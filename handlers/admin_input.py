"""Keep a typed admin response tied to the prompt that requested it."""
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

import discounts


async def bind_prompt(state: FSMContext, step, prompt, **data) -> None:
    previous = await state.get_data()
    if previous.get('discount'):
        await discounts.release_discount_dict(previous['discount'], state.key.user_id)
    await state.set_data({
        **data,
        "prompt_id": getattr(prompt, "message_id", None),
        "reply_required": "prompt_id" in previous,
    })
    await state.set_state(step)


async def matches_prompt(message: Message, data: dict) -> bool:
    if (message.text or "").strip().startswith("/"):
        await message.answer("دستور به‌عنوان پاسخ پذیرفته نمی‌شود. برای انصراف /cancel را بزنید.")
        return False
    reply = message.reply_to_message
    if reply or data.get("reply_required"):
        if not reply or reply.message_id != data.get("prompt_id"):
            await message.answer("لطفاً به آخرین درخواست ربات پاسخ (Reply) دهید یا /cancel را بزنید.")
            return False
    return True
