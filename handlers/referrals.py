"""Conservative invitation referrals: Telegram approval is always manual."""

import logging
from html import escape
from telegram import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, TelegramError
from config import ADMIN_IDS
import database as db

logger = logging.getLogger(__name__)


REFERRAL_START_PAYLOAD = "free_referrals"


def _keyboard(
    user_id: int,
    settings: dict,
    invite: str | None = None,
):
    rows = []
    if invite:
        rows.append([InlineKeyboardButton("📋 نسخ رابط الدعوة", copy_text=CopyTextButton(text=invite))])
    elif settings.get("enabled") and settings.get("channel_id"):
        rows.append([InlineKeyboardButton("🔗 إنشاء رابط الدعوة", callback_data="ref:create")])
    rows += [
        [InlineKeyboardButton("🎁 طلب اشتراك مجاني", callback_data="ref:request")],
        [InlineKeyboardButton("🔄 تحديث", callback_data="ref:refresh")],
    ]
    return InlineKeyboardMarkup(rows)


def referral_view(user_id: int):
    settings = db.db_get_referral_settings()
    stats = db.db_referral_stats(user_id)
    enabled = bool(settings["enabled"] and settings["channel_id"])
    text = "🎁 <b>اشتراك مجاني بالدعوات</b>\n\n"
    if not enabled:
        return text + "النظام غير متاح حاليًا. سيظهر الرابط بعد تفعيله من الإدارة.", _keyboard(
            user_id, settings
        )
    required = int(settings["points_required"])
    text += (
        f"المحتسبة: <b>{stats['counted']}</b>\nقيد التحقق: <b>{stats['pending']}</b>\n"
        f"الملغاة: <b>{stats['revoked']}</b>\nالمطلوب: <b>{required}</b>\n"
        f"المتبقي: <b>{max(0, required - stats['available'])}</b>\n\n"
        "بعد الوصول للرقم المطلوب، اضغط على طلب اشتراك مجاني، ويتم تفعيل الاشتراك بشكل فوري."
    )
    invite = db.db_get_user_invite_link(user_id, int(settings["channel_id"]))
    if invite:
        text = (
            "🎁 <b>اشتراك مجاني بالدعوات</b>\n\n"
            f"🔗 <b>رابط دعوتك:</b>\n<code>{escape(str(invite['invite_link']))}</code>\n\n"
            + text.removeprefix("🎁 <b>اشتراك مجاني بالدعوات</b>\n\n")
        )
    return text, _keyboard(
        user_id,
        settings,
        invite["invite_link"] if invite else None,
    )


async def show_referrals(update, context):
    text, markup = referral_view(update.effective_user.id)
    query = update.callback_query
    if query:
        try:
            await query.edit_message_text(
                text, reply_markup=markup, parse_mode="HTML", disable_web_page_preview=True
            )
        except BadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise
            logger.info("Referral view was already displayed")
    else:
        await update.message.reply_text(
            text, reply_markup=markup, parse_mode="HTML", disable_web_page_preview=True
        )


async def handle_referral_admin_input(update, context, text: str) -> bool:
    action = str(context.user_data.get("admin_action") or "")
    if not action.startswith("referral_setting:"):
        return False
    setting = action.split(":", 1)[1]
    try:
        value = int(str(text).strip())
        bounds = {
            "count_hours": (1, 720),
            "points_required": (1, 100000),
            "free_duration_days": (1, 3650),
        }
        minimum, maximum = bounds[setting]
        if not minimum <= value <= maximum:
            raise ValueError
        db.db_set_referral_settings(**{setting: value}, actor_id=update.effective_user.id)
    except (KeyError, TypeError, ValueError):
        await update.message.reply_text("القيمة غير صالحة أو خارج النطاق المسموح. أعد المحاولة أو اضغط إلغاء.")
        return True
    context.user_data.pop("admin_action", None)
    await update.message.reply_text(
        "✅ تم حفظ إعداد نظام الدعوات.",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🎁 فتح إدارة الدعوات", callback_data="adm_referrals")]]
        ),
    )
    return True


async def create_invite(update, context):
    settings = db.db_get_referral_settings()
    cid = settings.get("channel_id")
    if not settings.get("enabled") or not cid:
        await show_referrals(update, context)
        return
    existing = db.db_get_user_invite_link(update.effective_user.id, int(cid))
    if existing:
        await update.callback_query.answer("الرابط موجود لديك بالفعل.")
        await show_referrals(update, context)
        return
    try:
        created = await context.bot.create_chat_invite_link(
            chat_id=int(cid), name=f"ref-{update.effective_user.id}", creates_join_request=True
        )
        link = getattr(created, "invite_link", "")
        if not link:
            raise RuntimeError("Telegram returned no invite link")
        db.db_create_user_invite_link(update.effective_user.id, int(cid), link)
    except Exception:
        logger.exception("Referral invite creation failed for channel_id=%s", cid)
        await update.callback_query.answer(
            "تعذر إنشاء الرابط من Telegram. لم يتم حفظ أي رابط.", show_alert=True
        )
        return
    await update.callback_query.answer("✅ تم إنشاء رابط الدعوة وحفظه.")
    await show_referrals(update, context)


async def handle_join_request(update, context):
    request = update.chat_join_request
    if not request or not request.invite_link:
        return
    link = getattr(request.invite_link, "invite_link", "")
    if not link:
        return
    channel_id = int(request.chat.id)
    user_id = int(request.from_user.id)
    with db.db_lock:
        row = (
            db.get_db()
            .execute(
                "SELECT referrer_user_id FROM referral_invite_links WHERE invite_link=? AND channel_id=? AND status='active'",
                (link, channel_id),
            )
            .fetchone()
        )
    if not row or int(row["referrer_user_id"]) == user_id:
        return
    inserted, referral = db.db_create_referral_join_request(
        int(row["referrer_user_id"]), user_id, channel_id, link
    )
    if not inserted or not referral:
        return
    text = (
        "📥 <b>طلب انضمام عبر إحالة</b>\n\n"
        f"المستخدم: <code>{user_id}</code>\nصاحب الرابط: <code>{int(row['referrer_user_id'])}</code>\nالقناة: <code>{channel_id}</code>\n\nاختر قبول Telegram أو رفضه:"
    )
    markup = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ قبول", callback_data=f"ref:approve:{referral['id']}"),
                InlineKeyboardButton("❌ رفض", callback_data=f"ref:reject:{referral['id']}"),
            ]
        ]
    )
    for admin_id in ADMIN_IDS:
        try:
            await context.bot.send_message(
                chat_id=admin_id, text=text, reply_markup=markup, parse_mode="HTML"
            )
        except TelegramError:
            logger.warning("Could not notify admin about referral join request")


async def handle_referral_callback(update, context) -> bool:
    query = update.callback_query
    data = str(query.data or "")
    if not data.startswith("ref:"):
        return False
    if data == "ref:view":
        await query.answer(
            "هذا الزر قديم. تواصل مع الإدارة لتزويدك بالصفحة الجديدة الخاصة.",
            show_alert=True,
        )
        return True
    if data == "ref:refresh":
        await query.answer("✅ تم تحديث البيانات.")
        await show_referrals(update, context)
        return True
    if data == "ref:create":
        await create_invite(update, context)
        return True
    if data == "ref:request":
        ok, row, reason = db.db_create_free_subscription_request(update.effective_user.id)
        await query.answer("تم إرسال الطلب للإدارة." if ok else reason, show_alert=True)
        if ok:
            for admin_id in ADMIN_IDS:
                try:
                    await context.bot.send_message(
                        chat_id=admin_id,
                        text=f"🎁 طلب اشتراك مجاني\nالمستخدم: <code>{row['user_id']}</code>\nالنقاط المحجوزة: {row['points_reserved']}\nالمدة: {row['duration_days']} يوم",
                        parse_mode="HTML",
                        reply_markup=InlineKeyboardMarkup(
                            [
                                [
                                    InlineKeyboardButton(
                                        "✅ قبول", callback_data=f"ref:subapprove:{row['id']}"
                                    ),
                                    InlineKeyboardButton(
                                        "❌ رفض", callback_data=f"ref:subreject:{row['id']}"
                                    ),
                                ]
                            ]
                        ),
                    )
                except TelegramError:
                    logger.warning("Could not notify admin about free request")
        return True
    parts = data.split(":")
    if len(parts) != 3 or update.effective_user.id not in ADMIN_IDS:
        await query.answer("غير مصرح أو طلب غير صالح.", show_alert=True)
        return True
    try:
        item_id = int(parts[2])
    except ValueError:
        await query.answer("طلب غير صالح.", show_alert=True)
        return True
    if parts[1] in {"approve", "reject"}:
        with db.db_lock:
            row = (
                db.get_db()
                .execute(
                    "SELECT * FROM referrals WHERE id=? AND status='join_requested'", (item_id,)
                )
                .fetchone()
            )
        if not row:
            await query.answer("الطلب عولج سابقًا.", show_alert=True)
            return True
        try:
            if parts[1] == "approve":
                await context.bot.approve_chat_join_request(
                    chat_id=int(row["channel_id"]), user_id=int(row["referred_user_id"])
                )
                changed = db.db_approve_referral(item_id, update.effective_user.id)
            else:
                await context.bot.decline_chat_join_request(
                    chat_id=int(row["channel_id"]), user_id=int(row["referred_user_id"])
                )
                changed = db.db_reject_referral(item_id, update.effective_user.id, "رفض الأدمن")
            await query.edit_message_text(
                "✅ تم قبول طلب الانضمام، ويبدأ التحقق الدوري."
                if parts[1] == "approve" and changed
                else "❌ تم رفض طلب الانضمام."
                if changed
                else "الطلب عولج سابقًا."
            )
        except TelegramError:
            logger.warning("Telegram join request decision failed; DB state unchanged")
            await query.answer(
                "تعذر تنفيذ القرار في Telegram؛ لم تتغير قاعدة البيانات.", show_alert=True
            )
        return True
    if parts[1] in {"subapprove", "subreject"}:
        approved = parts[1] == "subapprove"
        if db.db_decide_free_subscription_request(item_id, update.effective_user.id, approved):
            if approved:
                row = next(
                    (
                        r
                        for r in db.db_list_free_subscription_requests("approved")
                        if int(r["id"]) == item_id
                    ),
                    None,
                )
                if row:
                    try:
                        db.db_extend_subscription(
                            int(row["user_id"]),
                            update.effective_user.id,
                            int(row["duration_days"]),
                            "اشتراك مجاني بالدعوات",
                        )
                    except Exception:
                        logger.exception("Free subscription grant failed after approved claim")
                        db.db_revert_free_subscription_request(
                            item_id,
                            update.effective_user.id,
                            "تعذر تفعيل الاشتراك بعد الموافقة، أُعيد الطلب للمراجعة.",
                        )
                        await query.answer(
                            "تعذر تفعيل الاشتراك؛ أُعيد الطلب إلى قائمة المعلّقة.",
                            show_alert=True,
                        )
                        return True
            await query.edit_message_text(
                "✅ تمت معالجة طلب الاشتراك." if approved else "❌ تم رفض طلب الاشتراك."
            )
        else:
            await query.answer("الطلب عولج سابقًا أو لم تعد النقاط كافية.", show_alert=True)
        return True
    return True


async def referral_membership_check_job(context):
    for row in db.db_list_due_referrals():
        try:
            member = await context.bot.get_chat_member(
                chat_id=int(row["channel_id"]), user_id=int(row["referred_user_id"])
            )
            await db.db_promote_due_referral(
                int(row["id"]),
                getattr(member, "status", "") in {"member", "administrator", "creator"},
            )
        except Exception:
            logger.warning("Referral membership check failed without changing state")
    for row in db.db_list_active_counted_referrals():
        try:
            member = await context.bot.get_chat_member(
                chat_id=int(row["channel_id"]), user_id=int(row["referred_user_id"])
            )
            if getattr(member, "status", "") not in {"member", "administrator", "creator"}:
                db.db_revoke_referral_if_member_left(int(row["id"]))
        except Exception:
            logger.warning("Counted referral membership check failed without changing state")


async def referral_channel_notification_job(context):
    pending = db.db_list_referral_channel_notifications(50)
    if not pending:
        return
    try:
        bot_user = await context.bot.get_me()
        if not bot_user.username:
            return
        entry_link = f"https://t.me/{bot_user.username}?start={REFERRAL_START_PAYLOAD}"
    except TelegramError:
        logger.warning("Could not build referral channel-change notification link")
        return
    for row in pending:
        text = (
            "📢 <b>تحديث نظام الاشتراك المجاني بالدعوات</b>\n\n"
            "تم تحديث قناة الدعوات من قبل الإدارة.\n\n"
            "تم الحفاظ على جميع نقاطك وإحالاتك السابقة دون تغيير.\n"
            "عند فتح واجهة الاشتراك المجاني سيظهر لك رابط دعوتك الجديد للقناة الحالية.\n\n"
            "لا تحتاج إلى اتخاذ أي إجراء بخصوص الإحالات السابقة."
        )
        try:
            await context.bot.send_message(
                chat_id=int(row["user_id"]),
                text=text,
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("🎁 فتح الاشتراك المجاني بالدعوات", url=entry_link)]]
                ),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        except TelegramError:
            logger.warning(
                "Could not send referral channel-change notification to user_id=%s",
                row["user_id"],
            )
            continue
        db.db_mark_referral_channel_notification_sent(row["change_id"], row["user_id"])
