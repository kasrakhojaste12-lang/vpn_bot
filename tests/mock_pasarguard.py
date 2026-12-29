# -*- coding: utf-8 -*-
"""
سرور جعلی (Mock) API پنل PasarGuard برای تست‌های خودکار

پیاده‌سازی حداقلی اما وفادار به قرارداد رسمی PasarGuard:
  POST /api/admin/token
  GET  /api/admin
  GET  /api/groups
  GET  /api/inbounds
  POST /api/user
  GET/PUT /api/user/{username}
  PUT  /api/user/{username}/disabled
  POST /api/user/{username}/reset
  DELETE /api/user/{username}
  GET  /sub/{token}
  GET  /sub/{token}/raw

امکانات تست:
  - دو روش احراز هویت: X-Api-Key یا Bearer token (از /api/admin/token)
  - شبیه‌سازی قطعی سرویس (state.outage = True → 503)
  - شبیه‌سازی خطای موقت n درخواست API بعدی (state.fail_api_requests)
  - انقضای توکن‌ها (state.expire_tokens()) برای تست تازه‌سازی خودکار
  - لاگ درخواست‌ها در state.requests
"""
from __future__ import annotations

import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from aiohttp import web

STATE_KEY = web.AppKey("state", object)
USERNAME_RE = re.compile(r"^[a-zA-Z0-9\-_@.]+$")
CONSECUTIVE_SPECIAL_RE = re.compile(r"[-_@.]{2}")


def _to_iso(expire) -> str | None:
    """تبدیل expire ورودی (int/ISO/None) به ISO UTC ثانیه‌ای مثل پاسخ PasarGuard"""
    if expire is None or expire == 0 or expire == "":
        return None
    if isinstance(expire, (int, float)):
        ts = int(expire)
        if ts > 10 ** 12:
            ts //= 1000
        if ts <= 0:
            return None
        return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(expire, str):
        text = expire.strip()
        if not text:
            return None
        try:
            return _to_iso(int(text))
        except ValueError:
            pass
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            return None
    return None


class MockPanelState:
    def __init__(self):
        self.admin_username = "paneladmin"
        self.admin_password = "PanelPass123!"
        self.api_key = "pg_key_11111111-2222-3333-4444-555555555555"
        self.groups = [
            {"id": 1, "name": "Default", "inbound_tags": ["vless-tcp"], "is_disabled": False, "total_users": 0},
            {"id": 2, "name": "Premium", "inbound_tags": ["vless-tcp", "trojan-ws"], "is_disabled": False, "total_users": 0},
            {"id": 3, "name": "Old", "inbound_tags": ["vmess"], "is_disabled": True, "total_users": 0},
        ]
        self.inbounds = [
            {"tag": "vless-tcp", "protocol": "vless", "port": 443},
            {"tag": "trojan-ws", "protocol": "trojan", "port": 8443},
            {"tag": "vmess", "protocol": "vmess", "port": 2053},
        ]
        self.users: dict[str, dict] = {}
        self.tokens: set[str] = set()
        self.token_counter = 0
        self.user_id_counter = 0
        self.requests: list[dict] = []
        self.outage = False
        self.fail_api_requests = 0
        self.fail_status = 503
        self.relative_subscription_url = False
        self.raw_links_enabled = True
        self.raw_links_override: list[str] | None = None
        self.base_url = ""
        self.sub_secret = "subsecret"

    def expire_tokens(self):
        self.tokens.clear()

    def active_groups(self):
        return [g for g in self.groups if not g.get("is_disabled")]


class MockPasarguardServer:
    def __init__(self, state: MockPanelState | None = None):
        self.state = state or MockPanelState()
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._app = self._build_app()

    @property
    def url(self) -> str:
        return self.state.base_url

    def _build_app(self) -> web.Application:
        app = web.Application()
        app[STATE_KEY] = self.state
        app.middlewares.append(self._middleware)
        r = app.router
        r.add_post("/api/admin/token", self._token)
        r.add_get("/api/admin", self._get_admin)
        r.add_get("/api/groups", self._list_groups)
        r.add_get("/api/inbounds", self._list_inbounds)
        r.add_post("/api/user", self._create_user)
        r.add_get("/api/users", self._list_users)
        r.add_get("/api/user/{username}", self._get_user)
        r.add_put("/api/user/{username}", self._modify_user)
        r.add_put("/api/user/{username}/disabled", self._set_disabled)
        r.add_post("/api/user/{username}/reset", self._reset_user)
        r.add_post("/api/user/{username}/revoke_sub", self._revoke_sub)
        r.add_get("/api/user/{username}/usage", self._usage)
        r.add_delete("/api/user/{username}", self._delete_user)
        r.add_get("/sub/{token}", self._sub_page)
        r.add_get("/sub/{token}/raw", self._sub_raw)
        return app

    @web.middleware
    async def _middleware(self, request: web.Request, handler):
        state: MockPanelState = request.app[STATE_KEY]
        path = request.path
        entry = {
            "method": request.method,
            "path": path,
            "query": dict(request.query),
            "auth": self._auth_kind(request),
            "status": None,
        }
        # ثبت بدنه JSON برای بررسی payloadها در تست
        if request.method in ("POST", "PUT", "PATCH") and request.can_read_body:
            try:
                raw = await request.text()
                entry["body"] = raw
            except Exception:
                entry["body"] = ""
        if path.startswith("/api/"):
            if state.outage:
                entry["status"] = 503
                state.requests.append(entry)
                return web.json_response({"detail": "Service unavailable (simulated outage)"}, status=503)
            if state.fail_api_requests > 0:
                state.fail_api_requests -= 1
                entry["status"] = state.fail_status
                state.requests.append(entry)
                return web.json_response({"detail": "Simulated transient failure"}, status=state.fail_status)
        try:
            response = await handler(request)
        except web.HTTPException as exc:
            entry["status"] = exc.status
            state.requests.append(entry)
            raise
        entry["status"] = response.status
        state.requests.append(entry)
        return response

    def _auth_kind(self, request: web.Request) -> dict:
        state: MockPanelState = request.app[STATE_KEY]
        api_key = request.headers.get("X-Api-Key", "")
        auth = request.headers.get("Authorization", "")
        kind = {"api_key": False, "api_key_valid": False, "bearer": False, "bearer_valid": False}
        if api_key:
            kind["api_key"] = True
            kind["api_key_valid"] = api_key == state.api_key
        if auth:
            if auth.startswith("apikey "):
                kind["api_key"] = True
                kind["api_key_valid"] = auth[7:].strip() == state.api_key
            elif auth.startswith("Bearer "):
                kind["bearer"] = True
                kind["bearer_valid"] = auth[7:].strip() in state.tokens
        return kind

    def _authorized(self, request: web.Request) -> bool:
        state: MockPanelState = request.app[STATE_KEY]
        api_key = request.headers.get("X-Api-Key", "")
        auth = request.headers.get("Authorization", "")
        if api_key and api_key == state.api_key:
            return True
        if auth.startswith("apikey ") and auth[7:].strip() == state.api_key:
            return True
        if auth.startswith("Bearer ") and auth[7:].strip() in state.tokens:
            return True
        return False

    def _unauthorized(self) -> web.Response:
        return web.json_response({"detail": "Not authenticated"}, status=401)

    def _user_public(self, user: dict) -> dict:
        state: MockPanelState = self.state
        sub_path = f"/sub/{user['sub_token']}"
        sub_url = sub_path if state.relative_subscription_url else (state.base_url.rstrip("/") + sub_path)
        return {
            "id": user["id"],
            "username": user["username"],
            "status": user["status"],
            "used_traffic": user["used_traffic"],
            "data_limit": user["data_limit"],
            "expire": user["expire"],
            "hwid_limit": user.get("hwid_limit"),
            "data_limit_reset_strategy": user.get("data_limit_reset_strategy", "no_reset"),
            "group_ids": list(user["group_ids"]),
            "note": user.get("note") or "",
            "subscription_url": sub_url,
            "created_at": user["created_at"],
            "online_at": user.get("online_at"),
        }

    # ---------- auth ----------
    async def _token(self, request: web.Request) -> web.Response:
        state: MockPanelState = self.state
        if request.content_type in ("application/json", "application/json; charset=utf-8"):
            data = await request.json()
            username = data.get("username", "")
            password = data.get("password", "")
        else:
            post = await request.post()
            username = post.get("username", "")
            password = post.get("password", "")
            grant_type = post.get("grant_type", "password")
            if grant_type != "password":
                return web.json_response({"detail": "Unsupported grant_type"}, status=400)
        if username != state.admin_username or password != state.admin_password:
            return web.json_response({"detail": "Incorrect username or password"}, status=401)
        state.token_counter += 1
        token = f"mock.jwt.token{state.token_counter}"
        state.tokens.add(token)
        return web.json_response({"access_token": token, "token_type": "bearer"})

    async def _get_admin(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return self._unauthorized()
        return web.json_response({
            "id": 1,
            "username": self.state.admin_username,
            "is_owner": True,
            "role": "full_access",
        })

    async def _list_groups(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return self._unauthorized()
        try:
            limit = int(request.query.get("limit", "100"))
            offset = int(request.query.get("offset", "0"))
        except ValueError:
            return web.json_response({"detail": "Invalid pagination"}, status=400)
        groups = []
        for g in self.state.groups:
            item = dict(g)
            item["total_users"] = sum(1 for u in self.state.users.values() if g["id"] in u["group_ids"])
            groups.append(item)
        total = len(groups)
        return web.json_response({"groups": groups[offset:offset + limit], "total": total})

    async def _list_inbounds(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return self._unauthorized()
        return web.json_response(list(self.state.inbounds))

    # ---------- users ----------
    def _validate_groups(self, group_ids):
        if not isinstance(group_ids, list) or not group_ids:
            return "group_ids must be a non-empty list"
        known = {g["id"] for g in self.state.groups}
        for gid in group_ids:
            if not isinstance(gid, int) or isinstance(gid, bool) or gid not in known:
                return f"group {gid!r} does not exist"
        return None

    def _validate_username(self, username) -> str | None:
        if not isinstance(username, str):
            return "username must be a string"
        if not (3 <= len(username) <= 128):
            return "username length must be between 3 and 128"
        if not USERNAME_RE.match(username):
            return "username contains invalid characters"
        if CONSECUTIVE_SPECIAL_RE.search(username):
            return "username cannot contain consecutive special characters"
        return None

    async def _create_user(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return self._unauthorized()
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"detail": "Invalid JSON"}, status=400)
        username = body.get("username")
        err = self._validate_username(username)
        if err:
            return web.json_response({"detail": [{"msg": err}]}, status=422)
        if username in self.state.users:
            return web.json_response({"detail": "User already exists"}, status=409)
        group_err = self._validate_groups(body.get("group_ids"))
        if group_err:
            return web.json_response({"detail": [{"msg": group_err}]}, status=422)
        try:
            data_limit = int(body.get("data_limit") or 0)
        except (TypeError, ValueError):
            return web.json_response({"detail": "Invalid data_limit"}, status=422)
        if data_limit < 0:
            return web.json_response({"detail": "data_limit must be >= 0"}, status=422)
        expire = _to_iso(body.get("expire"))
        status = body.get("status") or "active"
        if status not in ("active", "on_hold", "disabled"):
            return web.json_response({"detail": "Invalid status"}, status=422)
        note = body.get("note") or ""
        if len(note) > 500:
            return web.json_response({"detail": "note is too long"}, status=422)
        hwid_limit = body.get("hwid_limit")
        if hwid_limit is not None:
            if isinstance(hwid_limit, bool):
                return web.json_response({"detail": "Invalid hwid_limit"}, status=422)
            try:
                hwid_limit = int(hwid_limit)
            except (TypeError, ValueError):
                return web.json_response({"detail": "Invalid hwid_limit"}, status=422)
            if hwid_limit < 0:
                return web.json_response({"detail": "hwid_limit must be >= 0"}, status=422)
        self.state.user_id_counter += 1
        uid = self.state.user_id_counter
        token = f"{self.state.sub_secret}{uid:04d}"
        user = {
            "id": uid,
            "username": username,
            "status": status,
            "used_traffic": 0,
            "data_limit": data_limit,
            "expire": expire,
            "hwid_limit": hwid_limit,
            "group_ids": list(body.get("group_ids")),
            "note": note,
            "data_limit_reset_strategy": body.get("data_limit_reset_strategy") or "no_reset",
            "sub_token": token,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        self.state.users[username] = user
        return web.json_response(self._user_public(user), status=200)

    def _find_user(self, username: str) -> dict | None:
        return self.state.users.get(username)

    async def _list_users(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return self._unauthorized()
        try:
            limit = int(request.query.get("limit", "100"))
            offset = int(request.query.get("offset", "0"))
        except ValueError:
            return web.json_response({"detail": "Invalid pagination"}, status=400)
        if limit < 0 or offset < 0:
            return web.json_response({"detail": "Invalid pagination"}, status=400)
        search = (request.query.get("search") or "").strip().lower()
        users = [
            self._user_public(u) for u in self.state.users.values()
            if not search or search in u["username"].lower()
        ]
        users.sort(key=lambda u: u["id"])
        total = len(users)
        return web.json_response({"users": users[offset:offset + limit], "total": total})

    async def _get_user(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return self._unauthorized()
        username = request.match_info["username"]
        user = self._find_user(username)
        if not user:
            return web.json_response({"detail": "User not found"}, status=404)
        return web.json_response(self._user_public(user))

    async def _modify_user(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return self._unauthorized()
        username = request.match_info["username"]
        user = self._find_user(username)
        if not user:
            return web.json_response({"detail": "User not found"}, status=404)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"detail": "Invalid JSON"}, status=400)
        if "data_limit" in body and body["data_limit"] is not None:
            try:
                new_limit = int(body["data_limit"])
            except (TypeError, ValueError):
                return web.json_response({"detail": "Invalid data_limit"}, status=422)
            if new_limit < 0:
                return web.json_response({"detail": "data_limit must be >= 0"}, status=422)
            user["data_limit"] = new_limit
        if "expire" in body and body["expire"] is not None:
            user["expire"] = _to_iso(body["expire"])
        if "status" in body and body["status"] is not None:
            if body["status"] not in ("active", "on_hold", "disabled"):
                return web.json_response({"detail": "Invalid status"}, status=422)
            user["status"] = body["status"]
        if "group_ids" in body and body["group_ids"]:
            group_err = self._validate_groups(body["group_ids"])
            if group_err:
                return web.json_response({"detail": [{"msg": group_err}]}, status=422)
            user["group_ids"] = list(body["group_ids"])
        if "note" in body and body["note"] is not None:
            user["note"] = str(body["note"])[:500]
        if "data_limit_reset_strategy" in body and body["data_limit_reset_strategy"] is not None:
            user["data_limit_reset_strategy"] = body["data_limit_reset_strategy"]
        if "hwid_limit" in body and body["hwid_limit"] is not None:
            hwid_limit = body["hwid_limit"]
            if isinstance(hwid_limit, bool):
                return web.json_response({"detail": "Invalid hwid_limit"}, status=422)
            try:
                hwid_limit = int(hwid_limit)
            except (TypeError, ValueError):
                return web.json_response({"detail": "Invalid hwid_limit"}, status=422)
            if hwid_limit < 0:
                return web.json_response({"detail": "hwid_limit must be >= 0"}, status=422)
            user["hwid_limit"] = hwid_limit
        return web.json_response(self._user_public(user))

    async def _set_disabled(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return self._unauthorized()
        username = request.match_info["username"]
        user = self._find_user(username)
        if not user:
            return web.json_response({"detail": "User not found"}, status=404)
        body = await request.json()
        if "disabled" not in body:
            return web.json_response({"detail": "disabled field is required"}, status=422)
        user["status"] = "disabled" if bool(body["disabled"]) else "active"
        return web.json_response(self._user_public(user))

    async def _reset_user(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return self._unauthorized()
        username = request.match_info["username"]
        user = self._find_user(username)
        if not user:
            return web.json_response({"detail": "User not found"}, status=404)
        user["used_traffic"] = 0
        return web.json_response(self._user_public(user))

    async def _delete_user(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return self._unauthorized()
        username = request.match_info["username"]
        if username not in self.state.users:
            return web.json_response({"detail": "User not found"}, status=404)
        del self.state.users[username]
        return web.Response(status=204)

    async def _revoke_sub(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return self._unauthorized()
        user = self.state.users.get(request.match_info["username"])
        if not user:
            return web.json_response({"detail": "User not found"}, status=404)
        user["sub_token"] += "new"
        return web.json_response(self._user_public(user))

    async def _usage(self, request: web.Request) -> web.Response:
        # Same shape as PasarGuard's UserUsageStatsList: {"-1": [{period_start, total_traffic}]}
        if not self._authorized(request):
            return self._unauthorized()
        user = self.state.users.get(request.match_info["username"])
        if not user:
            return web.json_response({"detail": "User not found"}, status=404)
        q = request.query
        return web.json_response({"period": q["period"], "start": q["start"], "end": q["end"],
                                  "stats": {"-1": user.get("usage", [])}})

    # ---------- subscription ----------
    def _find_by_sub_token(self, token: str) -> dict | None:
        for user in self.state.users.values():
            if user["sub_token"] == token:
                return user
        return None

    async def _sub_page(self, request: web.Request) -> web.Response:
        token = request.match_info["token"]
        user = self._find_by_sub_token(token)
        if not user:
            return web.Response(status=404, text="Not found")
        return web.Response(text=f"subscription page for {user['username']}", content_type="text/plain")

    async def _sub_raw(self, request: web.Request) -> web.Response:
        if not self.state.raw_links_enabled:
            return web.Response(status=404, text="Not found")
        token = request.match_info["token"]
        user = self._find_by_sub_token(token)
        if not user:
            return web.Response(status=404, text="Not found")
        if self.state.raw_links_override is not None:
            links = [str(x) for x in self.state.raw_links_override]
        else:
            links = [
                f"vless://11111111-2222-3333-4444-555555555555@vpn.example.com:443?type=tcp&security=tls#{user['username']}-vless",
                f"trojan://secretpass@vpn.example.com:8443?type=ws&security=tls#{user['username']}-trojan",
            ]
        return web.Response(text="\n".join(links) + ("\n" if links else ""), content_type="text/plain")

    # ---------- lifecycle ----------
    async def start(self) -> "MockPasarguardServer":
        self._runner = web.AppRunner(self._app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await self._site.start()
        port = self._site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        self.state.base_url = f"http://127.0.0.1:{port}"
        return self

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None


@asynccontextmanager
async def running_mock_pasarguard(state: MockPanelState | None = None):
    server = MockPasarguardServer(state)
    await server.start()
    try:
        yield server
    finally:
        await server.stop()
