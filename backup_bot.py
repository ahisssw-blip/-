#!/usr/bin/env python3
"""Minimal helper bot: records /start and sends the user back to the primary bot."""

import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CommandHandler, ContextTypes

from config import BACKUP_BOT_TOKEN, PRIMARY_BOT_USERNAME
from database import close_db, db_mark_backup_bot_verified, init_db

logger = logging.getLogger(__name__)


async def backup_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.effective_message:
        return
    db_mark_backup_bot_verified(int(user.id))
    primary_username = PRIMARY_BOT_USERNAME
    keyboard = None
    if primary_username:
        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton("↩️ العودة إلى البوت الأساسي", url=f"https://t.me/{primary_username}")]]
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
    try:
        app.run_polling(allowed_updates=Update.ALL_TYPES)
    finally:
        close_db()


if __name__ == "__main__":
    main()
