import time
import logging
import json
import os
import urllib.request
import urllib.error
import base64
import asyncio
import math
from datetime import datetime, timedelta
import pytz
from telegram import (
    Update, InlineKeyboardMarkup, InlineKeyboardButton, 
    BotCommand, BotCommandScopeDefault, BotCommandScopeAllPrivateChats, 
    BotCommandScopeAllGroupChats, BotCommandScopeChat, ReplyKeyboardRemove,
    ChatMember, ChatMemberUpdated
)
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, PollAnswerHandler, 
    MessageHandler, ChatMemberHandler, filters, ContextTypes, ConversationHandler
)
from psycopg2.extras import RealDictCursor
from app.config import (
    BOT_TOKEN, PRIMARY_ADMIN_ID, DAILY_QUESTION_LIMIT, PLAN_TIERS,
    RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET, RENDER_EXTERNAL_URL
)
from app.database import (
    init_db, get_maintenance_until, get_user_profile, 
    get_all_users, get_today_attempts, save_student_feedback, get_all_student_feedbacks,
    get_student_feedbacks_count, get_paginated_student_feedbacks, record_blocked_user,
    get_total_registered_users_count, record_quiz_like, get_total_platform_likes,
    clear_paused_quiz_state, get_saved_questions, log_user_activity_time,
    check_and_update_inactivity, refresh_user_activity_epoch, get_db, release_db,
    get_seen_question_ids, admin_update_user_name, get_ist_date_str,
    schedule_announcement, update_announcement_content, update_announcement_time,
    get_broadcast_deliveries, record_broadcast_delivery, create_instant_broadcast_record,
    get_active_flash_sale, get_cached_flash_sale, activate_user_subscription_sync,
    calculate_discounted_price, get_total_quizzes_attempted_count
)
from app.onboarding import get_onboarding_handler, start_onboarding

from app.quiz_engine import (
    launch_quiz_setup, handle_poll_answer,
    pause_quiz_command, resume_quiz_command, stop_quiz_command, save_question_callback,
    quiz_extended_router, launch_booster_menu, ACTIVE_MENTAL_BOOSTERS
)

from app.stats import (
    get_overall_leaderboard, calculate_user_percentile, 
    calculate_user_rank, get_user_performance_summary
)
from app.admin import (
    admin_portal_command, admin_callback_handler, get_admin_nav_buttons,
    admin_view_user_payments_callback, admin_grant_plan_menu_callback, admin_execute_grant_callback,
    get_stored_admin_password, update_admin_password_db, ADMIN_AUTH_SESSIONS,
    fast_concurrent_broadcast, clear_admin_user_data_states, DISCOUNT_OPTIONS
)
from app.admin_query_engine import parse_and_execute_admin_query, generate_admin_intelligence_pdf
from app.pdf_generator import generate_student_pdf_report, generate_single_quiz_attempt_pdf
from app.pyq_fetcher import fetch_pyqs_for_quiz
from app.typing_engine import get_or_create_daily_materials, get_available_dates
from app.scorekeeper import scorekeeper_command, register_scorekeeper_handlers

logger = logging.getLogger(__name__)

PROFANE_WORDS = [
    "bad", "worst", "useless", "trash", "fake", "hate", "terrible", "waste", "horrible", "fraud", 
    "stupid", "scam", "idiot", "nonsense", "harsh", "abuse", "gali", "chutiya", "madarchod", 
    "bhenchod", "saala", "kutta", "harami", "bakwas", "cheater", "chor", "fuck", "shit", "bitch", 
    "asshole", "bastard", "crap", "bloody", "dick", "pussy"
]

PROFILE_CACHE = {}
CACHE_TTL = 60  # Increased to 60s to prevent rapid repeat database queries
FEEDBACKS_PER_PAGE = 5

ANNC_CONTENT, ANNC_DATETIME = range(104, 106)


async def typing_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Entry point for /typing command with Today's shortcut, language selection, and 15-day archive."""
    today_str = datetime.now(pytz.timezone("Asia/Kolkata")).strftime("%Y-%m-%d")

    keyboard = [
        [InlineKeyboardButton("⚡ Download Today's Paragraphs (Fresh Sets)", callback_data=f"tmenu_setdate_{today_str}")],
        [InlineKeyboardButton("🇬🇧 English (Times New Roman 12pt)", callback_data="tmenu_lang_english")],
        [InlineKeyboardButton("🇮🇳 हिन्दी (Mangal Inscript 12pt)", callback_data="tmenu_lang_hindi")],
        [InlineKeyboardButton("📅 Browse Previous Days Archive (15 Days)", callback_data="tmenu_date_picker")],
        [InlineKeyboardButton("ℹ️ Typing Exam Guidelines", callback_data="tmenu_guidelines")]
    ]
    msg = (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🏛 **LEARN WITH HIM TYPING BOOK** 🏛\n"
        "**Type Daily! Type Smartly! Daily Free Relevant Typing Material!**\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📅 **Today's Date:** `{today_str}`\n"
        "Official 10-Minute Assessment Sheets (~600 Words / 60 WPM Pace):\n\n"
        "▪ **English:** Times New Roman, 12pt, 1.5 Spacing, Exam Tab Indent\n"
        "▪ **Hindi:** Mangal (Inscript), 12pt, 1.5 Spacing, Exam Tab Indent\n"
        "▪ Deliverables: **PDF** (Print Ready) & **DOCX** (Editable Copy)\n"
        "▪ Fresh Sets Refreshed Every Midnight (00:00 IST)\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Choose an option to proceed:"
    )
    if update.callback_query:
        await update.callback_query.answer()
        try:
            await update.callback_query.edit_message_text(msg, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
        except Exception:
            await update.callback_query.message.reply_text(msg, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
    else:
        await update.message.reply_text(msg, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")


async def typing_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    await query.answer()

    today_str = datetime.now(pytz.timezone("Asia/Kolkata")).strftime("%Y-%m-%d")

    # Helper to send or edit response safely (documents cannot be edit_message_text'd)
    async def safe_reply(text: str, reply_markup=None):
        try:
            await query.edit_message_text(text, reply_markup=reply_markup, parse_mode="Markdown")
        except Exception:
            await query.message.reply_text(text, reply_markup=reply_markup, parse_mode="Markdown")

    # 1. 15-Day History Date Selector
    if data == "tmenu_date_picker":
        dates = get_available_dates(15)
        keyboard = []
        row = []
        for idx, d_str in enumerate(dates):
            label = f"📅 Today ({d_str})" if idx == 0 else f"🗓 {d_str}"
            row.append(InlineKeyboardButton(label, callback_data=f"tmenu_setdate_{d_str}"))
            if len(row) == 2:
                keyboard.append(row)
                row = []
        if row:
            keyboard.append(row)
        keyboard.append([InlineKeyboardButton("🔙 Back to Main Typing Menu", callback_data="cmd_typing_menu")])

        await safe_reply(
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "📅 **15-DAY TYPING MATERIAL ARCHIVE**\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "Select any date below to access its official 5 examination sets:",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        return

    # 2. Date Selected
    elif data.startswith("tmenu_setdate_"):
        target_date = data.replace("tmenu_setdate_", "")
        context.user_data["typing_target_date"] = target_date

        keyboard = [
            [InlineKeyboardButton("🇬🇧 English Sets", callback_data=f"tmenu_lang_english_{target_date}")],
            [InlineKeyboardButton("🇮🇳 हिन्दी Sets", callback_data=f"tmenu_lang_hindi_{target_date}")],
            [InlineKeyboardButton("📅 Pick Another Date", callback_data="tmenu_date_picker")],
            [InlineKeyboardButton("🔙 Main Menu", callback_data="cmd_typing_menu")]
        ]
        is_today_badge = " (Today's Fresh Sets)" if target_date == today_str else ""
        await safe_reply(
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📅 **SELECTED DATE:** `{target_date}`{is_today_badge}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Choose your exam language for this date:",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        return

    # 3. Language Selected -> Show 5 Sets
    elif data.startswith("tmenu_lang_"):
        parts = data.replace("tmenu_lang_", "").split("_")
        lang = parts[0]

        # Use target_date from callback if present, or fallback to user_data / today
        if len(parts) > 1:
            target_date = parts[1]
        else:
            target_date = context.user_data.get("typing_target_date") or today_str

        context.user_data["selected_typing_lang"] = lang
        context.user_data["typing_target_date"] = target_date

        keyboard = [
            [InlineKeyboardButton("📄 Set 01 (600 Words • Tab Indented)", callback_data=f"tget_{lang}_1_{target_date}")],
            [InlineKeyboardButton("📄 Set 02 (600 Words • Tab Indented)", callback_data=f"tget_{lang}_2_{target_date}")],
            [InlineKeyboardButton("📄 Set 03 (600 Words • Tab Indented)", callback_data=f"tget_{lang}_3_{target_date}")],
            [InlineKeyboardButton("📄 Set 04 (600 Words • Tab Indented)", callback_data=f"tget_{lang}_4_{target_date}")],
            [InlineKeyboardButton("📄 Set 05 (600 Words • Tab Indented)", callback_data=f"tget_{lang}_5_{target_date}")],
            [InlineKeyboardButton("⚡ Switch to Today's Date", callback_data=f"tmenu_setdate_{today_str}")],
            [InlineKeyboardButton("📅 Browse Other Dates", callback_data="tmenu_date_picker")],
            [InlineKeyboardButton("🔙 Back to Main Menu", callback_data="cmd_typing_menu")]
        ]
        font_note = "Times New Roman (12pt)" if lang == "english" else "Mangal Inscript (12pt)"
        await safe_reply(
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📋 **{lang.upper()} TYPING MATERIAL — {target_date}**\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"• Standard Font: `{font_note}`\n"
            f"• Structure: `4 Tab-Indented Paragraphs (~600 Words)`\n"
            f"• Standard Benchmark: `10 Mins / 60 WPM Target`\n\n"
            f"Select a set to download both PDF and Word (.docx) formats:",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        return

    # 4. Deliver PDF & Word Files with Clear Dated Filenames
    elif data.startswith("tget_"):
        parts = data.split("_")
        lang = parts[1]
        set_num = int(parts[2])
        target_date = parts[3]

        wait_msg = await query.message.reply_text(f"⏳ **Building official print-ready PDF and Word documents for {target_date} (Set #{set_num:02d})...**", parse_mode="Markdown")

        try:
            bundle = get_or_create_daily_materials(lang, set_num, target_date)
            
            pdf_display_name = f"Typing_{bundle['language']}_{target_date}_Set_{set_num:02d}.pdf"
            docx_display_name = f"Typing_{bundle['language']}_{target_date}_Set_{set_num:02d}.docx"

            caption_text = (
                f"🏛 **OFFICIAL TYPING TEST MATERIAL — SET {set_num:02d}**\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"▪ **Language:** {bundle['language']}\n"
                f"▪ **Date:** `{target_date}`\n"
                f"▪ **Word Count:** `{bundle['word_count']} Words` (4 Exam Tab-Indented Paras)\n"
                f"▪ **Font:** {'Times New Roman (12pt)' if lang == 'english' else 'Mangal Inscript (12pt)'}\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🖨 **Instructions:** Take a printout of the PDF for paper-to-screen practice, or open the DOCX file for terminal copy-testing."
            )

            nav_buttons = InlineKeyboardMarkup([
                [InlineKeyboardButton("⚡ Today's Paragraphs", callback_data=f"tmenu_setdate_{today_str}")],
                [InlineKeyboardButton("📋 View Other Sets", callback_data=f"tmenu_lang_{lang}_{target_date}")],
                [InlineKeyboardButton("📅 Browse Archive", callback_data="tmenu_date_picker")],
                [InlineKeyboardButton("🚀 Launch Quiz", callback_data="cmd_quiz")]
            ])

            # Send Word Document (.docx)
            with open(bundle["docx_path"], "rb") as f_docx:
                await context.bot.send_document(
                    chat_id=query.message.chat_id,
                    document=f_docx,
                    filename=docx_display_name,
                    caption=f"📝 **Editable Word Document (.docx)**\n📁 `{docx_display_name}`",
                    parse_mode="Markdown"
                )

            # Send Print-Ready PDF with interactive controls
            with open(bundle["pdf_path"], "rb") as f_pdf:
                await context.bot.send_document(
                    chat_id=query.message.chat_id,
                    document=f_pdf,
                    filename=pdf_display_name,
                    caption=caption_text,
                    reply_markup=nav_buttons,
                    parse_mode="Markdown"
                )

            try:
                await wait_msg.delete()
            except Exception:
                pass

        except Exception as e:
            logger.error(f"[TYPING DELIVERY ERROR] {e}")
            await wait_msg.edit_text(f"❌ Failed to generate typing sheet: {e}")
        return

    elif data == "tmenu_guidelines":
        guidelines_text = (
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "📖 **CAPF HCM & SSC PAPER-TO-SCREEN TYPING RULES**\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "▪ **English Qualifying Benchmark:** 35 WPM (10,500 KDPH).\n"
            "▪ **Hindi Qualifying Benchmark:** 30 WPM (9,000 KDPH) on Mangal Inscript.\n"
            "▪ **Exam Structure:** 4 distinct paragraphs with tab indents.\n"
            "▪ **Paper-to-Screen:** Physical sheet placed beside the keyboard; typing without looking at the monitor.\n"
            "▪ **Preparation Standard:** These 600-word daily sets build high endurance so you can comfortably qualify under exam hall pressure.\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
        )
        btn = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back to Typing Hub", callback_data="cmd_typing_menu")]])
        await safe_reply(guidelines_text, reply_markup=btn)
        return

    elif data == "cmd_typing_menu":
        await typing_command(update, context)
        return


def build_user_keypad_markup() -> InlineKeyboardMarkup:
    keyboard = [
        [
            InlineKeyboardButton("1", callback_data="userkp_digit_1"),
            InlineKeyboardButton("2", callback_data="userkp_digit_2"),
            InlineKeyboardButton("3", callback_data="userkp_digit_3")
        ],
        [
            InlineKeyboardButton("4", callback_data="userkp_digit_4"),
            InlineKeyboardButton("5", callback_data="userkp_digit_5"),
            InlineKeyboardButton("6", callback_data="userkp_digit_6")
        ],
        [
            InlineKeyboardButton("7", callback_data="userkp_digit_7"),
            InlineKeyboardButton("8", callback_data="userkp_digit_8"),
            InlineKeyboardButton("9", callback_data="userkp_digit_9")
        ],
        [
            InlineKeyboardButton("⌫ Clear", callback_data="userkp_clear"),
            InlineKeyboardButton("0", callback_data="userkp_digit_0"),
            InlineKeyboardButton("🔓 Unlock", callback_data="userkp_submit")
        ],
        [
            InlineKeyboardButton("🔑 Forgot PIN / Security Recovery", callback_data="login_forgot_pin")
        ]
    ]
    return InlineKeyboardMarkup(keyboard)


def log_command_usage(user_id: int, command_name: str):
    conn = None
    try:
        ist = pytz.timezone("Asia/Kolkata")
        now_str = datetime.now(ist).strftime("%Y-%m-%d %I:%M %p IST")
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO command_analytics (user_id, command_name, executed_at) VALUES (%s, %s, %s)",
            (user_id, command_name, now_str)
        )
        conn.commit()
        cursor.close()
        release_db(conn)
    except Exception:
        if conn:
            release_db(conn)


def log_pdf_generation_event(user_id: int, pdf_type: str):
    conn = None
    try:
        ist = pytz.timezone("Asia/Kolkata")
        now_str = datetime.now(ist).strftime("%Y-%m-%d %I:%M %p IST")
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO pdf_generation_logs (user_id, pdf_type, generated_at) 
            VALUES (%s, %s, %s)
            """,
            (user_id, pdf_type, now_str)
        )
        conn.commit()
        cursor.close()
        release_db(conn)
    except Exception:
        if conn:
            release_db(conn)


def get_cached_profile(user_id: int):
    now = time.time()
    if user_id in PROFILE_CACHE:
        prof, timestamp = PROFILE_CACHE[user_id]
        if now - timestamp < CACHE_TTL:
            return prof
    return None


def set_cached_profile(user_id: int, profile: dict):
    PROFILE_CACHE[user_id] = (profile, time.time())


async def fetch_user_profile_fast(user_id: int):
    cached = get_cached_profile(user_id)
    if cached is not None:
        return cached
    prof = await asyncio.to_thread(get_user_profile, user_id)
    if prof:
        set_cached_profile(user_id, prof)
    return prof


def get_user_active_plans_history(user_id: int):
    conn = None
    try:
        conn = get_db()
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        cursor.execute(
            "SELECT DISTINCT ON (payment_id) * FROM payment_transactions WHERE user_id = %s ORDER BY payment_id, id DESC",
            (user_id,)
        )
        rows = cursor.fetchall()
        cursor.close()
        release_db(conn)
        return [dict(r) for r in rows] if rows else []
    except Exception:
        if conn:
            release_db(conn)
        return []


def generate_razorpay_link_sync(user_id: int, plan_key: str) -> str:
    plan = PLAN_TIERS.get(plan_key)
    if not plan or plan["price"] == 0:
        return None

    key_id = (os.getenv("RAZORPAY_KEY_ID") or RAZORPAY_KEY_ID or "").strip()
    key_secret = (os.getenv("RAZORPAY_KEY_SECRET") or RAZORPAY_KEY_SECRET or "").strip()

    if not key_id or not key_secret:
        logging.error("[PAYMENT ERROR] Razorpay API keys missing.")
        return None

    active_sale = get_cached_flash_sale()
    final_price = calculate_discounted_price(plan["price"], active_sale["discount_percent"]) if active_sale else plan["price"]

    url = "https://api.razorpay.com/v1/payment_links"
    auth_str = f"{key_id}:{key_secret}"
    encoded_auth = base64.b64encode(auth_str.encode("ascii")).decode("ascii")

    profile = get_user_profile(user_id) or {}
    raw_phone = str(profile.get("phone_number") or "9123456789")
    
    clean_phone = "".join(filter(str.isdigit, raw_phone))
    if len(clean_phone) > 10:
        clean_phone = clean_phone[-10:]
    elif len(clean_phone) < 10:
        clean_phone = "9123456789"

    customer_name = str(profile.get("full_name") or "Student").strip()
    if not customer_name:
        customer_name = "Student"
    customer_name = customer_name[:50]

    base_render_url = (os.getenv("RENDER_EXTERNAL_URL") or RENDER_EXTERNAL_URL or "https://learnwithhimquiz.onrender.com").rstrip("/")
    callback_uri = f"{base_render_url}/razorpay-webhook?user_id={user_id}&plan_key={plan_key}&final_price={final_price}"

    desc = f"Subscription - {plan_key}"
    if active_sale:
        desc += f" ({int(float(active_sale['discount_percent']))}% OFF - {active_sale['sale_name']})"

    payload = {
        "amount": max(100, int(final_price * 100)),
        "currency": "INR",
        "accept_partial": False,
        "description": desc[:255],
        "customer": {
            "name": customer_name,
            "contact": f"+91{clean_phone}",
            "email": f"user{user_id}@gmail.com"
        },
        "notes": {
            "user_id": str(user_id),
            "plan_key": str(plan_key),
            "original_price": str(plan["price"]),
            "amount_paid": str(final_price),
            "sale_applied": str(active_sale.get("sale_name") or "NONE") if active_sale else "NONE"
        },
        "callback_url": callback_uri,
        "callback_method": "get"
    }

    req_data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=req_data, method="POST")
    req.add_header("Authorization", f"Basic {encoded_auth}")
    req.add_header("Content-Type", "application/json")

    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            res_body = response.read().decode("utf-8")
            res_json = json.loads(res_body)
            if response.status in (200, 201) and "short_url" in res_json:
                return res_json["short_url"]
            else:
                logging.error(f"[RAZORPAY FAIL] Status: {response.status}, Body: {res_body}")
                return None
    except urllib.error.HTTPError as http_err:
        err_body = http_err.read().decode("utf-8", errors="ignore")
        logging.error(f"[RAZORPAY HTTP ERROR] Status: {http_err.code}, Body: {err_body}")
        return None
    except Exception as e:
        logging.error(f"[RAZORPAY EXCEPTION] {e}")
        return None


async def send_registration_prompt(update: Update):
    msg = (
        "⚠️ **REGISTRATION REQUIRED!** ⚠️\n\n"
        "To start using the Quiz Book, please tap the registration button below to complete student setup:"
    )
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📝 Click Here for Registration", callback_data="trigger_start")]
    ])
    if update.callback_query:
        await update.callback_query.answer("⚠️ Registration Required!", show_alert=True)
        await update.callback_query.message.reply_text(msg, reply_markup=keyboard, parse_mode="Markdown")
    elif update.message:
        await update.message.reply_text(msg, reply_markup=keyboard, parse_mode="Markdown")


async def check_user_registration(update: Update) -> bool:
    user = update.effective_user
    if not user:
        return False
    profile = await fetch_user_profile_fast(user.id)
    if not profile or not profile.get("is_verified"):
        await send_registration_prompt(update)
        return False

    if profile.get("is_banned") == 1:
        ban_msg = "🛑 **ACCOUNT BANNED!**\n\nYour account has been suspended by the administrator. Access to quizzes and services is restricted."
        if update.callback_query:
            await update.callback_query.answer("🛑 Account Banned!", show_alert=True)
            await update.callback_query.message.reply_text(ban_msg, parse_mode="Markdown")
        elif update.message:
            await update.message.reply_text(ban_msg, parse_mode="Markdown")
        return False

    return True


# In-memory dictionary to track activity without continuous DB updates
LOCAL_ACTIVITY_TRACKER = {}

async def inactivity_guard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    if not user:
        return True

    user_id = user.id
    if user_id == PRIMARY_ADMIN_ID:
        return True

    now_ts = int(time.time())
    last_seen = LOCAL_ACTIVITY_TRACKER.get(user_id, 0)
    diff_sec = now_ts - last_seen

    # Track in local RAM — 0 network egress to Neon
    LOCAL_ACTIVITY_TRACKER[user_id] = now_ts

    # Only ping the database if locally idle for 5+ minutes
    if diff_sec >= 300:
        is_locked, db_diff = await asyncio.to_thread(check_and_update_inactivity, user_id)
        if is_locked:
            context.user_data["is_account_locked"] = True
            context.user_data["user_keypad_pin"] = ""
            msg = (
                f"🔒 **ACCOUNT LOCKED DUE TO INACTIVITY** 🔒\n"
                f"• • • ✧ • • •\n"
                f"You were inactive for `{db_diff // 60} mins`.\n\n"
                f"🔑 **PIN Status:** `[ _ _ _ _ ]`\n"
                f"👉 *Tap the visual keypad below to enter your secret 4-digit PIN:*"
            )
            markup = build_user_keypad_markup()
            if update.callback_query:
                await update.callback_query.answer("🔒 Account Locked!", show_alert=True)
                try:
                    await update.callback_query.edit_message_text(msg, reply_markup=markup, parse_mode="Markdown")
                except Exception:
                    await update.callback_query.message.reply_text(msg, reply_markup=markup, parse_mode="Markdown")
            elif update.message:
                await update.message.reply_text(msg, reply_markup=markup, parse_mode="Markdown")
            return False
            
    return True


async def maintenance_guard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not await inactivity_guard(update, context):
        return False

    user = update.effective_user
    if user and user.id == PRIMARY_ADMIN_ID:
        return True

    m_until = await asyncio.to_thread(get_maintenance_until)
    if int(time.time()) < m_until:
        remaining_sec = m_until - int(time.time())
        mins_left = max(1, (remaining_sec + 59) // 60)
        msg = f"🛠 **ADMIN HAS PAUSED THE SERVICE CURRENTLY** 🛠\n\n⏰ Service will resume in approx `{mins_left} mins`. Please try again later!"
        
        if update.callback_query:
            await update.callback_query.answer(f"🛠 Service Paused! Resuming in ~{mins_left} mins.", show_alert=True)
        elif update.message:
            await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=ReplyKeyboardRemove())
        return False
    return True


async def safe_send_admin_intelligence(bot, chat_id: int, text: str, reply_markup=None):
    if len(text) > 3800:
        text = text[:3750] + "\n\n*(List truncated for Telegram. Full dataset available in PDF export)*"
    
    try:
        await bot.send_message(chat_id=chat_id, text=text, reply_markup=reply_markup, parse_mode="Markdown")
    except Exception as md_err:
        logging.warning(f"[MARKDOWN PARSE ERROR] Falling back to plain text delivery: {md_err}")
        clean_text = text.replace("**", "").replace("`", "").replace("*", "").replace("• • • ✧ • • •", "------------------------------")
        try:
            await bot.send_message(chat_id=chat_id, text=clean_text, reply_markup=reply_markup)
        except Exception as fallback_err:
            logging.error(f"[FATAL SEND ERROR] {fallback_err}")


async def direct_admin_ask_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id != PRIMARY_ADMIN_ID:
        return

    raw_query = " ".join(context.args) if context.args else ""
    if not raw_query:
        await update.message.reply_text(
            "✍️ **ASK ADMIN INTELLIGENCE ENGINE**\n"
            "• • • ✧ • • •\n"
            "Usage: `/ask <your query>`\n\n"
            "Examples:\n"
            "• `/ask give all blocked users today list`\n"
            "• `/ask give total paid users in last 6 hours`\n"
            "• `/ask show student profile`\n"
            "• `/ask admin password?`\n"
            "• `/ask total registered users list`\n"
            "• `/ask summary of demo & paid users`\n"
            "• `/ask total quizzes attempted on bot`\n"
            "• `/ask today's new users list`",
            parse_mode="Markdown"
        )
        return

    status_msg = await update.message.reply_text("🔍 *Searching Database & Crunching Intelligence...*", parse_mode="Markdown")
    
    try:
        res = await asyncio.to_thread(parse_and_execute_admin_query, raw_query)
        context.user_data["last_ai_query_result"] = res

        nav = [
            [InlineKeyboardButton("📥 Download Complete Report as PDF", callback_data="admin_ai_download_last_pdf")],
            [InlineKeyboardButton("🔄 Ask Another Query", callback_data="admin_ai_assistant_menu")],
            [InlineKeyboardButton("👑 Master Admin Portal (/him)", callback_data="admin_home")]
        ]
        
        try:
            await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=status_msg.message_id)
        except Exception:
            pass

        await safe_send_admin_intelligence(context.bot, update.effective_chat.id, res["summary_markdown"], reply_markup=InlineKeyboardMarkup(nav))
    except Exception as e:
        await update.message.reply_text(f"⚠️ Error processing query: {e}")


async def strict_quiz_command_guard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return

    if not await check_user_registration(update):
        return

    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/quiz"))
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))
    
    profile = await fetch_user_profile_fast(user.id)

    attempted_today = await asyncio.to_thread(get_today_attempts, user.id)
    today_str = get_ist_date_str()

    paid_bal = int(profile.get("paid_question_balance") or 0)
    base_limit = max(DAILY_QUESTION_LIMIT, paid_bal)
    permanent_bonus = int(profile.get("bonus_quota") or 0)

    temp_bonus = 0
    if profile.get("gift_granted_date") == today_str:
        temp_bonus = int(profile.get("temporary_bonus_quota") or 0)

    allowed_limit = 10000 if user.id == PRIMARY_ADMIN_ID else (base_limit + permanent_bonus + temp_bonus)
    if attempted_today >= allowed_limit:
        limit_msg = (
            f"🛑 **Daily Limit Exhausted!** 🛑\n\n"
            f"You have reached your daily limit of `{allowed_limit}` questions for today (00:00 to 23:59).\n\n"
            f"💡 **Upgrade Limit:** Unlock higher daily questions via **💳 VIP Payment Plans**!"
        )
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("💳 View VIP Payment Plans", callback_data="cmd_plans")],
            [InlineKeyboardButton("🤝 Invite Friends (+10 Limit)", callback_data="cmd_referral")]
        ])
        await update.message.reply_text(limit_msg, reply_markup=keyboard, parse_mode="Markdown")
        return

    await launch_quiz_setup(update, context)


async def askadmin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return
    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/askadmin"))

    context.user_data["awaiting_user_query"] = True
    msg = (
        "💬 **DIRECT COMMUNICATION WITH HIMANSHU SIR** 💬\n"
        "• • • ✧ • • •\n"
        "Please send your question or query below:\n\n"
        "🎙️ **Record & Send a Voice Note**\n"
        "📝 **Text Message / Photo / Video / Audio / PDF**\n\n"
        "🔒 Your query will be delivered directly to Himanshu Sir."
    )
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.message.reply_text(msg, parse_mode="Markdown")
    else:
        await update.message.reply_text(msg, parse_mode="Markdown")


async def admininfo_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return
    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/admininfo"))

    total_users = await asyncio.to_thread(get_total_registered_users_count)
    total_likes = await asyncio.to_thread(get_total_platform_likes)
    total_quizzes = await asyncio.to_thread(get_total_quizzes_attempted_count)

    msg = (
        "👋 **Welcome to Quiz with HiM!** ❤️\n"
        "• • • ✧ • • •\n"
        "🎯 **Created by Himanshu Sir** (AIR #65 | 96.7/100 Marks in BSF HCM, Cleared SSC CGL 3x, CHSL 3x, CPO 3x, DP HCM).\n\n"
        "💡 Designed for fast, exam-relevant daily practice and instant performance tracking.\n\n"
        f"🌟 **PLATFORM STATISTICS:**\n"
        f"• 📚 **All-Time Quizzes Attempted:** `{total_quizzes}`\n"
        f"• 👥 **Registered Scholars:** `{total_users}`\n"
        f"• ❤️ **Community Likes:** `{total_likes}`\n\n"
        "📲 **Official Links:**\n"
        "• Telegram: https://t.me/learnwithhim\n"
        "• YouTube: https://youtube.com/@learnwithhim\n"
        "• Instagram: https://instagram.com/learnwithhimm\n"
        "• • • ✧ • • •"
    )

    buttons = InlineKeyboardMarkup([
        [InlineKeyboardButton("💬 Message Admin (/askadmin)", callback_data="cmd_askadmin")],
        [InlineKeyboardButton("🚀 Launch Quiz", callback_data="cmd_quiz"), InlineKeyboardButton("💳 VIP Plans", callback_data="cmd_plans")]
    ])

    await send_response(update, msg, reply_markup=buttons)


async def send_response(update: Update, text: str, reply_markup=None):
    if update.callback_query:
        await update.callback_query.answer()
        try:
            await update.callback_query.edit_message_text(text, reply_markup=reply_markup, parse_mode="Markdown")
        except Exception:
            await update.callback_query.message.reply_text(text, reply_markup=reply_markup, parse_mode="Markdown")
    elif update.message:
        markup = reply_markup if reply_markup else ReplyKeyboardRemove()
        await update.message.reply_text(text, reply_markup=markup, parse_mode="Markdown")


async def myplan_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return

    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/myplan"))
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))
    
    profile = await fetch_user_profile_fast(user.id)

    today_used = await asyncio.to_thread(get_today_attempts, user.id)
    today_str = get_ist_date_str()

    paid_bal = int(profile.get("paid_question_balance") or 0)
    base_limit = max(DAILY_QUESTION_LIMIT, paid_bal)
    permanent_bonus = int(profile.get("bonus_quota") or 0)

    temp_bonus = 0
    if profile.get("gift_granted_date") == today_str:
        temp_bonus = int(profile.get("temporary_bonus_quota") or 0)

    allowed_limit = 10000 if user.id == PRIMARY_ADMIN_ID else (base_limit + permanent_bonus + temp_bonus)
    remaining = max(0, allowed_limit - today_used)
    total_users = await asyncio.to_thread(get_total_registered_users_count)
    total_likes = await asyncio.to_thread(get_total_platform_likes)

    active_plan_name = "🎁 FREE DEMO PLAN"
    if paid_bal > 0:
        active_plan_name = f"💳 VIP PLAN ({paid_bal} Qs/Day)"

    expiry = profile.get("vip_pass_expiry") or "N/A"

    history_plans = await asyncio.to_thread(get_user_active_plans_history, user.id)
    ist_tz = pytz.timezone("Asia/Kolkata")
    now_ist_dt = datetime.now(ist_tz)
    active_packs = []
    expired_packs_count = 0

    for hp in history_plans:
        p_exp = hp.get('expiry_at')
        if not p_exp or p_exp == 'Active':
            created_str = hp.get('created_at', '')
            try:
                c_dt = datetime.strptime(created_str, "%d %b %Y, %I:%M %p IST")
                v_days = hp.get('validity_days', 7)
                calc_exp = c_dt + timedelta(days=v_days)
                p_exp = calc_exp.strftime("%Y-%m-%d %H:%M:%S IST")
            except Exception:
                p_exp = expiry

        is_pack_active = False
        if p_exp and p_exp != "N/A":
            try:
                p_exp_dt = datetime.strptime(str(p_exp).replace(" IST", "").strip(), "%Y-%m-%d %H:%M:%S")
                p_exp_dt = ist_tz.localize(p_exp_dt) if p_exp_dt.tzinfo is None else p_exp_dt
                if p_exp_dt > now_ist_dt:
                    is_pack_active = True
            except Exception:
                pass

        hp["_resolved_expiry"] = p_exp
        if is_pack_active:
            active_packs.append(hp)
        else:
            expired_packs_count += 1

    plans_text = ""
    if active_packs:
        plans_text = "\n📦 **ACTIVE PACKS BREAKDOWN:**\n"
        for idx, hp in enumerate(active_packs, start=1):
            plans_text += (
                f" {idx}. **{hp['plan_name']}** (`₹{hp['amount_paid']}`)\n"
                f"    👉 Quota: `+{hp['daily_quota']} Qs` | Txn ID: `{hp['payment_id']}`\n"
                f"    📅 Date: `{hp['created_at']}`\n"
                f"    ⏳ Expiry: `{hp['_resolved_expiry']}`\n"
            )
    else:
        plans_text = f"\n📦 **ACTIVE PACKS BREAKDOWN:**\n • `{active_plan_name}`\n"
    if expired_packs_count > 0:
        plans_text += f"\n📜 *Past Expired Packs:* `{expired_packs_count}`\n"

    gift_line = f"🎁 **Same-Day Gift Boost:** `+{temp_bonus} Qs (Today Only)`\n" if temp_bonus > 0 else ""
    msg = (
        f"💳 **YOUR SUBSCRIPTION STATUS** 💳\n"
        f"• • • ✧ • • •\n"
        f"👑 **Pass Status:** `{active_plan_name}`\n"
        f"⚡ **Daily Limit:** `{allowed_limit} Questions / Day`\n"
        f"📊 **Used Today:** `{today_used}` / `{allowed_limit}` Qs\n"
        f"🟢 **Available Today:** `{remaining}` Qs\n"
        f"⏳ **Expiry Date:** `{expiry}`\n"
        f"🎁 **Bonus Quota:** `+{profile.get('bonus_quota', 0)} Qs`\n"
        f"{gift_line}"
        f"🌟 **Scholars:** `{total_users}` | Likes: `{total_likes}` ❤️\n"
        f"• • • ✧ • • •"
        f"{plans_text}"
        f"• • • ✧ • • •"
    )

    btn_list = [
        [InlineKeyboardButton("💳 Upgrade Plans", callback_data="cmd_plans"), InlineKeyboardButton("💬 Message Admin", callback_data="cmd_askadmin")],
        [
            InlineKeyboardButton("🚀 Launch Quiz", callback_data="cmd_quiz"), 
            InlineKeyboardButton("👤 Profile Card", callback_data="cmd_profile")
        ]
    ]

    await send_response(update, msg, reply_markup=InlineKeyboardMarkup(btn_list))


async def plans_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return

    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/plans"))
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))
    profile = await fetch_user_profile_fast(user.id)

    active_sale = await asyncio.to_thread(get_cached_flash_sale)

    keyboard = []
    if profile and not profile.get("demo_used"):
        keyboard.append([InlineKeyboardButton("🎁 FREE DEMO TRIAL (2 Days - 20 Qs/Day)", callback_data="buy_plan_FREE_DEMO")])

    is_sale_valid = bool(active_sale and isinstance(active_sale, dict) and active_sale.get("discount_percent"))

    for k, p in PLAN_TIERS.items():
        if k == "FREE_DEMO":
            continue
        if is_sale_valid:
            disc_price = calculate_discounted_price(p["price"], active_sale["discount_percent"])
            btn_txt = f"📦 {k} (₹{p['price']} -> ₹{disc_price} - {p['days']}D - {p['daily_limit']} Qs/D)"
        else:
            btn_txt = f"📦 {k} (₹{p['price']} - {p['days']} Days - {p['daily_limit']} Qs/Day)"
        keyboard.append([InlineKeyboardButton(btn_txt, callback_data=f"buy_plan_{k}")])

    keyboard.append([InlineKeyboardButton("💬 Message Admin", callback_data="cmd_askadmin")])

    if is_sale_valid:
        try:
            now_dt = datetime.now(pytz.timezone("Asia/Kolkata")).replace(tzinfo=None)
            valid_until = active_sale['valid_until']
            if hasattr(valid_until, 'tzinfo') and valid_until.tzinfo is not None:
                valid_until = valid_until.astimezone(pytz.timezone("Asia/Kolkata")).replace(tzinfo=None)
            diff_sec = max(0, int((valid_until - now_dt).total_seconds()))
            hrs_left = diff_sec // 3600
            mins_left = (diff_sec % 3600) // 60
            pct = int(float(active_sale.get('discount_percent', 0)))
            clean_sale_name = str(active_sale.get('sale_name', 'SPECIAL DISCOUNT')).replace("*", "").replace("_", " ").replace("`", "").upper()

            msg = (
                f"🔥 **OFFER ACTIVE: {clean_sale_name} ({pct}% OFF)!** 🔥\n"
                f"• • • ✧ • • •\n"
                f"All VIP packs are discounted by **{pct}%**.\n"
                f"⏰ **Ends in:** `{hrs_left}h {mins_left}m`\n"
                f"• • • ✧ • • •\n"
                f"Select a pack below to unlock higher daily question limits:"
            )
        except Exception as e:
            logger.error(f"[PLANS SALE FORMAT ERROR] {e}")
            msg = (
                f"👑 **QUIZ WITH HIM — VIP MEMBERSHIP PACKS** 👑\n"
                f"• • • ✧ • • •\n"
                f"Select a pack below to unlock your daily question limit:"
            )
    else:
        msg = (
            f"👑 **QUIZ WITH HIM — VIP MEMBERSHIP PACKS** 👑\n"
            f"• • • ✧ • • •\n"
            f"Select a pack below to unlock your daily question limit:"
        )

    await send_response(update, msg, reply_markup=InlineKeyboardMarkup(keyboard))


async def handle_buy_plan_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = query.from_user.id
    plan_key = query.data.replace("buy_plan_", "")
    plan_info = PLAN_TIERS.get(plan_key)

    if not plan_info:
        await query.answer("⚠️ Invalid plan selected.", show_alert=True)
        return

    profile = await fetch_user_profile_fast(user_id)

    if plan_key == "FREE_DEMO":
        if profile and profile.get("demo_used"):
            await query.answer("🛑 Demo trial can only be used ONCE per student!", show_alert=True)
            await plans_command(update, context)
            return

        await query.answer()
        try:
            ok = await asyncio.to_thread(activate_user_subscription_sync, user_id, plan_key, "FREE_DEMO", 0)
            if ok:
                PROFILE_CACHE.pop(user_id, None)
        except Exception as e:
            logger.error(f"[FREE DEMO ACTIVATION ERROR] {e}")

        demo_msg = (
            f"🎉 **FREE DEMO TRIAL ACTIVATED!** 🎉\n\n"
            f"🎁 **Duration:** 2 Days Access\n"
            f"⚡ **Daily Limit:** 20 Questions / Day\n\n"
            f"Start practicing now with **/quiz**!"
        )
        demo_kb = InlineKeyboardMarkup([[InlineKeyboardButton("🚀 Launch Quiz", callback_data="cmd_quiz")]])
        try:
            await query.edit_message_text(demo_msg, reply_markup=demo_kb, parse_mode="Markdown")
        except Exception:
            await query.message.reply_text(demo_msg, reply_markup=demo_kb, parse_mode="Markdown")
        return

    await query.answer("⏳ Generating Razorpay payment link...")

    active_sale = await asyncio.to_thread(get_cached_flash_sale)
    charge_price = calculate_discounted_price(plan_info["price"], active_sale["discount_percent"]) if active_sale else plan_info["price"]

    payment_url = await asyncio.to_thread(generate_razorpay_link_sync, user_id, plan_key)

    if payment_url:
        keyboard = [
            [InlineKeyboardButton(f"💳 Pay ₹{charge_price} via Razorpay", url=payment_url)],
            [InlineKeyboardButton("🔙 Back to Plans", callback_data="cmd_plans")],
            [InlineKeyboardButton("💬 Message Admin", callback_data="cmd_askadmin")]
        ]

        if active_sale:
            price_details = (
                f"💰 **Original Price:** ₹{plan_info['price']}\n"
                f"🔥 **Sale Discount ({int(float(active_sale['discount_percent']))}% OFF):** -₹{plan_info['price'] - charge_price}\n"
                f"✨ **Final Amount Payable:** **₹{charge_price} INR**"
            )
        else:
            price_details = f"💰 **Amount Payable:** ₹{charge_price} INR"

        msg = (
            f"🛒 **SELECTED PACK:** {plan_info['name']}\n"
            f"• • • ✧ • • •\n"
            f"{price_details}\n"
            f"📅 **Validity:** {plan_info['days']} Days\n"
            f"⚡ **Daily Limit:** {plan_info['daily_limit']} Questions/Day\n\n"
            f"Tap **💳 Pay via Razorpay** below to complete payment via UPI, GPay, PhonePe, or Cards."
        )
        try:
            await query.edit_message_text(msg, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
        except Exception:
            try:
                await query.message.reply_text(msg, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
            except Exception:
                await query.message.reply_text(msg.replace("**", ""), reply_markup=InlineKeyboardMarkup(keyboard))
    else:
        err_kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 Try Again", callback_data=f"buy_plan_{plan_key}")],
            [InlineKeyboardButton("🔙 Back to Plans", callback_data="cmd_plans")],
            [InlineKeyboardButton("💬 Message Admin", callback_data="cmd_askadmin")]
        ])
        err_msg = "⚠️ Unable to generate payment link right now. Please try again or contact Admin via /askadmin."
        try:
            await query.edit_message_text(err_msg, reply_markup=err_kb)
        except Exception:
            await query.message.reply_text(err_msg, reply_markup=err_kb)


async def pdfreport_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return

    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/pdfreport"))
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))

    buttons = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔤 English Language", callback_data="pdfsubj_english")],
        [InlineKeyboardButton("🖥️ Computer Awareness", callback_data="pdfsubj_computer")],
        [InlineKeyboardButton("🌍 General Knowledge (GK)", callback_data="pdfsubj_gk")],
        [InlineKeyboardButton("📚 All Subjects", callback_data="pdfsubj_all")],
        [InlineKeyboardButton("💾 Saved / Bookmarked Questions", callback_data="pdfsubj_saved")],
        [InlineKeyboardButton("📊 Scorekeeper PDF Report", callback_data="sk_download_pdf")],
        [InlineKeyboardButton("👤 Back to Profile", callback_data="cmd_profile")]
    ])

    msg = (
        f"📄 **STUDENT PDF REPORT CENTER** 📄\n"
        f"• • • ✧ • • •\n"
        f"Select the **Subject** or module for your report:"
    )

    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(msg, reply_markup=buttons, parse_mode="Markdown")
    else:
        await update.message.reply_text(msg, reply_markup=buttons, parse_mode="Markdown")


async def pdf_step_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return

    query = update.callback_query
    user_id = query.from_user.id
    data = query.data

    if data.startswith("pdfsubj_"):
        subject = data.replace("pdfsubj_", "")
        if subject == "saved":
            buttons = [
                [InlineKeyboardButton("📅 Today's Saved Qs", callback_data=f"pdftime_{subject}_saved_today")],
                [InlineKeyboardButton("📅 Last 3 Days", callback_data=f"pdftime_{subject}_saved_3days")],
                [InlineKeyboardButton("📅 Last 1 Month", callback_data=f"pdftime_{subject}_saved_month")],
                [InlineKeyboardButton("📅 All Time", callback_data=f"pdftime_{subject}_saved_all")],
                [InlineKeyboardButton("🔙 Back to Subjects", callback_data="cmd_pdfreport")]
            ]
            msg = "💾 **SAVED QUESTIONS REPORT**\n• • • ✧ • • •\n📅 Select timeframe:"
        else:
            buttons = [
                [InlineKeyboardButton("📋 Full Questions Report", callback_data=f"pdftype_{subject}_full")],
                [InlineKeyboardButton("📊 Summary Report (No Qs)", callback_data=f"pdftype_{subject}_summary")],
                [InlineKeyboardButton("🔙 Back to Subjects", callback_data="cmd_pdfreport")]
            ]
            subj_names = {
                "english": "English Language",
                "computer": "Computer Awareness",
                "gk": "General Knowledge (GK)",
                "all": "All Subjects"
            }
            subj_name = subj_names.get(subject, subject.upper())
            msg = f"📄 **{subj_name.upper()} REPORT**\n• • • ✧ • • •\nSelect report type:"
        await query.edit_message_text(msg, reply_markup=InlineKeyboardMarkup(buttons), parse_mode="Markdown")
        return

    elif data.startswith("pdftype_"):
        parts = data.split("_")
        subject = parts[1]
        rtype = parts[2]
        buttons = [
            [InlineKeyboardButton("📅 Today's Report", callback_data=f"pdftime_{subject}_{rtype}_today")],
            [InlineKeyboardButton("📅 Last 3 Days", callback_data=f"pdftime_{subject}_{rtype}_3days")],
            [InlineKeyboardButton("📅 Last 1 Month", callback_data=f"pdftime_{subject}_{rtype}_month")],
            [InlineKeyboardButton("📅 All Time", callback_data=f"pdftime_{subject}_{rtype}_all")],
            [InlineKeyboardButton("🔙 Back", callback_data=f"pdfsubj_{subject}")]
        ]
        await query.edit_message_text("📅 **SELECT TIMEFRAME**\n• • • ✧ • • •\nSelect the timeframe for your report:", reply_markup=InlineKeyboardMarkup(buttons), parse_mode="Markdown")
        return

    elif data.startswith("pdftime_"):
        parts = data.split("_")
        subject = parts[1]
        rtype = parts[2]
        timeframe = parts[3]
        
        await query.answer()
        await query.edit_message_text("⏳ **Generating PDF Report...**\nPlease wait a moment...", parse_mode="Markdown")

        asyncio.create_task(asyncio.to_thread(log_pdf_generation_event, user_id, f"{subject}_{rtype}_{timeframe}"))

        pdf_file = await asyncio.to_thread(generate_student_pdf_report, user_id, None, subject, rtype, timeframe)
        profile = await fetch_user_profile_fast(user_id)
        student_name = profile.get("full_name", "Student") if profile else "Student"
        sid = profile.get("student_id", f"USER_{user_id}") if profile else f"USER_{user_id}"

        if pdf_file == "NO_ATTEMPTS":
            nav = InlineKeyboardMarkup([[InlineKeyboardButton("📄 Back to PDF Center", callback_data="cmd_pdfreport")]])
            await query.edit_message_text("ℹ️ **NO QUIZ ATTEMPTS FOUND!**\n\nYou have not attempted any quizzes matching these filters.", reply_markup=nav, parse_mode="Markdown")
        elif pdf_file == "NO_SAVED_QUESTIONS":
            nav = InlineKeyboardMarkup([[InlineKeyboardButton("📄 Back to PDF Center", callback_data="cmd_pdfreport")]])
            await query.edit_message_text("ℹ️ **NO SAVED QUESTIONS FOUND!**\n\nYou haven't bookmarked any questions matching these filters.", reply_markup=nav, parse_mode="Markdown")
        elif pdf_file and pdf_file.startswith("ERROR_DETAILS:"):
            nav = InlineKeyboardMarkup([[InlineKeyboardButton("📄 Back to PDF Center", callback_data="cmd_pdfreport")]])
            await query.edit_message_text(f"⚠️ **PDF Generation Error:**\n\n`{pdf_file}`", reply_markup=nav, parse_mode="Markdown")
        elif pdf_file and os.path.exists(pdf_file):
            caption = (
                f"📄 **STUDENT PDF REPORT**\n"
                f"• • • ✧ • • •\n"
                f"👤 **Student:** {student_name}\n"
                f"🪪 **Student ID:** `{sid}`\n"
                f"📚 **Subject:** `{subject.upper()}`\n"
                f"📅 **Timeframe:** `{timeframe.upper()}`"
            )
            with open(pdf_file, "rb") as doc:
                await context.bot.send_document(
                    chat_id=query.message.chat_id,
                    document=doc,
                    filename=os.path.basename(pdf_file),
                    caption=caption,
                    parse_mode="Markdown"
                )
            nav = InlineKeyboardMarkup([
                [InlineKeyboardButton("📄 Export Another PDF", callback_data="cmd_pdfreport")],
                [InlineKeyboardButton("👤 My Profile", callback_data="cmd_profile")]
            ])
            await context.bot.send_message(chat_id=query.message.chat_id, text="👇 **Navigation:**", reply_markup=nav, parse_mode="Markdown")
        else:
            nav = InlineKeyboardMarkup([[InlineKeyboardButton("📄 Back to PDF Center", callback_data="cmd_pdfreport")]])
            await query.edit_message_text("⚠️ **Failed to generate PDF file.**", reply_markup=nav, parse_mode="Markdown")


async def wrongquestions_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return

    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/wrongquestions"))
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))

    today_str = get_ist_date_str()

    def fetch_today_attempts():
        conn = get_db()
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        cursor.execute(
            "SELECT * FROM quiz_attempts WHERE user_id = %s AND attempt_date = %s ORDER BY id DESC", 
            (user.id, today_str)
        )
        rows = cursor.fetchall()
        cursor.close()
        release_db(conn)
        return rows

    attempts = await asyncio.to_thread(fetch_today_attempts)

    lines = [
        f"❌ **INCORRECT QUESTIONS LOG (TODAY: {today_str})** ❌",
        f"• • • ✧ • • •\n"
    ]

    found_wrong = False
    wrong_count = 0

    for a in attempts:
        ad = dict(a) if not isinstance(a, dict) else a
        dt = ad.get("attempt_timestamp") or ad.get("attempt_date") or "Today"
        
        raw_details = ad.get("details_json")
        details = []
        if raw_details:
            try:
                details = json.loads(raw_details) if isinstance(raw_details, str) else raw_details
            except Exception:
                details = []

        if isinstance(details, list):
            wrong_items = [q for q in details if isinstance(q, dict) and str(q.get("status", "")).upper() == "WRONG"]
            if wrong_items:
                found_wrong = True
                lines.append(f"📅 **Quiz at:** `{dt}`")
                for q_item in wrong_items:
                    wrong_count += 1
                    q_text = q_item.get("question_text") or q_item.get("question") or "N/A"
                    ans_text = q_item.get("correct_answer_text") or q_item.get("correct_answer") or "N/A"
                    lines.append(f" {wrong_count}. ❌ `{q_text}`\n    👉 **Correct Answer:** `{ans_text}`")
                lines.append("")

    if not found_wrong:
        lines.append("🎉 *Zero wrong questions logged for today! Excellent performance.*")

    msg = "\n".join(lines)
    if len(msg) > 4000:
        msg = msg[:3950] + "\n\n*(Truncated)*"

    nav = InlineKeyboardMarkup([
        [InlineKeyboardButton("🚀 Launch Quiz", callback_data="cmd_quiz"), InlineKeyboardButton("👤 Profile", callback_data="cmd_profile")]
    ])
    await send_response(update, msg, reply_markup=nav)


async def attemptedquestions_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return

    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/attemptedquestions"))
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))

    today_str = get_ist_date_str()

    def fetch_today_attempts():
        conn = get_db()
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        cursor.execute(
            "SELECT * FROM quiz_attempts WHERE user_id = %s AND attempt_date = %s ORDER BY id DESC", 
            (user.id, today_str)
        )
        rows = cursor.fetchall()
        cursor.close()
        release_db(conn)
        return rows

    attempts = await asyncio.to_thread(fetch_today_attempts)

    lines = [
        f"🎯 **TODAY'S ATTEMPTED QUESTIONS ({today_str})** 🎯",
        f"• • • ✧ • • •\n"
    ]

    found_any = False
    question_counter = 0

    for a in attempts:
        ad = dict(a) if not isinstance(a, dict) else a
        dt = ad.get("attempt_timestamp") or ad.get("attempt_date") or "Today"
        
        raw_details = ad.get("details_json")
        details = []
        if raw_details:
            try:
                details = json.loads(raw_details) if isinstance(raw_details, str) else raw_details
            except Exception:
                details = []

        if isinstance(details, list) and details:
            found_any = True
            lines.append(f"📅 **Quiz at:** `{dt}`")
            for q_item in details:
                if isinstance(q_item, dict):
                    question_counter += 1
                    q_text = q_item.get("question_text") or q_item.get("question") or "N/A"
                    ans_text = q_item.get("correct_answer_text") or q_item.get("correct_answer") or "N/A"
                    st = str(q_item.get("status", "")).upper()
                    
                    status_icon = "✅" if st == "CORRECT" else "❌" if st == "WRONG" else "⏭"
                    lines.append(f" {question_counter}. {status_icon} `{q_text}`\n    👉 **Correct Ans:** `{ans_text}`")
            lines.append("")

    if not found_any:
        lines.append("*No question attempts logged for today. Type /quiz to start practicing!*")

    msg = "\n".join(lines)
    if len(msg) > 4000:
        msg = msg[:3950] + "\n\n*(Truncated)*"

    nav = InlineKeyboardMarkup([
        [InlineKeyboardButton("🚀 Launch Quiz", callback_data="cmd_quiz"), InlineKeyboardButton("👤 Profile", callback_data="cmd_profile")]
    ])
    await send_response(update, msg, reply_markup=nav)


async def unattemptedquestions_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return

    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/unattemptedquestions"))
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))

    seen_ids = await asyncio.to_thread(get_seen_question_ids, user.id)
    seen_count = len(seen_ids)

    def get_total_bank_count() -> int:
        conn = None
        try:
            conn = get_db()
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM questions;")
            count = cursor.fetchone()[0]
            cursor.close()
            release_db(conn)
            return count
        except Exception:
            if conn:
                try:
                    conn.rollback()
                except Exception:
                    pass
                release_db(conn)
            try:
                from app.pyq_fetcher import QUESTION_BANK_CACHE
                if QUESTION_BANK_CACHE:
                    return sum(len(v) for v in QUESTION_BANK_CACHE.values() if isinstance(v, list))
            except Exception:
                pass
            return 1500

    total_bank = await asyncio.to_thread(get_total_bank_count)
    remaining_count = max(0, total_bank - seen_count)

    msg = (
        f"⏭️ **UNATTEMPTED QUESTIONS POOL** ⏭️\n"
        f"• • • ✧ • • •\n"
        f"📚 **Total Bank:** `{total_bank}` Qs\n"
        f"✅ **Solved:** `{seen_count}` Qs\n"
        f"⏭️ **Remaining:** `{remaining_count}` Qs\n\n"
        f"🚀 Tap **Launch Quiz** to attempt new questions!"
    )
    nav = InlineKeyboardMarkup([[InlineKeyboardButton("🚀 Launch Quiz", callback_data="cmd_quiz")]])
    await send_response(update, msg, reply_markup=nav)


async def editprofile_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return
    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/editprofile"))
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))
    await start_onboarding(update, context)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return
    
    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/help"))
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))

    msg = (
        f"🤖 **COMMAND DIRECTORY & GUIDE** 🤖\n"
        f"• • • ✧ • • •\n"
        f"• **/quiz** — 🚀 Launch Quiz (Computer/English/GK)\n"
        f"• **/scorekeeper** — 📊 Marks Keeper & AI Post Predictor\n"
        f"• **/log** — ⚡ 1-Line Quick Mock Score Logger\n"
        f"• **/typing** — ⌨️ Daily 600-Word Typing Material\n"
        f"• **/booster** — ⚡ Calculation Booster & Mind Math\n"
        f"• **/myplan** — 💵 Subscription Status\n"
        f"• **/plans** — 💳 VIP Payment Plans\n"
        f"• **/askadmin** — 💬 Secret Communication with Admin\n"
        f"• **/admininfo** — 👨‍🏫 About Himanshu Sir & Channels\n"
        f"• **/pdfreport** — 📄 Export Custom Academic Reports\n"
        f"• **/wrongquestions** — ❌ Today's Wrong Questions\n"
        f"• **/savedquestions** — 💾 Bookmarked Questions\n"
        f"• **/myprofile** — 👤 View Student Profile\n"
        f"• **/toppername** — 🏆 Global Leaderboard\n"
        f"• **/pause** / **/resume** / **/stop** — ⏸️ Quiz Controls"
    )

    buttons = [
        [InlineKeyboardButton("🚀 Launch Quiz", callback_data="cmd_quiz"), InlineKeyboardButton("📊 Scorekeeper", callback_data="cmd_scorekeeper")],
        [InlineKeyboardButton("⚡ Calc Booster", callback_data="cmd_calc_booster"), InlineKeyboardButton("📄 PDF Reports", callback_data="cmd_pdfreport")],
        [InlineKeyboardButton("💳 VIP Plans", callback_data="cmd_plans"), InlineKeyboardButton("💾 Bookmarks", callback_data="cmd_savedquestions")],
        [InlineKeyboardButton("👤 My Profile", callback_data="cmd_profile"), InlineKeyboardButton("💬 Message Admin", callback_data="cmd_askadmin")]
    ]

    await send_response(update, msg, reply_markup=InlineKeyboardMarkup(buttons))


async def saved_questions_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return

    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/savedquestions"))
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))
    saved = await asyncio.to_thread(get_saved_questions, user.id)
    
    if not saved:
        msg = "📖 **SAVED QUESTIONS**\n\nYou haven't bookmarked any questions yet. Tap **💾 Save Question** during quizzes to save questions here!"
        await send_response(update, msg, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🚀 Launch Quiz", callback_data="cmd_quiz")]]))
        return

    total_count = len(saved)
    lines = [
        f"📖 **SAVED QUESTIONS BOOKMARKS ({total_count})** 📖",
        f"• • • ✧ • • •\n"
    ]

    for idx, sq in enumerate(saved[:15], start=1):
        opts_list = json.loads(sq['options_json']) if sq['options_json'] else []
        corr_idx = sq['correct_option']
        corr_ans = opts_list[corr_idx] if 0 <= corr_idx < len(opts_list) else 'N/A'
        
        lines.append(
            f"**{idx}.** ❓ `{sq['question_text']}`\n"
            f"✅ **Correct Answer:** `{corr_ans}`\n"
            f"──────────────────────────────"
        )

    msg = "\n".join(lines)
    buttons = [
        [InlineKeyboardButton("📄 Export Saved to PDF", callback_data="pdfsubj_saved")],
        [InlineKeyboardButton("🚀 Launch Quiz", callback_data="cmd_quiz")]
    ]
    await send_response(update, msg, reply_markup=InlineKeyboardMarkup(buttons))


async def myprofile_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return

    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/myprofile"))
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))
    
    profile = await fetch_user_profile_fast(user.id)

    today_used = await asyncio.to_thread(get_today_attempts, user.id)
    today_str = get_ist_date_str()

    paid_bal = int(profile.get("paid_question_balance") or 0)
    base_limit = max(DAILY_QUESTION_LIMIT, paid_bal)
    permanent_bonus = int(profile.get("bonus_quota") or 0)

    temp_bonus = 0
    if profile.get("gift_granted_date") == today_str:
        temp_bonus = int(profile.get("temporary_bonus_quota") or 0)

    allowed_limit = 10000 if user.id == PRIMARY_ADMIN_ID else (base_limit + permanent_bonus + temp_bonus)
    remaining = max(0, allowed_limit - today_used)
    student_id = profile.get("student_id", f"USER_{user.id}")
    expiry = profile.get("vip_pass_expiry") or "N/A"
    
    perf = await asyncio.to_thread(get_user_performance_summary, user.id)
    total_quizzes_count = perf.get("total_tests", 0)

    msg = (
        f"👤 **STUDENT PROFILE CARD** 👤\n"
        f"• • • ✧ • • •\n"
        f"• **Name:** {profile['full_name']}\n"
        f"• **Student ID:** `{student_id}` 🪪\n"
        f"• **Target Exam:** `{profile['target_exam']}` 🎯\n"
        f"• **Location:** `{profile.get('state', 'N/A')}, India` 📍\n"
        f"• **Total Attempted Quizzes:** `{total_quizzes_count}` Quizzes 📚\n\n"
        f"📊 **DAILY USAGE:**\n"
        f"• **Used Today:** `{today_used}` / `{allowed_limit}` Qs\n"
        f"• **Available:** `{remaining}` Qs Available\n"
        f"• **VIP Expiry:** `{expiry}`\n"
        f"• • • ✧ • • •"
    )

    buttons = [
        [InlineKeyboardButton("🚀 Launch Quiz", callback_data="cmd_quiz"), InlineKeyboardButton("📊 Scorekeeper", callback_data="cmd_scorekeeper")],
        [InlineKeyboardButton("📄 PDF Reports", callback_data="cmd_pdfreport"), InlineKeyboardButton("💳 My Plan", callback_data="cmd_myplan")],
        [InlineKeyboardButton("💾 Bookmarks", callback_data="cmd_savedquestions"), InlineKeyboardButton("✏️ Edit Profile", callback_data="cmd_editprofile")]
    ]

    await send_response(update, msg, reply_markup=InlineKeyboardMarkup(buttons))


async def wholestate_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return

    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/mywholestate"))
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))
    profile = await fetch_user_profile_fast(user.id)

    perf = await asyncio.to_thread(get_user_performance_summary, user.id)
    rank = await asyncio.to_thread(calculate_user_rank, user.id)
    percentile = await asyncio.to_thread(calculate_user_percentile, user.id)
    student_id = profile.get("student_id", f"USER_{user.id}")

    msg = (
        f"🎓 **ACADEMIC PERFORMANCE REPORT** 🎓\n"
        f"• • • ✧ • • •\n"
        f"👤 **Name:** {profile['full_name']} (`{student_id}`)\n"
        f"🎯 **Target Exam:** `{profile['target_exam']}`\n\n"
        f"📈 **METRICS:**\n"
        f"• **Total Attempted Quizzes:** `{perf.get('total_tests', 0)}` Quizzes 📚\n"
        f"• **Questions Solved:** `{perf.get('total_qs', 0)}` 🖥\n"
        f"• **Global Rank:** `{rank}` 🥇\n"
        f"• **Percentile:** `{percentile}%` 📊"
    )

    buttons = [
        [InlineKeyboardButton("🚀 Launch Quiz", callback_data="cmd_quiz"), InlineKeyboardButton("📊 Scorekeeper", callback_data="cmd_scorekeeper")],
        [InlineKeyboardButton("🏆 Leaderboard", callback_data="cmd_toppers")]
    ]
    await send_response(update, msg, reply_markup=InlineKeyboardMarkup(buttons))


async def toppers_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return

    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/toppername"))
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))
    toppers = await asyncio.to_thread(get_overall_leaderboard, 10)
    
    if not toppers:
        await send_response(update, "🏆 No leaderboard records available yet. Be the first to attempt a quiz!")
        return

    lines = []
    for idx, t in enumerate(toppers, start=1):
        badge = " 🥇" if idx == 1 else " 🥈" if idx == 2 else " 🥉" if idx == 3 else " 🎖"
        lines.append(f"{idx}. **{t['full_name']}**{badge} — Avg: `{round(t['avg_score'], 2)}%`")

    msg = (
        f"🏆 **GLOBAL LEADERBOARD** 🏆\n"
        f"• • • ✧ • • •\n\n" + "\n".join(lines)
    )
    buttons = [[InlineKeyboardButton("🚀 Attempt Quiz", callback_data="cmd_quiz"), InlineKeyboardButton("📊 Scorekeeper", callback_data="cmd_scorekeeper")]]
    await send_response(update, msg, reply_markup=InlineKeyboardMarkup(buttons))


async def feedback_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return

    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/feedback"))
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))

    keyboard = [
        [InlineKeyboardButton("🌟 10/10 Quality Quizzes!", callback_data="fb_p1")],
        [InlineKeyboardButton("✨ Best Exam Prep Portal", callback_data="fb_p2")],
        [InlineKeyboardButton("🔥 Great Daily Routine!", callback_data="fb_p3")],
        [InlineKeyboardButton("✍️ Write Custom Review", callback_data="fb_custom")],
        [InlineKeyboardButton("📖 View All Student Reviews", callback_data="cmd_viewfeedbacks")]
    ]

    msg = (
        "💬 **STUDENT FEEDBACK PORTAL** 💬\n"
        "• • • ✧ • • •\n"
        "Tap a preset option below or write custom feedback:"
    )
    await send_response(update, msg, reply_markup=InlineKeyboardMarkup(keyboard))


async def render_reviews_page(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0):
    total_count = await asyncio.to_thread(get_student_feedbacks_count)
    if total_count == 0:
        msg = "📖 **STUDENT REVIEWS**\n\nNo reviews yet. Be the first to leave feedback using /feedback!"
        btn = InlineKeyboardMarkup([[InlineKeyboardButton("💬 Submit Feedback", callback_data="cmd_feedback")]])
        await send_response(update, msg, reply_markup=btn)
        return

    total_pages = max(1, math.ceil(total_count / FEEDBACKS_PER_PAGE))
    page = max(0, min(page, total_pages - 1))

    feedbacks = await asyncio.to_thread(get_paginated_student_feedbacks, page, FEEDBACKS_PER_PAGE)

    lines = [
        f"📖 **STUDENT REVIEWS BOARD** 📖",
        f"• • • ✧ • • •",
        f"📄 **Page:** `{page + 1}` of `{total_pages}`\n"
    ]

    start_idx = page * FEEDBACKS_PER_PAGE + 1
    for idx, fb in enumerate(feedbacks, start=start_idx):
        dt_str = fb.get('submitted_at', 'N/A')
        lines.append(f"**{idx}. {fb['full_name']}** `[{dt_str}]`:\n 💬 *\"{fb['feedback_text']}\"*\n")

    keyboard = []
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("◀️ Prev", callback_data=f"reviews_page_{page - 1}"))
    nav_row.append(InlineKeyboardButton(f"📄 {page + 1}/{total_pages}", callback_data="ignore"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton("Next ▶️", callback_data=f"reviews_page_{page + 1}"))
    
    if nav_row:
        keyboard.append(nav_row)

    keyboard.append([
        InlineKeyboardButton("💬 Submit Review", callback_data="cmd_feedback"),
        InlineKeyboardButton("🚀 Launch Quiz", callback_data="cmd_quiz")
    ])

    await send_response(update, "\n".join(lines), reply_markup=InlineKeyboardMarkup(keyboard))


async def viewfeedbacks_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return

    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/reviews"))
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))
    await render_reviews_page(update, context, page=0)


async def referral_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_guard(update, context): 
        return
    if not await check_user_registration(update): 
        return

    user = update.effective_user
    asyncio.create_task(asyncio.to_thread(log_command_usage, user.id, "/invite"))
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))
    bot_username = context.bot.username
    ref_link = f"https://t.me/{bot_username}?start=ref_{user.id}"

    msg = (
        f"🤝 **INVITE FRIENDS & UNLOCK +10 DAILY LIMIT** 🤝\n"
        f"• • • ✧ • • •\n"
        f"Share your invite link with **4 friends**:\n"
        f"`{ref_link}`\n\n"
        f"When 4 friends register, you get +10 extra questions added to your daily quota!"
    )
    await send_response(update, msg)


async def start_announcement_schedule(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.from_user.id != PRIMARY_ADMIN_ID:
        await query.message.reply_text("🛑 Access restricted to Primary Admin.")
        return ConversationHandler.END

    await query.edit_message_text(
        "📢 **SCHEDULED ANNOUNCEMENT SYSTEM**\n\n"
        "Send the Announcement Post now (Text, Photo, Video, Audio, or Voice with Caption):"
    )
    return ANNC_CONTENT


async def receive_announcement_content(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if msg.photo:
        context.user_data['annc_media_id'] = msg.photo[-1].file_id
        context.user_data['annc_media_type'] = "photo"
        context.user_data['annc_text'] = msg.caption or ""
    elif msg.video:
        context.user_data['annc_media_id'] = msg.video.file_id
        context.user_data['annc_media_type'] = "video"
        context.user_data['annc_text'] = msg.caption or ""
    elif msg.voice:
        context.user_data['annc_media_id'] = msg.voice.file_id
        context.user_data['annc_media_type'] = "voice"
        context.user_data['annc_text'] = msg.caption or ""
    elif msg.audio:
        context.user_data['annc_media_id'] = msg.audio.file_id
        context.user_data['annc_media_type'] = "audio"
        context.user_data['annc_text'] = msg.caption or ""
    elif msg.document:
        context.user_data['annc_media_id'] = msg.document.file_id
        context.user_data['annc_media_type'] = "document"
        context.user_data['annc_text'] = msg.caption or ""
    elif msg.animation:
        context.user_data['annc_media_id'] = msg.animation.file_id
        context.user_data['annc_media_type'] = "animation"
        context.user_data['annc_text'] = msg.caption or ""
    else:
        context.user_data['annc_media_id'] = None
        context.user_data['annc_media_type'] = "text"
        context.user_data['annc_text'] = msg.text or ""

    await msg.reply_text(
        "📅 **Enter Schedule Date & Time (IST)**\n\n"
        "Please type the exact publishing time in format:\n"
        "`YYYY-MM-DD HH:MM` (24-Hour Clock)\n"
        "Example: `2026-08-14 18:30`",
        parse_mode="Markdown"
    )
    return ANNC_DATETIME


async def finalize_announcement_schedule(update: Update, context: ContextTypes.DEFAULT_TYPE):
    dt_str = update.message.text.strip()
    try:
        scheduled_dt = datetime.strptime(dt_str, "%Y-%m-%d %H:%M")
        ist = pytz.timezone("Asia/Kolkata")
        now_ist = datetime.now(ist).replace(tzinfo=None)
        
        if scheduled_dt <= now_ist:
            await update.message.reply_text("❌ Scheduled time must be in the future! Please enter a valid future IST date and time:")
            return ANNC_DATETIME
    except ValueError:
        await update.message.reply_text("❌ Invalid format! Use `YYYY-MM-DD HH:MM` (e.g., `2026-08-14 18:30`):")
        return ANNC_DATETIME

    txt = context.user_data['annc_text']
    media_id = context.user_data['annc_media_id']
    media_type = context.user_data['annc_media_type']
    admin_id = update.message.from_user.id

    res = await asyncio.to_thread(schedule_announcement, txt, media_id, media_type, scheduled_dt, admin_id)
    annc_id = res['id']

    keyboard = [
        [
            InlineKeyboardButton("✍️ Edit Content", callback_data=f"admin_edit_annc_content_prompt_{annc_id}"),
            InlineKeyboardButton("⏰ Edit Time", callback_data=f"admin_edit_annc_time_prompt_{annc_id}")
        ],
        [
            InlineKeyboardButton("🗑 Delete Scheduled Post", callback_data=f"admin_del_pending_annc_{annc_id}")
        ],
        [
            InlineKeyboardButton("📋 Manage All Scheduled Posts", callback_data="admin_list_pending_annc_0"),
            InlineKeyboardButton("🔙 Back to Comms Menu", callback_data="admin_menu_comms")
        ]
    ]

    await update.message.reply_text(
        f"✅ **ANNOUNCEMENT SCHEDULED SUCCESSFULLY!**\n\n"
        f"📌 **ID:** #{res['id']}\n"
        f"⏰ **Publish Time (IST):** {scheduled_dt.strftime('%Y-%m-%d %I:%M %p')}\n"
        f"📝 **Media Type:** {media_type.upper()}\n\n"
        f"The background scheduler will automatically broadcast this to all users at the exact scheduled time!\n\n"
        f"👇 **Quick Actions for this Post:**",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown"
    )
    return ConversationHandler.END


async def cancel_admin_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Action canceled.", reply_markup=ReplyKeyboardRemove())
    return ConversationHandler.END


async def track_chat_member_updates(update: Update, context: ContextTypes.DEFAULT_TYPE):
    result = update.my_chat_member
    if not result:
        return

    was_member = result.old_chat_member.status in [ChatMember.MEMBER, ChatMember.ADMINISTRATOR, ChatMember.RESTRICTED]
    is_member = result.new_chat_member.status in [ChatMember.MEMBER, ChatMember.ADMINISTRATOR]

    if was_member and not is_member:
        user_id = result.chat.id
        logger.info(f"[USER BLOCKED BOT] User {user_id} set to inactive.")
        PROFILE_CACHE.pop(user_id, None)
        await asyncio.to_thread(record_blocked_user, user_id)


async def button_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    user = query.from_user

    if data.startswith("dl_single_quiz_pdf_"):
        await query.answer("⏳ Generating your Quiz Review PDF...", show_alert=False)
        raw_aid = data.replace("dl_single_quiz_pdf_", "")
        aid = int(raw_aid) if raw_aid.isdigit() else 0
        
        pdf_path = await asyncio.to_thread(generate_single_quiz_attempt_pdf, aid)

        if pdf_path and os.path.exists(pdf_path) and not str(pdf_path).startswith("ERROR"):
            with open(pdf_path, "rb") as doc:
                await context.bot.send_document(
                    chat_id=query.message.chat_id,
                    document=doc,
                    filename=os.path.basename(pdf_path),
                    caption=f"📄 **QUIZ REVIEW LEDGER (ATTEMPT #{aid})**\n• Complete solutions and answers included!",
                    parse_mode="Markdown"
                )
        else:
            await query.message.reply_text(f"⚠️ Failed to compile PDF: {pdf_path}")
        return

    if data.startswith("cmd_like_quiz_"):
        raw_aid = data.replace("cmd_like_quiz_", "")
        aid = int(raw_aid) if raw_aid.isdigit() else 0
        success, total_likes = await asyncio.to_thread(record_quiz_like, user.id, aid)
        
        if success:
            await query.answer(f"❤️ Liked! Total Platform Likes: {total_likes}", show_alert=True)
            try:
                current_markup = query.message.reply_markup
                if current_markup and current_markup.inline_keyboard:
                    new_keyboard = []
                    for row in current_markup.inline_keyboard:
                        new_row = []
                        for btn in row:
                            if btn.callback_data == data or btn.callback_data.startswith("cmd_liked_done_"):
                                new_row.append(InlineKeyboardButton(f"❤️ Liked ({total_likes})", callback_data=data))
                            else:
                                new_row.append(btn)
                        new_keyboard.append(new_row)
                    await query.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup(new_keyboard))
            except Exception:
                pass
        else:
            await query.answer("❤️ Thanks for liking!", show_alert=True)
        return

    if data.startswith("cmd_liked_done_"):
        total_likes = await asyncio.to_thread(get_total_platform_likes)
        await query.answer(f"❤️ You liked this quiz! Total Platform Likes: {total_likes}", show_alert=True)
        return

    if data.startswith("reviews_page_"):
        await query.answer()
        page_no = int(data.replace("reviews_page_", ""))
        await render_reviews_page(update, context, page=page_no)
        return

    if data.startswith("userkp_"):
        current_pin = context.user_data.get("user_keypad_pin", "")

        if data.startswith("userkp_digit_"):
            digit = data.replace("userkp_digit_", "")
            if len(current_pin) < 4:
                current_pin += digit
                context.user_data["user_keypad_pin"] = current_pin
            await query.answer()

        elif data == "userkp_clear":
            context.user_data["user_keypad_pin"] = ""
            current_pin = ""
            await query.answer("Cleared!")

        elif data == "userkp_submit":
            profile = await fetch_user_profile_fast(user.id)
            if profile and profile.get("pin") == current_pin:
                context.user_data["is_account_locked"] = False
                context.user_data.pop("user_keypad_pin", None)
                asyncio.create_task(asyncio.to_thread(refresh_user_activity_epoch, user.id))
                await query.answer("🔓 Account Unlocked Successfully!", show_alert=True)

                unlocked_menu_btn = InlineKeyboardMarkup([
                    [InlineKeyboardButton("🚀 Launch Quiz Now", callback_data="cmd_quiz"), InlineKeyboardButton("📊 Scorekeeper", callback_data="cmd_scorekeeper")],
                    [InlineKeyboardButton("👤 My Profile", callback_data="cmd_profile"), InlineKeyboardButton("💳 My Plan", callback_data="cmd_myplan")],
                    [InlineKeyboardButton("❓ Help & Support", callback_data="cmd_help")]
                ])
                await query.edit_message_text(
                    f"🔓 **ACCOUNT UNLOCKED!**\n"
                    f"• • • ✧ • • •\n"
                    f"Welcome back, **{profile['full_name']}**! Select an option below to continue practicing:",
                    reply_markup=unlocked_menu_btn,
                    parse_mode="Markdown"
                )
                return
            else:
                context.user_data["user_keypad_pin"] = ""
                await query.answer("❌ Incorrect PIN! Try again.", show_alert=True)
                current_pin = ""

        visible_display = " ".join([d for d in current_pin]) + " " + " ".join(["_" for _ in range(max(0, 4 - len(current_pin)))])
        msg = (
            f"🔒 **ACCOUNT LOCKED DUE TO INACTIVITY** 🔒\n"
            f"• • • ✧ • • •\n"
            f"🔑 **PIN Status:** `[ {visible_display.strip()} ]`\n"
            f"👉 *Tap the visual keypad below to enter your secret 4-digit PIN:*"
        )
        try:
            await query.edit_message_text(msg, reply_markup=build_user_keypad_markup(), parse_mode="Markdown")
        except Exception:
            pass
        return

    if data == "login_forgot_pin":
        await query.answer()
        msg = (
            "🔑 **FORGOT PIN RECOVERY**\n"
            "• • • ✧ • • •\n"
            "If you forgot your PIN, use **/askadmin** to send a reset request directly to Admin."
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("💬 Message Admin (/askadmin)", callback_data="cmd_askadmin")]
        ])
        await query.edit_message_text(msg, reply_markup=markup, parse_mode="Markdown")
        return

    if not await maintenance_guard(update, context): 
        return

    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 5))

    if data == "trigger_start":
        await start_onboarding(update, context)
        return

    if not await check_user_registration(update): 
        return

    if data == "cmd_askadmin":
        await askadmin_command(update, context)
    elif data == "cmd_admininfo":
        await admininfo_command(update, context)
    elif data == "cmd_scorekeeper":
        await scorekeeper_command(update, context)
    elif data == "cmd_quiz":
        profile = await fetch_user_profile_fast(user.id)
        attempted_today = await asyncio.to_thread(get_today_attempts, user.id)
        today_str = get_ist_date_str()
        
        paid_bal = int(profile.get("paid_question_balance") or 0) if profile else 0
        base_limit = max(DAILY_QUESTION_LIMIT, paid_bal)
        permanent_bonus = int(profile.get("bonus_quota") or 0) if profile else 0
        temp_bonus = int(profile.get("temporary_bonus_quota") or 0) if (profile and profile.get("gift_granted_date") == today_str) else 0
        allowed_limit = 10000 if user.id == PRIMARY_ADMIN_ID else (base_limit + permanent_bonus + temp_bonus)

        if attempted_today >= allowed_limit:
            await query.answer("🛑 Daily Limit Exhausted!", show_alert=True)
            return
        
        await launch_quiz_setup(update, context)
    elif data == "cmd_calc_booster":
        await launch_booster_menu(update, context)
    elif data == "cmd_myplan":
        await myplan_command(update, context)
    elif data == "cmd_plans":
        await plans_command(update, context)
    elif data.startswith("buy_plan_"):
        await handle_buy_plan_callback(update, context)
    elif data == "cmd_help":
        await help_command(update, context)
    elif data == "cmd_pdfreport":
        await pdfreport_command(update, context)
    elif data in ("cmd_wrongquestions", "cmd_wrong_qs"):
        await wrongquestions_command(update, context)
    elif data in ("cmd_attemptedquestions", "cmd_attempted_qs"):
        await attemptedquestions_command(update, context)
    elif data in ("cmd_unattemptedquestions", "cmd_unattempted_qs"):
        await unattemptedquestions_command(update, context)
    elif data == "cmd_pause_quiz":
        await pause_quiz_command(update, context)
    elif data == "cmd_resume_quiz":
        await resume_quiz_command(update, context)
    elif data == "cmd_stop_quiz":
        await stop_quiz_command(update, context)
    elif data == "cmd_savedquestions":
        await saved_questions_command(update, context)
    elif data == "cmd_save_question":
        await save_question_callback(update, context)
    elif data == "cmd_start_fresh_quiz":
        await asyncio.to_thread(clear_paused_quiz_state, user.id)
        await launch_quiz_setup(update, context)
    elif data == "cmd_profile":
        await myprofile_command(update, context)
    elif data == "cmd_editprofile":
        await editprofile_command(update, context)
    elif data == "cmd_toppers":
        await toppers_command(update, context)
    elif data == "cmd_wholestate":
        await wholestate_command(update, context)
    elif data == "cmd_referral":
        await referral_command(update, context)
    elif data == "cmd_feedback":
        await feedback_command(update, context)
    elif data == "cmd_viewfeedbacks":
        await render_reviews_page(update, context, page=0)
    elif data.startswith("fb_p"):
        presets = {
            "fb_p1": "10/10 Quality Quizzes!",
            "fb_p2": "Best Exam Prep Portal!",
            "fb_p3": "Great Daily Routine!"
        }
        fb_text = presets.get(data, "Great educational bot!")
        profile = await fetch_user_profile_fast(user.id)
        name = profile.get("full_name") if profile else user.full_name
        asyncio.create_task(asyncio.to_thread(save_student_feedback, user.id, name, fb_text))
        await query.edit_message_text(f"🎉 **Thank you, {name}!** Review saved:\n\n💬 *\"{fb_text}\"*", parse_mode="Markdown")

    elif data == "fb_custom":
        context.user_data["awaiting_custom_feedback"] = True
        await query.edit_message_text("✍️ Please reply with your custom feedback below:")


async def handle_text_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    msg_obj = update.message
    if not msg_obj:
        return

    text = msg_obj.text.strip() if msg_obj.text else ""
    photo = msg_obj.photo[-1] if msg_obj.photo else None
    video = msg_obj.video if msg_obj.video else None
    voice = msg_obj.voice if msg_obj.voice else None
    audio = msg_obj.audio if msg_obj.audio else None
    doc = msg_obj.document if msg_obj.document else None
    anim = msg_obj.animation if msg_obj.animation else None
    caption = msg_obj.caption.strip() if msg_obj.caption else ""

    # Mental math booster answer capture
    if context.user_data.get("awaiting_booster_user_ans"):
        context.user_data["awaiting_booster_user_ans"] = False
        booster_session = ACTIVE_MENTAL_BOOSTERS.pop(user.id, None)
        if booster_session:
            chain_data = booster_session["chain_data"]
            cur_step = booster_session.get("current_step", len(chain_data["steps"]) - 1)
            
            target_step_info = chain_data["steps"][cur_step]
            correct_ans = target_step_info["val"]
            user_input = text.strip()
            
            trail = [f"• Base: `{chain_data['steps'][0]['val']}`"]
            for s in chain_data["steps"][1:cur_step + 1]:
                trail.append(f"• Step {s['step']}: `{s['instruction']}` ➔ `{s['val']}`")
            trail_str = "\n".join(trail)

            if user_input.lstrip('-').isdigit() and int(user_input) == correct_ans:
                res_msg = (
                    f"🎉 **100% ACCURATE! BRILLIANT CALCULATION!** ✅\n"
                    f"• • • ✧ • • •\n"
                    f"Target Step: `Step {cur_step}`\n"
                    f"Your Answer: `{user_input}` | Correct: `{correct_ans}`\n\n"
                    f"📋 **Step-by-Step Breakdown:**\n{trail_str}"
                )
            else:
                res_msg = (
                    f"❌ **INCORRECT CALCULATION!**\n"
                    f"• • • ✧ • • •\n"
                    f"Target Step: `Step {cur_step}`\n"
                    f"Your Answer: `{user_input}`\n"
                    f"Correct Final Value: `{correct_ans}`\n\n"
                    f"📋 **Step-by-Step Breakdown:**\n{trail_str}"
                )

            nav = InlineKeyboardMarkup([
                [InlineKeyboardButton("🔄 Try Another Chain", callback_data="booster_mind_steps")],
                [InlineKeyboardButton("⚡ Booster Hub", callback_data="cmd_calc_booster")],
                [InlineKeyboardButton("🚀 Subject Quizzes", callback_data="cmd_quiz")]
            ])
            await update.message.reply_text(res_msg, reply_markup=nav, parse_mode="Markdown")
            return

    if user.id == PRIMARY_ADMIN_ID and context.user_data.get("awaiting_admin_password"):
        context.user_data["awaiting_admin_password"] = False
        stored_pass = get_stored_admin_password()
        
        if text.strip() == stored_pass:
            ADMIN_AUTH_SESSIONS[user.id] = time.time()
            await update.message.reply_text("🔓 **Master Admin Access Granted!**", parse_mode="Markdown")
            await admin_portal_command(update, context)
        else:
            context.user_data["awaiting_admin_password"] = True 
            await update.message.reply_text("❌ **Incorrect PIN!** Please try typing it again.", parse_mode="Markdown")
        return

    if user.id == PRIMARY_ADMIN_ID and context.user_data.get("awaiting_admin_ai_query"):
        context.user_data["awaiting_admin_ai_query"] = False
        raw_query = text or caption
        
        status_msg = await update.message.reply_text("🔍 *Searching Database & Crunching Intelligence...*", parse_mode="Markdown")
        
        try:
            res = await asyncio.to_thread(parse_and_execute_admin_query, raw_query)
            context.user_data["last_ai_query_result"] = res

            nav = [
                [InlineKeyboardButton("📥 Download Complete Report as PDF", callback_data="admin_ai_download_last_pdf")],
                [InlineKeyboardButton("🔄 Ask Another Query", callback_data="admin_ai_assistant_menu")],
                [InlineKeyboardButton("👑 Master Admin Portal (/him)", callback_data="admin_home")]
            ]
            
            try:
                await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=status_msg.message_id)
            except Exception:
                pass

            await safe_send_admin_intelligence(context.bot, update.effective_chat.id, res["summary_markdown"], reply_markup=InlineKeyboardMarkup(nav))
        except Exception as e:
            await update.message.reply_text(f"⚠️ Error running query: {e}")
        return

    if user.id == PRIMARY_ADMIN_ID and context.user_data.get("awaiting_sale_name"):
        context.user_data["awaiting_sale_name"] = False
        sale_name = text.strip() or "Special Discount Offer"
        context.user_data["sale_name"] = sale_name

        pct_buttons = []
        row = []
        for pct in DISCOUNT_OPTIONS:
            row.append(InlineKeyboardButton(f"💸 {pct}% OFF", callback_data=f"admin_sale_pct_{pct}"))
            if len(row) == 2:
                pct_buttons.append(row)
                row = []
        if row:
            pct_buttons.append(row)
        pct_buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="admin_sale_dashboard")])

        msg = (
            f"🏷 **Selected Sale Title:** `{sale_name}`\n\n"
            f"💸 **STEP 2/4: CHOOSE DISCOUNT PERCENTAGE**\n"
            f"• • • ✧ • • •\n"
            f"Please tap the percentage discount you want to offer on all VIP packs:"
        )
        await update.message.reply_text(msg, reply_markup=InlineKeyboardMarkup(pct_buttons), parse_mode="Markdown")
        return

    if user.id == PRIMARY_ADMIN_ID and context.user_data.get("awaiting_edit_annc_content"):
        annc_id = context.user_data.pop("awaiting_edit_annc_content")
        new_text = caption if (photo or video or voice or audio or doc or anim) else text
        media_id = photo.file_id if photo else (video.file_id if video else (voice.file_id if voice else (audio.file_id if audio else (doc.file_id if doc else (anim.file_id if anim else None)))))
        media_type = "photo" if photo else ("video" if video else ("voice" if voice else ("audio" if audio else ("document" if doc else ("animation" if anim else "text")))))

        success = await asyncio.to_thread(update_announcement_content, annc_id, new_text, media_id, media_type)
        if success:
            nav = InlineKeyboardMarkup([[InlineKeyboardButton("🔍 View Updated Post", callback_data=f"admin_view_pending_annc_{annc_id}")], [InlineKeyboardButton("🔙 Back to Menu", callback_data="admin_menu_comms")]])
            await update.message.reply_text(f"✅ **Content for Scheduled Post #{annc_id} updated successfully!**", reply_markup=nav, parse_mode="Markdown")
        else:
            await update.message.reply_text("❌ Error updating announcement content.")
        return

    if user.id == PRIMARY_ADMIN_ID and context.user_data.get("awaiting_edit_annc_time"):
        annc_id = context.user_data.pop("awaiting_edit_annc_time")
        try:
            scheduled_dt = datetime.strptime(text, "%Y-%m-%d %H:%M")
            ist = pytz.timezone("Asia/Kolkata")
            now_ist = datetime.now(ist).replace(tzinfo=None)
            if scheduled_dt <= now_ist:
                await update.message.reply_text("❌ Scheduled time must be in the future (IST)! Please try again:")
                return
            
            success = await asyncio.to_thread(update_announcement_time, annc_id, scheduled_dt)
            if success:
                nav = InlineKeyboardMarkup([[InlineKeyboardButton("🔍 View Post", callback_data=f"admin_view_pending_annc_{annc_id}")], [InlineKeyboardButton("🔙 Back to Menu", callback_data="admin_menu_comms")]])
                await update.message.reply_text(f"✅ **Publish Time for Post #{annc_id} updated to:** `{scheduled_dt.strftime('%Y-%m-%d %H:%M %p IST')}`!", reply_markup=nav, parse_mode="Markdown")
            else:
                await update.message.reply_text("❌ Error updating announcement time.")
        except ValueError:
            await update.message.reply_text("❌ Invalid format! Use `YYYY-MM-DD HH:MM` (e.g. `2026-08-14 18:30`):")
        return

    if user.id == PRIMARY_ADMIN_ID and context.user_data.get("awaiting_edit_live_broadcast"):
        annc_id = context.user_data.pop("awaiting_edit_live_broadcast")
        new_text = text or caption
        deliveries = await asyncio.to_thread(get_broadcast_deliveries, annc_id)
        
        await update.message.reply_text(f"⏳ **Live updating message in {len(deliveries)} users' chats...**")
        
        updated_count = 0
        for d in deliveries:
            try:
                await context.bot.edit_message_text(
                    chat_id=d['user_id'],
                    message_id=d['message_id'],
                    text=new_text,
                    parse_mode="Markdown"
                )
                updated_count += 1
                await asyncio.sleep(0.03)
            except Exception:
                try:
                    await context.bot.edit_message_caption(
                        chat_id=d['user_id'],
                        message_id=d['message_id'],
                        caption=new_text,
                        parse_mode="Markdown"
                    )
                    updated_count += 1
                    await asyncio.sleep(0.03)
                except Exception:
                    pass

        await asyncio.to_thread(update_announcement_content, annc_id, new_text, None, "text")
        nav = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back to Sent Logs", callback_data="admin_list_sent_annc_0")]])
        await update.message.reply_text(f"✅ **LIVE EDIT COMPLETE! Updated in {updated_count}/{len(deliveries)} users' chats.**", reply_markup=nav, parse_mode="Markdown")
        return

    if user.id == PRIMARY_ADMIN_ID and context.user_data.get("awaiting_admin_warning_msg_uid"):
        target_student_id = context.user_data.pop("awaiting_admin_warning_msg_uid")
        warning_notice = (
            f"⚠️ **OFFICIAL ADMINISTRATIVE WARNING** ⚠️\n"
            f"• • • ✧ • • •\n"
            f"Dear Student, an official warning has been issued to your account by Himanshu Sir.\n\n"
            f"📝 **Notice:**\n`{text or caption or '[Media Attached]'}`\n"
            f"⏰ **Timestamp:** `{datetime.now(pytz.timezone('Asia/Kolkata')).strftime('%d %b %Y, %I:%M %p IST')}`\n"
            f"• • • ✧ • • •\n"
            f"Please ensure compliance with platform rules to prevent suspension."
        )
        try:
            btn = InlineKeyboardMarkup([[InlineKeyboardButton("🚀 Return to Quiz Practice", callback_data="cmd_quiz")]])
            if voice:
                await context.bot.send_voice(chat_id=target_student_id, voice=voice.file_id, caption=warning_notice, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            elif photo:
                await context.bot.send_photo(chat_id=target_student_id, photo=photo.file_id, caption=warning_notice, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            elif video:
                await context.bot.send_video(chat_id=target_student_id, video=video.file_id, caption=warning_notice, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            elif audio:
                await context.bot.send_audio(chat_id=target_student_id, audio=audio.file_id, caption=warning_notice, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            elif doc:
                await context.bot.send_document(chat_id=target_student_id, document=doc.file_id, caption=warning_notice, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            elif anim:
                await context.bot.send_animation(chat_id=target_student_id, animation=anim.file_id, caption=warning_notice, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            else:
                await context.bot.send_message(chat_id=target_student_id, text=warning_notice, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            
            await update.message.reply_text(f"✅ **Warning delivered to student (`{target_student_id}`)!**", reply_markup=get_admin_nav_buttons(target_student_id), parse_mode="Markdown")
        except Exception as e:
            await update.message.reply_text(f"❌ **Failed to deliver warning:** {e}", reply_markup=get_admin_nav_buttons(target_student_id), parse_mode="Markdown")
        return

    if user.id == PRIMARY_ADMIN_ID and context.user_data.get("awaiting_admin_direct_msg_uid"):
        target_student_id = context.user_data.pop("awaiting_admin_direct_msg_uid")
        outbound_text = text or caption or ""
        header_text = (
            f"📩 **MESSAGE FROM HIMANSHU SIR / ADMIN**\n"
            f"• • • ✧ • • •\n"
            f"{outbound_text}\n"
            f"• • • ✧ • • •\n"
            f"💬 *Reply anytime via /askadmin if you have questions!*"
        )
        try:
            btn = InlineKeyboardMarkup([[InlineKeyboardButton("💬 Reply Back to Admin", callback_data="cmd_askadmin")]])
            if voice:
                await context.bot.send_voice(chat_id=target_student_id, voice=voice.file_id, caption=header_text, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            elif video:
                await context.bot.send_video(chat_id=target_student_id, video=video.file_id, caption=header_text, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            elif audio:
                await context.bot.send_audio(chat_id=target_student_id, audio=audio.file_id, caption=header_text, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            elif doc:
                await context.bot.send_document(chat_id=target_student_id, document=doc.file_id, caption=header_text, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            elif anim:
                await context.bot.send_animation(chat_id=target_student_id, animation=anim.file_id, caption=header_text, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            elif photo:
                await context.bot.send_photo(chat_id=target_student_id, photo=photo.file_id, caption=header_text, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            else:
                await context.bot.send_message(chat_id=target_student_id, text=header_text, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            
            await update.message.reply_text(f"✅ **Message sent to Student (`{target_student_id}`)!**", reply_markup=get_admin_nav_buttons(target_student_id), parse_mode="Markdown")
        except Exception as e:
            await update.message.reply_text(f"❌ **Failed to deliver message:** {e}", reply_markup=get_admin_nav_buttons(target_student_id), parse_mode="Markdown")
        return

    if user.id == PRIMARY_ADMIN_ID and context.user_data.get("awaiting_admin_reply_qid"):
        qid = context.user_data.pop("awaiting_admin_reply_qid")
        context.user_data.pop("active_reply_query_data", None)
        ist = pytz.timezone("Asia/Kolkata")
        now_str = datetime.now(ist).strftime("%Y-%m-%d %I:%M %p IST")

        reply_content = text or caption or ("[Voice Note]" if voice else ("[Audio]" if audio else ("[Video]" if video else ("[Document]" if doc else ("[Animation]" if anim else "[Photo Attachment]")))))

        conn = get_db()
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        cursor.execute(
            "UPDATE student_queries SET admin_reply = %s, status = 'RESOLVED', replied_at = %s WHERE id = %s RETURNING user_id, query_text",
            (reply_content, now_str, qid)
        )
        row = cursor.fetchone()
        conn.commit()
        cursor.close()
        release_db(conn)

        if row:
            student_uid = row["user_id"]
            user_msg = (
                f"💬 **RESPONSE FROM HIMANSHU SIR!**\n"
                f"• • • ✧ • • •\n"
                f"❓ **Your Question:**\n*\"{row['query_text'] or 'Media Query'}\"*\n\n"
                f"👨‍🏫 **Reply:**\n`{reply_content}`\n"
                f"• • • ✧ • • •"
            )
            try:
                btn = InlineKeyboardMarkup([[InlineKeyboardButton("💬 Reply Back to Admin", callback_data="cmd_askadmin")]])
                if voice:
                    await context.bot.send_voice(chat_id=student_uid, voice=voice.file_id, caption=user_msg, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
                elif video:
                    await context.bot.send_video(chat_id=student_uid, video=video.file_id, caption=user_msg, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
                elif audio:
                    await context.bot.send_audio(chat_id=student_uid, audio=audio.file_id, caption=user_msg, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
                elif doc:
                    await context.bot.send_document(chat_id=student_uid, document=doc.file_id, caption=user_msg, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
                elif anim:
                    await context.bot.send_animation(chat_id=student_uid, animation=anim.file_id, caption=user_msg, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
                elif photo:
                    await context.bot.send_photo(chat_id=student_uid, photo=photo.file_id, caption=user_msg, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
                else:
                    await context.bot.send_message(chat_id=student_uid, text=user_msg, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
                
                await update.message.reply_text(f"✅ **Reply sent to query #{qid} (Student ID `{student_uid}`)!**", reply_markup=get_admin_nav_buttons(student_uid), parse_mode="Markdown")
            except Exception as e:
                await update.message.reply_text(f"⚠️ Reply saved, but error delivering to user: {e}", reply_markup=get_admin_nav_buttons(student_uid), parse_mode="Markdown")
        return

    if context.user_data.get("awaiting_user_query"):
        context.user_data["awaiting_user_query"] = False
        ist = pytz.timezone("Asia/Kolkata")
        now_str = datetime.now(ist).strftime("%Y-%m-%d %I:%M %p IST")
        profile = get_user_profile(user.id) or {}
        name = profile.get("full_name", user.full_name)

        query_text_val = text or caption or ("🎙️ [Voice Note Query]" if voice else ("📷 [Photo Query]" if photo else ("🎬 [Video Query]" if video else ("🎵 [Audio Query]" if audio else ("📄 [Document Query]" if doc else "Media Query")))))
        
        photo_fid = photo.file_id if photo else None
        voice_fid = voice.file_id if voice else None
        video_fid = video.file_id if video else None
        audio_fid = audio.file_id if audio else None
        doc_fid = doc.file_id if doc else None
        
        media_type = "voice" if voice else ("photo" if photo else ("video" if video else ("audio" if audio else ("document" if doc else "text"))))

        conn = get_db()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO student_queries 
            (user_id, student_name, query_text, photo_file_id, voice_file_id, video_file_id, audio_file_id, doc_file_id, media_type, created_at) 
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (user.id, name, query_text_val, photo_fid, voice_fid, video_fid, audio_fid, doc_fid, media_type, now_str)
        )
        conn.commit()
        cursor.close()
        release_db(conn)

        try:
            admin_notice = (
                f"📩 **NEW STUDENT QUERY!**\n"
                f"👤 **Student:** {name} (`{user.id}`)\n"
                f"❓ **Query:** *\"{query_text_val}\"*"
            )
            btn = InlineKeyboardMarkup([[InlineKeyboardButton("📩 Inspect Support Threads", callback_data="admin_view_student_threads_0")]])
            
            if voice_fid:
                await context.bot.send_voice(chat_id=PRIMARY_ADMIN_ID, voice=voice_fid, caption=admin_notice, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            elif photo_fid:
                await context.bot.send_photo(chat_id=PRIMARY_ADMIN_ID, photo=photo_fid, caption=admin_notice, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            elif video_fid:
                await context.bot.send_video(chat_id=PRIMARY_ADMIN_ID, video=video_fid, caption=admin_notice, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            elif audio_fid:
                await context.bot.send_audio(chat_id=PRIMARY_ADMIN_ID, audio=audio_fid, caption=admin_notice, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            elif doc_fid:
                await context.bot.send_document(chat_id=PRIMARY_ADMIN_ID, document=doc_fid, caption=admin_notice, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
            else:
                await context.bot.send_message(chat_id=PRIMARY_ADMIN_ID, text=admin_notice, reply_markup=btn, parse_mode="Markdown", disable_notification=False)
        except Exception:
            pass

        await update.message.reply_text(
            "✅ **QUERY SENT!**\n\nHimanshu Sir has received your message and will reply shortly.",
            reply_markup=ReplyKeyboardRemove(),
            parse_mode="Markdown"
        )
        return

    if not await maintenance_guard(update, context): 
        return
    asyncio.create_task(asyncio.to_thread(log_user_activity_time, user.id, 10))

    if user.id == PRIMARY_ADMIN_ID and context.user_data.get("awaiting_admin_editname"):
        target_uid = context.user_data.pop("awaiting_admin_editname")
        asyncio.create_task(asyncio.to_thread(admin_update_user_name, target_uid, text))
        await update.message.reply_text(f"✅ **Student name updated to:** `{text}` for user `{target_uid}`!", reply_markup=get_admin_nav_buttons(target_uid), parse_mode="Markdown")
        return

    if user.id == PRIMARY_ADMIN_ID and context.user_data.get("awaiting_admin_search"):
        context.user_data["awaiting_admin_search"] = False
        all_u = await asyncio.to_thread(get_all_users)
        
        search_query = text.strip().lower()
        matches = [
            u for u in all_u if (
                search_query in str(u.get("user_id", "")).strip().lower()
                or search_query in str(u.get("student_id", "")).strip().lower() 
                or search_query in str(u.get("phone_number", "")).strip().lower() 
                or search_query in str(u.get("full_name", "")).strip().lower()
                or search_query in str(u.get("username", "")).strip().lower()
            )
        ]

        if not matches:
            back_btn = InlineKeyboardMarkup([
                [InlineKeyboardButton("🔍 New Search", callback_data="admin_search_prompt")], 
                [InlineKeyboardButton("👑 Master Admin Portal (/him)", callback_data="admin_home")]
            ])
            await update.message.reply_text(f"⚠️ No student record found matching: `{text}`", reply_markup=back_btn, parse_mode="Markdown")
            return

        keyboard = []
        for m in matches[:10]:
            clean_uid = m['user_id']
            sid = m.get("student_id") or f"USER_{clean_uid}"
            keyboard.append([InlineKeyboardButton(f"👤 {m['full_name']} (ID: {sid} | TG: {clean_uid})", callback_data=f"admin_inspect_u_{clean_uid}")])
        
        keyboard.append([InlineKeyboardButton("👑 Master Admin Portal (/him)", callback_data="admin_home")])
        await update.message.reply_text(f"🔍 **Search Results for '{text}':**", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
        return

    if context.user_data.get("awaiting_custom_feedback"):
        context.user_data["awaiting_custom_feedback"] = False
        
        if any(bad_word in text.lower() for bad_word in PROFANE_WORDS):
            await update.message.reply_text("🙏 Thank you for your feedback!", reply_markup=ReplyKeyboardRemove())
            return

        profile = await fetch_user_profile_fast(user.id)
        name = profile.get("full_name") if profile else user.full_name
        asyncio.create_task(asyncio.to_thread(save_student_feedback, user.id, name, text))
        await update.message.reply_text(f"🎉 **Feedback Received!** Thank you *{name}*:\n\n💬 *\"{text}\"*", reply_markup=ReplyKeyboardRemove(), parse_mode="Markdown")
        return

    if context.user_data.get("awaiting_broadcast"):
        context.user_data["awaiting_broadcast"] = False
        bc_type = context.user_data.get("broadcast_target", "all")
        users = await asyncio.to_thread(get_all_users)
        
        ist = pytz.timezone("Asia/Kolkata")
        now_ist = datetime.now(ist)
        
        target_uids = []
        for u in users:
            if u.get('is_banned') == 2 or u.get('is_banned') == 1: 
                continue
            
            if bc_type == "all":
                target_uids.append(u['user_id'])
                continue
                
            exp_str = u.get("vip_pass_expiry")
            if not exp_str: 
                continue
            
            exp_dt = None
            try:
                clean_exp = exp_str.replace(" IST", "").strip()
                exp_dt = datetime.strptime(clean_exp, "%Y-%m-%d %H:%M:%S")
                exp_dt = ist.localize(exp_dt) if exp_dt.tzinfo is None else exp_dt
            except Exception: 
                continue
            
            is_paid_user = u.get("paid_question_balance", 0) > 20 or u.get("payment_id") not in (None, 'DEMO_PASS', 'OFFICIAL_SUBSCRIBED')
            
            if bc_type == "paid" and exp_dt > now_ist and is_paid_user: 
                target_uids.append(u['user_id'])
            elif bc_type == "expiredpaid" and exp_dt <= now_ist and is_paid_user: 
                target_uids.append(u['user_id'])
            elif bc_type == "activedemo" and exp_dt > now_ist and not is_paid_user: 
                target_uids.append(u['user_id'])
            elif bc_type == "expireddemo" and exp_dt <= now_ist and not is_paid_user: 
                target_uids.append(u['user_id'])
            
        if not target_uids:
            await update.message.reply_text("⚠️ No users found in this target segment! Broadcast cancelled.", reply_markup=ReplyKeyboardRemove())
            return
            
        b_msg = (
            f"📢 **ANNOUNCEMENT FROM HIMANSHU SIR** 📢\n"
            f"• • • ✧ • • •\n\n"
            f"{text or caption}\n\n"
            f"• • • ✧ • • •\n"
            f"🚀 Tap **/quiz** to launch your daily session now!"
        )
        btn = InlineKeyboardMarkup([[InlineKeyboardButton("🚀 Launch Quiz Now", callback_data="cmd_quiz")]])
        
        media_fid = photo.file_id if photo else (video.file_id if video else (voice.file_id if voice else (audio.file_id if audio else (doc.file_id if doc else (anim.file_id if anim else None)))))
        m_type = "photo" if photo else ("video" if video else ("voice" if voice else ("audio" if audio else ("document" if doc else ("animation" if anim else "text")))))
        
        annc_id = await asyncio.to_thread(create_instant_broadcast_record, b_msg, media_fid, m_type, user.id)

        sent_count = await fast_concurrent_broadcast(
            bot=context.bot,
            user_ids=target_uids,
            text=b_msg,
            reply_markup=btn,
            photo=media_fid if m_type == "photo" else None,
            video=media_fid if m_type == "video" else None,
            voice=media_fid if m_type == "voice" else None,
            audio=media_fid if m_type == "audio" else None,
            document=media_fid if m_type == "document" else None,
            animation=media_fid if m_type == "animation" else None,
            media_type=m_type,
            annc_id=annc_id
        )
        
        keyboard = [
            [
                InlineKeyboardButton("✍️ Live Edit in Users' Chats", callback_data=f"admin_edit_sent_broadcast_prompt_{annc_id}"),
                InlineKeyboardButton("🗑 Live Unsend / Delete for All", callback_data=f"admin_delete_sent_broadcast_{annc_id}")
            ],
            [
                InlineKeyboardButton("📢 Live Sent Broadcasts History", callback_data="admin_list_sent_annc_0"),
                InlineKeyboardButton("👑 Master Admin Portal (/him)", callback_data="admin_home")
            ]
        ]
        
        labels = {
            "all": "ALL REGISTERED USERS",
            "paid": "ACTIVE PAID VIP USERS",
            "expiredpaid": "EXPIRED PAID USERS",
            "activedemo": "ACTIVE FREE DEMO USERS",
            "expireddemo": "EXPIRED FREE DEMO USERS"
        }
        
        await update.message.reply_text(
            f"✅ **Targeted Broadcast delivered fast with sound to {sent_count}/{len(target_uids)} {labels.get(bc_type, 'users')}!**\n\n"
            f"👇 **Quick Actions for this Broadcast:**",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="Markdown"
        )


async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    err_str = str(context.error)
    if "Message is not modified" in err_str:
        return
    logging.error(f"Exception caught in global error handler: {context.error}")


async def post_init(application: Application):
    try:
        await application.bot.delete_my_commands(scope=BotCommandScopeDefault())
        await application.bot.delete_my_commands(scope=BotCommandScopeAllPrivateChats())
        await application.bot.delete_my_commands(scope=BotCommandScopeAllGroupChats())
    except Exception as e:
        logging.warning(f"Note on command purge: {e}")

    allowed_commands = [
        BotCommand("quiz", "🚀 Start Quiz (Computer/English/GK)"),
        BotCommand("scorekeeper", "📊 SSC CGL Mains & Multi-Exam Scorekeeper + Predictor"),
        BotCommand("log", "⚡ Quick-Log Mock Score in 1 Line"),
        BotCommand("typing", "⌨️ Daily 600-Word Paper-to-Screen Typing Material"),
        BotCommand("booster", "⚡ Dynamic Math Calculation Booster"),
        BotCommand("myplan", "💵 Subscriptions"),
        BotCommand("plans", "💳 VIP Payment Plans"),
        BotCommand("askadmin", "💬 Secret Communication with Admin"),
        BotCommand("admininfo", "👨‍🏫 About Himanshu Sir & Channels"),
        BotCommand("pdfreport", "📄 Export Academic PDF Report"),
        BotCommand("wrongquestions", "❌ View Wrong Questions"),
        BotCommand("unattemptedquestions", "⏭️ View Unattempted Questions"),
        BotCommand("attemptedquestions", "🎯 View Attempted Questions"),
        BotCommand("savedquestions", "💾 View Bookmarked Questions"),
        BotCommand("myprofile", "👤 View Student Profile"),
        BotCommand("editprofile", "✏️ Edit Profile Details"),
        BotCommand("mywholestate", "📊 View Performance & Rank"),
        BotCommand("toppername", "🏆 Global Leaderboard"),
        BotCommand("feedback", "💬 Submit Feedback"),
        BotCommand("reviews", "📖 View Student Reviews"),
        BotCommand("invite", "🤝 Invite Friends (+10 Quota)"),
        BotCommand("pause", "⏸️ Pause Current Running Quiz"),
        BotCommand("resume", "▶️ Resume Paused Quiz"),
        BotCommand("stop", "🛑 Stop Quiz Completely"),
        BotCommand("help", "🤖 Show Command Directory")
    ]
    
    await application.bot.set_my_commands(allowed_commands, scope=BotCommandScopeDefault())
    await application.bot.set_my_commands(allowed_commands, scope=BotCommandScopeAllPrivateChats())

    try:
        admin_commands = [
            BotCommand("him", "👑 Open Master Admin Portal"),
            BotCommand("admin", "👑 Master Dashboard"),
            BotCommand("ask", "🧠 Ask Admin AI Intelligence"),
            BotCommand("ai", "🧠 Omniscient Query Engine")
        ] + allowed_commands
        await application.bot.set_my_commands(admin_commands, scope=BotCommandScopeChat(chat_id=PRIMARY_ADMIN_ID))
    except Exception as e:
        logging.warning(f"Admin command scope setup note: {e}")


def build_application() -> Application:
    init_db()
    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .concurrent_updates(True)
        .build()
    )

    app.add_handler(get_onboarding_handler())

    annc_conv_handler = ConversationHandler(
        entry_points=[CallbackQueryHandler(start_announcement_schedule, pattern="^admin_schedule_annc$")],
        states={
            ANNC_CONTENT: [MessageHandler(filters.ALL & ~filters.COMMAND, receive_announcement_content)],
            ANNC_DATETIME: [MessageHandler(filters.TEXT & ~filters.COMMAND, finalize_announcement_schedule)],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_admin_action),
            CallbackQueryHandler(admin_callback_handler, pattern="^admin_")
        ],
        per_user=True,
        per_chat=True
    )

    app.add_handler(annc_conv_handler)

    # Register /scorekeeper & /log handlers + DB tables
    register_scorekeeper_handlers(app)

    app.add_handler(CommandHandler("typing", typing_command))
    app.add_handler(CallbackQueryHandler(typing_router, pattern="^(tmenu_|tget_|cmd_typing_menu)"))

    app.add_handler(CommandHandler("ask", direct_admin_ask_command))
    app.add_handler(CommandHandler("ai", direct_admin_ask_command))
    app.add_handler(CommandHandler("query", direct_admin_ask_command))

    app.add_handler(CommandHandler("quiz", strict_quiz_command_guard))
    app.add_handler(CommandHandler("booster", launch_booster_menu))
    app.add_handler(CommandHandler("myplan", myplan_command))
    app.add_handler(CommandHandler("plans", plans_command))
    app.add_handler(CommandHandler("askadmin", askadmin_command))
    app.add_handler(CommandHandler("admininfo", admininfo_command))
    app.add_handler(CommandHandler("pause", pause_quiz_command))
    app.add_handler(CommandHandler("resume", resume_quiz_command))
    app.add_handler(CommandHandler("stop", stop_quiz_command))
    app.add_handler(CommandHandler("savedquestions", saved_questions_command))
    app.add_handler(CommandHandler("pdfreport", pdfreport_command))
    app.add_handler(CommandHandler("wrongquestions", wrongquestions_command))
    app.add_handler(CommandHandler("attemptedquestions", attemptedquestions_command))
    app.add_handler(CommandHandler("unattemptedquestions", unattemptedquestions_command))
    app.add_handler(CommandHandler("myprofile", myprofile_command))
    app.add_handler(CommandHandler("editprofile", editprofile_command))
    app.add_handler(CommandHandler("mywholestate", wholestate_command))
    app.add_handler(CommandHandler("toppername", toppers_command))
    app.add_handler(CommandHandler("toppersname", toppers_command))
    app.add_handler(CommandHandler("feedback", feedback_command))
    app.add_handler(CommandHandler("reviews", viewfeedbacks_command))
    app.add_handler(CommandHandler("viewfeedbacks", viewfeedbacks_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("invite", referral_command))
    
    app.add_handler(CommandHandler("him", admin_portal_command))
    app.add_handler(CommandHandler("admin", admin_portal_command))
    app.add_handler(CommandHandler("admit", admin_portal_command))

    app.add_handler(CallbackQueryHandler(quiz_extended_router, pattern="^(cmd_calc_booster|booster_|bop_|bopdiff_|bstep_|bmode_|qsubj_|qeng_|qsubopt_|qengopt_|qtopic_|qlang_|qcombo_|qpass_|qinterrupt_|cmd_prompt_submit_quiz|qfinal_submit_)"))
    
    app.add_handler(CallbackQueryHandler(pdf_step_handler, pattern="^(pdfsubj_|pdftype_|pdftime_)"))
    app.add_handler(CallbackQueryHandler(admin_view_user_payments_callback, pattern="^admin_view_payments_"))
    app.add_handler(CallbackQueryHandler(admin_grant_plan_menu_callback, pattern="^admin_grant_menu_"))
    app.add_handler(CallbackQueryHandler(admin_execute_grant_callback, pattern="^admin_exec_grant_"))
    
    app.add_handler(CallbackQueryHandler(admin_callback_handler, pattern="^(admin_|audit_|genpdf_|adminkp_)"))
    
    app.add_handler(CallbackQueryHandler(button_router, pattern="^cmd_|^fb_|^trigger_start|^buy_plan_|^userkp_|^login_|^reviews_page_|^dl_single_quiz_pdf_"))

    app.add_handler(ChatMemberHandler(track_chat_member_updates, ChatMemberHandler.MY_CHAT_MEMBER))

    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, handle_text_messages))
    app.add_handler(PollAnswerHandler(handle_poll_answer))
    app.add_error_handler(global_error_handler)

    return app