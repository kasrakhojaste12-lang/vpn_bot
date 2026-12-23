# -*- coding: utf-8 -*-
"""
تست مرورگر واقعی پنل مدیریت (اختیاری، نیازمند Google Chrome یا Microsoft Edge)

این اسکریپت سرور پنل را روی یک دیتابیس موقت با داده‌های آزمایشی بالا می‌آورد و رابط کاربری را
در حالت headless با Chrome DevTools Protocol اجرا و سناریوی کامل را انجام می‌دهد:
راه‌اندازی اولیه → داشبورد → بررسی فونت استعداد → ناوبری تعاملی پیش‌نمایش →
افزودن زیردکمه و زیرِ زیردکمه برای «خرید سرویس» → تغییر نام/رنگ زیرمنوی موجود →
جابه‌جایی ترتیب → حذف با تایید → بررسی درخت در موبایل → متن‌ها → پلن‌ها → کاربران و سفارش‌ها.

اجرا:
    python tests/browser_e2e.py
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import aiohttp
from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import database as db  # noqa: E402
from tests.mock_pasarguard import MockPasarguardServer  # noqa: E402

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def find_chrome() -> str | None:
    for name in ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser', 'microsoft-edge'):
        if path := shutil.which(name):
            return path
    for path in CHROME_CANDIDATES:
        if os.path.isfile(path):
            return path
    return None


class CDP:
    def __init__(self, ws):
        self.ws = ws
        self.next_id = 0
        self.pending = {}
        self.events = []
        self.errors = []
        self.reader = asyncio.create_task(self._read())

    async def _read(self):
        try:
            async for msg in self.ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                data = json.loads(msg.data)
                if "id" in data:
                    fut = self.pending.pop(data["id"], None)
                    if fut and not fut.done():
                        fut.set_result(data)
                else:
                    method = data.get("method", "")
                    params = data.get("params", {})
                    self.events.append((method, params))
                    if method == "Runtime.exceptionThrown":
                        details = params.get("exceptionDetails", {})
                        text = details.get("text", "")
                        exc = details.get("exception", {}).get("description", "")
                        self.errors.append(f"exception: {text} {exc}")
                    elif method == "Runtime.consoleAPICalled" and params.get("type") == "error":
                        args = " ".join(str(a.get("value", a.get("description", ""))) for a in params.get("args", []))
                        self.errors.append(f"console.error: {args}")
        except Exception:
            pass

    async def send(self, method, params=None, timeout=15):
        self.next_id += 1
        mid = self.next_id
        fut = asyncio.get_event_loop().create_future()
        self.pending[mid] = fut
        await self.ws.send_json({"id": mid, "method": method, "params": params or {}})
        data = await asyncio.wait_for(fut, timeout)
        if "error" in data:
            raise RuntimeError(f"CDP {method} error: {data['error']}")
        return data.get("result", {})

    async def evaluate(self, expr, await_promise=False):
        result = await self.send("Runtime.evaluate", {
            "expression": expr, "awaitPromise": await_promise, "returnByValue": True,
        })
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            desc = details.get("exception", {}).get("description") or details.get("text")
            raise RuntimeError(f"JS exception: {desc}")
        return result.get("result", {}).get("value")

    async def wait_for(self, expr, timeout=8, timeout_message="شرط برقرار نشد"):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = await self.evaluate(expr)
            if last:
                return last
            await asyncio.sleep(0.1)
        raise TimeoutError(f"{timeout_message}: {expr} (last={last!r})")

    async def screenshot(self, path):
        data = await self.send("Page.captureScreenshot", {"format": "png"})
        Path(path).write_bytes(base64.b64decode(data["data"]))

    async def close(self):
        self.reader.cancel()
        await self.ws.close()


SET_VALUE_JS = r"""
function __setValue(sel, val) {
  const el = document.querySelector(sel);
  if (!el) throw new Error('element not found: ' + sel);
  const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype
    : el.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, val);
  el.dispatchEvent(new Event('input', {bubbles: true}));
  el.dispatchEvent(new Event('change', {bubbles: true}));
}
function __clickText(tag, text) {
  const els = [...document.querySelectorAll(tag)];
  const el = els.find(e => e.textContent.trim() === text);
  if (!el) throw new Error('element with text not found: ' + text);
  el.click();
  return true;
}
function __clickContains(tag, text) {
  const els = [...document.querySelectorAll(tag)];
  const el = els.find(e => e.textContent.includes(text));
  if (!el) throw new Error('element containing text not found: ' + text);
  el.click();
  return true;
}
function __previewTexts() {
  return [...document.querySelectorAll('#preview-chat .tg-btn')].map(b => b.textContent.trim());
}
function __previewClick(text) {
  const els = [...document.querySelectorAll('#preview-chat .tg-btn')];
  const el = els.find(e => e.textContent.trim().includes(text));
  if (!el) throw new Error('preview button not found: ' + text + ' in ' + JSON.stringify(els.map(e => e.textContent.trim())));
  el.click();
  return true;
}
function __menuRow(labelPart, parentId) {
  return [...document.querySelectorAll('#menu-tree .tree-row')].find(r => {
    const lbl = (r.querySelector('.tree-label') || {}).textContent || '';
    if (!lbl.includes(labelPart)) return false;
    if (parentId !== undefined && r.dataset.parent !== String(parentId)) return false;
    return true;
  });
}
function __parseRgb(str) {
  const m = String(str || '').match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)/);
  if (!m) return null;
  return { r: +m[1], g: +m[2], b: +m[3], a: m[4] === undefined ? 1 : +m[4] };
}
function __luminance(c) {
  const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
}
function __contrast(a, b) {
  const l1 = __luminance(a), l2 = __luminance(b);
  return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
}
function __effectiveBg(el) {
  let cur = el;
  while (cur && cur !== document.documentElement) {
    const cs = getComputedStyle(cur);
    const c = __parseRgb(cs.backgroundColor);
    if (c && c.a > 0.5) return c;
    if (cs.backgroundImage && cs.backgroundImage !== 'none' && (!c || c.a < 0.5)) return null;
    cur = cur.parentElement;
  }
  return __parseRgb(getComputedStyle(document.body).backgroundColor);
}
function __themeAudit(expected) {
  const root = document.documentElement;
  const theme = root.dataset.theme;
  const mode = root.dataset.themeMode;
  if (expected && theme !== expected) throw new Error('theme expected ' + expected + ' got ' + theme);
  const bodyBg = __parseRgb(getComputedStyle(document.body).backgroundColor);
  const colorScheme = getComputedStyle(root).colorScheme || '';
  const input = document.querySelector('.input, .select, .textarea');
  if (theme === 'dark') {
    if (!bodyBg || bodyBg.r > 60) throw new Error('dark body bg too light: ' + JSON.stringify(bodyBg));
    if (input) {
      const bg = __parseRgb(getComputedStyle(input).backgroundColor);
      if (bg && bg.r > 90) throw new Error('white/light input in dark theme');
    }
    if (colorScheme && !colorScheme.includes('dark')) throw new Error('color-scheme not dark: ' + colorScheme);
    const white = [];
    for (const el of document.querySelectorAll('body *')) {
      const r = el.getBoundingClientRect();
      if (r.width * r.height < 1500) continue;
      const cs = getComputedStyle(el);
      if (cs.visibility === 'hidden' || cs.display === 'none') continue;
      const c = __parseRgb(cs.backgroundColor);
      if (c && c.a > 0.8 && c.r > 240 && c.g > 240 && c.b > 240) {
        white.push((el.tagName + '.' + (el.className || '')).slice(0, 90));
      }
    }
    if (white.length) throw new Error('white boxes in dark theme: ' + white.slice(0, 6).join(' | '));
  } else {
    if (!bodyBg || bodyBg.r < 150) throw new Error('light body bg too dark: ' + JSON.stringify(bodyBg));
    if (input) {
      const bg = __parseRgb(getComputedStyle(input).backgroundColor);
      if (bg && bg.r < 100) throw new Error('dark input in light theme');
    }
    if (colorScheme && !colorScheme.includes('light')) throw new Error('color-scheme not light: ' + colorScheme);
  }
  const checks = [
    ['body', document.body],
    ['.card', document.querySelector('.card')],
    ['.auth-card', document.querySelector('.auth-card')],
    ['.input', document.querySelector('.input, .select, .textarea')],
    ['.tbl th', document.querySelector('.tbl th')],
    ['.tbl td', document.querySelector('.tbl td')],
    ['.btn', document.querySelector('.card .btn, .modal .btn, .auth-card .btn') || document.querySelector('.btn')],
    ['.modal', document.querySelector('.modal')],
    ['.error-box', document.querySelector('.error-box:not(.hidden)')],
    ['.tab.active', document.querySelector('.tab.active')],
    ['.hint', document.querySelector('.hint')],
  ];
  const fails = [];
  for (const [label, el] of checks) {
    if (!el) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    const cs = getComputedStyle(el);
    const fg = __parseRgb(cs.color);
    const bg = __effectiveBg(el);
    if (!fg || !bg) continue;
    const ratio = __contrast(fg, bg);
    const min = label === '.hint' ? 2.8 : 3.0;
    if (ratio < min) fails.push(label + '=' + ratio.toFixed(2));
  }
  if (fails.length) throw new Error('low contrast in ' + theme + ': ' + fails.join(', '));
  return { theme: theme, mode: mode, bodyBg: bodyBg, colorScheme: colorScheme, inputs: !!input };
}
"""


async def run():
    chrome = find_chrome()
    if not chrome:
        print("SKIP: Chrome/Edge not found")
        return 0

    tmpdir = tempfile.mkdtemp(prefix="vpn_panel_e2e_")
    shots = Path(tmpdir) / "shots"
    shots.mkdir()
    db.DB_NAME = os.path.join(tmpdir, "vpnbot.db")
    config.ADMIN_PANEL_ENABLED = True
    config.ADMIN_IDS = []
    config.BROADCAST_MESSAGES_PER_SECOND = 20
    config.ADMIN_PANEL_USERNAME = ""
    config.ADMIN_PANEL_PASSWORD = ""
    config.ADMIN_PANEL_PASSWORD_HASH = ""
    config.ADMIN_SETUP_TOKEN = ""
    config.WEBAPP_URL = ""
    # پنل واقعی در تست مرورگر استفاده نمی‌شود؛ یک Mock محلی در ادامه بالا می‌آید
    config.PANEL_URL = "http://127.0.0.1:1"
    config.PANEL_USERNAME = "inherited-test"
    config.PANEL_PASSWORD = ""
    config.PANEL_API_KEY = ""
    config.PANEL_AUTH_MODE = "auto"
    config.PANEL_GROUP_IDS = []
    config.PANEL_HTTP_BACKOFF_SECONDS = 0.0
    from admin_panel import routes as admin_routes
    admin_routes._failed_logins.clear()

    await db.init_db()
    for uid in (901, 902, 903):
        await db.get_or_create_user(uid, f'fixture{uid}', 'Fixture')
        await db.create_transaction(uid, 0, 'charge', 'rejected')
    for uid in range(5000, 5051):
        await db.claim_trial_slot(uid, 1024 ** 3, 5, 2)

    extension = await db.create_transaction(901, 90000, 'purchase', 'failed', plan_key='vol_30')
    await db.get_or_create_service_record(extension, 901, 'tg901_existing')
    await db.update_service_record(extension, action='extend', status='failed', applied=1)
    refund_pending = await db.create_transaction(902, 90000, 'purchase', 'refund_pending', plan_key='vol_30')
    # یک سفارش خرید در انتظار تایید برای تست دکمه «تایید و ساخت کانفیگ» در مرورگر
    e2e_user_id = 424242
    await db.get_or_create_user(e2e_user_id, "e2euser", "E2E User")
    pending_tx_id = await db.create_transaction(
        e2e_user_id, 90000, "purchase", "awaiting_delivery", plan_key="vol_30"
    )
    # سفارش دوم برای تست مودال «عدم ارسال و بازگشت وجه به کیف پول» در تب سفارش‌ها
    refund_tx_id = await db.create_transaction(
        e2e_user_id, 55000, "purchase", "awaiting_delivery", plan_key="vol_30"
    )

    mock_panel = MockPasarguardServer()
    await mock_panel.start()

    class FakeBot:
        id = 123456

        async def send_message(self, *a, **k):
            return None

        async def send_photo(self, *a, **k):
            return None

        async def get_chat(self, chat_id):
            return SimpleNamespace(title="کانال E2E", username=str(chat_id).lstrip("@"))

        async def get_chat_member(self, chat_id, user_id):
            return SimpleNamespace(status="administrator")

        async def get_chat_member_count(self, chat_id):
            return 123

    from webapp import create_app
    app = create_app(FakeBot())
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{port}"

    profile = os.path.join(tmpdir, "chrome-profile")
    port_file = Path(profile) / 'DevToolsActivePort'
    proc = subprocess.Popen(
        [chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
         "--remote-debugging-port=0", f"--user-data-dir={profile}", "--window-size=1360,950", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    cdp = None
    try:
        async with aiohttp.ClientSession() as http:
            ws_url = None
            for _ in range(80):
                try:
                    debug_port = int(port_file.read_text().splitlines()[0])
                    async with http.get(f"http://127.0.0.1:{debug_port}/json/list") as r:
                        targets = await r.json()
                    page_target = next((t for t in targets if t.get("type") == "page"), None)
                    if page_target:
                        ws_url = page_target["webSocketDebuggerUrl"]
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.15)
            if not ws_url:
                raise RuntimeError("Chrome DevTools did not start")
            ws = await http.ws_connect(ws_url, max_msg_size=0)
            cdp = CDP(ws)
            await cdp.send("Page.enable")
            await cdp.send("Runtime.enable")
            await cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1360, "height": 950, "deviceScaleFactor": 1, "mobile": False})
            await cdp.evaluate(SET_VALUE_JS)
            # پیش‌فرض پوسته «خودکار» است و باید پیش از اولین رنگ‌آمیزی از prefers-color-scheme پیروی کند
            await cdp.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-color-scheme", "value": "dark"}]})
            await cdp.send("Page.navigate", {"url": base + "/admin/"})
            await cdp.wait_for("document.readyState === 'complete' && !!document.querySelector('.auth-card')")
            await cdp.evaluate(SET_VALUE_JS)
            init_theme = await cdp.evaluate("({theme: document.documentElement.dataset.theme, mode: document.documentElement.dataset.themeMode, ls: localStorage.getItem('vpn_admin_theme'), toggle: document.querySelector('.theme-fab').textContent})")
            assert init_theme["theme"] == "dark" and init_theme["mode"] == "auto" and init_theme["ls"] is None, init_theme
            assert "خودکار" in init_theme["toggle"], init_theme
            audit = await cdp.evaluate("__themeAudit('dark')")
            print("✓ پوسته پیش‌فرض خودکار: تشخیص prefers-color-scheme تیره در صفحه ورود؛", audit["colorScheme"], audit["mode"])
            await cdp.screenshot(shots / "01_setup_dark.png")

            # چرخه دکمه: خودکار → روشن → تیره → خودکار + ذخیره در localStorage
            await cdp.evaluate("document.querySelector('.theme-fab').click()")
            await cdp.wait_for("document.documentElement.dataset.theme === 'light' && localStorage.getItem('vpn_admin_theme') === 'light'")
            await asyncio.sleep(0.3)
            await cdp.evaluate("__themeAudit('light')")
            light_login_bg = await cdp.evaluate("getComputedStyle(document.querySelector('.auth-card')).backgroundColor")
            await cdp.screenshot(shots / "01_setup_light.png")
            await cdp.evaluate("document.querySelector('.theme-fab').click()")
            await cdp.wait_for("document.documentElement.dataset.theme === 'dark' && localStorage.getItem('vpn_admin_theme') === 'dark'")
            await asyncio.sleep(0.3)
            await cdp.evaluate("__themeAudit('dark')")
            dark_login_bg = await cdp.evaluate("getComputedStyle(document.querySelector('.auth-card')).backgroundColor")
            assert light_login_bg != dark_login_bg, (light_login_bg, dark_login_bg)
            # پایداری انتخاب پس از بارگذاری مجدد صفحه
            await cdp.send("Page.reload")
            await cdp.wait_for("document.readyState === 'complete' && !!document.querySelector('.auth-card') && document.documentElement.dataset.theme === 'dark'")
            await cdp.evaluate(SET_VALUE_JS)
            await cdp.evaluate("__themeAudit('dark')")
            # حالت خودکار به تغییر زنده سیستم‌عامل واکنش می‌دهد
            await cdp.evaluate("document.querySelector('.theme-fab').click()")  # dark → auto
            await cdp.wait_for("document.documentElement.dataset.themeMode === 'auto' && document.documentElement.dataset.theme === 'dark'")
            await cdp.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-color-scheme", "value": "light"}]})
            await cdp.wait_for("document.documentElement.dataset.theme === 'light'")
            await asyncio.sleep(0.3)
            await cdp.evaluate("__themeAudit('light')")
            await cdp.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-color-scheme", "value": "dark"}]})
            await cdp.wait_for("document.documentElement.dataset.theme === 'dark'")
            await asyncio.sleep(0.3)
            await cdp.evaluate("__themeAudit('dark')")
            # برای ادامه سناریو، حالت تیره صریح را انتخاب می‌کنیم
            await cdp.evaluate("window.AdminTheme.setMode('dark')")
            await cdp.wait_for("document.documentElement.dataset.themeMode === 'dark' && document.documentElement.dataset.theme === 'dark'")
            print("✓ چرخه پوسته ورود (خودکار/روشن/تیره)، ذخیره localStorage، پایداری پس از reload و واکنش زنده به تغییر رنگ سیستم")

            # ---------- 1) Setup form ----------
            assert "راه‌اندازی اولیه" in await cdp.evaluate("document.querySelector('.auth-card h1').textContent")
            await cdp.screenshot(shots / "01_setup.png")
            await cdp.evaluate(SET_VALUE_JS)
            await cdp.evaluate("__setValue('#auth-username', 'admin')")
            await cdp.evaluate("__setValue('#auth-password', 'BrowserTest123!')")
            await cdp.evaluate("__setValue('#auth-confirm', 'BrowserTest123!')")
            await cdp.evaluate("document.querySelector('.auth-card button[type=submit]').click()")
            await cdp.wait_for("!!document.querySelector('.stats-grid')", timeout_message="داشبورد بارگذاری نشد")
            stats_cards = await cdp.evaluate("document.querySelectorAll('.stat').length")
            audit = await cdp.evaluate("__themeAudit('dark')")
            print("✓ ورود و داشبورد; stat cards:", stats_cards, "; پوسته تیره:", audit["theme"], audit["mode"])
            assert stats_cards == 9, stats_cards
            await cdp.wait_for("document.querySelectorAll('.ledger tbody tr').length === 6")
            await cdp.screenshot(shots / "02_dashboard.png")
            await cdp.evaluate("document.querySelector('.segments [data-kind=charge]').click()")
            await cdp.wait_for("document.querySelectorAll('.ledger tbody tr').length === 3")
            await cdp.evaluate("document.querySelector('.queue-row.blue').click()")
            await cdp.wait_for("document.querySelectorAll('.transaction-scroll tbody tr').length === 2")
            assert await cdp.evaluate("document.querySelector('.toolbar select:last-child').value === 'awaiting_delivery'")
            await cdp.evaluate("document.querySelector('.tab[data-tab=overview]').click()")
            await cdp.wait_for("!!document.querySelector('.ledger tbody tr')")
            await cdp.evaluate("document.querySelector('.see-all').click()")
            await cdp.wait_for("document.querySelectorAll('.transaction-scroll tbody tr').length === 7")
            await cdp.evaluate("document.querySelector('.tab[data-tab=overview]').click()")
            await cdp.wait_for("!!document.querySelector('.stats-grid')")
            await cdp.evaluate("document.querySelector('#nav-toggle').click()")
            assert await cdp.evaluate("document.querySelector('.workspace').classList.contains('condensed')")
            await cdp.evaluate("document.querySelector('#nav-toggle').click()")

            # ---------- 2) Menu tab: font + full tree + interactive preview ----------
            await cdp.evaluate("document.querySelector('.tab[data-tab=menu]').click()")
            await cdp.wait_for("document.querySelectorAll('#menu-tree .tree-row').length === 19")
            await cdp.evaluate(SET_VALUE_JS)
            preview_buttons = await cdp.evaluate("document.querySelectorAll('#preview-chat .tg-btn').length")
            assert preview_buttons == 8, preview_buttons
            await cdp.evaluate("__themeAudit('dark')")
            print("✓ منوی پیش‌فرض: 19 گزینه در درخت (شامل زیرمنوها)، 8 دکمه در پیش‌نمایش اصلی")

            # فونت استعداد (self-hosted)
            font_info = await cdp.evaluate("""(async () => {
              await document.fonts.ready;
              return {
                family: getComputedStyle(document.body).fontFamily,
                inputFamily: getComputedStyle(document.querySelector('.topbar button') || document.body).fontFamily,
                faces: [...document.fonts].filter(f => f.family.includes('Estedad')).map(f => f.weight + ':' + f.status),
                check: document.fonts.check('16px Estedad'),
              };
            })()""", await_promise=True)
            print("  فونت:", json.dumps(font_info, ensure_ascii=False))
            assert "Estedad" in font_info["family"], font_info
            assert "Estedad" in font_info["inputFamily"], font_info
            assert font_info["check"], font_info
            assert any(s.endswith(":loaded") for s in font_info["faces"]), font_info
            print("✓ فونت Estedad بارگذاری شد (self-hosted woff2)")

            # ناوبری تعاملی پیش‌نمایش: منوی اصلی → خرید → حجمی → پلن → صفحه تأیید → انصراف → بازگشت
            await cdp.evaluate("__previewClick('🛒 خرید سرویس')")
            await cdp.wait_for("document.querySelector('#preview-path').textContent.includes('خرید سرویس')")
            await cdp.wait_for("document.querySelector('#preview-chat .bubble').textContent.includes('دسته بندی سرویس مورد نظرت رو انتخاب کن')")
            buy_preview = await cdp.evaluate("__previewTexts()")
            assert buy_preview == ["نامگذاری", "حجمی", "پیشنهاد ویژه", "🔙 بازگشت"], buy_preview
            await cdp.evaluate("__previewClick('حجمی')")
            await cdp.wait_for("document.querySelector('#preview-chat .bubble').textContent.includes('دسته‌بندی: حجمی')")
            vol_preview = await cdp.evaluate("__previewTexts()")
            assert (len(vol_preview) == 6 and '۳۰ گیگابایت - 30 روزه - 90٬000 تومان' == vol_preview[0]
                    and vol_preview[-2] == "📏 حجم دلخواه" and vol_preview[-1] == "🔙 بازگشت"), vol_preview
            await cdp.screenshot(shots / "03_preview_plan_list.png")
            await cdp.evaluate("__previewClick('۳۰ گیگابایت')")
            await cdp.wait_for("document.querySelector('#preview-chat .bubble').textContent.includes('پلن انتخابی: ۳۰ گیگابایت')")
            confirm_preview = await cdp.evaluate("__previewTexts()")
            assert confirm_preview == ["✅ تایید و پرداخت از کیف پول", "🏷 کد تخفیف", "🔙 انصراف"], confirm_preview
            assert "صفحه تأیید خرید" in await cdp.evaluate("document.querySelector('#preview-path').textContent")
            assert await cdp.evaluate("document.querySelectorAll('#preview-controls button').length === 2")
            await cdp.screenshot(shots / "03b_preview_confirm.png")
            # پیش‌نمایش حالت کمبود موجودی (هر دو حالت از همان آیتم‌های منو ساخته می‌شوند)
            await cdp.evaluate("__clickText('#preview-controls button', '⚠️ کمبود موجودی (شارژ کیف پول)')")
            await cdp.wait_for("document.querySelector('#preview-chat .bubble').textContent.includes('کمبود دارید')")
            shortage_preview = await cdp.evaluate("__previewTexts()")
            assert shortage_preview == ["💳 شارژ کیف پول", "🏷 کد تخفیف", "🔙 انصراف"], shortage_preview
            shortage_bubble = await cdp.evaluate("document.querySelector('#preview-chat .bubble').textContent")
            assert "پلن انتخابی: ۳۰ گیگابایت" in shortage_bubble and "تومان" in shortage_bubble, shortage_bubble
            await cdp.screenshot(shots / "03c_preview_shortage.png")
            await cdp.evaluate("__clickText('#preview-controls button', '💳 موجودی کافی (تأیید خرید)')")
            await cdp.wait_for("__previewTexts().includes('✅ تایید و پرداخت از کیف پول')")
            # انصراف (goto) → برگشت به زیرمنوی خرید
            await cdp.evaluate("__previewClick('انصراف')")
            await cdp.wait_for("document.querySelector('#preview-chat .bubble').textContent.includes('دسته بندی سرویس مورد نظرت رو انتخاب کن')")
            await cdp.evaluate("__previewClick('بازگشت')")
            await cdp.wait_for("document.querySelector('#preview-path').textContent.trim() === 'منوی اصلی'")
            await cdp.wait_for("__previewTexts().includes('🎓 آموزش اتصال')")
            # متن → بازگشت به منوی اصلی
            await cdp.evaluate("__previewClick('🎓 آموزش اتصال')")
            await cdp.wait_for("[...document.querySelectorAll('#preview-chat .tg-btn')].some(b => b.textContent.trim() === '🔙 بازگشت به منوی اصلی')")
            await cdp.evaluate("__previewClick('🔙 بازگشت به منوی اصلی')")
            await cdp.wait_for("document.querySelector('#preview-path').textContent.trim() === 'منوی اصلی'")
            print("✓ پیش‌نمایش تعاملی: حرکت در زیرمنوها، انتخاب پلن، صفحه تأیید خرید (موجودی کافی و کمبود)، انصراف و بازگشت")

            buy_id = await cdp.evaluate("__menuRow('🛒 خرید سرویس').dataset.id")
            print("  شناسه گزینه خرید:", buy_id)

            # 2-الف) افزودن زیردکمه «🔥 پیشنهاد امروز» زیر «خرید سرویس» از طریق دکمه ＋
            await cdp.evaluate("""(() => {
              const r = __menuRow('🛒 خرید سرویس');
              r.querySelector('button[title="افزودن زیرگزینه"]').click();
              return true;
            })()""")
            await cdp.wait_for("!!document.querySelector('#f-label') && document.querySelector('#f-parent').value === '%s'" % buy_id)
            crumb = await cdp.evaluate("document.querySelector('#menu-editor .breadcrumb').textContent")
            assert "منوی اصلی" in crumb and "🛒 خرید سرویس" in crumb and "گزینه جدید" in crumb, crumb
            await cdp.evaluate("__setValue('#f-label', '🔥 پیشنهاد امروز')")
            await cdp.evaluate("__setValue('#f-type', 'submenu')")
            await cdp.wait_for("!document.querySelector('#f-response').closest('.field').classList.contains('hidden')")
            await cdp.evaluate("__setValue('#f-response', 'زیرمنوی ویژه')")
            await cdp.evaluate("document.querySelector('.swatch[data-color=emoji_yellow]').click()")
            # پیش‌نمایش زنده: زیرمنوی خرید + دکمه پیش‌نویس با رنگ زرد
            await cdp.wait_for("__previewTexts().some(t => t === '🟡 🔥 پیشنهاد امروز')")
            await cdp.screenshot(shots / "04_menu_add_subbutton.png")
            await cdp.evaluate("__clickText('button', 'ساخت گزینه')")
            await cdp.wait_for("document.querySelectorAll('#menu-tree .tree-row').length === 20")
            await cdp.wait_for("document.querySelector('#preview-path').textContent.trim() === 'منوی اصلی › 🛒 خرید سرویس'")
            await cdp.wait_for("__previewTexts().includes('🟡 🔥 پیشنهاد امروز')")
            # کلیک روی زیردکمه جدید در پیش‌نمایش → ورود به زیرمنوی خالی (فقط دکمه بازگشت به خرید)
            await cdp.evaluate("__previewClick('🔥 پیشنهاد امروز')")
            await cdp.wait_for("document.querySelector('#preview-path').textContent.includes('🔥 پیشنهاد امروز')")
            await cdp.wait_for("document.querySelector('#preview-chat .bubble').textContent.trim() === 'زیرمنوی ویژه'")
            sub_a_preview = await cdp.evaluate("__previewTexts()")
            assert sub_a_preview == ["🔙 بازگشت"], sub_a_preview
            await cdp.evaluate("__previewClick('بازگشت')")
            await cdp.wait_for("document.querySelector('#preview-path').textContent.trim() === 'منوی اصلی › 🛒 خرید سرویس'")
            sub_a_id = await cdp.evaluate("__menuRow('🔥 پیشنهاد امروز').dataset.id")
            print("✓ افزودن زیردکمه زیر «خرید سرویس» (شناسه %s) و نمایش در درخت و پیش‌نمایش" % sub_a_id)

            # 2-ب) افزودن زیرِ زیردکمه «📚 راهنمای ویژه» زیر «🔥 پیشنهاد امروز»
            await cdp.evaluate("__menuRow('🔥 پیشنهاد امروز').querySelector('button[title=\"افزودن زیرگزینه\"]').click()")
            await cdp.wait_for("!!document.querySelector('#f-label') && document.querySelector('#f-parent').value === '%s' && document.querySelector('#f-label').value === ''" % sub_a_id)
            await cdp.evaluate("__setValue('#f-label', '📚 راهنمای ویژه')")
            await cdp.evaluate("__setValue('#f-type', 'submenu')")
            await cdp.evaluate("__setValue('#f-response', 'سطح سوم')")
            await cdp.evaluate("__clickText('button', 'ساخت گزینه')")
            await cdp.wait_for("document.querySelectorAll('#menu-tree .tree-row').length === 21")
            await cdp.wait_for("!!__menuRow('📚 راهنمای ویژه')")
            await cdp.wait_for("document.querySelector('#preview-path').textContent.includes('پیشنهاد امروز')")
            await cdp.wait_for("__previewTexts().includes('📚 راهنمای ویژه')")
            # کلیک روی زیرِ زیردکمه در پیش‌نمایش → ورود به زیرمنوی سطح ۳ و بازگشت
            await cdp.evaluate("__previewClick('📚 راهنمای ویژه')")
            await cdp.wait_for("document.querySelector('#preview-path').textContent.includes('راهنمای ویژه') && document.querySelector('#preview-chat .bubble').textContent.trim() === 'سطح سوم'")
            await cdp.screenshot(shots / "05_menu_nested_submenu.png")
            await cdp.evaluate("__previewClick('بازگشت')")
            await cdp.wait_for("document.querySelector('#preview-path').textContent.includes('پیشنهاد امروز') && document.querySelector('#preview-chat .bubble').textContent.trim() === 'زیرمنوی ویژه'")
            await cdp.evaluate("__previewClick('بازگشت')")
            await cdp.wait_for("document.querySelector('#preview-path').textContent.trim() === 'منوی اصلی › 🛒 خرید سرویس'")
            sub_b_id = await cdp.evaluate("__menuRow('📚 راهنمای ویژه').dataset.id")
            print("✓ افزودن زیرِ زیردکمه (شناسه %s) و ناوبری تعاملی سطح ۳ در پیش‌نمایش" % sub_b_id)

            # Moving a draft must show it under its new parent only.
            await cdp.evaluate("__menuRow('📚 راهنمای ویژه').click()")
            await cdp.evaluate("__setValue('#f-parent', '%s')" % buy_id)
            assert '📚 راهنمای ویژه' in await cdp.evaluate('__previewTexts()')
            await cdp.evaluate("__previewClick('🔥 پیشنهاد امروز')")
            assert '📚 راهنمای ویژه' not in await cdp.evaluate('__previewTexts()')
            await cdp.evaluate("__clickText('#menu-editor button', 'انصراف')")

            # 2-ج) تغییر نام، رنگ و متن زیرگزینه موجود «حجمی»
            await cdp.evaluate("(() => { const r = __menuRow('حجمی', '%s'); if (!r) throw new Error('volume row'); r.click(); return true; })()" % buy_id)
            await cdp.wait_for("document.querySelector('#f-label') && document.querySelector('#f-label').value === 'حجمی'")
            await cdp.evaluate("__setValue('#f-label', '📊 حجمی ویژه')")
            await cdp.evaluate("document.querySelector('.swatch[data-color=success]').click()")
            await cdp.evaluate("__setValue('#f-response', 'پلن‌های {category_title}:')")
            volume_colored = await cdp.evaluate("""(() => {
              const b = [...document.querySelectorAll('#preview-chat .tg-btn')].find(x => x.textContent.trim() === '📊 حجمی ویژه');
              return !!b && (b.classList.contains('native-success') || b.textContent.includes('🟢'));
            })()""")
            assert volume_colored, "volume button should show success color in preview"
            await cdp.screenshot(shots / "06_menu_edit_subbutton.png")
            await cdp.evaluate("__clickText('button', 'ذخیره تغییرات')")
            # صبر تا پاسخ ذخیره از سرور برسد (توست موفقیت ویرایش)
            await cdp.wait_for("document.querySelector('#toast').textContent.includes('تغییرات ذخیره شد')")
            await cdp.wait_for("!!__menuRow('📊 حجمی ویژه', '%s')" % buy_id)
            await cdp.wait_for("document.querySelector('#preview-path').textContent.trim() === 'منوی اصلی › 🛒 خرید سرویس'")
            renamed_ok = await cdp.evaluate("""(() => {
              const b = [...document.querySelectorAll('#preview-chat .tg-btn')].find(x => x.textContent.trim() === '📊 حجمی ویژه');
              return !!b && (b.classList.contains('native-success') || b.textContent.includes('🟢'));
            })()""")
            assert renamed_ok
            # کلیک روی زیرگزینه تغییرنام‌یافته در پیش‌نمایش → نمای لیست پلن‌ها با سرصفحه جدید
            await cdp.evaluate("__previewClick('📊 حجمی ویژه')")
            await cdp.wait_for("document.querySelector('#preview-chat .bubble').textContent.trim() === 'پلن‌های 📊 حجمی ویژه:'")
            plan_preview = await cdp.evaluate("__previewTexts()")
            assert len(plan_preview) == 6 and "۳۰ گیگابایت" in plan_preview[0] and plan_preview[-2] == "📏 حجم دلخواه" and plan_preview[-1] == "🔙 بازگشت", plan_preview
            await cdp.screenshot(shots / "07_preview_renamed_category.png")
            await cdp.evaluate("__previewClick('بازگشت')")
            await cdp.wait_for("document.querySelector('#preview-path').textContent.trim() === 'منوی اصلی › 🛒 خرید سرویس'")
            print("✓ تغییر نام/رنگ/متن زیرگزینه موجود و بازتاب در درخت و پیش‌نمایش (لیست پلن‌ها)")

            # 2-د) جابه‌جایی ترتیب: انتقال «🔥 پیشنهاد امروز» به بالای «پیشنهاد ویژه» با دکمه ↑
            for _ in range(2):
                await cdp.evaluate("__menuRow('🔥 پیشنهاد امروز').querySelector('button[title=\"انتقال به بالا\"]').click()")
                await asyncio.sleep(0.35)
            await cdp.wait_for("""(() => {
              const t = __previewTexts();
              const a = t.findIndex(x => x.includes('پیشنهاد امروز'));
              const s = t.findIndex(x => x.includes('پیشنهاد ویژه'));
              return a > 0 && s > 0 && a < s;
            })()""", timeout_message="ترتیب جدید در پیش‌نمایش اعمال نشد")
            reordered_preview = await cdp.evaluate("__previewTexts()")
            await cdp.screenshot(shots / "07_menu_reordered.png")
            print("✓ جابه‌جایی ترتیب زیرگزینه‌ها؛ ترتیب پیش‌نمایش:", reordered_preview)

            # 2-ه) حذف «🔥 پیشنهاد امروز» (با تایید) → حذف آبشاری «📚 راهنمای ویژه» هم
            await cdp.evaluate("__menuRow('🔥 پیشنهاد امروز').querySelector('button[title=\"حذف\"]').click()")
            await cdp.wait_for("!!document.querySelector('.modal-overlay')")
            delete_msg = await cdp.evaluate("document.querySelector('.modal-overlay').textContent")
            assert "زیرگزینه نیز همراه آن حذف می‌شود" in delete_msg, delete_msg
            await cdp.screenshot(shots / "08_delete_confirm.png")
            await cdp.evaluate("__clickText('.modal-overlay button', 'حذف')")
            await cdp.wait_for("document.querySelectorAll('#menu-tree .tree-row').length === 19")
            await cdp.wait_for("!__menuRow('🔥 پیشنهاد امروز') && !__menuRow('📚 راهنمای ویژه')")
            await cdp.wait_for("!__previewTexts().some(t => t.includes('پیشنهاد امروز'))")
            print("✓ حذف زیرمنوی اضافه‌شده با دیالوگ تایید (حذف آبشاری زیرِ زیردکمه)")

            # 2-و) بررسی وضعیت ذخیره‌شده از طریق API (از داخل نشست مرورگر)
            api_check = await cdp.evaluate("""(async () => {
              const menu = await (await fetch('/admin/api/menu')).json();
              const buyId = Number('%s');
              const buy = menu.items.find(i => i.id === buyId);
              const kids = menu.items.filter(i => i.parent_id === buyId).sort((a,b) => a.sort_order - b.sort_order);
              const vol = kids.find(k => k.action_key === 'volume');
              return {
                total: menu.items.length,
                buyType: buy.action_type,
                kids: kids.map(k => ({label: k.label, type: k.action_type})),
                volColor: vol.color,
                volResponse: vol.response_text,
                hasSubA: menu.items.some(i => i.label.includes('پیشنهاد امروز') || i.label.includes('راهنمای ویژه')),
                rootCount: menu.items.filter(i => i.parent_id === null).length,
                flowChildren: menu.items.filter(i => i.parent_id === menu.items.find(x => x.action_type === 'purchase_confirm').id).length,
              };
            })()""" % buy_id, await_promise=True)
            print("  وضعیت ذخیره‌شده منو:", json.dumps(api_check, ensure_ascii=False))
            assert api_check["total"] == 19 and api_check["rootCount"] == 9, api_check
            assert api_check["buyType"] == "submenu", api_check
            assert api_check["kids"] == [
                {"label": "نامگذاری", "type": "plan_list"},
                {"label": "📊 حجمی ویژه", "type": "plan_list"},
                {"label": "پیشنهاد ویژه", "type": "plan_list"},
                {"label": "🧾 صفحه تأیید خرید", "type": "purchase_confirm"},
            ], api_check
            assert api_check["volColor"] == "success", api_check
            assert api_check["volResponse"] == "پلن‌های {category_title}:", api_check
            assert api_check["hasSubA"] is False and api_check["flowChildren"] == 4, api_check
            print("✓ وضعیت نهایی منو در دیتابیس مطابق تغییرات پنل است")

            # ---------- 3) Texts tab ----------
            await cdp.evaluate("document.querySelector('.tab[data-tab=texts]').click()")
            await cdp.wait_for("document.querySelectorAll('.text-card').length >= 18")
            text_count = await cdp.evaluate("document.querySelectorAll('.text-card').length")
            await cdp.evaluate("""(() => {
              const cards = [...document.querySelectorAll('.text-card')];
              const card = cards.find(c => c.querySelector('.key').textContent === 'help_text');
              const ta = card.querySelector('textarea');
              ta.value = 'راهنمای ویرایش‌شده از مرورگر {first_name}';
              ta.dispatchEvent(new Event('input', {bubbles: true}));
              card.querySelector('button.btn.sm:not(.ghost)').click();
            })()""")
            await cdp.wait_for("!!document.querySelector('#toast.show.ok')")
            await cdp.evaluate("__themeAudit('dark')")
            await cdp.screenshot(shots / "06_texts.png")
            print("✓ ویرایش متن ربات از تب متن‌ها; تعداد متن‌ها:", text_count)

            # ---------- 4) Plans tab ----------
            await cdp.evaluate("document.querySelector('.tab[data-tab=plans]').click()")
            await cdp.wait_for("document.querySelectorAll('.plan-card').length >= 6")
            await cdp.wait_for("!!document.querySelector('#custom-volume-settings-card')")
            cv_defaults = await cdp.evaluate("""(() => ({
              enabled: document.querySelector('#cv-enabled').checked,
              min: document.querySelector('#cv-min-gb').value,
              max: document.querySelector('#cv-max-gb').value,
              price: document.querySelector('#cv-price-per-gb').value,
              days: document.querySelector('#cv-duration-days').value,
              bubbles: [...document.querySelectorAll('#cv-preview .bubble')].map(b => b.textContent),
              buttons: [...document.querySelectorAll('#cv-preview .tg-btn')].map(b => b.textContent.trim()),
            }))()""")
            assert (cv_defaults["enabled"], cv_defaults["min"], cv_defaults["max"], cv_defaults["price"], cv_defaults["days"]) == (True, "10", "500", "3500", "30"), cv_defaults
            assert len(cv_defaults["bubbles"]) == 2, cv_defaults
            assert "حداقل: 10 گیگابایت" in cv_defaults["bubbles"][0] and "حداکثر: 500 گیگابایت" in cv_defaults["bubbles"][0], cv_defaults
            assert "سرویس حجمی | 50 گیگابایت | 1 ماهه" in cv_defaults["bubbles"][1] and "175٬000 تومان" in cv_defaults["bubbles"][1], cv_defaults
            assert "🔙 انصراف" in cv_defaults["buttons"] and "✅ تایید و پرداخت از کیف پول" in cv_defaults["buttons"], cv_defaults
            await cdp.evaluate(SET_VALUE_JS)
            await cdp.evaluate("document.querySelector('#cv-price-per-gb').value = '4000'; document.querySelector('#cv-price-per-gb').dispatchEvent(new Event('input', {bubbles: true}))")
            await cdp.wait_for("[...document.querySelectorAll('#cv-preview .bubble')].some(b => b.textContent.includes('200٬000 تومان'))")
            await cdp.evaluate("document.querySelector('#cv-price-per-gb').value = '3500'; document.querySelector('#cv-price-per-gb').dispatchEvent(new Event('input', {bubbles: true}))")
            await cdp.evaluate("document.querySelector('#cv-save').click()")
            await cdp.wait_for("document.querySelector('#toast').textContent.includes('تنظیمات حجم دلخواه ذخیره شد')")
            await cdp.evaluate("__themeAudit('dark')")
            await cdp.screenshot(shots / "09b_custom_volume_settings.png")
            print("✓ بخش تنظیمات حجم دلخواه: مقادیر پیش‌فرض، پیش‌نمایش زنده پیام/قیمت و ذخیره")
            plans_before = await cdp.evaluate("document.querySelectorAll('.plan-card').length")
            await cdp.evaluate("__clickText('button', 'افزودن پلن')")
            await cdp.wait_for("!!document.querySelector('.modal-overlay')")
            await cdp.evaluate("""(() => {
              const modal = document.querySelector('.modal');
              const inputs = modal.querySelectorAll('input');
              const set = (el, v) => { el.value = v; el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true})); };
              set(inputs[0], 'vol_80');
              set(inputs[1], '۸۰ گیگابایت ویژه');
              set(inputs[2], '210000');
              set(inputs[3], '80');
              set(inputs[5], '45');
              const btn = [...modal.querySelectorAll('button')].find(b => b.textContent.trim() === 'ساخت پلن');
              btn.click();
            })()""")
            await cdp.wait_for("document.querySelectorAll('.plan-card').length === %d" % (plans_before + 1))
            await cdp.wait_for("[...document.querySelectorAll('.plan-card')].some(c => c.textContent.includes('vol_80') && c.textContent.includes('۴۵ روزه'))")
            await cdp.evaluate("__themeAudit('dark')")
            await cdp.screenshot(shots / "10_plans.png")
            print("✓ افزودن پلن جدید (با مدت اعتبار ۴۵ روزه) از مودال; تعداد پلن‌ها:", plans_before + 1)

            # ---------- 4.5) Discount codes tab (CRUD + stats modal) ----------
            await cdp.evaluate("document.querySelector('.tab[data-tab=discounts]').click()")
            await cdp.wait_for("!!document.querySelector('#content .card h2') && document.querySelector('#content .card h2').textContent.includes('کدهای تخفیف')")
            await cdp.evaluate(SET_VALUE_JS)
            await cdp.evaluate("__clickContains('button', 'ساخت کد تخفیف')")
            await cdp.wait_for("!!document.querySelector('#dc-code')")
            await cdp.evaluate("__setValue('#dc-code', 'E2E20')")
            await cdp.evaluate("__setValue('#dc-percent', '20')")
            await cdp.evaluate("__setValue('#dc-max-uses', '2')")
            await cdp.evaluate("__setValue('#dc-per-user', '1')")
            await cdp.evaluate("__clickText('.modal button', 'ساخت کد تخفیف')")
            await cdp.wait_for("!document.querySelector('.modal-overlay') && document.querySelector('#content').textContent.includes('E2E20')")
            await cdp.wait_for("document.querySelector('#content .tbl tbody tr').textContent.includes('۲۰٪')")
            # غیرفعال‌سازی و فعال‌سازی
            await cdp.evaluate("__clickContains('#content tbody tr button', 'غیرفعال‌سازی')")
            await cdp.wait_for("document.querySelector('#content .tbl tbody tr').textContent.includes('غیرفعال')")
            await cdp.evaluate("__clickContains('#content tbody tr button', 'فعال‌سازی')")
            await cdp.wait_for("document.querySelector('#content .tbl tbody tr').textContent.includes('فعال')")
            # مودال آمار/کاربران
            await cdp.evaluate("__clickContains('#content tbody tr button', 'کاربران و آمار')")
            await cdp.wait_for("!!document.querySelector('.modal-overlay') && document.querySelector('.modal h3').textContent.includes('E2E20')")
            await cdp.evaluate("__themeAudit('dark')")
            await cdp.evaluate("__clickText('.modal button', 'بستن')")
            await cdp.wait_for("!document.querySelector('.modal-overlay')")
            await cdp.evaluate("__themeAudit('dark')")
            await cdp.screenshot(shots / "10b_discounts.png")
            print("✓ تب کدهای تخفیف: ساخت E2E20 (۲۰٪، سقف ۲)، تغییر وضعیت، مودال آمار/کاربران")

            # ---------- 4.6) Broadcast tab (preview + confirm + history) ----------
            await cdp.evaluate("document.querySelector('.tab[data-tab=broadcast]').click()")
            await cdp.wait_for("!!document.querySelector('#bc-text') && !!document.querySelector('#bc-preview-btn')")
            await cdp.evaluate(SET_VALUE_JS)
            # A replaced upload finishing last must not overwrite the current image.
            upload_check = await cdp.evaluate("""(async () => {
              const realFetch = window.fetch, pending = [];
              const photo = document.querySelector('#bc-photo'), preview = document.querySelector('#bc-preview-btn');
              const pick = (name) => {
                const transfer = new DataTransfer();
                transfer.items.add(new File([Uint8Array.from(atob('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIW2P4////fwAJ+wP9QW9eWQAAAABJRU5ErkJggg=='), x => x.charCodeAt(0))], name, {type: 'image/png'}));
                photo.files = transfer.files; photo.dispatchEvent(new Event('change'));
              };
              const complete = async (index) => {
                pending[index](new Response(JSON.stringify({ photo_file_id: 'pic' + index })));
                await new Promise(resolve => setTimeout(resolve, 10));
              };
              try {
                window.fetch = (url, opts) => url.endsWith('/broadcasts/photo')
                  ? new Promise(resolve => pending.push(resolve)) : realFetch(url, opts);
                pick('old.png'); pick('current.png');
                const blocked = preview.disabled;
                await complete(1); await complete(0);
                const current = document.querySelector('#content').textContent.includes('current.png');
                __clickText('#content button', 'حذف تصویر');
                return [blocked, current, !preview.disabled];
              } finally { window.fetch = realFetch; }
            })()""", await_promise=True)
            assert upload_check == [True, True, True], upload_check
            await cdp.evaluate("__setValue('#bc-audience', 'all')")
            await cdp.evaluate("__setValue('#bc-format', 'HTML')")
            await cdp.evaluate("__setValue('#bc-text', 'پیام آزمایشی مرورگر <b>تست</b>')")
            await cdp.evaluate("document.querySelector('#bc-preview-btn').click()")
            await cdp.wait_for("!!document.querySelector('.modal-overlay') && document.querySelector('.modal-overlay').textContent.includes('پیش‌نمایش و تأیید پیام همگانی')")
            preview_modal_text = await cdp.evaluate("document.querySelector('.modal-overlay').textContent")
            assert "تعداد گیرندگان" in preview_modal_text and "پیام آزمایشی مرورگر" in preview_modal_text, preview_modal_text[:400]
            await cdp.evaluate("__themeAudit('dark')")
            await cdp.screenshot(shots / "10c_broadcast_preview.png")
            await cdp.evaluate("__clickContains('.modal button', 'تأیید و ارسال')")
            await cdp.wait_for("document.querySelector('#toast').textContent.includes('صف ارسال قرار گرفت')")
            await cdp.wait_for("document.querySelector('#content').textContent.includes('تکمیل‌شده')", timeout=15)
            history_text = await cdp.evaluate("document.querySelector('#content').textContent")
            assert "پیام آزمایشی مرورگر" in history_text and "همه کاربران" in history_text, history_text[:600]
            await cdp.evaluate("__themeAudit('dark')")
            await cdp.screenshot(shots / "10d_broadcast_history.png")
            print("✓ تب پیام همگانی: پیش‌نمایش با تعداد گیرندگان، تأیید، تاریخچه و گزارش تکمیل‌شده")

            # ---------- 4.7) Settings tab (new-user, service notifications, trial) ----------
            await cdp.evaluate("document.querySelector('.tab[data-tab=settings]').click()")
            await cdp.wait_for("!!document.querySelector('#set-save-trial') && !!document.querySelector('#set-save-service-notify')")
            await cdp.wait_for("document.querySelector('#content').textContent.includes('کاربران تست رایگان')")
            await cdp.evaluate(SET_VALUE_JS)
            settings_text = await cdp.evaluate("document.querySelector('#content').textContent")
            assert "تست رایگان" in settings_text and "PasarGuard" in settings_text, settings_text[:500]
            # At this width only the longer approval label wraps to a second line.
            await cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1660, "height": 950, "deviceScaleFactor": 1, "mobile": False})
            layout = await cdp.evaluate("""(() => {
              const rect = el => el.getBoundingClientRect();
              const cards = ['notifications', 'service-notify', 'instant-delivery', 'auto-approve', 'trial']
                .map(key => document.getElementById('set-save-' + key).closest('.card'));
              const approval = rect(cards[3]);
              const across = cards.map(rect).filter(r => r.right <= approval.left || r.left >= approval.right);
              const covered = across.reduce((sum, r) => sum + Math.max(0,
                Math.min(approval.bottom, r.bottom) - Math.max(approval.top, r.top)), 0);
              const fields = ids => ids.map(id => rect(document.getElementById('set-' + id)).bottom);
              return {
                coverage: covered / approval.height,
                spaceBelow: cards.map(c => rect(c).bottom - rect(c.querySelector('button[id^="set-save-"]')).bottom),
                rows: [fields(['auto-approve-max-amount', 'auto-approve-daily-limit']),
                       fields(['sn-low-pct', 'sn-critical-pct']), fields(['sn-expiry-days', 'sn-critical-days']),
                       fields(['trial-data-gb', 'trial-duration-hours', 'trial-connection-limit'])]
              };
            })()""")
            assert layout['coverage'] > 0.9 and max(layout['spaceBelow']) <= 32, layout
            assert all(max(row) - min(row) <= 1 for row in layout['rows']), layout
            await cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1360, "height": 950, "deviceScaleFactor": 1, "mobile": False})
            await cdp.evaluate("__setValue('#set-trial-data-gb', '2')")
            await cdp.wait_for("document.querySelectorAll('#trial-list tbody tr').length === 50")
            await cdp.evaluate("document.querySelector('#trial-list .pager button:last-child').click()")
            await cdp.wait_for("document.querySelectorAll('#trial-list tbody tr').length === 1")
            assert await cdp.evaluate("document.querySelector('#set-trial-data-gb').value") == '2'
            await cdp.evaluate("__setValue('#set-trial-duration-hours', '10')")
            await cdp.evaluate("__setValue('#set-trial-connection-limit', '3')")
            await cdp.evaluate("document.querySelector('#set-save-trial').click()")
            await cdp.wait_for("document.querySelector('#toast').textContent.includes('تنظیمات تست رایگان ذخیره شد')")
            saved_trial = await cdp.evaluate("""(async () => {
              const s = await (await fetch('/admin/api/settings')).json();
              return s.trial;
            })()""", await_promise=True)
            assert saved_trial["data_gb"] == 2 and saved_trial["duration_hours"] == 10 and saved_trial["connection_limit"] == 3, saved_trial
            await cdp.screenshot(shots / "10e_settings_trial.png")

            # حالت تایید خودکار: ذخیره دامنه/سقف‌ها از UI و بازخوانی از API، سپس برگشت به پیش‌فرض خاموش
            await cdp.wait_for("!!document.querySelector('#set-save-auto-approve')")
            auto_text = await cdp.evaluate("document.querySelector('#content').textContent")
            assert "حالت تایید خودکار" in auto_text and "بدون بررسی انسانی" in auto_text, auto_text[:600]
            await cdp.evaluate("__setValue('#set-auto-approve-scope', 'wallet_receipt')")
            await cdp.evaluate("__setValue('#set-auto-approve-max-amount', '120000')")
            await cdp.evaluate("__setValue('#set-auto-approve-daily-limit', '2')")
            await cdp.evaluate("document.querySelector('#set-save-auto-approve').click()")
            await cdp.wait_for("document.querySelector('#toast').textContent.includes('تنظیمات حالت تایید خودکار ذخیره شد')")
            saved_auto = await cdp.evaluate("""(async () => {
              const s = await (await fetch('/admin/api/settings')).json();
              return s.auto_approve;
            })()""", await_promise=True)
            assert saved_auto["enabled"] is False and saved_auto["scope"] == "wallet_receipt" \
                and saved_auto["max_amount"] == 120000 and saved_auto["daily_limit_per_user"] == 2, saved_auto
            await cdp.evaluate("document.querySelector('#set-auto-approve-enabled').click()")
            assert await cdp.evaluate("document.querySelector('#set-auto-approve-status.green').textContent === 'روشن'")
            await cdp.evaluate("document.querySelector('#set-auto-approve-enabled').click()")
            await cdp.evaluate("__setValue('#set-auto-approve-scope', 'wallet')")
            await cdp.evaluate("__setValue('#set-auto-approve-max-amount', '0')")
            await cdp.evaluate("__setValue('#set-auto-approve-daily-limit', '0')")
            await cdp.evaluate("document.querySelector('#set-save-auto-approve').click()")
            await cdp.wait_for("document.querySelector('#toast').textContent.includes('تنظیمات حالت تایید خودکار ذخیره شد')")
            saved_auto2 = await cdp.evaluate("""(async () => {
              const s = await (await fetch('/admin/api/settings')).json();
              return s.auto_approve;
            })()""", await_promise=True)
            assert saved_auto2["enabled"] is False and saved_auto2["scope"] == "wallet", saved_auto2
            await cdp.evaluate("__themeAudit('dark')")
            await cdp.screenshot(shots / "10f_settings_auto_approve.png")
            print("✓ تب تنظیمات: کارت‌های اعلان‌ها و تست رایگان; ذخیره حجم/مدت/محدودیت تست و بازخوانی از API")
            print("✓ حالت تایید خودکار: ذخیره دامنه/سقف مبلغ/سقف روزانه از UI، هشدار فیش، تغییر وضعیت 🟢/🔴 و بازگشت به پیش‌فرض")

            # ---------- 4.8) عضویت اجباری کانال (کارت تنظیمات + تست + ذخیره) ----------
            await cdp.wait_for("!!document.querySelector('#membership-settings-card') && !!document.querySelector('#set-save-membership')")
            ms_text = await cdp.evaluate("document.querySelector('#membership-settings-card').textContent")
            assert "عضویت اجباری در کانال" in ms_text and "کانال‌ها" in ms_text and "getChatMember" in ms_text, ms_text[:600]
            assert await cdp.evaluate("document.querySelector('#set-membership-enabled').checked") is False
            assert await cdp.evaluate("document.querySelector('#set-membership-allow-on-error').checked") is True
            assert "کاربران تأییدشده: ۰" in await cdp.evaluate("document.querySelector('#set-membership-verified-count').textContent")
            await cdp.evaluate("document.querySelector('#set-membership-enabled').click()")
            assert await cdp.evaluate("document.querySelector('#set-membership-status.green').textContent === 'روشن'")
            # فعال‌سازی بدون کانال → خطای اعتبارسنجی در کارت
            await cdp.evaluate("document.querySelector('#set-save-membership').click()")
            await cdp.wait_for("!document.querySelector('#set-membership-error').classList.contains('hidden') && document.querySelector('#set-membership-error').textContent.includes('حداقل یک کانال')")
            # افزودن/حذف ردیف کانال
            await cdp.evaluate("document.querySelector('#set-membership-add-channel').click()")
            assert await cdp.evaluate("document.querySelectorAll('.membership-channel-row').length") == 2
            await cdp.evaluate("document.querySelectorAll('.membership-channel-row')[1].querySelector('.membership-remove').click()")
            assert await cdp.evaluate("document.querySelectorAll('.membership-channel-row').length") == 1
            await cdp.evaluate("__setValue('.membership-channel-row .membership-chat-id', '@e2e_channel')")
            await cdp.evaluate("__setValue('.membership-channel-row .membership-join-url', 'https://t.me/e2e_channel')")
            await cdp.evaluate("__setValue('.membership-channel-row .membership-label', 'کانال اصلی E2E')")
            await cdp.evaluate("document.querySelector('#set-membership-test').click()")
            await cdp.wait_for("document.querySelector('#set-membership-test-result').textContent.includes('ادمین است')")
            test_ms_text = await cdp.evaluate("document.querySelector('#set-membership-test-result').textContent")
            assert "@e2e_channel" in test_ms_text and "کانال E2E" in test_ms_text and "۱۲۳" in test_ms_text, test_ms_text
            await cdp.evaluate("document.querySelector('#set-save-membership').click()")
            await cdp.wait_for("document.querySelector('#toast').textContent.includes('تنظیمات عضویت اجباری ذخیره شد')")
            saved_ms = await cdp.evaluate("""(async () => {
              const s = await (await fetch('/admin/api/settings')).json();
              return s.membership;
            })()""", await_promise=True)
            assert saved_ms["enabled"] is True and len(saved_ms["channels"]) == 1, saved_ms
            assert saved_ms["channels"][0]["chat_id"] == "@e2e_channel"
            assert saved_ms["channels"][0]["join_url"] == "https://t.me/e2e_channel"
            assert saved_ms["channels"][0]["label"] == "کانال اصلی E2E"
            assert saved_ms["allow_on_error"] is True
            await cdp.evaluate("document.querySelector('#membership-settings-card').scrollIntoView()")
            await cdp.evaluate("__themeAudit('dark')")
            await cdp.screenshot(shots / "10g_settings_membership.png")
            print("✓ کارت عضویت اجباری: پیش‌فرض خاموش، اعتبارسنجی کانال، تست وضعیت ربات در کانال، ذخیره کانال/لینک/برچسب و شمارنده تأییدشده")

            # ---------- 4.9) Wallet tab (dark theme check) ----------
            await cdp.evaluate("document.querySelector('.tab[data-tab=wallet]').click()")
            await cdp.wait_for("!document.querySelector('#content .loading') && document.querySelector('#content').textContent.includes('دفتر تراکنش‌های کیف پول')")
            await cdp.evaluate("__themeAudit('dark')")
            await cdp.screenshot(shots / "10h_wallet.png")

            # ---------- 5) Users tab + modal ----------
            await cdp.evaluate("document.querySelector('.tab[data-tab=users]').click()")
            await cdp.wait_for("document.querySelectorAll('.tbl tbody tr').length >= 3")
            users_rows = await cdp.evaluate("document.querySelectorAll('.tbl tbody tr').length")
            await cdp.evaluate("document.querySelector('.tbl tbody tr button').click()")
            await cdp.wait_for("!!document.querySelector('.modal h3') && document.querySelector('.modal h3').textContent.includes('جزئیات کاربر')")
            modal_text = await cdp.evaluate("document.querySelector('.modal').textContent.slice(0, 120)")
            await cdp.evaluate("__themeAudit('dark')")
            await cdp.screenshot(shots / "08_user_modal.png")
            await cdp.evaluate("__clickText('.modal button', 'بستن')")
            await cdp.wait_for("!document.querySelector('.modal-overlay')")
            await cdp.evaluate("__themeAudit('dark')")
            print("✓ تب کاربران; تعداد ردیف‌ها:", users_rows, "; مودال جزئیات باز شد")

            # ---------- 5.5) PasarGuard panel tab ----------
            await cdp.evaluate("document.querySelector('.tab[data-tab=panel]').click()")
            await cdp.wait_for("!!document.querySelector('#panel-url') && !!document.querySelector('#panel-test')")
            await cdp.evaluate(SET_VALUE_JS)
            # Changing just the group must not freeze unrelated environment settings.
            await cdp.evaluate("__setValue('#panel-group-ids', '2')")
            await cdp.evaluate("document.querySelector('#panel-save').click()")
            await cdp.wait_for("document.querySelector('#toast').textContent.includes('تنظیمات پنل ذخیره شد') && !document.querySelector('#panel-save').disabled")
            saved_panel = await db.get_panel_settings_row()
            assert saved_panel['group_ids'] == '2'
            assert all(saved_panel[key] is None for key in ('username', 'url', 'auth_mode'))
            await cdp.evaluate("__setValue('#panel-url', %s)" % json.dumps(mock_panel.url))
            await cdp.evaluate("__setValue('#panel-auth-mode', 'api_key')")
            await cdp.evaluate("__setValue('#panel-api-key', %s)" % json.dumps(mock_panel.state.api_key))
            await cdp.evaluate("__setValue('#panel-group-ids', '1')")
            await cdp.evaluate("document.querySelector('#panel-save').click()")
            await cdp.wait_for("document.querySelector('#toast').textContent.includes('تنظیمات پنل ذخیره شد')")
            await cdp.wait_for("!!document.querySelector('#panel-url') && document.querySelector('#content').textContent.includes('تنظیم شده')")
            assert await cdp.evaluate("document.querySelector('#panel-group-ids').value") == "1"
            assert await cdp.evaluate("document.querySelector('#panel-api-key').value") == ""

            saved_panel = await db.get_panel_settings_row()
            assert saved_panel['username'] is None and saved_panel['group_ids'] == '1'
            await cdp.evaluate("document.querySelector('#panel-fetch-groups').click()")
            await cdp.wait_for("document.querySelectorAll('#panel-groups-list input[type=checkbox]').length === 3")
            groups_text = await cdp.evaluate("document.querySelector('#panel-groups-list').textContent")
            assert "Default" in groups_text and "Premium" in groups_text and "Old" in groups_text, groups_text[:400]
            assert await cdp.evaluate("document.querySelectorAll('#panel-groups-list input[type=checkbox]')[0].checked") is True
            await cdp.evaluate("document.querySelector('#panel-test').click()")
            await cdp.wait_for("document.querySelector('#panel-test-result').textContent.includes('اتصال موفق')")
            test_result = await cdp.evaluate("document.querySelector('#panel-test-result').textContent")
            assert "paneladmin" in test_result, test_result
            await cdp.evaluate("__themeAudit('dark')")
            await cdp.screenshot(shots / "13_panel_settings.png")
            print("✓ تب پنل PasarGuard: ذخیره تنظیمات، دریافت گروه‌ها از پنل Mock و تست اتصال موفق")

            # ---------- 6) Orders tab ----------
            await cdp.evaluate("document.querySelector('.tab[data-tab=orders]').click()")
            await cdp.wait_for("document.querySelectorAll('.tbl tbody tr').length >= 5")
            orders_rows = await cdp.evaluate("document.querySelectorAll('.tbl tbody tr').length")
            actions = await cdp.evaluate("""Object.fromEntries([...document.querySelectorAll('.tbl tbody tr')].map(row =>
              [row.cells[0].textContent.trim(), [...row.querySelectorAll('button')].map(b => b.textContent)]))""")
            assert actions[f'#{extension}'] == ['تلاش مجدد'], actions
            assert actions[f'#{refund_pending}'] == ['تلاش مجدد بازپرداخت'], actions
            headers_text = await cdp.evaluate("document.querySelector('.tbl thead').textContent")
            assert "ساخت کانفیگ (پنل)" in headers_text and "عملیات" in headers_text, headers_text
            await cdp.evaluate("__themeAudit('dark')")
            await cdp.screenshot(shots / "09_orders.png")
            print("✓ تب سفارش‌ها; تعداد ردیف‌ها:", orders_rows)

            # تایید و ساخت خودکار کانفیگ برای سفارش در انتظار (با پنل Mock)
            await cdp.evaluate("""(() => {
              const rows = [...document.querySelectorAll('.tbl tbody tr')];
              const row = rows.find(r => r.cells[0] && r.cells[0].textContent.trim() === '#%s');
              if (!row) throw new Error('pending order row not found');
              const btn = [...row.querySelectorAll('button')].find(b => b.textContent.includes('تایید و ساخت کانفیگ'));
              if (!btn) throw new Error('approve button not found in row');
              btn.click();
              return true;
            })()""" % pending_tx_id)
            await cdp.wait_for("!!document.querySelector('.modal-overlay') && document.querySelector('.modal-overlay').textContent.includes('تایید و ساخت خودکار کانفیگ')")
            await cdp.evaluate("__clickText('.modal-overlay button', 'تایید و ساخت')")
            expected_panel_username = f"tg{e2e_user_id}_{pending_tx_id}"
            await cdp.wait_for("document.querySelector('#toast').textContent.includes('کانفیگ با موفقیت ساخته')", timeout=15)
            await cdp.wait_for("""(() => {
              const rows = [...document.querySelectorAll('.tbl tbody tr')];
              return rows.some(r => r.cells[0] && r.cells[0].textContent.trim() === '#%s' && r.textContent.includes('%s') && r.textContent.includes('ساخته شد در پنل'));
            })()""" % (pending_tx_id, expected_panel_username))
            assert expected_panel_username in mock_panel.state.users, list(mock_panel.state.users)
            assert mock_panel.state.users[expected_panel_username]["data_limit"] == 30 * (1024 ** 3)
            await cdp.screenshot(shots / "14_order_provisioned.png")
            print("✓ تایید سفارش از مرورگر → ساخت کاربر در پنل Mock (%s) و تحویل به کاربر" % expected_panel_username)

            # «عدم ارسال و بازگشت وجه به کیف پول» از پنل وب با مودال دلیل اختیاری
            await cdp.evaluate("""(() => {
              const rows = [...document.querySelectorAll('.tbl tbody tr')];
              const row = rows.find(r => r.cells[0] && r.cells[0].textContent.trim() === '#%s');
              if (!row) throw new Error('refund order row not found');
              const btn = [...row.querySelectorAll('button')].find(b => b.textContent.includes('عدم ارسال و بازگشت وجه به کیف پول'));
              if (!btn) throw new Error('refund button not found in row');
              btn.click();
              return true;
            })()""" % refund_tx_id)
            await cdp.wait_for("!!document.querySelector('#order-refund-submit') && document.querySelector('.modal h3').textContent.includes('عدم ارسال و بازگشت وجه سفارش #%s')" % refund_tx_id)
            await cdp.evaluate("__themeAudit('dark')")
            await cdp.evaluate(SET_VALUE_JS)
            await cdp.evaluate("__setValue('#order-refund-reason-input', 'لغو آزمایشی مرورگر')")
            await cdp.evaluate("document.querySelector('#order-refund-submit').click()")
            await cdp.wait_for("document.querySelector('#toast').textContent.includes('بازگردانده شد')", timeout=15)
            await cdp.wait_for("""(() => {
              const rows = [...document.querySelectorAll('.tbl tbody tr')];
              return rows.some(r => r.cells[0] && r.cells[0].textContent.trim() === '#%s' && r.textContent.includes('لغو / بازپرداخت‌شده') && r.textContent.includes('لغو آزمایشی مرورگر'));
            })()""" % refund_tx_id)
            refunded_tx = await db.get_transaction(refund_tx_id)
            assert refunded_tx["status"] == "cancelled" and refunded_tx["payment_state"] == "refunded" and refunded_tx["refund_amount"] == 55000, refunded_tx
            history_rows = await db.list_order_history(refund_tx_id)
            assert any(h["event"] == "refunded" for h in history_rows), history_rows
            await cdp.screenshot(shots / "15_order_refunded.png")
            print("✓ بازگشت وجه سفارش از پنل وب: مودال با دلیل اختیاری → لغو، ثبت در دفتر/تاریخچه و نمایش وضعیت بازپرداخت")

            # ---------- 7) Mobile view of menu tab ----------
            await cdp.evaluate("document.querySelector('.tab[data-tab=menu]').click()")
            await cdp.wait_for("document.querySelectorAll('#menu-tree .tree-row').length === 19")
            await cdp.evaluate(SET_VALUE_JS)
            await cdp.send("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})
            await asyncio.sleep(0.4)
            await cdp.screenshot(shots / "12_mobile_menu.png")
            overflow = await cdp.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 2")
            print("✓ نمای موبایل; بدون سرریز افقی:", overflow)
            # Navigate through the actual mobile drawer, not hidden desktop controls.
            assert overflow
            async def mobile_tab(tab):
                await cdp.evaluate("document.querySelector('#nav-toggle').click()")
                await cdp.wait_for("!!document.querySelector('.drawer-open .tab.active') && !document.querySelector('#tabs').inert")
                await cdp.evaluate("document.querySelector('.tab[data-tab=%s]').click()" % tab)
                await cdp.wait_for("document.querySelector('#tabs').inert && !document.querySelector('.stage').inert")
            await mobile_tab('discounts')
            await cdp.wait_for("!!document.querySelector('#content .card h2') && document.querySelector('#content .card h2').textContent.includes('کدهای تخفیف')")
            await asyncio.sleep(0.2)
            overflow_disc = await cdp.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 2")
            assert overflow_disc
            await mobile_tab('broadcast')
            await cdp.wait_for("!!document.querySelector('#bc-text')")
            await asyncio.sleep(0.2)
            overflow_bc = await cdp.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 2")
            assert overflow_bc
            await mobile_tab('settings')
            await cdp.wait_for("!!document.querySelector('#set-save-trial')")
            await asyncio.sleep(0.2)
            overflow_settings = await cdp.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 2")
            print("✓ نمای موبایل تب‌های تخفیف/پیام همگانی/تنظیمات; بدون سرریز افقی:", overflow_disc, overflow_bc, overflow_settings)
            assert overflow_settings, "settings tab should not overflow horizontally on mobile"
            assert await cdp.evaluate("""(() => {
              const cards = [...document.querySelectorAll('#content .card')].map(c => c.getBoundingClientRect());
              return cards.length >= 7 && cards.every((r, i) => r.width >= innerWidth - 40 &&
                (!i || (r.top >= cards[i-1].bottom && r.top - cards[i-1].bottom <= 16)));
            })()"""), "settings should stack in reading order on mobile"
            await cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1360, "height": 950, "deviceScaleFactor": 1, "mobile": False})

            # ---------- 7.5) Light theme sweep across every tab ----------
            await cdp.evaluate("""(() => {
              const b = document.querySelector('.topbar .theme-toggle');
              for (let i = 0; i < 3 && window.AdminTheme.getMode() !== 'light'; i++) b.click();
              return {mode: window.AdminTheme.getMode(), theme: document.documentElement.dataset.theme};
            })()""")
            await cdp.wait_for("document.documentElement.dataset.theme === 'light' && document.documentElement.dataset.themeMode === 'light'")
            await asyncio.sleep(0.3)
            light_tabs = [
                ("overview", "!!document.querySelector('.stats-grid')"),
                ("menu", "document.querySelectorAll('#menu-tree .tree-row').length >= 19"),
                ("texts", "document.querySelectorAll('.text-card').length >= 18"),
                ("users", "document.querySelectorAll('.tbl tbody tr').length >= 3"),
                ("orders", "document.querySelectorAll('.tbl tbody tr').length >= 5"),
                ("wallet", "document.querySelector('#content').textContent.includes('دفتر تراکنش‌های کیف پول')"),
                ("plans", "document.querySelectorAll('.plan-card').length >= 6"),
                ("discounts", "document.querySelector('#content').textContent.includes('کدهای تخفیف')"),
                ("broadcast", "!!document.querySelector('#bc-text')"),
                ("settings", "!!document.querySelector('#set-save-trial') && !!document.querySelector('#membership-settings-card')"),
                ("panel", "!!document.querySelector('#panel-url')"),
            ]
            for tab_id, wait_expr in light_tabs:
                await cdp.evaluate("document.querySelector('.tab[data-tab=%s]').click()" % tab_id)
                await cdp.wait_for("!document.querySelector('#content .loading') && (%s)" % wait_expr)
                await asyncio.sleep(0.12)
                audit = await cdp.evaluate("__themeAudit('light')")
                assert audit["theme"] == "light", (tab_id, audit)
            await cdp.evaluate("document.querySelector('.tab[data-tab=overview]').click()")
            await cdp.wait_for("!!document.querySelector('.stats-grid')")
            await cdp.screenshot(shots / "02_dashboard_light.png")
            await cdp.evaluate("document.querySelector('.tab[data-tab=settings]').click()")
            await cdp.wait_for("!!document.querySelector('#membership-settings-card')")
            await cdp.evaluate("document.querySelector('#membership-settings-card').scrollIntoView()")
            await cdp.screenshot(shots / "10g_settings_membership_light.png")
            print("✓ پوسته روشن: بررسی کنتراست و نبود جعبه‌های تیره در همه %d تب پنل" % len(light_tabs))
            # بازگشت به پوسته تیره پیش از خروج (برای بررسی پایداری روی صفحه ورود)
            await cdp.evaluate("""(() => {
              const b = document.querySelector('.topbar .theme-toggle');
              for (let i = 0; i < 3 && window.AdminTheme.getMode() !== 'dark'; i++) b.click();
              return window.AdminTheme.getMode();
            })()""")
            await cdp.wait_for("document.documentElement.dataset.theme === 'dark' && document.documentElement.dataset.themeMode === 'dark'")
            await asyncio.sleep(0.3)

            # ---------- 8) Verify persisted state through API from the browser session ----------
            api_state = await cdp.evaluate("""(async () => {
              const st = await (await fetch('/admin/api/auth/status')).json();
              const hdr = {'X-CSRF-Token': st.csrf_token, 'Content-Type': 'application/json'};
              const menu = await (await fetch('/admin/api/menu')).json();
              const texts = await (await fetch('/admin/api/texts')).json();
              const plans = await (await fetch('/admin/api/plans')).json();
              const root = menu.items.filter(i => i.parent_id === null).sort((a,b) => a.sort_order - b.sort_order);
              const buy = menu.items.find(i => i.legacy_key === 'menu_buy');
              const flow = menu.items.find(i => i.action_type === 'purchase_confirm');
              return {
                rootLabels: root.map(i => i.label),
                totalItems: menu.items.length,
                buyChildren: menu.items.filter(i => i.parent_id === buy.id).sort((a,b) => a.sort_order - b.sort_order).map(i => i.label),
                flowChildren: menu.items.filter(i => i.parent_id === flow.id).sort((a,b) => a.sort_order - b.sort_order).map(i => i.label),
                textsCount: texts.texts.length,
                helpText: texts.texts.find(t => t.key === 'help_text').value,
                planKeys: plans.plans.map(p => p.plan_key),
              };
            })()""", await_promise=True)
            print("  وضعیت نهایی ذخیره‌شده:", json.dumps(api_state, ensure_ascii=False))
            assert api_state["rootLabels"] == [
                "🛒 خرید سرویس", "📦 سرویس‌های من", "♻️ تمدید سرویس", "💰 کیف پول + شارژ",
                "🎓 آموزش اتصال", "🆘 پشتیبانی", "🎁 دعوت دوستان (بونوس)", "🛍 باز کردن فروشگاه (Mini App)",
                "🎁 دریافت تست",
            ], api_state["rootLabels"]
            assert api_state["totalItems"] == 19
            assert api_state["buyChildren"] == ["نامگذاری", "📊 حجمی ویژه", "پیشنهاد ویژه", "🧾 صفحه تأیید خرید"], api_state["buyChildren"]
            assert api_state["flowChildren"] == ["✅ تایید و پرداخت از کیف پول", "💳 شارژ کیف پول", "🏷 کد تخفیف", "🔙 انصراف"], api_state["flowChildren"]
            assert "راهنمای ویرایش‌شده از مرورگر" in api_state["helpText"]
            assert "vol_80" in api_state["planKeys"]

            # ---------- 9) Logout ----------
            await cdp.evaluate("document.querySelector('.account summary').click()")
            await cdp.wait_for("!!document.querySelector('.account[open] .account-options button')")
            await cdp.evaluate("__clickText('.topbar button', 'خروج')")
            await cdp.wait_for("!!document.querySelector('.auth-card') && document.querySelector('.auth-card h1').textContent.includes('ورود')")
            audit = await cdp.evaluate("__themeAudit('dark')")
            assert audit["theme"] == "dark" and audit["mode"] == "dark", audit
            await cdp.screenshot(shots / "11_login.png")
            # پوسته روی صفحه ورود هم پس از خروج حفظ شده؛ تغییر به روشن و بررسی کنتراست
            await cdp.evaluate("""(() => {
              const b = document.querySelector('.theme-fab');
              for (let i = 0; i < 3 && window.AdminTheme.getMode() !== 'light'; i++) b.click();
              return window.AdminTheme.getMode();
            })()""")
            await cdp.wait_for("document.documentElement.dataset.theme === 'light'")
            await asyncio.sleep(0.3)
            await cdp.evaluate("__themeAudit('light')")
            await cdp.screenshot(shots / "11_login_light.png")
            print("✓ خروج و بازگشت به فرم ورود; پایداری پوسته تیره و بررسی پوسته روشن صفحه ورود")

            if cdp.errors:
                print("!! خطاهای جاوااسکریپت در مرورگر:")
                for e in cdp.errors:
                    print("   ", e)
                return 1
            print("✓ هیچ خطای جاوااسکریپت/کنسولی در مرورگر رخ نداد")
            print("اسکرین‌شات‌ها:", shots)
            return 0
    finally:
        if cdp:
            if cdp.errors:
                print("!! JS errors:", file=sys.stderr)
                for e in cdp.errors:
                    print("   ", e, file=sys.stderr)
            await cdp.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        await mock_panel.stop()
        await runner.cleanup()


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
