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
from aiogram.fsm.storage.memory import MemoryStorage

import config
from config import BOT_TOKEN
from database import init_db
from middlewares import BanCheckMiddleware
from webapp import start_webapp

# هندلرها
from handlers import (
    admin_handlers,
    user_handlers,
    wallet_handlers,
    purchase_handlers,
    referral_handlers,
    common_handlers,
)

logging.basicConfig(level=logging.INFO)


async def main():
    # مقداردهی اولیه دیتابیس (ساخت جداول در صورت نیاز)
    await init_db()

    # برخی سرورها IPv6 معیوب/کندی دارند که باعث تایم‌اوت اتصال به تلگرام می‌شود.
    # با family=socket.AF_INET، aiohttp را مجبور می‌کنیم فقط از IPv4 استفاده کند.
    session = AiohttpSession()
    session._connector_init["family"] = socket.AF_INET

    bot = Bot(
        token=BOT_TOKEN,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())

    # ثبت میان‌افزار بررسی بن (روی همه پیام‌ها و کال‌بک‌ها)
    dp.message.middleware(BanCheckMiddleware())
    dp.callback_query.middleware(BanCheckMiddleware())

    # ترتیب ثبت روترها مهم است:
    # ابتدا روتر ادمین (چون فیلتر IsAdmin دارد و مسیرهای خاص خودش را می‌گیرد)
    dp.include_router(common_handlers.router)   # /cancel - باید قبل از هندلرهای FSM باشد
    dp.include_router(admin_handlers.router)
    dp.include_router(referral_handlers.router)
    dp.include_router(wallet_handlers.router)
    dp.include_router(purchase_handlers.router)
    dp.include_router(user_handlers.router)

    # Mini App (اختیاری): فقط در صورت تنظیم WEBAPP_URL فعال می‌شود
    runner = None
    if getattr(config, "WEBAPP_URL", ""):
        runner = await start_webapp(
            bot,
            host=getattr(config, "WEBAPP_HOST", "127.0.0.1"),
            port=int(getattr(config, "WEBAPP_PORT", 8080)),
        )
        # دکمه منوی پایین چت (Menu Button) را به Mini App وصل می‌کنیم
        from aiogram.types import MenuButtonWebApp, WebAppInfo
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="🛍 فروشگاه", web_app=WebAppInfo(url=config.WEBAPP_URL))
        )

    # حذف وبهوک احتمالی و شروع Polling
    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("🤖 ربات با موفقیت استارت شد...")
    try:
        await dp.start_polling(bot)
    finally:
        if runner:
            await runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("ربات متوقف شد.")