# -*- coding: utf-8 -*-
"""
نقطه ورود اصلی ربات
اجرا: python main.py
"""
import asyncio
import logging
import socket

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation

import config
import broadcast
from config import BOT_TOKEN
import database as db
from middlewares import BanCheckMiddleware, MembershipGateMiddleware
from webapp import start_webapp

# هندلرها
from handlers import (
    admin_handlers,
    user_handlers,
    wallet_handlers,
    purchase_handlers,
    custom_volume_handlers,
    referral_handlers,
    common_handlers,
    dynamic_handlers,
    membership_handlers,
    trial_handlers,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)


async def main():
    if not BOT_TOKEN or BOT_TOKEN.endswith("PUT_YOUR_BOT_TOKEN_HERE"):
        logger.critical("BOT_TOKEN تنظیم نشده است. فایل .env.example را به .env کپی کنید و BOT_TOKEN را قرار دهید.")
        raise SystemExit(1)

    # مقداردهی اولیه دیتابیس (ساخت جداول و انتقال منو/متن‌های پیش‌فرض در صورت نیاز)
    await db.init_db()
    await db.recover_interrupted_manual_deliveries()
    # پیام‌های همگانی ناتمام از اجرای قبلی را ناموفق علامت می‌زنیم (از ارسال دوباره جلوگیری می‌شود)
    try:
        await broadcast.fail_interrupted_on_startup()
    except Exception:
        logger.exception("بررسی پیام‌های همگانی ناتمام ناموفق بود")

    # برخی سرورها IPv6 معیوب/کندی دارند که باعث تایم‌اوت اتصال به تلگرام می‌شود.
    # با family=socket.AF_INET، aiohttp را مجبور می‌کنیم فقط از IPv4 استفاده کند.
    session = AiohttpSession()
    session._connector_init["family"] = socket.AF_INET

    bot = Bot(
        token=BOT_TOKEN,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage(), events_isolation=SimpleEventIsolation())

    # ثبت میان‌افزار بررسی بن (روی همه پیام‌ها و کال‌بک‌ها)
    dp.message.middleware(BanCheckMiddleware())
    dp.callback_query.middleware(BanCheckMiddleware())
    # میان‌افزار عضویت اجباری کانال (خاموش به‌صورت پیش‌فرض تا زمان تنظیم در پنل)
    dp.message.outer_middleware(MembershipGateMiddleware())
    dp.callback_query.outer_middleware(MembershipGateMiddleware())

    # ثبت منوی دستورات "/" تلگرام از روی متن‌های قابل ویرایش (set_my_commands)
    await common_handlers.register_bot_commands(bot)

    # ترتیب ثبت روترها مهم است:
    # ابتدا روتر دستورات (/start /buy /services /wallet /support /cancel) تا در هر وضعیتی
    # دستور را بگیرد و به‌عنوان متن ورودی جریان FSM تفسیر نشود.
    dp.include_router(common_handlers.router)
    dp.include_router(membership_handlers.router)
    dp.include_router(dynamic_handlers.router)  # منوی داینامیک (پنل مدیریت وب)
    dp.include_router(admin_handlers.router)
    dp.include_router(referral_handlers.router)
    dp.include_router(wallet_handlers.router)
    dp.include_router(purchase_handlers.router)
    dp.include_router(custom_volume_handlers.router)
    dp.include_router(trial_handlers.router)
    dp.include_router(user_handlers.router)

    # سرور وب (aiohttp): پنل مدیریت (/admin) و در صورت تنظیم WEBAPP_URL، Mini App
    runner = None
    webapp_url = getattr(config, "WEBAPP_URL", "")
    admin_enabled = getattr(config, "ADMIN_PANEL_ENABLED", True)
    if webapp_url or admin_enabled:
        runner = await start_webapp(
            bot,
            host=getattr(config, "WEBAPP_HOST", "127.0.0.1"),
            port=int(getattr(config, "WEBAPP_PORT", 8080)),
        )
    if webapp_url:
        # دکمه منوی پایین چت (Menu Button) را به Mini App وصل می‌کنیم
        from aiogram.types import MenuButtonWebApp, WebAppInfo
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="🛍 فروشگاه", web_app=WebAppInfo(url=config.WEBAPP_URL))
        )

    # حلقه پس‌زمینه تلاش مجدد خودکار سفارش‌های ناموفق پنل PasarGuard
    import provisioning
    import service_notifications
    retry_task = None
    if int(getattr(config, "PANEL_RETRY_INTERVAL_SECONDS", 60) or 0) > 0:
        retry_task = asyncio.create_task(provisioning.retry_loop(bot))
    # حلقه پس‌زمینه اعلان‌های کمبود حجم / نزدیک انقضا
    service_notify_task = None
    try:
        service_notify_interval = float(getattr(config, "SERVICE_NOTIFY_INTERVAL_MINUTES", 5) or 0)
    except (TypeError, ValueError):
        service_notify_interval = 5
    if service_notify_interval > 0:
        service_notify_task = asyncio.create_task(service_notifications.notification_loop(bot))
    # کارگر پس‌زمینه صف ارسال پیام‌های همگانی
    broadcast.manager.ensure_worker(bot)

    # حذف وبهوک احتمالی و شروع Polling
    await bot.delete_webhook(drop_pending_updates=False)
    logging.info("🤖 ربات با موفقیت استارت شد...")
    try:
        await dp.start_polling(bot)
    finally:
        await broadcast.stop_worker()
        if retry_task:
            retry_task.cancel()
            try:
                await retry_task
            except (asyncio.CancelledError, Exception):
                pass
        if service_notify_task:
            service_notify_task.cancel()
            try:
                await service_notify_task
            except (asyncio.CancelledError, Exception):
                pass
        if runner:
            await runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("ربات متوقف شد.")