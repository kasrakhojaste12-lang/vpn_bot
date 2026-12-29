"""برنامه‌های اتصال برای Mini App: لینک دانلود مستقیم و رسمی هر برنامه به تفکیک دستگاه."""
from __future__ import annotations

import asyncio
import logging
import re
import time

import aiohttp

logger = logging.getLogger(__name__)

GITHUB = "https://github.com"
REFRESH_SECONDS = 6 * 3600
RETRY_SECONDS = 600

# نام فایل این برنامه‌ها شمارهٔ نسخه دارد، پس لینک ثابت «آخرین نسخه» ندارند.
# این نسخه‌ها بررسی شده‌اند و تا وقتی نسخهٔ تازه‌تر از گیت‌هاب خوانده نشود استفاده می‌شوند.
_tags = {"2dust/v2rayNG": "2.3.15", "throneproj/Throne": "1.4.7", "KaringX/karing": "v1.2.29.3212"}
_next_refresh = 0.0
_lock = asyncio.Lock()


def _latest(repo: str, file: str) -> str:
    return f"{{github}}/{repo}/releases/latest/download/{file}"


def _tagged(repo: str, file: str) -> str:
    return f"{{github}}/{repo}/releases/download/{{tag:{repo}}}/{file}"


def _app_store(app_id: int) -> str:
    return f"https://apps.apple.com/app/id{app_id}"


def _google_play(package: str) -> str:
    return f"https://play.google.com/store/apps/details?id={package}"


_HAPP, _INCY = "Happ-proxy/happ-desktop", "INCY-DEV/incy-platforms"
_HIDDIFY, _V2RAYN = "hiddify/hiddify-app", "2dust/v2rayN"
_THRONE, _KARING = "throneproj/Throne", "KaringX/karing"

# add: برنامه لینک اشتراک را با یک لمس می‌گیرد (قالب لینک‌ها در webapp/open.html است).
# {version} همان tag بدون v اول است.
APPS = [
    {"id": "happ", "name": "Happ", "note": "ساده و مناسب شروع", "add": True, "files": {
        "android": [("دانلود", _latest("Happ-proxy/happ-android", "Happ.apk")),
                    ("Google Play", _google_play("com.happproxy"))],
        "ios": [("App Store", _app_store(6504287215))],
        "windows": [("دانلود", _latest(_HAPP, "setup-Happ.x64.exe"))],
        "macos": [("دانلود", _latest(_HAPP, "Happ.macOS.universal.dmg"))],
        "linux": [("دانلود deb", _latest(_HAPP, "Happ.linux.x64.deb")),
                  ("rpm", _latest(_HAPP, "Happ.linux.x64.rpm"))]}},
    {"id": "incy", "name": "INCY", "note": "برای موبایل و کامپیوتر", "add": True, "files": {
        "android": [("دانلود", _latest(_INCY, "Incy.apk")),
                    ("Google Play", _google_play("llc.itdev.incy"))],
        "ios": [("App Store", _app_store(6756943388))],
        # سازنده نسخهٔ کامپیوتر را هنوز pre-alpha می‌داند.
        "windows": [("دانلود نسخهٔ آزمایشی", _latest(_INCY, "incy-windows-setup.exe"))],
        "macos": [("App Store", _app_store(6756943388))],
        "linux": [("دانلود نسخهٔ آزمایشی deb", _latest(_INCY, "incy-linux-x64.deb")),
                  ("rpm", _latest(_INCY, "incy-linux-x64.rpm"))]}},
    {"id": "v2rayng", "name": "v2rayNG", "note": "متن‌باز، با زبان فارسی", "add": True, "files": {
        "android": [("دانلود", _tagged("2dust/v2rayNG", "v2rayNG_{version}_universal.apk"))]}},
    {"id": "hiddify", "name": "Hiddify", "note": "متن‌باز، با زبان فارسی", "add": True, "files": {
        "android": [("دانلود", _latest(_HIDDIFY, "Hiddify-Android-arm64.apk")),
                    ("گوشی قدیمی", _latest(_HIDDIFY, "Hiddify-Android-arm7.apk")),
                    ("Google Play", _google_play("app.hiddify.com"))],
        "ios": [("App Store", _app_store(6596777532))],
        "windows": [("دانلود", _latest(_HIDDIFY, "Hiddify-Windows-Setup-x64.exe"))],
        "macos": [("دانلود", _latest(_HIDDIFY, "Hiddify-MacOS.dmg"))],
        "linux": [("دانلود AppImage", _latest(_HIDDIFY, "Hiddify-Linux-x64.AppImage")),
                  ("deb", _latest(_HIDDIFY, "Hiddify-Debian-x64.deb"))]}},
    {"id": "v2rayn", "name": "v2rayN", "note": "متن‌باز، با زبان فارسی و تنظیمات کامل", "add": False, "files": {
        "windows": [("دانلود", _latest(_V2RAYN, "v2rayN-windows-64-desktop.zip"))],
        "macos": [("دانلود", _latest(_V2RAYN, "v2rayN-macos-arm64.dmg")),
                  ("مک اینتل", _latest(_V2RAYN, "v2rayN-macos-64.dmg"))],
        "linux": [("دانلود deb", _latest(_V2RAYN, "v2rayN-linux-64.deb")),
                  ("rpm", _latest(_V2RAYN, "v2rayN-linux-rhel-64.rpm"))]}},
    # نسخهٔ مک Throne امضا ندارد و بدون دستور ترمینال باز نمی‌شود، پس پیشنهاد نمی‌شود.
    {"id": "throne", "name": "Throne", "note": "متن‌باز، با زبان فارسی، برای کامپیوتر", "add": True, "files": {
        "windows": [("دانلود", _tagged(_THRONE, "Throne-{version}-windows-universal-installer.exe"))],
        "linux": [("دانلود deb", _tagged(_THRONE, "Throne-{version}-debian-amd64.deb")),
                  ("rpm", _tagged(_THRONE, "Throne-{version}-fedora-amd64.rpm"))]}},
    {"id": "streisand", "name": "Streisand", "note": "برای آیفون و آیپد", "add": True, "files": {
        "ios": [("App Store", _app_store(6450534064))]}},
    {"id": "v2box", "name": "V2Box", "note": "برای آیفون و آیپد", "add": False, "files": {
        "ios": [("App Store", _app_store(6446814690))]}},
    {"id": "karing", "name": "Karing", "note": "متن‌باز، برای موبایل و کامپیوتر", "add": True, "files": {
        "android": [("دانلود", _tagged(_KARING, "karing_{version}_android_arm64-v8a.apk")),
                    ("گوشی قدیمی", _tagged(_KARING, "karing_{version}_android_armeabi-v7a.apk"))],
        "ios": [("App Store", _app_store(6472431552))],
        "windows": [("دانلود", _tagged(_KARING, "karing_{version}_windows_x64.exe"))],
        "macos": [("دانلود", _tagged(_KARING, "karing_{version}_macos_universal.dmg"))],
        "linux": [("دانلود deb", _tagged(_KARING, "karing_{version}_linux_amd64.deb")),
                  ("rpm", _tagged(_KARING, "karing_{version}_linux_amd64.rpm"))]}},
]


def _fill(template: str, tags: dict) -> str:
    url = template.replace("{github}", GITHUB)
    for repo, tag in tags.items():
        if f"{{tag:{repo}}}" in url:
            url = url.replace(f"{{tag:{repo}}}", tag).replace("{version}", tag.removeprefix("v"))
    return url


async def _newer_tag(session: aiohttp.ClientSession, repo: str) -> str:
    """آخرین نسخه، فقط اگر همهٔ فایل‌هایی که لینک می‌دهیم در آن باشد."""
    async with session.head(f"{GITHUB}/{repo}/releases/latest", allow_redirects=False) as response:
        tag = response.headers.get("Location", "").rpartition("/tag/")[2]
    if not re.fullmatch(r"[\w.-]{1,40}", tag):
        raise ValueError("no release tag")
    if tag == _tags[repo]:
        return tag
    for app in APPS:
        for files in app["files"].values():
            for _, template in files:
                if f"{{tag:{repo}}}" in template:
                    async with session.head(_fill(template, {repo: tag}), allow_redirects=False) as response:
                        if response.status not in (200, 302):
                            raise ValueError(f"release {tag} has no {template.rpartition('/')[2]}")
    return tag


async def _refresh() -> None:
    global _next_refresh
    async with _lock:
        if time.monotonic() < _next_refresh:
            return
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6)) as session:
            found = await asyncio.gather(*(_newer_tag(session, repo) for repo in _tags), return_exceptions=True)
        failed = False
        for repo, tag in zip(list(_tags), found):
            if isinstance(tag, str):
                _tags[repo] = tag
            else:
                failed = True
                logger.warning("Latest version of %s was not read: %r", repo, tag)
        _next_refresh = time.monotonic() + (RETRY_SECONDS if failed else REFRESH_SECONDS)


async def list_apps() -> list[dict]:
    if time.monotonic() >= _next_refresh:
        await _refresh()
    return [{**app, "files": {platform: [{"label": label, "url": _fill(template, _tags)} for label, template in files]
                              for platform, files in app["files"].items()}} for app in APPS]
