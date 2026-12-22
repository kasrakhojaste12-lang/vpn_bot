# -*- coding: utf-8 -*-
"""
کیبوردهای مربوط به نمایش پلن‌ها و تایید خرید
"""
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

import database as db
from config import format_toman
from callback_data import PlanCallback, ConfirmPurchaseCallback, ServiceCategoryCallback


async def get_service_categories_kb() -> InlineKeyboardMarkup:
    """دسته‌بندی‌های سرویس در منوی خرید"""
    builder = InlineKeyboardBuilder()
    builder.button(text="نامگذاری", callback_data=ServiceCategoryCallback(category="unlimited").pack())
    builder.button(text="حجمی", callback_data=ServiceCategoryCallback(category="volume").pack())
    builder.button(text="پیشنهاد ویژه", callback_data=ServiceCategoryCallback(category="special").pack())
    builder.button(text="بازگشت", callback_data="back_to_main")
    builder.adjust(1)
    return builder.as_markup()


async def get_plans_kb() -> InlineKeyboardMarkup:
    """لیست همه پلن‌ها به تفکیک حجمی / نامحدود (قیمت‌ها از دیتابیس خوانده می‌شوند)"""
    plans = await db.get_all_plans()
    builder = InlineKeyboardBuilder()

    for key, plan in plans.items():
        text = f"{plan['title']} - {format_toman(plan['price'])}"
        builder.button(text=text, callback_data=PlanCallback(key=key).pack())

    builder.button(text="🔙 بازگشت", callback_data="back_to_main")
    builder.adjust(1)  # هر پلن در یک ردیف جدا
    return builder.as_markup()


async def get_category_plans_kb(category: str) -> InlineKeyboardMarkup:
    """لیست پلن‌های یک دسته‌بندی خاص (حجمی / نامگذاری / پیشنهاد ویژه)"""
    plans = await db.get_all_plans()
    builder = InlineKeyboardBuilder()

    for key, plan in plans.items():
        if category == "special" or plan.get("type") == category:
            text = f"{plan['title']} - {format_toman(plan['price'])}"
            builder.button(text=text, callback_data=PlanCallback(key=key).pack())

    builder.button(text="🔙 بازگشت", callback_data="menu_buy")
    builder.adjust(1)  # هر پلن در یک ردیف جدا
    return builder.as_markup()


def get_confirm_purchase_kb(quote_token: str) -> InlineKeyboardMarkup:
    """تایید نهایی خرید یک پلن مشخص"""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ تایید و پرداخت از کیف پول",
        callback_data=ConfirmPurchaseCallback(key=quote_token).pack()
    )
    builder.button(text="🔙 انصراف", callback_data="menu_buy")
    builder.adjust(1)
    return builder.as_markup()
