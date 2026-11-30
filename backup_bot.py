#!/usr/bin/env python3
"""Minimal helper bot: records /start and probes active users periodically."""

import asyncio
import datetime
import math
import logging
import os
from urllib.parse import urlparse

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import Forbidden, RetryAfter, TelegramError, TimedOut
from telegram.ext import Application, CommandHandler, ContextTypes

from config import BACKUP_BOT_ENABLED, BACKUP_BOT_TOKEN, PRIMARY_BOT_USERNAME
from database import (
    close_db,
    db_count_backup_probe_users,
    db_list_backup_probe_users,
    db_mark_backup_bot_verified,
    db_mark_backup_probe,
    db_release_backup_probe,
    init_db,
)

logger = logging.getLogger(__name__)


def normalize_bot_username(value: str | None) -> str:
    """Normalize locally so an older deployed config.py remains compatible."""
    raw = str(value or "").strip()
    if "://" in raw:
        raw = urlparse(raw).path
    return raw.split("?", 1)[0].split("#", 1)[0].strip("/").lstrip("@")


PROBE_INTERVAL_SECONDS = 60
DEFAULT_PROBE_MINUTE_CAP = 50
MAX_PROBE_MINUTE_CAP = 500


def _probe_cap() -> int:
    try:
        return max(1, min(int(os.getenv("BACKUP_PROBE_PER_MINUTE", DEFAULT_PROBE_MINUTE_CAP)), MAX_PROBE_MINUTE_CAP))
    except ValueError:
        return DEFAULT_PROBE_MINUTE_CAP


def _batch_size(backlog: int, now: datetime.datetime) -> int:
    if backlog <= 0:
        return 0
    seconds_left = (24 * 60 * 60) - (now.timestamp() % (24 * 60 * 60))
    minutes_left = max(1, math.ceil(seconds_left / PROBE_INTERVAL_SECONDS))
    return max(1, min(_probe_cap(), math.ceil(backlog / minutes_left)))


async def daily_backup_probe_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Probe oldest-due users; transient failures remain due for a later retry."""
    if not BACKUP_BOT_ENABLED:
        return

    now = datetime.datetime.now(datetime.timezone.utc)
    limit = _batch_size(db_count_backup_probe_users(), now)
    if not limit:
        return
    for row in db_list_backup_probe_users(limit=limit):
        user_id = int(row["user_id"])
        try:
            sent = await context.bot.send_message(chat_id=user_id, text="·", disable_notification=True)
            db_mark_backup_probe(user_id)
            await asyncio.sleep(0.2)
            try:
                await context.bot.delete_message(chat_id=user_id, message_id=int(sent.message_id))
            except TelegramError:
                logger.info("Could not delete daily backup probe for user_id=%s", user_id)
        except Forbidden:
            db_mark_backup_probe(user_id, blocked=True)
            logger.info("Backup bot is blocked by user_id=%s", user_id)
        except RetryAfter as exc:
            db_release_backup_probe(user_id)
            await asyncio.sleep(max(0.0, float(exc.retry_after)))
            logger.warning("Telegram requested a retry delay for user_id=%s", user_id)
        except TimedOut:
            db_release_backup_probe(user_id)
            logger.warning("Temporary backup probe failure for user_id=%s; retrying later", user_id)
        except TelegramError:
            db_release_backup_probe(user_id)
            logger.warning("Backup probe failed for user_id=%s; retrying later", user_id, exc_info=True)


async def backup_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.effective_message:
        return
    db_mark_backup_bot_verified(int(user.id))
    primary_username = normalize_bot_username(PRIMARY_BOT_USERNAME)
    resume_token = None
    args = getattr(context, "args", None) or []
    if args and str(args[0]).startswith("verify_"):
        resume_token = str(args[0])[len("verify_") :]
    logger.info("Backup start handled for user_id=%s resume=%s", int(user.id), bool(resume_token))
    keyboard = None
    if primary_username:
        start_arg = f"resume_{resume_token}" if resume_token else "start"
        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton("↩️ العودة إلى البوت الأساسي", url=f"https://t.me/{primary_username}?start={start_arg}")]]
        )
    await update.effective_message.reply_text(
        "✅ تم تفعيل البوت المساعد بنجاح.\n\n"
        "الآن ارجع إلى البوت الأساسي واضغط «تحققت من التفعيل» للمتابعة.",
        reply_markup=keyboard,
    )


def main() -> None:
    if not BACKUP_BOT_TOKEN:
        raise RuntimeError("BACKUP_BOT_TOKEN is not configured")
    init_db()
    app = Application.builder().token(BACKUP_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", backup_start))
    app.job_queue.run_repeating(
        daily_backup_probe_job,
        interval=PROBE_INTERVAL_SECONDS,
        first=15,
        name="daily-backup-probe",
    )
    try:
        app.run_polling(allowed_updates=Update.ALL_TYPES)
    finally:
        close_db()


if __name__ == "__main__":
    main()
