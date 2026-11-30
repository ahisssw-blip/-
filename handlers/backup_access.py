"""Primary-bot access gate backed by a separate helper bot."""

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, TelegramError
from telegram.ext import ApplicationHandlerStop

from config import ADMIN_IDS, BACKUP_BOT_TOKEN, BACKUP_BOT_USERNAME
from database import db_is_backup_bot_verified

BACKUP_CHECK_CALLBACK = "backup:check"


def backup_bot_link() -> str | None:
    username = BACKUP_BOT_USERNAME.strip().lstrip("@")
    if not username:
        return None
    return f"https://t.me/{username}?start=verify"


def backup_required_view() -> tuple[str, InlineKeyboardMarkup]:
    link = backup_bot_link()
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


async def show_backup_required(update, context) -> None:
    text, markup = backup_required_view()
    query = getattr(update, "callback_query", None)
    try:
        if query:
            await query.edit_message_text(text, reply_markup=markup, parse_mode="HTML")
        else:
            await update.effective_message.reply_text(text, reply_markup=markup, parse_mode="HTML")
    except BadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


async def require_backup_verification(update, context) -> bool:
    user = getattr(update, "effective_user", None)
    if not user or int(user.id) in ADMIN_IDS:
        return True
    if not backup_bot_link() or not BACKUP_BOT_TOKEN:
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
    if not backup_bot_link() or not BACKUP_BOT_TOKEN or db_is_backup_bot_verified(int(user.id)):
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
