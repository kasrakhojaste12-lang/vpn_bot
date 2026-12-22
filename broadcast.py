# -*- coding: utf-8 -*-
"""صف و کارگر پس‌زمینهٔ ارسال پیام همگانی (Broadcast).

- یک کارگر سراسری با asyncio.Queue همهٔ پیام‌های همگانی را با نرخ محدود
  (پیش‌فرض ۲۰ پیام در ثانیه، حداکثر ۲۵) ارسال می‌کند.
- خطای 429 تلگرام با احترام به retry_after دوباره تلاش می‌شود.
- کاربرانی که ربات را بلاک کرده‌اند یا حسابشان غیرفعال است در users.bot_blocked
  علامت می‌خورند و در ارسال‌های بعدی نادیده گرفته می‌شوند.
- پیشرفت و گزارش نهایی در جدول broadcasts ذخیره می‌شود.
"""
import asyncio
import logging
import time

from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)

import config
import database as db
import menu_service

logger = logging.getLogger(__name__)

VALID_AUDIENCES = ("all", "active", "no_service", "expiring")
MAX_TEXT_LENGTH = 4096
MAX_CAPTION_LENGTH = 1024
MAX_RETRY_AFTER_ATTEMPTS = 3
MAX_NETWORK_RETRIES = 2


def broadcast_rate() -> int:
    rate = int(getattr(config, "BROADCAST_MESSAGES_PER_SECOND", 20) or 20)
    return max(1, min(25, rate))


def expiry_soon_days() -> int:
    return max(0, int(getattr(config, "BROADCAST_EXPIRY_SOON_DAYS", 3) or 0))


def normalize_parse_mode(raw) -> str | None:
    if raw is None:
        return None
    val = str(raw).strip()
    if not val or val.lower() in ("none", "plain", "text"):
        return None
    if val.lower() == "html":
        return "HTML"
    if val.lower() in ("markdownv2", "markdown_v2", "mdv2"):
        return "MarkdownV2"
    return None


def validate_broadcast_payload(data: dict) -> tuple[dict | None, dict]:
    """اعتبارسنجی و نرمال‌سازی محتوای پیام همگانی. خروجی: (payload، errors)."""
    errors: dict[str, str] = {}
    text = str(data.get("text") or "").replace("\x00", "")
    photo_id = str(data.get("photo_id") or data.get("photo_file_id") or "").strip() or None
    if photo_id and len(photo_id) > 512:
        errors["photo_file_id"] = "شناسه تصویر نامعتبر است."
        photo_id = None
    audience = str(data.get("audience") or "all").strip()
    if audience not in VALID_AUDIENCES:
        errors["audience"] = "دسته گیرندگان نامعتبر است."
    parse_mode = normalize_parse_mode(data.get("parse_mode", data.get("format")))
    content_type = "photo" if photo_id else "text"
    if content_type == "text":
        if not text.strip():
            errors["text"] = "متن پیام نمی‌تواند خالی باشد."
        elif len(text) > MAX_TEXT_LENGTH:
            errors["text"] = f"متن پیام حداکثر {MAX_TEXT_LENGTH} کاراکتر است."
    else:
        if len(text) > MAX_CAPTION_LENGTH:
            errors["text"] = f"کپشن تصویر حداکثر {MAX_CAPTION_LENGTH} کاراکتر است."
    if errors:
        return None, errors
    return {
        "content_type": content_type,
        "text": text,
        "photo_id": photo_id,
        "parse_mode": parse_mode,
        "audience": audience,
    }, {}


async def audience_label(audience: str) -> str:
    key = f"broadcast_audience_{audience}_label"
    return await menu_service.text(key)


async def count_recipients(audience: str) -> int:
    ids = await db.get_broadcast_recipient_ids(
        audience, expiry_soon_days(), int(time.time())
    )
    return len(ids)


class BroadcastManager:
    """کارگر singleton با صف FIFO؛ برای هر event loop یک task جدا می‌سازد."""

    def __init__(self):
        self._task: asyncio.Task | None = None
        self._queue: asyncio.Queue | None = None
        self._bot = None
        self._loop = None
        self.last_attempt_at = 0.0

    def ensure_worker(self, bot):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if (self._task is None or self._task.done()
                or self._loop is not loop):
            self._queue = asyncio.Queue()
            self._bot = bot
            self._loop = loop
            self._task = loop.create_task(self._worker(bot), name="broadcast-worker")
        else:
            self._bot = bot

    async def enqueue(self, bot, broadcast_id: int) -> None:
        self.ensure_worker(bot)
        if self._queue is None:
            raise RuntimeError("broadcast worker unavailable")
        await self._queue.put(int(broadcast_id))

    async def wait_for_idle(self, timeout: float = 15.0) -> None:
        queue = self._queue
        if queue is None:
            return
        await asyncio.wait_for(queue.join(), timeout=timeout)

    async def stop(self) -> None:
        task = self._task
        self._task = None
        self._queue = None
        self._bot = None
        self._loop = None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _worker(self, bot) -> None:
        while True:
            queue = self._queue
            if queue is None:
                return
            broadcast_id = await queue.get()
            try:
                await run_broadcast(bot, broadcast_id, worker=self)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("broadcast %s crashed", broadcast_id)
            finally:
                queue.task_done()


manager = BroadcastManager()


async def enqueue_broadcast(bot, broadcast_id: int) -> None:
    await manager.enqueue(bot, broadcast_id)


async def stop_worker() -> None:
    await manager.stop()


async def create_and_enqueue(bot, admin_id: int | None, admin_username: str | None,
                             data: dict) -> tuple[int, int, dict]:
    """اعتبارسنجی، شمارش گیرندگان، ثبت تاریخچه و قرار دادن در صف ارسال."""
    normalized, errors = validate_broadcast_payload(data)
    if errors:
        raise ValueError("; ".join(errors.values()))
    if bot is None:
        raise RuntimeError("bot instance is not available")
    count = await count_recipients(normalized["audience"])
    broadcast_id = await db.create_broadcast(
        admin_id=admin_id,
        admin_username=admin_username,
        content_type=normalized["content_type"],
        text=normalized["text"],
        photo_id=normalized["photo_id"],
        parse_mode=normalized["parse_mode"],
        audience=normalized["audience"],
        target_count=count,
    )
    await manager.enqueue(bot, broadcast_id)
    return broadcast_id, count, normalized


def _retry_after_seconds(exc) -> float:
    try:
        return float(exc.retry_after)
    except Exception:
        return 1.0


def _is_blocked_error(exc: Exception) -> bool:
    if isinstance(exc, TelegramForbiddenError):
        return True
    if isinstance(exc, TelegramBadRequest):
        msg = str(exc).lower()
        if ("chat not found" in msg or "user is deactivated" in msg
                or "bot was blocked" in msg or "user not found" in msg):
            return True
    return False


async def _send_one(bot, broadcast: dict, chat_id: int) -> None:
    parse_mode = broadcast.get("parse_mode") or None
    if broadcast.get("content_type") == "photo" and broadcast.get("photo_id"):
        await bot.send_photo(
            chat_id=chat_id,
            photo=broadcast["photo_id"],
            caption=broadcast.get("text") or None,
            parse_mode=parse_mode,
        )
    else:
        await bot.send_message(
            chat_id=chat_id,
            text=broadcast.get("text") or "",
            parse_mode=parse_mode,
        )


async def run_broadcast(bot, broadcast_id: int, *, worker: BroadcastManager = manager) -> None:
    """اجرای یک پیام همگانی؛ هیچ خطایی نباید کارگر را متوقف کند."""
    sent = failed = blocked = 0
    processed = last_saved = 0
    interval = 1.0 / broadcast_rate()
    try:
        broadcast = await db.get_broadcast(broadcast_id)
        if not broadcast or broadcast.get("status") != "pending":
            return
        if bot is None:
            raise RuntimeError("ربات در دسترس نیست")
        recipients = await db.get_broadcast_recipient_ids(
            broadcast["audience"], expiry_soon_days(), int(time.time())
        )
        await db.start_broadcast_run(broadcast_id, len(recipients))
        for uid in recipients:
            outcome = "failed"
            retry_429 = 0
            retry_network = 0
            while True:
                remaining = interval - (time.monotonic() - worker.last_attempt_at)
                if remaining > 0:
                    await asyncio.sleep(remaining)
                # A ban may have arrived after recipient selection or during backoff.
                user = await db.get_user(uid)
                if not user or user["is_banned"] or user["bot_blocked"]:
                    outcome = "blocked"
                    break
                worker.last_attempt_at = time.monotonic()
                try:
                    await _send_one(bot, broadcast, uid)
                    outcome = "sent"
                    break
                except TelegramRetryAfter as exc:
                    retry_429 += 1
                    if retry_429 > MAX_RETRY_AFTER_ATTEMPTS:
                        outcome = "failed"
                        break
                    wait_seconds = _retry_after_seconds(exc)
                    logger.warning(
                        "broadcast %s got 429; sleeping %.2fs (attempt %s)",
                        broadcast_id, wait_seconds, retry_429,
                    )
                    await asyncio.sleep(max(0.0, wait_seconds))
                    continue
                except TelegramNetworkError:
                    retry_network += 1
                    if retry_network > MAX_NETWORK_RETRIES:
                        outcome = "failed"
                        break
                    await asyncio.sleep(min(2.0 * retry_network, 5.0))
                    continue
                except Exception as exc:
                    if _is_blocked_error(exc):
                        outcome = "blocked"
                        try:
                            await db.mark_bot_blocked(uid, "blocked_or_deactivated")
                        except Exception:
                            logger.exception("failed to mark user %s blocked", uid)
                    else:
                        logger.warning(
                            "broadcast %s failed for %s: %s", broadcast_id, uid, exc
                        )
                        outcome = "failed"
                    break

            if outcome == "sent":
                sent += 1
            elif outcome == "blocked":
                blocked += 1
            else:
                failed += 1
            processed += 1
            if processed - last_saved >= 5 or processed == len(recipients):
                await db.update_broadcast_progress(broadcast_id, sent, failed, blocked)
                last_saved = processed

        await db.finish_broadcast_run(
            broadcast_id, sent, failed, blocked, status="completed"
        )
    except asyncio.CancelledError:
        try:
            await db.finish_broadcast_run(
                broadcast_id, sent, failed, blocked, status="failed",
                error="اجرای پیام همگانی متوقف شد",
            )
        except Exception:
            pass
        raise
    except Exception as exc:
        error_message = str(exc)
        logger.exception("broadcast %s failed unexpectedly", broadcast_id)
        await db.finish_broadcast_run(
            broadcast_id, sent, failed, blocked, status="failed", error=error_message
        )

    await _notify_admin_report(bot, broadcast_id, sent, failed, blocked)


async def _notify_admin_report(bot, broadcast_id: int, sent: int, failed: int,
                               blocked: int) -> None:
    try:
        row = await db.get_broadcast(broadcast_id) or {}
        admin_id = row.get("admin_id")
        if not admin_id:
            return
        text = await menu_service.text(
            "broadcast_finished_text",
            broadcast_id=str(broadcast_id),
            total=str(int(row.get("target_count") or 0)),
            sent=str(sent),
            failed=str(failed),
            blocked=str(blocked),
        )
        await bot.send_message(chat_id=int(admin_id), text=text)
    except Exception:
        logger.debug("could not notify admin about broadcast %s", broadcast_id, exc_info=True)


async def fail_interrupted_on_startup() -> int:
    return await db.fail_interrupted_broadcasts("اجرای قبلی پیام همگانی ناتمام ماند")
