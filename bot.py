import asyncio
import copy
import html
import logging
import os
import signal
import time
from aiohttp import web

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MessageOriginChannel,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, RetryAfter
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from database import DEFAULT_CHANNEL_CONFIG, TEMPLATE_PRESETS, Database
from helpers import build_caption_and_markup, build_preview, parse_buttons

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
OWNER_ID = int(os.environ.get("OWNER_ID", "0"))

if not BOT_TOKEN or not OWNER_ID:
    raise ValueError("BOT_TOKEN aur OWNER_ID environment variables set karo!")

db = Database()
fsub_cache = {}  # user_id -> timestamp (60s TTL cache for fast UI)


# ----------------- FSUB & ACCESS CHECK -----------------

async def check_user_fsub(bot, user_id: int) -> list:
    if user_id == OWNER_ID or not db.fsub_channels:
        return []

    now = time.time()
    if fsub_cache.get(user_id, 0) > now:
        return []

    missing = []
    for ch in db.fsub_channels:
        try:
            member = await bot.get_chat_member(ch["id"], user_id)
            if member.status in ("left", "kicked"):
                missing.append(ch)
        except Exception:
            # Agar bot us FSub channel me admin nahi ya error aaye toh skip na kare ya safe handle kare
            missing.append(ch)

    if not missing:
        fsub_cache[user_id] = now + 60
    return missing


def fsub_markup(missing_channels: list):
    rows = []
    for idx, ch in enumerate(missing_channels, 1):
        rows.append([InlineKeyboardButton(f"📢 Join {ch['title']}", url=ch["url"])])
    rows.append([InlineKeyboardButton("🔄 I Joined / Verify", callback_data="verify_fsub")])
    return InlineKeyboardMarkup(rows)


async def ensure_access(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    if not user:
        return False

    if user.id in db.banned_users and user.id != OWNER_ID:
        if update.callback_query:
            await update.callback_query.answer("🚫 Aap Bot se Banned hain.", show_alert=True)
        elif update.message:
            await update.message.reply_text("🚫 Aapko is bot se ban kiya gaya hai.")
        return False

    await db.register_user(user.id, user.first_name, user.username)

    missing = await check_user_fsub(context.bot, user.id)
    if missing:
        text = (
            "🔒 <b>Access Locked!</b>\n\n"
            "Is bot ko free me use karne ke liye pehle niche diye <b>Channel(s)</b> join karo, "
            "phir <b>🔄 I Joined / Verify</b> dabao:"
        )
        kb = fsub_markup(missing)
        if update.callback_query:
            await update.callback_query.answer("Pehle required channel join karo!", show_alert=True)
            try:
                await update.callback_query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
            except BadRequest:
                pass
        elif update.message:
            await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return False

    return True


# ----------------- UI KEYBOARDS -----------------

def main_menu_keyboard(user_id: int):
    rows = [
        [InlineKeyboardButton("⚙️ My Channels Panel", callback_data="panel")],
        [InlineKeyboardButton("➕ Connect Channel", callback_data="add_ch")],
        [
            InlineKeyboardButton("📊 My Stats", callback_data="my_stats"),
            InlineKeyboardButton("📖 Help & Tags", callback_data="help"),
        ],
    ]
    if user_id == OWNER_ID:
        rows.append([InlineKeyboardButton("👑 Owner Admin Panel", callback_data="adm_panel")])
    return InlineKeyboardMarkup(rows)


def channel_panel_keyboard(chat_id: int, cfg: dict):
    en_txt = "🟢 Status: ON" if cfg.get("enabled", True) else "🔴 Status: OFF"
    mode_txt = "🔄 Replace" if cfg.get("mode", "replace") == "replace" else "➕ Append"
    font_map = {"normal": "Normal", "smallcaps": "SᴍᴀʟʟCᴀᴘs", "bold": "Bold", "mono": "Mono"}
    font_txt = f"🔤 Font: {font_map.get(cfg.get('font_style', 'normal'), 'Normal')}"

    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(en_txt, callback_data=f"tgl_en:{chat_id}"),
            InlineKeyboardButton(mode_txt, callback_data=f"tgl_mode:{chat_id}"),
        ],
        [
            InlineKeyboardButton("✨ Quick Templates", callback_data=f"presets:{chat_id}"),
            InlineKeyboardButton("📝 Custom Template", callback_data=f"set_tpl:{chat_id}"),
        ],
        [
            InlineKeyboardButton("🔘 URL Buttons", callback_data=f"set_btn:{chat_id}"),
            InlineKeyboardButton(font_txt, callback_data=f"tgl_font:{chat_id}"),
        ],
        [
            InlineKeyboardButton("🚫 Filters & Min-Size", callback_data=f"flt:{chat_id}"),
            InlineKeyboardButton("🎬 Media Types", callback_data=f"med:{chat_id}"),
        ],
        [
            InlineKeyboardButton("👀 Live Preview", callback_data=f"prv:{chat_id}"),
            InlineKeyboardButton("📋 Clone Settings", callback_data=f"clone:{chat_id}"),
        ],
        [
            InlineKeyboardButton("♻️ Reset Default", callback_data=f"rst:{chat_id}"),
            InlineKeyboardButton("🗑 Remove", callback_data=f"del_ch:{chat_id}"),
        ],
        [InlineKeyboardButton("🔙 Back to Channels", callback_data="panel")],
    ])


def filters_keyboard(chat_id: int, cfg: dict):
    lnk = "✅" if cfg.get("strip_links", True) else "❌"
    usr = "✅" if cfg.get("strip_usernames", True) else "❌"
    min_mb = cfg.get("min_size_mb", 0)
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(f"🔗 Strip Links {lnk}", callback_data=f"tgl_lnk:{chat_id}"),
            InlineKeyboardButton(f"👤 Strip @User {usr}", callback_data=f"tgl_usr:{chat_id}"),
        ],
        [
            InlineKeyboardButton("🗑 Remove Words", callback_data=f"set_rm:{chat_id}"),
            InlineKeyboardButton("✏️ Replace Words", callback_data=f"set_rep:{chat_id}"),
        ],
        [
            InlineKeyboardButton("⏭ Ignore Words", callback_data=f"set_ign:{chat_id}"),
            InlineKeyboardButton(f"📏 Min Size: {min_mb}MB", callback_data=f"set_min:{chat_id}"),
        ],
        [InlineKeyboardButton("🔙 Back", callback_data=f"ch:{chat_id}")],
    ])


def media_keyboard(chat_id: int, cfg: dict):
    m = cfg.get("media_types", {})
    ic = lambda k: "✅" if m.get(k, False) else "❌"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(f"🎥 Video {ic('video')}", callback_data=f"tgl_m:video:{chat_id}"),
            InlineKeyboardButton(f"📁 Document {ic('document')}", callback_data=f"tgl_m:document:{chat_id}"),
        ],
        [
            InlineKeyboardButton(f"🖼 Photo {ic('photo')}", callback_data=f"tgl_m:photo:{chat_id}"),
            InlineKeyboardButton(f"🎵 Audio {ic('audio')}", callback_data=f"tgl_m:audio:{chat_id}"),
        ],
        [InlineKeyboardButton(f"🎞 GIF/Anim {ic('animation')}", callback_data=f"tgl_m:animation:{chat_id}")],
        [InlineKeyboardButton("🔙 Back", callback_data=f"ch:{chat_id}")],
    ])


def admin_panel_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔒 Manage FSub Channels", callback_data="adm_fsub")],
        [InlineKeyboardButton("📢 Broadcast to All Users", callback_data="adm_bcast")],
        [
            InlineKeyboardButton("🚫 Ban User", callback_data="adm_ban"),
            InlineKeyboardButton("✅ Unban User", callback_data="adm_unban"),
        ],
        [InlineKeyboardButton("📊 Global Bot Stats", callback_data="adm_stats")],
        [InlineKeyboardButton("🏠 Main Menu", callback_data="home")],
    ])


# ----------------- COMMANDS -----------------

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("awaiting", None)
    if not await ensure_access(update, context):
        return
    user = update.effective_user
    await update.message.reply_text(
        f"👋 <b>Welcome {html.escape(user.first_name)}!</b>\n\n"
        "Main ek <b>Ultra-Fast Advanced Auto-Caption Bot</b> hoon.\n"
        "Apne channels me mujhe <b>Admin</b> banao — main automatic setup ho jaunga aur har post pe Pro Caption + Buttons laga dunga!\n\n"
        "👇 Niche se shuru karo:",
        parse_mode=ParseMode.HTML,
        reply_markup=main_menu_keyboard(user.id),
    )


async def cmd_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_access(update, context):
        return
    await show_user_channels(update, context, is_edit=False)


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    st = db.get_global_stats()
    await update.message.reply_text(
        f"👑 <b>Owner Admin Panel</b>\n\n"
        f"👥 Users: <code>{st['total_users']}</code> | 📢 Channels: <code>{st['total_channels']}</code>\n"
        f"✍️ Captioned: <code>{st['total_captioned']}</code> | 🔒 FSub: <code>{st['fsub_count']}</code>",
        parse_mode=ParseMode.HTML,
        reply_markup=admin_panel_keyboard(),
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_access(update, context):
        return
    await update.message.reply_text(get_help_text(), parse_mode=ParseMode.HTML)


def get_help_text():
    return (
        "📖 <b>Smart Placeholders (Tags):</b>\n\n"
        "• <code>{clean_name}</code> — Clean File Name\n"
        "• <code>{small_name}</code> — Sᴍᴀʟʟ Cᴀᴘs Clean Name\n"
        "• <code>{file_name}</code> — Original File Name\n"
        "• <code>{file_size}</code> — Size (MB/GB)\n"
        "• <code>{duration}</code> — Duration (01:45:00)\n"
        "• <code>{quality}</code> — 4K, 1080p, 720p, WEB-DL\n"
        "• <code>{codec}</code> — HEVC, x264, 10bit\n"
        "• <code>{year}</code> — Movie Year (2025)\n"
        "• <code>{season_ep}</code> — Episode (S01E05)\n"
        "• <code>{language}</code> — Hindi, Dual Audio, etc.\n"
        "• <code>{ext}</code> — MKV, MP4, PDF...\n"
        "• <code>{hashtags}</code> — Auto #Tags\n"
        "• <code>{caption}</code> — Filtered Original Caption\n"
        "• <code>{channel_title}</code> / <code>{channel_username}</code>\n\n"
        "💡 <b>Easy Tip:</b> Type nahi karna toh Channel Settings me <b>✨ Quick Templates</b> use karo!"
    )


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("awaiting", None)
    await update.message.reply_text("❌ Cancelled.", reply_markup=main_menu_keyboard(update.effective_user.id))


async def cmd_addchannel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_access(update, context):
        return
    if not context.args:
        await update.message.reply_text("Usage: <code>/addchannel -1001234567890</code> (ya post forward karo)", parse_mode=ParseMode.HTML)
        return
    await connect_channel_helper(update, context, context.args[0])


# ----------------- AUTO-CONNECT ON ADMIN ADD -----------------

async def handle_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mcm = update.my_chat_member
    if not mcm or mcm.chat.type != "channel":
        return

    new_m = mcm.new_chat_member
    adder = mcm.from_user
    if not adder:
        return

    if new_m.status in ("administrator", "creator"):
        if new_m.status == "administrator" and not getattr(new_m, "can_edit_messages", False):
            try:
                await context.bot.send_message(
                    adder.id,
                    f"⚠️ Aapne mujhe <b>{html.escape(mcm.chat.title or 'Channel')}</b> me add kiya, "
                    "par <b>Edit Messages</b> permission OFF hai! Use ON karein.",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass
            return

        await db.register_user(adder.id, adder.first_name, adder.username)
        await db.add_channel(mcm.chat.id, mcm.chat.title or str(mcm.chat.id), adder.id, mcm.chat.username or "")
        try:
            await context.bot.send_message(
                adder.id,
                f"🎉 <b>Auto-Connected!</b>\n\n"
                f"📢 Channel: <b>{html.escape(mcm.chat.title or str(mcm.chat.id))}</b>\n"
                f"Ab niche tap karke template aur buttons set karo:",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("⚙️ Configure Channel", callback_data=f"ch:{mcm.chat.id}")],
                ]),
            )
        except Exception:
            pass
    elif new_m.status in ("left", "kicked"):
        await db.delete_channel(mcm.chat.id)


# ----------------- PANEL HELPERS -----------------

async def show_user_channels(update: Update, context: ContextTypes.DEFAULT_TYPE, is_edit: bool = True):
    uid = update.effective_user.id
    channels = db.get_user_channels(uid)
    rows = [
        [InlineKeyboardButton(
            f"{'🟢' if ch.get('enabled', True) else '🔴'} {ch.get('title', ch['_id'])}",
            callback_data=f"ch:{ch['_id']}",
        )]
        for ch in channels
    ]
    rows.append([InlineKeyboardButton("➕ Connect New Channel", callback_data="add_ch")])
    rows.append([InlineKeyboardButton("🏠 Main Menu", callback_data="home")])
    text = (
        "📢 <b>Your Connected Channels:</b>\nSelect karo:"
        if channels
        else "❌ Aapne abhi koi channel connect nahi kiya.\n\nBot ko apne channel me <b>Admin</b> banao ya <b>➕ Connect New Channel</b> dabao!"
    )
    if is_edit:
        await update.callback_query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows))
    else:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows))


def format_channel_overview(chat_id: int, cfg: dict) -> str:
    title = html.escape(cfg.get("title", str(chat_id)))
    btn_st = "Set ✅" if cfg.get("buttons") else "None ❌"
    posts = cfg.get("captioned_count", 0)
    return (
        f"⚙️ <b>Channel:</b> {title}\n"
        f"🆔 <code>{chat_id}</code> | ✍️ Captioned: <code>{posts}</code>\n"
        f"🔘 <b>Buttons:</b> {btn_st} | 📏 <b>Min Size:</b> {cfg.get('min_size_mb', 0)}MB\n\n"
        f"📝 <b>Current Template:</b>\n<pre>{html.escape(cfg.get('template', ''))}</pre>"
    )


# ----------------- CALLBACK HANDLERS -----------------

async def handle_callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = query.from_user
    data = query.data

    if data == "verify_fsub":
        fsub_cache.pop(user.id, None)
        missing = await check_user_fsub(context.bot, user.id)
        if missing:
            await query.answer("❌ Abhi bhi saare channels join nahi kiye!", show_alert=True)
            return
        await query.answer("✅ Verified!", show_alert=False)
        await query.edit_message_text(
            f"🎉 <b>Welcome {html.escape(user.first_name)}!</b>\nVerification complete. Ab aap bot use kar sakte ho:",
            parse_mode=ParseMode.HTML,
            reply_markup=main_menu_keyboard(user.id),
        )
        return

    if not await ensure_access(update, context):
        return
    await query.answer()

    # Main Navigation
    if data == "home":
        context.user_data.pop("awaiting", None)
        await query.edit_message_text(
            "🏠 <b>Main Menu</b>", parse_mode=ParseMode.HTML, reply_markup=main_menu_keyboard(user.id)
        )
        return

    if data == "panel":
        context.user_data.pop("awaiting", None)
        await show_user_channels(update, context, is_edit=True)
        return

    if data == "add_ch":
        context.user_data["awaiting"] = ("add_ch", None)
        await query.edit_message_text(
            "➕ <b>Channel Connect Karo (Super Easy)</b>\n\n"
            "<b>Method 1 (Fastest):</b> Apne channel me jaake is Bot ko <b>Admin</b> banao (<i>Edit Messages</i> ON) — Bot khud connect ho jayega!\n\n"
            "<b>Method 2:</b> Bot ko Admin banane ke baad apne channel ka koi bhi ek post mujhe yahan <b>Forward</b> kar do (ya ID `-100xxxx` bhejo).\n\n"
            "Cancel: /cancel",
            parse_mode=ParseMode.HTML,
        )
        return

    if data == "my_stats":
        chs = db.get_user_channels(user.id)
        total_p = sum(c.get("captioned_count", 0) for c in chs)
        await query.edit_message_text(
            f"📊 <b>Your Statistics</b>\n\n"
            f"📢 Connected Channels: <code>{len(chs)}</code>\n"
            f"✍️ Total Posts Captioned: <code>{total_p}</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Main Menu", callback_data="home")]]),
        )
        return

    if data == "help":
        await query.edit_message_text(
            get_help_text(),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Main Menu", callback_data="home")]]),
        )
        return

    # ---------- OWNER ADMIN PANEL ----------
    if data.startswith("adm_"):
        if user.id != OWNER_ID:
            return
        if data == "adm_panel":
            context.user_data.pop("awaiting", None)
            st = db.get_global_stats()
            await query.edit_message_text(
                f"👑 <b>Owner Admin Panel</b>\n\n"
                f"👥 Users: <code>{st['total_users']}</code> | 📢 Channels: <code>{st['total_channels']}</code>\n"
                f"✍️ Captioned: <code>{st['total_captioned']}</code> | 🔒 FSub: <code>{st['fsub_count']}</code>",
                parse_mode=ParseMode.HTML,
                reply_markup=admin_panel_keyboard(),
            )
        elif data == "adm_fsub":
            rows = [
                [InlineKeyboardButton(f"🗑 Remove: {c['title']}", callback_data=f"adm_del_fsub:{c['id']}")]
                for c in db.fsub_channels
            ]
            rows.append([InlineKeyboardButton("➕ Add FSub Channel", callback_data="adm_add_fsub")])
            rows.append([InlineKeyboardButton("🔙 Back", callback_data="adm_panel")])
            f_list = "\n".join(f"• <b>{html.escape(c['title'])}</b> (<code>{c['id']}</code>)" for c in db.fsub_channels) or "None"
            await query.edit_message_text(
                f"🔒 <b>Force Subscribe Channels:</b>\n\n{f_list}\n\n"
                "⚠️ <i>Note: Bot ko FSub channel me Admin zaroor banana.</i>",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(rows),
            )
        elif data == "adm_add_fsub":
            context.user_data["awaiting"] = ("adm_fsub", None)
            await query.edit_message_text(
                "🔒 <b>Add FSub Channel</b>\n\n"
                "Bot ko apne FSub channel me <b>Admin</b> banao, phir us channel se koi post yahan <b>Forward</b> karo (ya `@username` / `-100id` bhejo).\n\n"
                "Cancel: /cancel",
                parse_mode=ParseMode.HTML,
            )
        elif data.startswith("adm_del_fsub:"):
            fid = int(data.split(":")[1])
            await db.remove_fsub_channel(fid)
            fsub_cache.clear()
            await query.edit_message_text("🗑 FSub Channel removed!", reply_markup=admin_panel_keyboard())
        elif data == "adm_bcast":
            context.user_data["awaiting"] = ("adm_bcast", None)
            await query.edit_message_text(
                "📢 <b>Broadcast Mode</b>\n\nAb mujhe koi bhi message (Text, Photo, Video, Buttons) bhejo — main use saare users ko bhej dunga.\nCancel: /cancel",
                parse_mode=ParseMode.HTML,
            )
        elif data == "adm_ban":
            context.user_data["awaiting"] = ("adm_ban", None)
            await query.edit_message_text("🚫 Ban karne ke liye User ID bhejo (Cancel: /cancel):")
        elif data == "adm_unban":
            context.user_data["awaiting"] = ("adm_unban", None)
            await query.edit_message_text("✅ Unban karne ke liye User ID bhejo (Cancel: /cancel):")
        elif data == "adm_stats":
            st = db.get_global_stats()
            await query.edit_message_text(
                f"📊 <b>Global Stats</b>\n\n"
                f"👥 Total Users: <code>{st['total_users']}</code>\n"
                f"🚫 Banned Users: <code>{len(db.banned_users)}</code>\n"
                f"📢 Total Channels: <code>{st['total_channels']}</code>\n"
                f"✍️ Total Captioned: <code>{st['total_captioned']}</code>",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="adm_panel")]]),
            )
        return

    # ---------- CHANNEL SPECIFIC ----------
    parts = data.split(":")
    action = parts[0]

    # Verify channel ownership
    if action in ("tgl_m", "apply_p", "clone_do"):
        chat_id = int(parts[2])
    else:
        chat_id = int(parts[1])

    cfg = db.get_channel_fast(chat_id)
    if not cfg or (cfg.get("owner_id") != user.id and user.id != OWNER_ID):
        await query.edit_message_text("❌ Channel nahi mila ya aapka access nahi hai.", reply_markup=main_menu_keyboard(user.id))
        return

    if action == "ch":
        context.user_data.pop("awaiting", None)
        await query.edit_message_text(
            format_channel_overview(chat_id, cfg),
            parse_mode=ParseMode.HTML,
            reply_markup=channel_panel_keyboard(chat_id, cfg),
        )
    elif action == "tgl_en":
        await db.update_channel(chat_id, {"enabled": not cfg.get("enabled", True)})
        await query.edit_message_reply_markup(reply_markup=channel_panel_keyboard(chat_id, cfg))
    elif action == "tgl_mode":
        new_m = "append" if cfg.get("mode", "replace") == "replace" else "replace"
        await db.update_channel(chat_id, {"mode": new_m})
        await query.edit_message_reply_markup(reply_markup=channel_panel_keyboard(chat_id, cfg))
    elif action == "tgl_font":
        order = ["normal", "smallcaps", "bold", "mono"]
        curr = cfg.get("font_style", "normal")
        nxt = order[(order.index(curr) + 1) % len(order)] if curr in order else "normal"
        await db.update_channel(chat_id, {"font_style": nxt})
        await query.edit_message_reply_markup(reply_markup=channel_panel_keyboard(chat_id, cfg))
    elif action == "presets":
        rows = [
            [InlineKeyboardButton(p["name"], callback_data=f"apply_p:{idx}:{chat_id}")]
            for idx, p in enumerate(TEMPLATE_PRESETS)
        ]
        rows.append([InlineKeyboardButton("🔙 Back", callback_data=f"ch:{chat_id}")])
        await query.edit_message_text(
            "✨ <b>One-Tap Pro Templates:</b>\nPasand ka style select karo:",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(rows),
        )
    elif action == "apply_p":
        p_idx = int(parts[1])
        await db.update_channel(chat_id, {"template": TEMPLATE_PRESETS[p_idx]["template"]})
        await query.edit_message_text(
            f"✅ <b>{TEMPLATE_PRESETS[p_idx]['name']}</b> applied!\n\n" + format_channel_overview(chat_id, cfg),
            parse_mode=ParseMode.HTML,
            reply_markup=channel_panel_keyboard(chat_id, cfg),
        )
    elif action == "set_tpl":
        context.user_data["awaiting"] = ("tpl", chat_id)
        await query.edit_message_text(
            "📝 <b>Apna Custom Template Bhejo:</b>\n"
            "(Tags dekhne ke liye /help dekho, ya /cancel karo)",
            parse_mode=ParseMode.HTML,
        )
    elif action == "set_btn":
        context.user_data["awaiting"] = ("btn", chat_id)
        await query.edit_message_text(
            "🔘 <b>URL Buttons Format:</b>\n\n"
            "<code>Join Main - https://t.me/channel1</code>\n"
            "Same row me 2 buttons:\n"
            "<code>Updates - https://t.me/c1 | Backup - https://t.me/c2</code>\n\n"
            "Hatane ke liye <code>clear</code> bhejo. Cancel: /cancel",
            parse_mode=ParseMode.HTML,
        )
    elif action == "flt":
        rm = ", ".join(cfg.get("remove_words", [])) or "None"
        rep = ", ".join(f"{k}=>{v}" for k, v in cfg.get("replace_words", {}).items()) or "None"
        ign = ", ".join(cfg.get("ignore_words", [])) or "None"
        await query.edit_message_text(
            f"🚫 <b>Advanced Filters</b>\n\n"
            f"🗑 <b>Remove:</b> <code>{html.escape(rm)}</code>\n"
            f"✏️ <b>Replace:</b> <code>{html.escape(rep)}</code>\n"
            f"⏭ <b>Ignore Post Words:</b> <code>{html.escape(ign)}</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=filters_keyboard(chat_id, cfg),
        )
    elif action == "tgl_lnk":
        await db.update_channel(chat_id, {"strip_links": not cfg.get("strip_links", True)})
        await query.edit_message_reply_markup(reply_markup=filters_keyboard(chat_id, cfg))
    elif action == "tgl_usr":
        await db.update_channel(chat_id, {"strip_usernames": not cfg.get("strip_usernames", True)})
        await query.edit_message_reply_markup(reply_markup=filters_keyboard(chat_id, cfg))
    elif action == "set_rm":
        context.user_data["awaiting"] = ("rm_words", chat_id)
        await query.edit_message_text("🗑 Comma se separate karke words bhejo jo hatane hain (ya `clear`):")
    elif action == "set_rep":
        context.user_data["awaiting"] = ("rep_words", chat_id)
        await query.edit_message_text("✏️ Har line me `old => new` bhejo (ya `clear`):")
    elif action == "set_ign":
        context.user_data["awaiting"] = ("ign_words", chat_id)
        await query.edit_message_text(
            "⏭ <b>Ignore Words:</b>\nJin posts me ye words honge unpe auto-caption nahi lagega (e.g. `#promo, #ad`). Comma se separate karke bhejo (ya `clear`):"
        )
    elif action == "set_min":
        context.user_data["awaiting"] = ("min_size", chat_id)
        await query.edit_message_text("📏 Minimum file size **MB** me number bhejo (e.g. `10` ya off karne ke liye `0`):")
    elif action == "med":
        await query.edit_message_text(
            "🎬 <b>Media Types Choose Karo:</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=media_keyboard(chat_id, cfg),
        )
    elif action == "tgl_m":
        mtype = parts[1]
        mt = cfg.get("media_types", {})
        mt[mtype] = not mt.get(mtype, False)
        await db.update_channel(chat_id, {"media_types": mt})
        await query.edit_message_reply_markup(reply_markup=media_keyboard(chat_id, cfg))
    elif action == "prv":
        cap, mk = build_preview(cfg, cfg.get("title", "Channel"))
        await context.bot.send_message(
            user.id,
            f"👀 <b>Live Preview:</b>\n\n{cap}",
            parse_mode=ParseMode.HTML,
            reply_markup=mk,
        )
    elif action == "clone":
        others = [c for c in db.get_user_channels(user.id) if c["_id"] != chat_id]
        if not others:
            await query.answer("Clone karne ke liye kam se kam 2 channels chahiye!", show_alert=True)
            return
        rows = [
            [InlineKeyboardButton(f"📥 Copy FROM: {c.get('title')}", callback_data=f"clone_do:{c['_id']}:{chat_id}")]
            for c in others
        ]
        rows.append([InlineKeyboardButton("🔙 Back", callback_data=f"ch:{chat_id}")])
        await query.edit_message_text(
            "📋 Kis channel ki settings is channel me copy karni hain?",
            reply_markup=InlineKeyboardMarkup(rows),
        )
    elif action == "clone_do":
        src_id = int(parts[1])
        src_cfg = db.get_channel_fast(src_id)
        if src_cfg and (src_cfg.get("owner_id") == user.id or user.id == OWNER_ID):
            fields = [
                "mode", "font_style", "template", "buttons", "strip_links",
                "strip_usernames", "remove_words", "replace_words", "ignore_words",
                "min_size_mb", "media_types",
            ]
            copied = {k: copy.deepcopy(src_cfg[k]) for k in fields if k in src_cfg}
            await db.update_channel(chat_id, copied)
            await query.edit_message_text(
                "✅ Settings cloned successfully!\n\n" + format_channel_overview(chat_id, cfg),
                parse_mode=ParseMode.HTML,
                reply_markup=channel_panel_keyboard(chat_id, cfg),
            )
    elif action == "rst":
        rst_data = copy.deepcopy(DEFAULT_CHANNEL_CONFIG)
        rst_data.pop("captioned_count", None)
        await db.update_channel(chat_id, rst_data)
        await query.edit_message_text(
            "♻️ Reset to default!\n\n" + format_channel_overview(chat_id, cfg),
            parse_mode=ParseMode.HTML,
            reply_markup=channel_panel_keyboard(chat_id, cfg),
        )
    elif action == "del_ch":
        await query.edit_message_text(
            f"⚠️ Remove <b>{html.escape(cfg.get('title', str(chat_id)))}</b>?",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("✅ Haan", callback_data=f"del_yes:{chat_id}"),
                    InlineKeyboardButton("❌ Nahi", callback_data=f"ch:{chat_id}"),
                ]
            ]),
        )
    elif action == "del_yes":
        await db.delete_channel(chat_id)
        await show_user_channels(update, context, is_edit=True)


# ----------------- INPUT & BROADCAST -----------------

async def connect_channel_helper(update: Update, context: ContextTypes.DEFAULT_TYPE, identifier):
    msg = update.message
    uid = update.effective_user.id
    try:
        chat = await context.bot.get_chat(identifier)
        bot_m = await context.bot.get_chat_member(chat.id, context.bot.id)
        if bot_m.status not in ("administrator", "creator"):
            await msg.reply_text("❌ Bot is channel me Admin nahi hai!")
            return
        if bot_m.status == "administrator" and not getattr(bot_m, "can_edit_messages", False):
            await msg.reply_text("⚠️ Bot ko <b>Edit Messages</b> permission do!", parse_mode=ParseMode.HTML)
            return

        # Ownership check: User must be admin/creator of that channel
        if uid != OWNER_ID:
            usr_m = await context.bot.get_chat_member(chat.id, uid)
            if usr_m.status not in ("administrator", "creator"):
                await msg.reply_text("🚫 Aap is channel ke Admin/Owner nahi ho!")
                return

        await db.add_channel(chat.id, chat.title or str(chat.id), uid, chat.username or "")
        context.user_data.pop("awaiting", None)
        await msg.reply_text(
            f"✅ <b>Connected:</b> {html.escape(chat.title or str(chat.id))}",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⚙️ Configure Channel", callback_data=f"ch:{chat.id}")],
                [InlineKeyboardButton("🏠 Main Menu", callback_data="home")],
            ]),
        )
    except Exception as e:
        await msg.reply_text(f"❌ Error: <code>{html.escape(str(e))}</code>", parse_mode=ParseMode.HTML)


async def run_broadcast(context: ContextTypes.DEFAULT_TYPE, src_msg, status_msg):
    users = await db.get_all_user_ids()
    sent, failed = 0, 0
    for idx, uid in enumerate(users, 1):
        try:
            await context.bot.copy_message(
                chat_id=uid,
                from_chat_id=src_msg.chat_id,
                message_id=src_msg.message_id,
                reply_markup=src_msg.reply_markup,
            )
            sent += 1
        except RetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
            try:
                await context.bot.copy_message(
                    chat_id=uid, from_chat_id=src_msg.chat_id, message_id=src_msg.message_id
                )
                sent += 1
            except Exception:
                failed += 1
        except Forbidden:
            failed += 1
            await db.remove_user(uid)
        except Exception:
            failed += 1

        if idx % 25 == 0:
            try:
                await status_msg.edit_text(f"📢 Broadcasting... {idx}/{len(users)}\n✅ Sent: {sent} | ❌ Failed: {failed}")
            except Exception:
                pass
        await asyncio.sleep(0.05)

    await status_msg.edit_text(
        f"✅ <b>Broadcast Complete!</b>\n\n📨 Sent: <code>{sent}</code>\n❌ Failed/Blocked: <code>{failed}</code>",
        parse_mode=ParseMode.HTML,
    )


async def handle_private_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user:
        return
    awaiting = context.user_data.get("awaiting")
    if not awaiting:
        return
    if not await ensure_access(update, context):
        return

    action, chat_id = awaiting
    msg = update.message
    uid = update.effective_user.id

    # Broadcast (can be any media/text)
    if action == "adm_bcast" and uid == OWNER_ID:
        context.user_data.pop("awaiting", None)
        st_msg = await msg.reply_text("🚀 Broadcast starting...")
        asyncio.create_task(run_broadcast(context, msg, st_msg))
        return

    # Add FSub Channel
    if action == "adm_fsub" and uid == OWNER_ID:
        target = None
        if isinstance(msg.forward_origin, MessageOriginChannel):
            target = msg.forward_origin.chat.id
        elif msg.text:
            t = msg.text.strip()
            target = int(t) if t.lstrip("-").isdigit() else t
        if not target:
            await msg.reply_text("❌ Channel post forward karo ya ID/@username bhejo.")
            return
        try:
            chat = await context.bot.get_chat(target)
            bot_m = await context.bot.get_chat_member(chat.id, context.bot.id)
            if bot_m.status not in ("administrator", "creator"):
                await msg.reply_text("❌ Pehle Bot ko is FSub channel me Admin banao!")
                return
            url = f"https://t.me/{chat.username}" if chat.username else (chat.invite_link or await context.bot.export_chat_invite_link(chat.id))
            await db.add_fsub_channel(chat.id, chat.title or str(chat.id), url)
            fsub_cache.clear()
            context.user_data.pop("awaiting", None)
            await msg.reply_text(
                f"✅ FSub Added: <b>{html.escape(chat.title or str(chat.id))}</b>",
                parse_mode=ParseMode.HTML,
                reply_markup=admin_panel_keyboard(),
            )
        except Exception as e:
            await msg.reply_text(f"❌ Error: <code>{html.escape(str(e))}</code>", parse_mode=ParseMode.HTML)
        return

    # Connect User Channel
    if action == "add_ch":
        if isinstance(msg.forward_origin, MessageOriginChannel):
            await connect_channel_helper(update, context, msg.forward_origin.chat.id)
        elif msg.text:
            t = msg.text.strip()
            await connect_channel_helper(update, context, int(t) if t.lstrip("-").isdigit() else t)
        else:
            await msg.reply_text("❌ Channel se post forward karo ya Channel ID bhejo.")
        return

    if not msg.text:
        await msg.reply_text("❌ Sirf text bhejo (ya /cancel).")
        return

    text = msg.text.strip()

    if action in ("adm_ban", "adm_unban") and uid == OWNER_ID:
        if not text.isdigit():
            await msg.reply_text("❌ Numeric User ID bhejo.")
            return
        target_uid = int(text)
        await db.ban_user(target_uid, ban=(action == "adm_ban"))
        context.user_data.pop("awaiting", None)
        await msg.reply_text(f"✅ User <code>{target_uid}</code> {'banned' if action == 'adm_ban' else 'unbanned'}!", parse_mode=ParseMode.HTML)
        return

    back_kb = InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Back to Channel", callback_data=f"ch:{chat_id}")]])

    if action == "tpl":
        final_tpl = msg.text_html if msg.entities else msg.text
        await db.update_channel(chat_id, {"template": final_tpl})
        context.user_data.pop("awaiting", None)
        await msg.reply_text("✅ Template updated!", reply_markup=back_kb)
    elif action == "btn":
        if text.lower() == "clear":
            await db.update_channel(chat_id, {"buttons": ""})
            context.user_data.pop("awaiting", None)
            await msg.reply_text("🗑 Buttons cleared!", reply_markup=back_kb)
            return
        if not parse_buttons(text):
            await msg.reply_text("❌ Format galat hai! Example:\n<code>Join - https://t.me/mychannel</code>", parse_mode=ParseMode.HTML)
            return
        await db.update_channel(chat_id, {"buttons": text})
        context.user_data.pop("awaiting", None)
        await msg.reply_text("✅ Buttons saved!", reply_markup=back_kb)
    elif action == "rm_words":
        words = [] if text.lower() == "clear" else [w.strip() for w in text.split(",") if w.strip()]
        await db.update_channel(chat_id, {"remove_words": words})
        context.user_data.pop("awaiting", None)
        await msg.reply_text(f"✅ {len(words)} Remove Words saved!", reply_markup=back_kb)
    elif action == "ign_words":
        words = [] if text.lower() == "clear" else [w.strip() for w in text.split(",") if w.strip()]
        await db.update_channel(chat_id, {"ignore_words": words})
        context.user_data.pop("awaiting", None)
        await msg.reply_text(f"✅ {len(words)} Ignore Words saved!", reply_markup=back_kb)
    elif action == "rep_words":
        rep = {}
        if text.lower() != "clear":
            for line in text.splitlines():
                if "=>" in line:
                    old, new = line.split("=>", 1)
                    if old.strip():
                        rep[old.strip()] = new.strip()
        await db.update_channel(chat_id, {"replace_words": rep})
        context.user_data.pop("awaiting", None)
        await msg.reply_text(f"✅ {len(rep)} Replace Rules saved!", reply_markup=back_kb)
    elif action == "min_size":
        if not text.isdigit():
            await msg.reply_text("❌ Sirf number (MB) bhejo, e.g. `10` ya `0`:")
            return
        await db.update_channel(chat_id, {"min_size_mb": int(text)})
        context.user_data.pop("awaiting", None)
        await msg.reply_text(f"✅ Min File Size set to {text} MB!", reply_markup=back_kb)


# ----------------- ULTRA-FAST CHANNEL POST ENGINE -----------------

async def handle_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.channel_post
    if not msg:
        return

    chat_id = msg.chat.id
    cfg = db.get_channel_fast(chat_id)  # Instant RAM lookup (0ms DB latency)
    if not cfg or not cfg.get("enabled", True):
        return

    new_caption, reply_markup = build_caption_and_markup(msg, cfg)
    if new_caption is None:
        return

    for _ in range(3):
        try:
            await context.bot.edit_message_caption(
                chat_id=chat_id,
                message_id=msg.message_id,
                caption=new_caption,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
            asyncio.create_task(db.increment_captioned(chat_id))  # Background DB stat update
            break
        except RetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except BadRequest as e:
            err = str(e).lower()
            if "message is not modified" in err:
                break
            elif "can't parse entities" in err:
                try:
                    await context.bot.edit_message_caption(
                        chat_id=chat_id, message_id=msg.message_id, caption=new_caption, reply_markup=reply_markup
                    )
                    asyncio.create_task(db.increment_captioned(chat_id))
                except Exception:
                    pass
                break
            else:
                break
        except (Forbidden, Exception):
            break


# ----------------- WEB SERVER + STARTUP -----------------

async def health_check(request):
    return web.Response(text="Advanced Auto Caption Pro v2.0 Running!")


async def main():
    await db.init_db(OWNER_ID)

    app_web = web.Application()
    app_web.router.add_get("/", health_check)
    app_web.router.add_get("/health", health_check)
    runner = web.AppRunner(app_web)
    await runner.setup()
    port = int(os.environ.get("PORT", 8080))
    await web.TCPSite(runner, "0.0.0.0", port).start()

    # concurrent_updates(True) makes multi-user & multi-channel blazing fast!
    bot_app = Application.builder().token(BOT_TOKEN).concurrent_updates(True).build()

    bot_app.add_handler(CommandHandler("start", cmd_start))
    bot_app.add_handler(CommandHandler(["panel", "settings"], cmd_panel))
    bot_app.add_handler(CommandHandler("admin", cmd_admin))
    bot_app.add_handler(CommandHandler("help", cmd_help))
    bot_app.add_handler(CommandHandler("cancel", cmd_cancel))
    bot_app.add_handler(CommandHandler("addchannel", cmd_addchannel))

    bot_app.add_handler(ChatMemberHandler(handle_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    bot_app.add_handler(CallbackQueryHandler(handle_callbacks))
    bot_app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, handle_private_input))
    bot_app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST, handle_channel_post))

    await bot_app.initialize()
    await bot_app.start()
    await bot_app.updater.start_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)
    logger.info("Bot v2.0 polling started successfully!")

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    await stop_event.wait()

    await bot_app.updater.stop()
    await bot_app.stop()
    await bot_app.shutdown()
    await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
