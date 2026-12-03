"""Conservative invitation referrals: Telegram approval is always manual."""

import asyncio
import logging
from html import escape
from telegram import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, TelegramError
from config import ADMIN_IDS
import database as db

logger = logging.getLogger(__name__)


REFERRAL_START_PAYLOAD = "free_referrals"
_invite_creation_lock = asyncio.Lock()


def _admin_referral_card(referral):
    text = (
        "📥 <b>طلب انضمام عبر إحالة</b>\n\n"
        f"رقم الطلب: <code>{int(referral['id'])}</code>\n"
        f"المستخدم: <code>{int(referral['referred_user_id'])}</code>\n"
        f"صاحب الرابط: <code>{int(referral['referrer_user_id'])}</code>\n"
        f"القناة: <code>{int(referral['channel_id'])}</code>\n\n"
        "اختر قرار Telegram؛ سيتم عرض الطلب التالي في هذه الرسالة."
    )
    markup = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ قبول", callback_data=f"ref:approve:{int(referral['id'])}"),
                InlineKeyboardButton("❌ رفض", callback_data=f"ref:reject:{int(referral['id'])}"),
            ],
            [
                InlineKeyboardButton(
                    "🗃 إخفاء الطلب القديم من القائمة",
                    callback_data=f"ref:hide:{int(referral['id'])}",
                )
            ],
        ]
    )
    return text, markup


async def _refresh_admin_referral_queue(bot, admin_id: int):
    stored = db.db_get_referral_admin_queue_message(admin_id)
    if not stored:
        return
    next_items = db.db_list_referrals("join_requested", 1)
    chat_id, message_id = int(stored["chat_id"]), int(stored["message_id"])
    if not next_items:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=message_id)
        except TelegramError:
            logger.info("Referral queue message could not be deleted for admin_id=%s", admin_id)
        db.db_clear_referral_admin_queue_message(admin_id)
        return
    text, markup = _admin_referral_card(next_items[0])
    try:
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            reply_markup=markup,
            parse_mode="HTML",
        )
    except BadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return
        logger.warning("Old referral queue message is unavailable for admin_id=%s", admin_id)
    except TelegramError:
        logger.warning("Could not edit referral queue message for admin_id=%s", admin_id)
    else:
        return
    try:
        replacement = await bot.send_message(
            chat_id=chat_id, text=text, reply_markup=markup, parse_mode="HTML"
        )
        db.db_set_referral_admin_queue_message(admin_id, chat_id, replacement.message_id)
    except TelegramError:
        logger.warning("Could not recreate referral queue message for admin_id=%s", admin_id)


async def _notify_referral_admin(bot, admin_id: int, referral):
    text, markup = _admin_referral_card(referral)
    stored = db.db_get_referral_admin_queue_message(admin_id)
    if stored:
        await _refresh_admin_referral_queue(bot, admin_id)
        return
    try:
        message = await bot.send_message(
            chat_id=admin_id, text=text, reply_markup=markup, parse_mode="HTML"
        )
    except TelegramError:
        logger.warning("Could not notify admin about referral join request")
        return
    db.db_set_referral_admin_queue_message(admin_id, admin_id, message.message_id)


async def _refresh_admin_referral_list_message(query, admin_id: int):
    """Refresh a static admin list after a decision; the dedicated queue is handled separately."""
    message = query.message
    if not message:
        return
    stored = db.db_get_referral_admin_queue_message(admin_id)
    if (
        stored
        and int(stored["message_id"]) == int(message.message_id)
        and int(stored["chat_id"]) == int(message.chat.id)
    ):
        return
    referrals = db.db_list_referrals("join_requested", 25)
    total = db.db_count_pending_referrals()
    text = f"📥 طلبات الانضمام الجديدة ({total})\n\n"
    rows = []
    for referral in referrals:
        referral_id = int(referral["id"])
        text += (
            f"#{referral_id} — المستخدم <code>{int(referral['referred_user_id'])}</code> "
            f"عبر <code>{int(referral['referrer_user_id'])}</code>\n"
        )
        rows.append(
            [
                InlineKeyboardButton("✅ قبول", callback_data=f"ref:approve:{referral_id}"),
                InlineKeyboardButton("❌ رفض", callback_data=f"ref:reject:{referral_id}"),
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    "🗃 إخفاء الطلب القديم من القائمة",
                    callback_data=f"adm_ref_join_hide:{referral_id}",
                )
            ]
        )
    if not referrals:
        text += "لا توجد طلبات معلقة ظاهرة."
    if total:
        rows.append(
            [
                InlineKeyboardButton(
                    "✅ قبول كل الطلبات المعلقة", callback_data="adm_ref_join_bulk_confirm"
                )
            ]
        )
    rows.append([InlineKeyboardButton("🔙 رجوع", callback_data="adm_referrals")])
    try:
        await query.edit_message_text(
            text, reply_markup=InlineKeyboardMarkup(rows), parse_mode="HTML"
        )
    except BadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            logger.warning("Could not refresh admin referral list after a decision")


def _keyboard(
    user_id: int,
    settings: dict,
    invite: str | None = None,
):
    rows = []
    if invite:
        rows.append(
            [InlineKeyboardButton("📋 نسخ رابط الدعوة", copy_text=CopyTextButton(text=invite))]
        )
        share_text = f"🎁 انضم إلى القناة عبر رابط الدعوة الخاص بي:\n{invite}"
        rows.append(
            [
                InlineKeyboardButton(
                    "📤 نسخ بطاقة المشاركة", copy_text=CopyTextButton(text=share_text)
                )
            ]
        )
    elif settings.get("enabled") and settings.get("channel_id"):
        rows.append([InlineKeyboardButton("🔗 إنشاء رابط الدعوة", callback_data="ref:create")])
    rows += [
        [InlineKeyboardButton("🎁 طلب اشتراك مجاني", callback_data="ref:request")],
        [InlineKeyboardButton("📋 تفاصيل إحالاتي", callback_data="ref:details:0")],
        [InlineKeyboardButton("ℹ️ كيف تُحتسب الإحالة؟", callback_data="ref:explain")],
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
        "بعد الوصول للرقم المطلوب، أرسل طلب الاشتراك المجاني. يبدأ التفعيل بعد مراجعة الإدارة والموافقة على الطلب."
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


def _referral_explanation_view():
    settings = db.db_get_referral_settings()
    hours = int(settings.get("count_hours") or 48)
    text = (
        "ℹ️ <b>كيف يعمل الاشتراك المجاني بالدعوات؟</b>\n\n"
        "1. أنشئ رابطك وشاركه بنفسك؛ لا تُحتسب نقطة عند النسخ أو المشاركة.\n"
        "2. يرسل المدعو طلب انضمام إلى القناة.\n"
        "3. توافق الإدارة على الطلب يدويًا؛ لا تُحتسب النقطة بعد الموافقة مباشرة.\n"
        f"4. تبدأ فترة تحقق دورية مدتها {hours} ساعة وفق الإعداد الحالي.\n"
        "5. إذا بقي المدعو عضوًا بعد اكتمال التحقق تُحتسب النقطة.\n"
        "6. تُلغى الإحالة إذا لم يكتمل الانضمام أو غادر المدعو لاحقًا.\n\n"
        "تغيير قناة الدعوات لا يحذف الإحالات أو النقاط القديمة؛ الروابط الجديدة تخص القناة الحالية."
    )
    return text, InlineKeyboardMarkup(
        [[InlineKeyboardButton("🔙 العودة إلى الإحالات", callback_data="ref:refresh")]]
    )


def _referral_details_view(user_id: int, page: int = 0):
    page_size = 8
    total = db.db_count_user_referrals(user_id)
    page_count = max(1, (total + page_size - 1) // page_size)
    page = max(0, min(int(page), page_count - 1))
    referrals = db.db_list_user_referrals(user_id, page_size, page * page_size)
    labels = {
        "join_requested": "طلب انضمام بانتظار قرار الإدارة",
        "approved_pending": "قيد التحقق حتى اكتمال المدة",
        "counted": "محتسبة",
        "revoked": "ملغاة",
        "rejected": "مرفوضة",
    }
    text = (
        "📋 <b>تفاصيل إحالاتي</b>\n\n"
        "لا تُحتسب النقطة عند فتح الرابط أو إرسال الطلب؛ تبدأ بعد موافقة الإدارة، "
        "ثم تُحتسب بعد بقاء العضو في القناة طوال مدة التحقق.\n\n"
    )
    if not referrals:
        text += "لا توجد إحالات مسجلة بعد."
    else:
        for row in referrals:
            text += (
                f"<b>إحالة #{int(row['id'])}</b> — {escape(labels.get(row['status'], row['status']))}\n"
                f"تاريخ الطلب: {escape(str(row['requested_at']))}\n"
                f"آخر حالة: {escape(str(row['counted_at'] or row['revoked_at'] or row['approved_at'] or '—'))}\n\n"
            )
    nav = []
    if page:
        nav.append(InlineKeyboardButton("⬅️ السابق", callback_data=f"ref:details:{page - 1}"))
    if page + 1 < page_count:
        nav.append(InlineKeyboardButton("التالي ➡️", callback_data=f"ref:details:{page + 1}"))
    rows = [nav] if nav else []
    rows.append([InlineKeyboardButton("🔙 الاشتراك المجاني بالدعوات", callback_data="ref:refresh")])
    return text, InlineKeyboardMarkup(rows)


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
        await update.message.reply_text(
            "القيمة غير صالحة أو خارج النطاق المسموح. أعد المحاولة أو اضغط إلغاء."
        )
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
    async with _invite_creation_lock:
        existing = db.db_get_user_invite_link(update.effective_user.id, int(cid))
        if existing:
            await update.callback_query.answer("الرابط موجود لديك بالفعل.")
            await show_referrals(update, context)
            return
        created_link = ""
        try:
            created = await context.bot.create_chat_invite_link(
                chat_id=int(cid), name=f"ref-{update.effective_user.id}", creates_join_request=True
            )
            created_link = getattr(created, "invite_link", "")
            if not created_link:
                raise RuntimeError("Telegram returned no invite link")
            saved = db.db_create_user_invite_link(update.effective_user.id, int(cid), created_link)
            if not saved or str(saved["invite_link"]) != created_link:
                try:
                    await context.bot.revoke_chat_invite_link(
                        chat_id=int(cid), invite_link=created_link
                    )
                except TelegramError:
                    logger.exception("Could not revoke an unlinked duplicate referral invite")
                await update.callback_query.answer("الرابط موجود لديك بالفعل.")
                await show_referrals(update, context)
                return
        except Exception:
            if created_link:
                try:
                    await context.bot.revoke_chat_invite_link(
                        chat_id=int(cid), invite_link=created_link
                    )
                except TelegramError:
                    logger.exception("Could not revoke referral invite after local save failure")
            logger.exception("Referral invite creation failed for channel_id=%s", cid)
            await update.callback_query.answer(
                "تعذر إنشاء الرابط أو حفظه؛ لم يُعرض رابط غير محفوظ.", show_alert=True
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
    for admin_id in ADMIN_IDS:
        await _notify_referral_admin(context.bot, admin_id, referral)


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
    if data == "ref:explain":
        text, markup = _referral_explanation_view()
        await query.answer()
        await query.edit_message_text(text, reply_markup=markup, parse_mode="HTML")
        return True
    if data.startswith("ref:details:"):
        try:
            page = int(data.rsplit(":", 1)[1])
        except ValueError:
            page = 0
        text, markup = _referral_details_view(update.effective_user.id, page)
        await query.answer()
        try:
            await query.edit_message_text(text, reply_markup=markup, parse_mode="HTML")
        except BadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise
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
    if parts[1] == "hide":
        hidden = db.db_hide_pending_referral(
            item_id, update.effective_user.id, "أرشفة يدوية من رسالة طابور الإحالات"
        )
        await query.answer(
            "أُخفي من قائمة الإدارة فقط؛ لم يتغير طلب Telegram."
            if hidden
            else "الطلب حُسم أو أُخفي سابقًا.",
            show_alert=True,
        )
        await _refresh_admin_referral_queue(context.bot, update.effective_user.id)
        await _refresh_admin_referral_list_message(query, update.effective_user.id)
        return True
    if parts[1] in {"approve", "reject"}:
        with db.db_lock:
            row = (
                db.get_db()
                .execute(
                    """SELECT r.* FROM referrals r WHERE r.id=? AND r.status='join_requested'
                       AND NOT EXISTS (
                           SELECT 1 FROM referral_admin_hidden_requests h WHERE h.referral_id=r.id
                       )""",
                    (item_id,),
                )
                .fetchone()
            )
        if not row:
            await query.answer("الطلب عولج سابقًا.", show_alert=True)
            await _refresh_admin_referral_queue(context.bot, update.effective_user.id)
            await _refresh_admin_referral_list_message(query, update.effective_user.id)
            return True
        try:
            decision = parts[1]
            if decision == "approve":
                await context.bot.approve_chat_join_request(
                    chat_id=int(row["channel_id"]), user_id=int(row["referred_user_id"])
                )
                telegram_result = "approved"
            else:
                await context.bot.decline_chat_join_request(
                    chat_id=int(row["channel_id"]), user_id=int(row["referred_user_id"])
                )
                telegram_result = "rejected"
            try:
                changed = (
                    db.db_approve_referral(item_id, update.effective_user.id)
                    if decision == "approve"
                    else db.db_reject_referral(item_id, update.effective_user.id, "رفض الأدمن")
                )
            except Exception:
                db.db_record_referral_conflict(
                    item_id,
                    decision,
                    telegram_result,
                    "error",
                    "تعذر حفظ نتيجة القرار محليًا؛ يلزم إجراء يدوي.",
                    update.effective_user.id,
                )
                logger.exception(
                    "Referral decision persisted only in Telegram: referral_id=%s", item_id
                )
                await query.answer(
                    "تم تنفيذ القرار في Telegram لكن تعذر حفظه محليًا؛ أُضيف للمراجعة.",
                    show_alert=True,
                )
                return True
            await query.answer(
                "تم القرار؛ يجري عرض الطلب التالي." if changed else "حُسم الطلب مسبقًا؛ تم تجاوزه.",
                show_alert=not changed,
            )
            await _refresh_admin_referral_queue(context.bot, update.effective_user.id)
            await _refresh_admin_referral_list_message(query, update.effective_user.id)
        except TelegramError as exc:
            latest = None
            # A competing admin may have completed Telegram's decision just before
            # committing the corresponding SQLite status. Re-read briefly so the
            # stale button is skipped instead of being reported as an ordinary failure.
            for attempt in range(5):
                with db.db_lock:
                    latest = (
                        db.get_db()
                        .execute("SELECT status FROM referrals WHERE id=?", (item_id,))
                        .fetchone()
                    )
                if not latest or latest["status"] != "join_requested":
                    break
                if attempt < 4:
                    await asyncio.sleep(0.1)
            if latest and latest["status"] != "join_requested":
                await query.answer("حُسم الطلب مسبقًا بواسطة مشرف آخر؛ تم تجاوزه.", show_alert=True)
                await _refresh_admin_referral_queue(context.bot, update.effective_user.id)
                await _refresh_admin_referral_list_message(query, update.effective_user.id)
                return True
            error_text = str(exc).lower().replace("_", " ")
            stale_indicators = (
                "request not found",
                "join request not found",
                "request is not pending",
                "not pending",
                "already a participant",
                "already participant",
                "already a member",
            )
            if isinstance(exc, BadRequest) and any(
                marker in error_text for marker in stale_indicators
            ):
                db.db_hide_pending_referral(
                    item_id,
                    update.effective_user.id,
                    f"Telegram أفاد أن الطلب غير معلق: {str(exc)[:300]}",
                )
                await query.answer(
                    "الطلب لم يعد معلقًا في Telegram؛ أُخفي من قائمة الإدارة.",
                    show_alert=True,
                )
                await _refresh_admin_referral_queue(context.bot, update.effective_user.id)
                await _refresh_admin_referral_list_message(query, update.effective_user.id)
                return True
            db.db_record_referral_conflict(
                item_id,
                parts[1],
                "unknown",
                "unchanged",
                "تعذر تأكيد نتيجة Telegram؛ لم تُغيّر قاعدة البيانات.",
                update.effective_user.id,
            )
            logger.warning(
                "Telegram join request decision failed; referral_id=%s decision=%s error_type=%s error=%s",
                item_id,
                parts[1],
                type(exc).__name__,
                str(exc),
            )
            await query.answer(
                "تعذر تأكيد حالة الطلب من Telegram؛ أبقيناه للمراجعة ولم نغيّر قاعدة البيانات.",
                show_alert=True,
            )
            await _refresh_admin_referral_queue(context.bot, update.effective_user.id)
        return True
    if parts[1] in {"subapprove", "subreject"}:
        approved = parts[1] == "subapprove"
        if db.db_decide_free_subscription_request(item_id, update.effective_user.id, approved):
            if approved:
                row = db.db_get_free_subscription_request(item_id)
                try:
                    if not row or row["status"] != "approved":
                        raise RuntimeError("Approved subscription request was not found by id")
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
    cursor_key = "referral_membership_cursor"
    after_id = int(context.application.bot_data.get(cursor_key, 0) or 0)
    counted_rows = db.db_list_active_counted_referrals(500, after_id)
    if not counted_rows:
        after_id = 0
        counted_rows = db.db_list_active_counted_referrals(500, 0)
    for row in counted_rows:
        try:
            member = await context.bot.get_chat_member(
                chat_id=int(row["channel_id"]), user_id=int(row["referred_user_id"])
            )
            is_member = getattr(member, "status", "") in {"member", "administrator", "creator"}
            is_member = is_member or bool(getattr(member, "is_member", False))
            if not is_member:
                db.db_revoke_referral_if_member_left(int(row["id"]))
        except Exception:
            logger.warning("Counted referral membership check failed without changing state")
        finally:
            after_id = int(row["id"])
            context.application.bot_data[cursor_key] = after_id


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
