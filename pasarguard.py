# -*- coding: utf-8 -*-
"""
کلاینت API پنل PasarGuard

مرجع endpoints (بر اساس OpenAPI/سورس رسمی PasarGuard panel):
  POST /api/admin/token                       (form: username, password) -> {access_token, token_type}
  GET  /api/admin                             (احراز هویت / اطلاعات ادمین فعلی)
  GET  /api/groups?limit=...                  -> {groups: [...], total}
  POST /api/user                              (ساخت کاربر) -> UserResponse
  GET  /api/user/{username}                   -> UserResponse
  PUT  /api/user/{username}                   (ویرایش: data_limit, expire, status, group_ids, ...)
  PUT  /api/user/{username}/disabled          (body: {"disabled": bool})
  POST /api/user/{username}/reset             (صفر کردن مصرف)
  DELETE /api/user/{username}
  GET  <subscription_url>/raw                 (لیست خام لینک‌های کانفیگ، بدون احراز هویت)

احراز هویت:
  - کلید API پنل (فرمت pg_key_...) با هدر X-Api-Key (روش توصیه‌شده PasarGuard)
  - یا نام کاربری/رمز ادمین با توکن Bearer (POST /api/admin/token)

هیچ رمز/توکن/کلیدی لاگ نمی‌شود.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import quote

import aiohttp

import config
import database as db
from config import format_toman  # noqa: F401  (برای سازگاری import ها)

logger = logging.getLogger(__name__)

# backoff پیش‌فرض برای خطاهای شبکه/5xx (ثانیه)؛ در تست‌ها قابل بازنویسی است
DEFAULT_HTTP_BACKOFF = 0.5
DEFAULT_RETRIES = 2  # یعنی حداکثر ۳ تلاش برای هر درخواست

# کش توکن‌ها: key -> (access_token, expires_at_ts or None)
_token_cache: dict[str, tuple[str, float | None]] = {}


def reset_token_cache() -> None:
    _token_cache.clear()


class PasarGuardError(Exception):
    """خطای پایه پنل PasarGuard"""

    def __init__(self, message: str, status: int | None = None, detail: str | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.detail = detail


class PasarGuardConfigError(PasarGuardError):
    """تنظیمات پنل ناقص/نامعتبر است"""


class PasarGuardAuthError(PasarGuardError):
    """احراز هویت پنل ناموفق بود"""


class PasarGuardNotFound(PasarGuardError):
    """کاربر/منبع در پنل یافت نشد"""


class PasarGuardUnavailable(PasarGuardError):
    """پنل در دسترس نیست یا خطای سرور/شبکه"""


# ===================== تنظیمات مؤثر (env + بازنویسی DB) =====================

@dataclass
class PanelConfig:
    url: str = ""
    username: str = ""
    password: str = ""
    api_key: str = ""
    auth_mode: str = "auto"
    group_ids: list[int] = field(default_factory=list)
    timeout: int = 15

    @property
    def effective_auth_mode(self) -> str:
        mode = (self.auth_mode or "auto").strip().lower()
        if mode == "api_key":
            return "api_key"
        if mode == "password":
            return "password"
        return "api_key" if self.api_key else "password"

    @property
    def configured(self) -> bool:
        if not self.url:
            return False
        if self.effective_auth_mode == "api_key":
            return bool(self.api_key)
        return bool(self.username and self.password)


def _parse_group_ids(raw) -> list[int]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        items = raw
    else:
        items = str(raw).replace(" ", "").split(",")
    result: list[int] = []
    for item in items:
        try:
            value = int(str(item).strip())
        except (TypeError, ValueError):
            continue
        if value > 0 and value not in result:
            result.append(value)
    return result


def _env_config() -> PanelConfig:
    return PanelConfig(
        url=str(getattr(config, "PANEL_URL", "") or "").strip().rstrip("/"),
        username=str(getattr(config, "PANEL_USERNAME", "") or ""),
        password=str(getattr(config, "PANEL_PASSWORD", "") or ""),
        api_key=str(getattr(config, "PANEL_API_KEY", "") or "").strip(),
        auth_mode=str(getattr(config, "PANEL_AUTH_MODE", "auto") or "auto").strip().lower(),
        group_ids=_parse_group_ids(getattr(config, "PANEL_GROUP_IDS", []) or []),
        timeout=int(getattr(config, "PANEL_TIMEOUT_SECONDS", 15) or 15),
    )


async def get_panel_config() -> PanelConfig:
    """ترکیب مقادیر .env با بازنویسی‌های ذخیره‌شده در پنل وب (DB بر env اولویت دارد)."""
    cfg = _env_config()
    try:
        row = await db.get_panel_settings_row()
    except Exception:
        row = None
    if row:
        if row.get("url") is not None:
            cfg.url = str(row["url"] or "").strip().rstrip("/")
        if row.get("username") is not None:
            cfg.username = str(row["username"] or "")
        if row.get("password") is not None:
            cfg.password = str(row["password"] or "")
        if row.get("api_key") is not None:
            cfg.api_key = str(row["api_key"] or "").strip()
        if row.get("auth_mode") is not None and str(row["auth_mode"]).strip():
            cfg.auth_mode = str(row["auth_mode"]).strip().lower()
        if row.get("group_ids") is not None:
            cfg.group_ids = _parse_group_ids(row["group_ids"])
    if cfg.timeout <= 0:
        cfg.timeout = 15
    return cfg


# ===================== کلاینت =====================

def _jwt_exp(token: str) -> float | None:
    """خواندن exp از JWT بدون اعتبارسنجی امضا (فقط برای تازه‌سازی زودتر از انقضا)"""
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
        exp = data.get("exp")
        return float(exp) if exp is not None else None
    except Exception:
        return None


def _extract_detail(data) -> str:
    """استخراج پیام خطای FastAPI بدون افشای اطلاعات حساس"""
    if isinstance(data, dict):
        detail = data.get("detail")
        if isinstance(detail, str):
            return detail[:300]
        if isinstance(detail, list):
            parts = []
            for item in detail[:5]:
                if isinstance(item, dict):
                    loc = ".".join(str(x) for x in (item.get("loc") or [])[-2:])
                    msg = str(item.get("msg") or "")
                    parts.append(f"{loc}: {msg}" if loc else msg)
                else:
                    parts.append(str(item))
            return "; ".join(parts)[:300]
    if isinstance(data, str):
        return data[:300]
    return ""


class PasarGuardClient:
    """کلاینت async پنل PasarGuard با کش توکن، تایم‌اوت و retry با backoff"""

    def __init__(self, cfg: PanelConfig | None = None, *, backoff_base: float = DEFAULT_HTTP_BACKOFF,
                 retries: int = DEFAULT_RETRIES, timeout: float | None = None):
        if cfg is None:
            raise PasarGuardConfigError("تنظیمات پنل بارگذاری نشده است.")
        self.cfg = cfg
        self.base_url = (cfg.url or "").strip().rstrip("/")
        if not self.base_url:
            raise PasarGuardConfigError(
                "آدرس پنل PasarGuard تنظیم نشده است. PANEL_URL را در .env یا تب «پنل PasarGuard» وارد کنید."
            )
        if not (self.base_url.startswith("http://") or self.base_url.startswith("https://")):
            raise PasarGuardConfigError("آدرس پنل باید با http:// یا https:// شروع شود.")
        self.auth_mode = cfg.effective_auth_mode
        if self.auth_mode == "api_key" and not cfg.api_key:
            raise PasarGuardConfigError("کلید API پنل (PANEL_API_KEY) تنظیم نشده است.")
        if self.auth_mode == "password" and not (cfg.username and cfg.password):
            raise PasarGuardConfigError("نام کاربری و رمز پنل (PANEL_USERNAME / PANEL_PASSWORD) تنظیم نشده است.")
        self.timeout = aiohttp.ClientTimeout(total=float(timeout or cfg.timeout or 15), connect=5, sock_read=float(timeout or cfg.timeout or 15))
        self.backoff_base = max(0.0, float(backoff_base))
        self.retries = max(0, int(retries))

    # ---------- احراز هویت ----------

    def _cache_key(self) -> str:
        return f"{self.base_url}|{self.cfg.username}|{self.cfg.password}"

    async def _fetch_token(self) -> str:
        url = f"{self.base_url}/api/admin/token"
        form = {
            "grant_type": "password",
            "username": self.cfg.username,
            "password": self.cfg.password,
        }
        last_exc: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                async with aiohttp.ClientSession(timeout=self.timeout) as session:
                    async with session.post(url, data=form) as resp:
                        status = resp.status
                        try:
                            data = await resp.json(content_type=None)
                        except Exception:
                            data = None
                        if status == 200 and isinstance(data, dict) and data.get("access_token"):
                            token = str(data["access_token"])
                            exp = _jwt_exp(token)
                            _token_cache[self._cache_key()] = (token, exp)
                            logger.info("PasarGuard: توکن ادمین با موفقیت دریافت شد")
                            return token
                        if status in (400, 401, 403):
                            logger.warning("PasarGuard: ورود ادمین ناموفق بود (status=%s)", status)
                            raise PasarGuardAuthError(
                                "ورود به پنل PasarGuard ناموفق بود؛ نام کاربری/رمز یا کلید API را بررسی کنید.",
                                status=status, detail=_extract_detail(data),
                            )
                        if status in (429, 500, 502, 503, 504):
                            last_exc = PasarGuardUnavailable(
                                f"پنل PasarGuard خطای موقت داد (HTTP {status}).", status=status
                            )
                        else:
                            raise PasarGuardError(
                                f"خطای پنل PasarGuard در دریافت توکن (HTTP {status}).",
                                status=status, detail=_extract_detail(data),
                            )
            except PasarGuardError:
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                last_exc = exc
                logger.warning("PasarGuard: خطای شبکه در دریافت توکن (attempt %s): %s", attempt + 1, type(exc).__name__)
            if attempt < self.retries:
                await asyncio.sleep(self.backoff_base * (2 ** attempt))
        raise PasarGuardUnavailable(f"امکان اتصال به پنل PasarGuard وجود ندارد: {type(last_exc).__name__ if last_exc else 'unknown'}")

    async def _get_token(self, force_refresh: bool = False) -> str:
        key = self._cache_key()
        if not force_refresh:
            cached = _token_cache.get(key)
            if cached:
                token, exp = cached
                if exp is None or exp > time.time() + 30:
                    return token
        return await self._fetch_token()

    def _auth_headers(self, token: str | None = None) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.auth_mode == "api_key":
            headers["X-Api-Key"] = self.cfg.api_key
        else:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    # ---------- درخواست HTTP ----------

    async def _request(self, method: str, path: str, *, json_body: dict | None = None,
                       params: dict | None = None, expect_json: bool = True,
                       retries: int | None = None):
        url = f"{self.base_url}{path}"
        # A lost write response is ambiguous. Reconcile it at order level before retrying.
        max_retries = self.retries if retries is None else max(0, int(retries))
        if method != "GET":
            max_retries = 0
        refreshed = False
        attempt = 0
        while True:
            token = None if self.auth_mode == "api_key" else await self._get_token()
            headers = self._auth_headers(token)
            try:
                async with aiohttp.ClientSession(timeout=self.timeout) as session:
                    # aiohttp also retries PUT on disconnect independently of our own loop.
                    if method != "GET" and hasattr(session, "_retry_connection"):
                        session._retry_connection = False
                    async with session.request(method, url, json=json_body, params=params, headers=headers,
                                               allow_redirects=method == "GET") as resp:
                        status = resp.status
                        logger.info("PasarGuard API: %s %s -> %s", method, path, status)
                        if status == 401:
                            if self.auth_mode == "password" and not refreshed:
                                refreshed = True
                                logger.info("PasarGuard: توکن منقضی/نامعتبر شد؛ تازه‌سازی توکن")
                                _token_cache.pop(self._cache_key(), None)
                                continue
                            raise PasarGuardAuthError(
                                "احراز هویت پنل PasarGuard نامعتبر است (کلید API یا نام کاربری/رمز را بررسی کنید).",
                                status=401,
                            )
                        if status == 404:
                            raise PasarGuardNotFound("کاربر مورد نظر در پنل PasarGuard یافت نشد.", status=404)
                        if status >= 400:
                            try:
                                data = await resp.json(content_type=None)
                            except Exception:
                                data = (await resp.text())[:300]
                            detail = _extract_detail(data)
                            if status == 409:
                                raise PasarGuardError(
                                    "کاربر با این نام از قبل در پنل PasarGuard وجود دارد.",
                                    status=409, detail=detail,
                                )
                            if status == 403:
                                raise PasarGuardError(
                                    "دسترسی API به این بخش از پنل PasarGuard مجاز نیست" + (f": {detail}" if detail else ""),
                                    status=403, detail=detail,
                                )
                            if status in (429, 500, 502, 503, 504):
                                if attempt < max_retries:
                                    wait = self.backoff_base * (2 ** attempt)
                                    attempt += 1
                                    logger.warning("PasarGuard: خطای موقت HTTP %s؛ تلاش مجدد %s/%s", status, attempt, max_retries)
                                    await asyncio.sleep(wait)
                                    continue
                                raise PasarGuardUnavailable(
                                    f"پنل PasarGuard پس از چند تلاش در دسترس نشد (HTTP {status}).",
                                    status=status, detail=detail,
                                )
                            raise PasarGuardError(
                                f"خطای پنل PasarGuard (HTTP {status})" + (f": {detail}" if detail else ""),
                                status=status, detail=detail,
                            )
                        if status == 204 or not expect_json:
                            return None
                        try:
                            return await resp.json(content_type=None)
                        except Exception:
                            raise PasarGuardError("پاسخ نامعتبر از پنل PasarGuard دریافت شد.", status=status)
            except PasarGuardError:
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                if attempt < max_retries:
                    wait = self.backoff_base * (2 ** attempt)
                    attempt += 1
                    logger.warning(
                        "PasarGuard: خطای شبکه (%s)؛ تلاش مجدد %s/%s",
                        type(exc).__name__, attempt, max_retries,
                    )
                    await asyncio.sleep(wait)
                    continue
                logger.warning("PasarGuard: خطای شبکه در %s %s: %s", method, path, type(exc).__name__)
                raise PasarGuardUnavailable(
                    f"امکان اتصال به پنل PasarGuard وجود ندارد ({type(exc).__name__})."
                )

    # ---------- متدهای API ----------

    async def get_current_admin(self) -> dict:
        data = await self._request("GET", "/api/admin")
        return data if isinstance(data, dict) else {}

    async def list_groups(self) -> list[dict]:
        try:
            data = await self._request("GET", "/api/groups", params={"limit": 100, "offset": 0})
        except PasarGuardNotFound:
            return []
        groups = data.get("groups") if isinstance(data, dict) else data
        return groups if isinstance(groups, list) else []

    async def list_inbounds(self) -> list:
        try:
            data = await self._request("GET", "/api/inbounds")
            return data if isinstance(data, list) else []
        except PasarGuardError:
            return []

    async def resolve_group_ids(self, group_ids: list[int] | None = None) -> list[int]:
        if group_ids:
            return [int(g) for g in group_ids if int(g) > 0]
        if self.cfg.group_ids:
            return list(self.cfg.group_ids)
        groups = await self.list_groups()
        enabled = [g for g in groups if isinstance(g, dict) and not g.get("is_disabled")]
        if len(enabled) == 1 and enabled[0].get("id") is not None:
            logger.info("PasarGuard: گروه پیش‌فرض به‌صورت خودکار انتخاب شد (id=%s)", enabled[0]["id"])
            return [int(enabled[0]["id"])]
        if not enabled:
            raise PasarGuardConfigError(
                "هیچ گروه فعالی در پنل PasarGuard یافت نشد؛ ابتدا در پنل گروه بسازید یا PANEL_GROUP_IDS را تنظیم کنید."
            )
        raise PasarGuardConfigError(
            "چند گروه در پنل PasarGuard وجود دارد؛ گروه پیش‌فرض را در تنظیمات پنل (یا PANEL_GROUP_IDS در .env) انتخاب کنید."
        )

    async def create_user(self, username: str, data_limit: int, expire: int,
                          group_ids: list[int] | None = None, note: str | None = None,
                          status: str = "active", hwid_limit: int | None = None) -> dict:
        groups = await self.resolve_group_ids(group_ids)
        payload: dict = {
            "username": username,
            "status": status,
            "data_limit": max(0, int(data_limit)),
            "expire": max(0, int(expire or 0)),
            "data_limit_reset_strategy": "no_reset",
            "group_ids": groups,
        }
        if note:
            payload["note"] = str(note)[:500]
        if hwid_limit is not None:
            payload["hwid_limit"] = max(0, int(hwid_limit))
        data = await self._request("POST", "/api/user", json_body=payload)
        return data if isinstance(data, dict) else {}

    async def get_user(self, username: str) -> dict:
        safe = quote(str(username), safe="")
        data = await self._request("GET", f"/api/user/{safe}")
        return data if isinstance(data, dict) else {}

    async def list_users(self, offset: int = 0, limit: int = 100,
                         search: str | None = None) -> dict:
        """دریافت صفحه‌ای کاربران پنل (GET /api/users?offset=&limit=) → {users, total}.

        برای بررسی گروهی سرویس‌ها بدون ارسال یک درخواست به ازای هر کاربر استفاده می‌شود.
        """
        params: dict = {"offset": max(0, int(offset)), "limit": max(1, int(limit))}
        if search:
            params["search"] = str(search)
        data = await self._request("GET", "/api/users", params=params)
        if isinstance(data, dict):
            users = data.get("users")
            total = data.get("total")
        elif isinstance(data, list):
            users = data
            total = len(data)
        else:
            users, total = [], 0
        if not isinstance(users, list):
            users = []
        try:
            total_int = int(total) if total is not None else len(users)
        except (TypeError, ValueError):
            total_int = len(users)
        return {"users": users, "total": max(total_int, len(users))}

    async def modify_user(self, username: str, **fields) -> dict:
        payload: dict = {}
        for key in ("data_limit", "expire", "status", "group_ids", "note",
                    "data_limit_reset_strategy", "hwid_limit"):
            if key in fields and fields[key] is not None:
                payload[key] = fields[key]
        if "data_limit" in payload:
            payload["data_limit"] = max(0, int(payload["data_limit"]))
        if "expire" in payload:
            payload["expire"] = max(0, int(payload["expire"] or 0))
        if "hwid_limit" in payload:
            payload["hwid_limit"] = max(0, int(payload["hwid_limit"]))
        safe = quote(str(username), safe="")
        data = await self._request("PUT", f"/api/user/{safe}", json_body=payload)
        return data if isinstance(data, dict) else {}

    async def reset_usage(self, username: str) -> dict:
        safe = quote(str(username), safe="")
        data = await self._request("POST", f"/api/user/{safe}/reset")
        return data if isinstance(data, dict) else {}

    async def revoke_subscription(self, username: str) -> dict:
        """لینک و کلیدهای تازه می‌سازد؛ لینک و کانفیگ‌های قبلی از کار می‌افتند."""
        safe = quote(str(username), safe="")
        data = await self._request("POST", f"/api/user/{safe}/revoke_sub")
        return data if isinstance(data, dict) else {}

    async def get_daily_usage(self, username: str, start: datetime, end: datetime) -> dict[str, int]:
        """مصرف هر روز به بایت، با کلید تاریخ در منطقهٔ زمانی start"""
        safe = quote(str(username), safe="")
        data = await self._request("GET", f"/api/user/{safe}/usage", params={
            "period": "day", "start": start.isoformat(), "end": end.isoformat()})
        days: dict[str, int] = {}
        for rows in ((data or {}).get("stats") or {}).values():
            for row in rows:
                day = datetime.fromisoformat(row["period_start"]).astimezone(start.tzinfo).date().isoformat()
                days[day] = days.get(day, 0) + int(row["total_traffic"])
        return days

    async def set_disabled(self, username: str, disabled: bool) -> dict:
        safe = quote(str(username), safe="")
        data = await self._request(
            "PUT", f"/api/user/{safe}/disabled", json_body={"disabled": bool(disabled)}
        )
        return data if isinstance(data, dict) else {}

    async def delete_user(self, username: str) -> None:
        safe = quote(str(username), safe="")
        await self._request("DELETE", f"/api/user/{safe}", expect_json=False)

    # ---------- لینک اشتراک و کانفیگ‌ها ----------

    def _absolute_url(self, url: str) -> str:
        """تبدیل subscription_url برگشتی پنل به URL کامل و قابل باز شدن.

        PasarGuard ممکن است subscription_url را به شکل‌های زیر برگرداند (بر اساس
        تنظیمات url_prefix / sub_domain و مسیر subscription):
          - https://sub.example.com/sub/token  (کامل) → بدون تغییر
          - //sub.example.com/sub/token        (protocol-relative) → افزودن scheme پنل
          - sub.example.com/sub/token          (دامنه بدون scheme) → افزودن scheme پنل
          - /sub/token یا sub/token            (مسیر نسبی) → ترکیب با آدرس پنل
        """
        url = (url or "").strip()
        if not url:
            return ""
        if url.startswith(("http://", "https://")):
            return url
        base = self.base_url.rstrip("/")
        base_scheme = "https"
        if base.startswith("http://"):
            base_scheme = "http"
        elif base.startswith("https://"):
            base_scheme = "https"
        if url.startswith("//"):
            return f"{base_scheme}:{url}"
        if url.startswith("/"):
            return base + url
        # اگر بخش اول شبیه دامنه/هاست است (مثل sub.example.com یا host:port)
        first_segment = url.split("/", 1)[0]
        if "." in first_segment or ":" in first_segment:
            return f"{base_scheme}://{url}"
        return f"{base}/{url}"

    async def fetch_raw_links(self, subscription_url: str) -> list[str]:
        """دریافت لیست لینک‌های کانفیگ از مسیر /raw لینک اشتراک (در صورت پشتیبانی پنل)"""
        sub_url = self._absolute_url(subscription_url)
        if not sub_url:
            return []
        raw_url = sub_url.rstrip("/") + "/raw"
        try:
            timeout = aiohttp.ClientTimeout(total=min(float(self.cfg.timeout or 15), 10), connect=5)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(raw_url, headers={"Accept": "text/plain"}) as resp:
                    if resp.status != 200:
                        logger.info("PasarGuard: دریافت raw links ناموفق بود (HTTP %s)", resp.status)
                        return []
                    text = await resp.text()
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            logger.info("PasarGuard: دریافت raw links ممکن نشد (%s)", type(exc).__name__)
            return []
        links = []
        for line in text.splitlines():
            line = line.strip()
            if line:
                links.append(line)
            if len(links) >= 100:
                break
        return links

    async def get_subscription_links(self, username: str | None = None, user: dict | None = None) -> dict:
        if user is None:
            if not username:
                raise PasarGuardError("نام کاربری پنل مشخص نیست.")
            user = await self.get_user(username)
        sub_url = self._absolute_url(str(user.get("subscription_url") or ""))
        links = await self.fetch_raw_links(sub_url) if sub_url else []
        return {"subscription_url": sub_url, "config_links": links, "user": user}

    async def test_connection(self) -> dict:
        started = time.monotonic()
        admin = await self.get_current_admin()
        latency_ms = int((time.monotonic() - started) * 1000)
        groups = None
        groups_error = None
        try:
            groups = await self.list_groups()
        except PasarGuardError as exc:
            groups_error = exc.message
        return {
            "ok": True,
            "admin_username": admin.get("username") or self.cfg.username or "",
            "is_owner": bool(admin.get("is_owner")) if "is_owner" in admin else None,
            "latency_ms": latency_ms,
            "auth_mode": self.auth_mode,
            "groups": groups,
            "groups_error": groups_error,
        }
