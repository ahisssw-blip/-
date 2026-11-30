"""Primary-bot access gate backed by a separate helper bot."""

import logging
from urllib.parse import urlparse

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, Forbidden, TelegramError
from telegram.ext import ApplicationHandlerStop

from config import (
    ADMIN_IDS,
    BACKUP_BOT_ENABLED,
    BACKUP_BOT_TOKEN,
    BACKUP_BOT_USERNAME,
)
from database import db_create_backup_resume_token, db_is_backup_bot_verified, db_mark_user_blocked

BACKUP_CHECK_CALLBACK = "backup:check"
logger = logging.getLogger(__name__)


def normalize_bot_username(value: str | None) -> str:
    """Normalize locally so an older deployed config.py remains compatible."""
    raw = str(value or "").strip()
    if "://" in raw:
        raw = urlparse(raw).path
    return raw.split("?", 1)[0].split("#", 1)[0].strip("/").lstrip("@")


def backup_bot_link(start_payload: str = "verify") -> str | None:
    username = normalize_bot_username(BACKUP_BOT_USERNAME)
    if not username:
        return None
    return f"https://t.me/{username}?start={start_payload}"


def backup_required_view(link: str | None = None) -> tuple[str, InlineKeyboardMarkup]:
    link = link or backup_bot_link()
    rows = []
    if link:
        rows.append([InlineKeyboardButton("🤖 تفعيل البوت المساعد", url=link)])
    rows.append([InlineKeyboardButton("✅ تحققت من التفعيل", callback_data=BACKUP_CHECK_CALLBACK)])
    text = (
        "🔐 <b>يلزم تفعيل البوت المساعد</b>\n\n"
        "للمتابعة، افتح البوت المساعد واضغط Start، ثم ارجع إلى هنا واضغط «تحققت من التفعيل».\n\n"
        "لن يتم السماح باستخدام البوت الأساسي قبل إتمام هذه الخطوة."
    )
    if not link:
        text += "\n\n⚠️ لم يتم إعداد اسم مستخدم البوت المساعد بعد."
    return text, InlineKeyboardMarkup(rows)


def _resume_payload(update, context) -> dict | None:
    query = getattr(update, "callback_query", None)
    if query and getattr(query, "data", None) and query.data != BACKUP_CHECK_CALLBACK:
        return {"kind": "callback", "data": str(query.data)}
    message = getattr(update, "effective_message", None)
    args = getattr(context, "args", None) or []
    if message and not args:
        text = str(getattr(message, "text", "") or "").strip()
        parts = text.split(maxsplit=1)
        if parts and parts[0].split("@", 1)[0] == "/start" and len(parts) == 2:
            args = [parts[1].strip()]
    if message and args and str(args[0]) not in {"verify", "resume"} and not str(args[0]).startswith("resume_"):
        return {"kind": "start", "arg": str(args[0])}
    return None


async def show_backup_required(update, context) -> None:
    user = getattr(update, "effective_user", None)
    payload = _resume_payload(update, context) if user else None
    link = backup_bot_link()
    if payload:
        token = db_create_backup_resume_token(int(user.id), payload)
        link = backup_bot_link(f"verify_{token}")
        logger.info("Saved backup resume route for user_id=%s kind=%s", int(user.id), payload.get("kind"))
    text, markup = backup_required_view(link)
    query = getattr(update, "callback_query", None)
    message = getattr(update, "effective_message", None)
    try:
        if query and hasattr(query, "edit_message_text"):
            await query.edit_message_text(text, reply_markup=markup, parse_mode="HTML")
        elif message and hasattr(message, "reply_text"):
            await message.reply_text(text, reply_markup=markup, parse_mode="HTML")
        else:
            logger.warning(
                "Cannot show backup verification view: update has no editable message for user_id=%s",
                getattr(user, "id", None),
            )
    except Forbidden:
        if user:
            db_mark_user_blocked(int(user.id))
        logger.info("Skipped backup verification view because user blocked the primary bot")
    except BadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


async def require_backup_verification(update, context) -> bool:
    user = getattr(update, "effective_user", None)
    if not user or int(user.id) in ADMIN_IDS:
        return True
    if not BACKUP_BOT_ENABLED or not backup_bot_link() or not BACKUP_BOT_TOKEN:
        # Safe default: do not lock users until the helper bot username is configured.
        return True
    if db_is_backup_bot_verified(int(user.id)):
        return True
    await show_backup_required(update, context)
    return False


async def handle_backup_callback(update, context) -> bool:
    query = update.callback_query
    if not query or query.data != BACKUP_CHECK_CALLBACK:
        return False
    user = update.effective_user
    if user and db_is_backup_bot_verified(int(user.id)):
        await query.answer("✅ تم التحقق ويمكنك المتابعة.", show_alert=True)
        return True
    await query.answer("لم يتم العثور على تفعيل بعد. اضغط Start في البوت المساعد ثم أعد المحاولة.", show_alert=True)
    await show_backup_required(update, context)
    return True


async def backup_access_gate(update, context) -> None:
    """Run before all handlers and stop every private user action when unverified."""
    user = getattr(update, "effective_user", None)
    chat = getattr(update, "effective_chat", None)
    if not user or int(user.id) in ADMIN_IDS or not chat or chat.type != "private":
        return
    query = getattr(update, "callback_query", None)
    if query and query.data == BACKUP_CHECK_CALLBACK:
        return
    if (
        not BACKUP_BOT_ENABLED
        or not backup_bot_link()
        or not BACKUP_BOT_TOKEN
        or db_is_backup_bot_verified(int(user.id))
    ):
        return
    await show_backup_required(update, context)
    raise ApplicationHandlerStop


async def run_backup_bot(application) -> None:
    """Unused by the primary process; kept as a small testable hook for deployments."""
    try:
        await application.initialize()
        await application.start()
        await application.updater.start_polling()
    except TelegramError:
        raise
