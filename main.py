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

from config import BOT_TOKEN
from database import init_db
from middlewares import BanCheckMiddleware

# هندلرها
from handlers import (
    admin_handlers,
    user_handlers,
    wallet_handlers,
    purchase_handlers,
    referral_handlers,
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
    dp.include_router(admin_handlers.router)
    dp.include_router(referral_handlers.router)
    dp.include_router(wallet_handlers.router)
    dp.include_router(purchase_handlers.router)
    dp.include_router(user_handlers.router)

    # حذف وبهوک احتمالی و شروع Polling
    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("🤖 ربات با موفقیت استارت شد...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("ربات متوقف شد.")