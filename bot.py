import asyncio
import copy
import html
import io
import logging
import os
import signal
import time
from aiohttp import web

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputFile,
    InputMediaPhoto,
    InputMediaVideo,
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

from database import (
    DEFAULT_CHANNEL_CONFIG,
    DEFAULT_EASY_BUILDER,
    DEFAULT_WATERMARK_CONFIG,
    TEMPLATE_PRESETS,
    Database,
)
from helpers import (
    build_caption_and_markup,
    build_easy_template,
    build_preview,
    normalize_tg_url,
    parse_buttons,
)
from watermark import apply_watermark, generate_preview_sample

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
fsub_cache = {}
logo_cache = {}


# ----------------- IMAGE CACHE HELPER -----------------

async def get_cached_tg_image(bot, file_id: str):
    if not file_id:
        return None
    if file_id in logo_cache:
        return logo_cache[file_id]
    try:
        tg_file = await bot.get_file(file_id)
        data = bytes(await tg_file.download_as_bytearray())
        if len(logo_cache) > 60:
            logo_cache.clear()
        logo_cache[file_id] = data
        return data
    except Exception as e:
        logger.warning(f"Failed to download image {file_id}: {e}")
        return None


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
            missing.append(ch)
    if not missing:
        fsub_cache[user_id] = now + 60
    return missing


def fsub_markup(missing_channels: list):
    rows = [[InlineKeyboardButton(f"📢 Join {ch['title']}", url=ch["url"])] for ch in missing_channels]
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
            "Bot use karne ke liye pehle niche diye <b>Channel(s)</b> join karo, "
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
    font_txt = f"🔤 {font_map.get(cfg.get('font_style', 'normal'), 'Normal')}"
    wm_mode = cfg.get("watermark", {}).get("mode", "off")
    wm_txt = f"🎨 Watermark: {'OFF' if wm_mode == 'off' else wm_mode.upper()}"

    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(en_txt, callback_data=f"tgl_en:{chat_id}"),
            InlineKeyboardButton(mode_txt, callback_data=f"tgl_mode:{chat_id}"),
        ],
        [
            InlineKeyboardButton("🪄 Easy Caption Builder", callback_data=f"eb:{chat_id}"),
            InlineKeyboardButton("✨ Quick Templates", callback_data=f"presets:{chat_id}"),
        ],
        [
            InlineKeyboardButton("🔘 Join / URL Buttons", callback_data=f"btns:{chat_id}"),
            InlineKeyboardButton(wm_txt, callback_data=f"wm:{chat_id}"),
        ],
        [
            InlineKeyboardButton("📝 Advanced Template", callback_data=f"set_tpl:{chat_id}"),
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
            InlineKeyboardButton("🗑 Remove Channel", callback_data=f"del_ch:{chat_id}"),
        ],
        [InlineKeyboardButton("🔙 Back to Channels", callback_data="panel")],
    ])


def easy_builder_keyboard(chat_id: int, eb: dict):
    ic = lambda k, default=True: "✅" if eb.get(k, default) else "❌"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(f"🎬 Title {ic('title')}", callback_data=f"eb_t:title:{chat_id}"),
            InlineKeyboardButton(f"📦 Size {ic('size')}", callback_data=f"eb_t:size:{chat_id}"),
        ],
        [
            InlineKeyboardButton(f"🎞 Quality {ic('quality')}", callback_data=f"eb_t:quality:{chat_id}"),
            InlineKeyboardButton(f"🌐 Audio {ic('language')}", callback_data=f"eb_t:language:{chat_id}"),
        ],
        [
            InlineKeyboardButton(f"⏱ Duration {ic('duration', False)}", callback_data=f"eb_t:duration:{chat_id}"),
            InlineKeyboardButton(f"🧬 Codec {ic('codec', False)}", callback_data=f"eb_t:codec:{chat_id}"),
        ],
        [InlineKeyboardButton(f"#️⃣ Auto Hashtags {ic('hashtags', False)}", callback_data=f"eb_t:hashtags:{chat_id}")],
        [
            InlineKeyboardButton("✏️ Set Top Header", callback_data=f"eb_hdr:{chat_id}"),
            InlineKeyboardButton("✏️ Set Bottom Join Line", callback_data=f"eb_ftr:{chat_id}"),
        ],
        [
            InlineKeyboardButton("✅ Save & Apply", callback_data=f"eb_save:{chat_id}"),
            InlineKeyboardButton("🔙 Back", callback_data=f"ch:{chat_id}"),
        ],
    ])


def buttons_menu_keyboard(chat_id: int, cfg: dict):
    cols = cfg.get("button_cols", 1)
    btn_list = cfg.get("button_list", [])
    rows = [
        [InlineKeyboardButton("➕ Add Channel / Group Button", callback_data=f"btn_add:{chat_id}")],
        [InlineKeyboardButton(f"📐 Layout: {cols} Button Per Row", callback_data=f"btn_col:{chat_id}")],
    ]
    if btn_list:
        rows.append([
            InlineKeyboardButton("➖ Remove Last", callback_data=f"btn_del:{chat_id}"),
            InlineKeyboardButton("🗑 Clear All", callback_data=f"btn_clr:{chat_id}"),
        ])
    rows.append([InlineKeyboardButton("📝 Bulk Edit (Expert)", callback_data=f"btn_raw:{chat_id}")])
    rows.append([InlineKeyboardButton("🔙 Back to Channel", callback_data=f"ch:{chat_id}")])
    return InlineKeyboardMarkup(rows)


def watermark_keyboard(chat_id: int, cfg: dict):
    wm = cfg.get("watermark", DEFAULT_WATERMARK_CONFIG)
    mode_lbl = {"off": "🔴 OFF", "text": "📝 Text Only", "logo": "🖼 Logo Only", "both": "🔥 Text + Logo"}
    style_lbl = {"corner": "Corner Badge", "banner": "Strip Banner", "diagonal": "Diagonal", "tiled": "Tiled Grid"}
    pos_lbl = {"tl": "Top-Left", "tr": "Top-Right", "bl": "Bottom-Left", "br": "Bottom-Right", "center": "Center"}
    size_lbl = {1: "Small", 2: "Medium", 3: "Large"}

    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"Mode: {mode_lbl.get(wm.get('mode', 'off'))}", callback_data=f"wm_tgl:{chat_id}")],
        [
            InlineKeyboardButton(f"🎭 Style: {style_lbl.get(wm.get('style', 'corner'))}", callback_data=f"wm_sty:{chat_id}"),
            InlineKeyboardButton(f"📍 Pos: {pos_lbl.get(wm.get('position', 'br'))}", callback_data=f"wm_pos:{chat_id}"),
        ],
        [
            InlineKeyboardButton(f"💧 Opacity: {wm.get('opacity', 75)}%", callback_data=f"wm_opa:{chat_id}"),
            InlineKeyboardButton(f"🎨 Color: {wm.get('color', 'white').title()}", callback_data=f"wm_col:{chat_id}"),
        ],
        [
            InlineKeyboardButton(f"📏 Size: {size_lbl.get(wm.get('size', 2))}", callback_data=f"wm_siz:{chat_id}"),
            InlineKeyboardButton("✏️ Set Text", callback_data=f"wm_txt:{chat_id}"),
        ],
        [
            InlineKeyboardButton("🖼 Upload Logo", callback_data=f"wm_lgo:{chat_id}"),
            InlineKeyboardButton("🎬 Custom Video Cover", callback_data=f"wm_cov:{chat_id}"),
        ],
        [InlineKeyboardButton("👀 Preview Watermark & Logo", callback_data=f"wm_prv:{chat_id}")],
        [InlineKeyboardButton("🔙 Back to Channel", callback_data=f"ch:{chat_id}")],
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
        "Main ek <b>Ultra-Fast Auto-Caption + Watermark Bot</b> hoon.\n"
        "• Purane links & @usernames automatic hatata hoon\n"
        "• Bina coding ke <b>🪄 Easy Caption Builder</b> se caption banao\n"
        "• <b>🔘 Join Buttons</b> me kisi bhi channel/group ka @username ya link lagao\n"
        "• Photos & Videos pe <b>Logo + Watermark</b> lagao!\n\n"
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
        "📖 <b>Easy Guide & Smart Tags:</b>\n\n"
        "<b>1. Caption Banana (Sabse Aasan):</b>\n"
        "Channel Settings me <b>🪄 Easy Caption Builder</b> kholo — bas Size, Quality, Audio tick karo aur apna Footer likh do!\n\n"
        "<b>2. Channel/Group Link Buttons Lagana:</b>\n"
        "<b>🔘 Join / URL Buttons</b> -> <b>➕ Add Button</b> -> Button Name likho (e.g. <code>Join Channel</code>) -> `@username` ya `https://t.me/...` bhejo!\n\n"
        "<b>3. Watermark & Logo:</b>\n"
        "Photos aur Normal Videos pe lagta hai (Document/File pe Telegram thumbnail edit allow nahi karta).\n\n"
        "<b>Custom Template Tags (Optional):</b>\n"
        "<code>{title}</code>, <code>{file_size}</code>, <code>{quality}</code>, <code>{language}</code>, <code>{duration}</code>, <code>{codec}</code>, <code>{year}</code>, <code>{season_ep}</code>, <code>{hashtags}</code>, <code>{channel_title}</code>"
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


# ----------------- AUTO-CONNECT -----------------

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
                f"Ab niche tap karke easy caption, buttons & watermark set karo:",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Configure Channel", callback_data=f"ch:{mcm.chat.id}")]]),
            )
        except Exception:
            pass
    elif new_m.status in ("left", "kicked"):
        await db.delete_channel(mcm.chat.id)


# ----------------- PANEL FORMATTERS -----------------

async def show_user_channels(update: Update, context: ContextTypes.DEFAULT_TYPE, is_edit: bool = True):
    uid = update.effective_user.id
    channels = db.get_user_channels(uid)
    rows = [
        [InlineKeyboardButton(f"{'🟢' if ch.get('enabled', True) else '🔴'} {ch.get('title', ch['_id'])}", callback_data=f"ch:{ch['_id']}")]
        for ch in channels
    ]
    rows.append([InlineKeyboardButton("➕ Connect New Channel", callback_data="add_ch")])
    rows.append([InlineKeyboardButton("🏠 Main Menu", callback_data="home")])
    text = (
        "📢 <b>Your Connected Channels:</b>\nSelect karo:"
        if channels
        else "❌ Koi channel connected nahi hai.\n\nBot ko apne channel me <b>Admin</b> banao ya <b>➕ Connect New Channel</b> dabao!"
    )
    if is_edit:
        await update.callback_query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows))
    else:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows))


def format_channel_overview(chat_id: int, cfg: dict) -> str:
    title = html.escape(cfg.get("title", str(chat_id)))
    btn_count = len(cfg.get("button_list", []))
    btn_st = f"{btn_count} Button(s) ✅" if btn_count else ("Set ✅" if cfg.get("buttons") else "None ❌")
    wm = cfg.get("watermark", {})
    wm_st = "OFF ❌" if wm.get("mode", "off") == "off" else f"{wm.get('mode', '').upper()} ({wm.get('style', 'corner')}) ✅"
    return (
        f"⚙️ <b>Channel:</b> {title}\n"
        f"🆔 <code>{chat_id}</code> | ✍️ Captioned: <code>{cfg.get('captioned_count', 0)}</code>\n"
        f"🔘 <b>Buttons:</b> {btn_st} | 🎨 <b>Watermark:</b> {wm_st}\n\n"
        f"📝 <b>Current Template:</b>\n<pre>{html.escape(cfg.get('template', ''))}</pre>"
    )


def format_easy_builder_text(eb: dict) -> str:
    tpl = build_easy_template(eb)
    return (
        "🪄 <b>Easy Caption Builder</b>\n"
        "Jo details caption me chahiye unpe tap karke ✅/❌ karo, aur <b>✅ Save & Apply</b> dabao!\n\n"
        f"<b>Top Header:</b> <code>{html.escape(eb.get('header') or 'None')}</code>\n"
        f"<b>Bottom Join Line:</b> <code>{html.escape(eb.get('footer') or 'None')}</code>\n\n"
        f"<b>Generated Format:</b>\n<pre>{html.escape(tpl)}</pre>"
    )


def format_buttons_overview(cfg: dict) -> str:
    btn_list = cfg.get("button_list", [])
    if btn_list:
        b_lines = "\n".join(f"{i}. <b>{html.escape(b['text'])}</b> → <code>{html.escape(b['url'])}</code>" for i, b in enumerate(btn_list, 1))
    elif cfg.get("buttons"):
        b_lines = f"<pre>{html.escape(cfg['buttons'])}</pre>"
    else:
        b_lines = "<i>Abhi koi button add nahi hai.</i>"

    return (
        "🔘 <b>Join / URL Buttons Manager</b>\n\n"
        "Yahan aap apne kisi bhi Channel, Group ya Website ka button add kar sakte ho.\n\n"
        f"<b>Active Buttons:</b>\n{b_lines}"
    )


def format_wm_overview(cfg: dict) -> str:
    wm = cfg.get("watermark", DEFAULT_WATERMARK_CONFIG)
    logo_st = "Uploaded ✅" if wm.get("logo_file_id") else "Not Set ❌"
    cov_st = "Set ✅" if wm.get("custom_cover_id") else "Video Default"
    return (
        "🎨 <b>Thumbnail & Logo Watermark</b>\n\n"
        f"✏️ <b>Text:</b> <code>{html.escape(wm.get('text') or 'Not Set')}</code>\n"
        f"🖼 <b>Logo:</b> {logo_st} | 🎬 <b>Video Cover:</b> {cov_st}\n\n"
        "<i>⚠️ Note: Watermark Photos aur Normal Videos pe lagta hai (Document/Files pe Telegram thumbnail edit allow nahi karta).</i>"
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
            f"🎉 <b>Welcome {html.escape(user.first_name)}!</b>\nVerification complete:",
            parse_mode=ParseMode.HTML,
            reply_markup=main_menu_keyboard(user.id),
        )
        return

    if not await ensure_access(update, context):
        return
    await query.answer()

    if data == "home":
        context.user_data.pop("awaiting", None)
        await query.edit_message_text("🏠 <b>Main Menu</b>", parse_mode=ParseMode.HTML, reply_markup=main_menu_keyboard(user.id))
        return
    if data == "panel":
        context.user_data.pop("awaiting", None)
        await show_user_channels(update, context, is_edit=True)
        return
    if data == "add_ch":
        context.user_data["awaiting"] = ("add_ch", None)
        await query.edit_message_text(
            "➕ <b>Channel Connect Karo</b>\n\n"
            "<b>Method 1:</b> Apne channel me Bot ko <b>Admin</b> banao (<i>Edit Messages</i> ON) — khud connect ho jayega!\n"
            "<b>Method 2:</b> Channel se koi post yahan <b>Forward</b> kar do (ya ID `-100xxxx` bhejo).\n\nCancel: /cancel",
            parse_mode=ParseMode.HTML,
        )
        return
    if data == "my_stats":
        chs = db.get_user_channels(user.id)
        total_p = sum(c.get("captioned_count", 0) for c in chs)
        await query.edit_message_text(
            f"📊 <b>Your Stats</b>\n\n📢 Channels: <code>{len(chs)}</code>\n✍️ Captioned: <code>{total_p}</code>",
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
            rows = [[InlineKeyboardButton(f"🗑 Remove: {c['title']}", callback_data=f"adm_del_fsub:{c['id']}")] for c in db.fsub_channels]
            rows.append([InlineKeyboardButton("➕ Add FSub Channel", callback_data="adm_add_fsub")])
            rows.append([InlineKeyboardButton("🔙 Back", callback_data="adm_panel")])
            f_list = "\n".join(f"• <b>{html.escape(c['title'])}</b> (<code>{c['id']}</code>)" for c in db.fsub_channels) or "None"
            await query.edit_message_text(
                f"🔒 <b>Force Subscribe Channels:</b>\n\n{f_list}\n\n⚠️ <i>Bot ko FSub channel me Admin zaroor banana.</i>",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(rows),
            )
        elif data == "adm_add_fsub":
            context.user_data["awaiting"] = ("adm_fsub", None)
            await query.edit_message_text("🔒 FSub channel me Bot ko Admin banao, phir wahan se koi post Forward karo (ya `@username`/`-100id`).\nCancel: /cancel")
        elif data.startswith("adm_del_fsub:"):
            await db.remove_fsub_channel(int(data.split(":")[1]))
            fsub_cache.clear()
            await query.edit_message_text("🗑 FSub Channel removed!", reply_markup=admin_panel_keyboard())
        elif data == "adm_bcast":
            context.user_data["awaiting"] = ("adm_bcast", None)
            await query.edit_message_text("📢 Broadcast karne ke liye koi bhi message bhejo. Cancel: /cancel")
        elif data == "adm_ban":
            context.user_data["awaiting"] = ("adm_ban", None)
            await query.edit_message_text("🚫 Ban karne ke liye User ID bhejo (Cancel: /cancel):")
        elif data == "adm_unban":
            context.user_data["awaiting"] = ("adm_unban", None)
            await query.edit_message_text("✅ Unban karne ke liye User ID bhejo (Cancel: /cancel):")
        elif data == "adm_stats":
            st = db.get_global_stats()
            await query.edit_message_text(
                f"📊 <b>Global Stats</b>\n\n👥 Users: <code>{st['total_users']}</code>\n🚫 Banned: <code>{len(db.banned_users)}</code>\n📢 Channels: <code>{st['total_channels']}</code>\n✍️ Captioned: <code>{st['total_captioned']}</code>",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="adm_panel")]]),
            )
        return

    # ---------- CHANNEL SPECIFIC ----------
    parts = data.split(":")
    action = parts[0]
    chat_id = int(parts[2]) if action in ("tgl_m", "apply_p", "clone_do", "eb_t") else int(parts[1])

    cfg = db.get_channel_fast(chat_id)
    if not cfg or (cfg.get("owner_id") != user.id and user.id != OWNER_ID):
        await query.edit_message_text("❌ Channel nahi mila ya access nahi hai.", reply_markup=main_menu_keyboard(user.id))
        return

    if action == "ch":
        context.user_data.pop("awaiting", None)
        await query.edit_message_text(format_channel_overview(chat_id, cfg), parse_mode=ParseMode.HTML, reply_markup=channel_panel_keyboard(chat_id, cfg))
    elif action == "tgl_en":
        await db.update_channel(chat_id, {"enabled": not cfg.get("enabled", True)})
        await query.edit_message_reply_markup(reply_markup=channel_panel_keyboard(chat_id, cfg))
    elif action == "tgl_mode":
        await db.update_channel(chat_id, {"mode": "append" if cfg.get("mode", "replace") == "replace" else "replace"})
        await query.edit_message_reply_markup(reply_markup=channel_panel_keyboard(chat_id, cfg))
    elif action == "tgl_font":
        order = ["normal", "smallcaps", "bold", "mono"]
        curr = cfg.get("font_style", "normal")
        await db.update_channel(chat_id, {"font_style": order[(order.index(curr) + 1) % len(order)] if curr in order else "normal"})
        await query.edit_message_reply_markup(reply_markup=channel_panel_keyboard(chat_id, cfg))

    # ---------- EASY CAPTION BUILDER ----------
    elif action == "eb":
        context.user_data.pop("awaiting", None)
        eb = cfg.get("easy_builder", copy.deepcopy(DEFAULT_EASY_BUILDER))
        await query.edit_message_text(format_easy_builder_text(eb), parse_mode=ParseMode.HTML, reply_markup=easy_builder_keyboard(chat_id, eb))
    elif action == "eb_t":
        key = parts[1]
        eb = copy.deepcopy(cfg.get("easy_builder", DEFAULT_EASY_BUILDER))
        eb[key] = not eb.get(key, key in ("title", "size", "quality", "language"))
        await db.update_channel(chat_id, {"easy_builder": eb})
        await query.edit_message_text(format_easy_builder_text(eb), parse_mode=ParseMode.HTML, reply_markup=easy_builder_keyboard(chat_id, eb))
    elif action == "eb_hdr":
        context.user_data["awaiting"] = ("eb_hdr", chat_id)
        await query.edit_message_text("✏️ <b>Top Header Line</b> bhejo (jo title ke upar dikhegi, e.g. <code>🔥 New Movie Uploaded</code>).\nHatane ke liye `clear` bhejo | Cancel: /cancel", parse_mode=ParseMode.HTML)
    elif action == "eb_ftr":
        context.user_data["awaiting"] = ("eb_ftr", chat_id)
        await query.edit_message_text("✏️ <b>Bottom Join Line</b> bhejo (e.g. <code>📢 Join Our Channel: @MyChannel</code>).\nHatane ke liye `clear` bhejo | Cancel: /cancel", parse_mode=ParseMode.HTML)
    elif action == "eb_save":
        eb = cfg.get("easy_builder", DEFAULT_EASY_BUILDER)
        new_tpl = build_easy_template(eb)
        await db.update_channel(chat_id, {"template": new_tpl})
        await query.edit_message_text("✅ <b>Easy Caption Saved & Applied!</b>\n\n" + format_channel_overview(chat_id, cfg), parse_mode=ParseMode.HTML, reply_markup=channel_panel_keyboard(chat_id, cfg))

    # ---------- QUICK TEMPLATES & CUSTOM ----------
    elif action == "presets":
        rows = [[InlineKeyboardButton(p["name"], callback_data=f"apply_p:{i}:{chat_id}")] for i, p in enumerate(TEMPLATE_PRESETS)]
        rows.append([InlineKeyboardButton("🔙 Back", callback_data=f"ch:{chat_id}")])
        await query.edit_message_text("✨ <b>One-Tap Pro Templates:</b>", parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows))
    elif action == "apply_p":
        p_idx = int(parts[1])
        await db.update_channel(chat_id, {"template": TEMPLATE_PRESETS[p_idx]["template"]})
        await query.edit_message_text("✅ Applied!\n\n" + format_channel_overview(chat_id, cfg), parse_mode=ParseMode.HTML, reply_markup=channel_panel_keyboard(chat_id, cfg))
    elif action == "set_tpl":
        context.user_data["awaiting"] = ("tpl", chat_id)
        await query.edit_message_text(
            "📝 <b>Apna Custom Caption Template Bhejo:</b>\n\n"
            "Niche diye example ko copy karke edit kar sakte ho:\n"
            "<code>&lt;b&gt;🎬 {title}&lt;/b&gt;\n\n📦 Size: {file_size}\n🎞 Quality: {quality}\n📢 Join: @YourChannel</code>\n\n"
            "💡 <i>Agar ye mushkil lage toh Back jaake <b>🪄 Easy Caption Builder</b> use karo!</i>\nCancel: /cancel",
            parse_mode=ParseMode.HTML,
        )

    # ---------- EASY BUTTONS MANAGER ----------
    elif action == "btns":
        context.user_data.pop("awaiting", None)
        await query.edit_message_text(format_buttons_overview(cfg), parse_mode=ParseMode.HTML, reply_markup=buttons_menu_keyboard(chat_id, cfg))
    elif action == "btn_add":
        context.user_data["awaiting"] = ("btn_step1", chat_id)
        await query.edit_message_text(
            "🔘 <b>Step 1/2: Button Ka Naam Bhejo</b>\n\n"
            "Button ke upar kya likha dikhna chahiye?\n"
            "Examples:\n• <code>📢 Join Main Channel</code>\n• <code>💬 Join Discussion Group</code>\n• <code>🎬 Watch Online</code>\n\nCancel: /cancel",
            parse_mode=ParseMode.HTML,
        )
    elif action == "btn_col":
        new_cols = 2 if cfg.get("button_cols", 1) == 1 else 1
        await db.update_channel(chat_id, {"button_cols": new_cols})
        await query.edit_message_reply_markup(reply_markup=buttons_menu_keyboard(chat_id, cfg))
    elif action == "btn_del":
        bl = list(cfg.get("button_list", []))
        if bl:
            bl.pop()
            await db.update_channel(chat_id, {"button_list": bl})
        await query.edit_message_text(format_buttons_overview(cfg), parse_mode=ParseMode.HTML, reply_markup=buttons_menu_keyboard(chat_id, cfg))
    elif action == "btn_clr":
        await db.update_channel(chat_id, {"button_list": [], "buttons": ""})
        await query.edit_message_text(format_buttons_overview(cfg), parse_mode=ParseMode.HTML, reply_markup=buttons_menu_keyboard(chat_id, cfg))
    elif action == "btn_raw":
        context.user_data["awaiting"] = ("btn", chat_id)
        await query.edit_message_text(
            "📝 <b>Bulk Buttons Format:</b>\n"
            "<code>Join Channel - @MyChannel</code>\n"
            "<code>Join Group - https://t.me/mygroup | Backup - @Backup</code>\n\nClear: <code>clear</code> | Cancel: /cancel",
            parse_mode=ParseMode.HTML,
        )

    # ---------- WATERMARK MENU ----------
    elif action == "wm":
        context.user_data.pop("awaiting", None)
        await query.edit_message_text(format_wm_overview(cfg), parse_mode=ParseMode.HTML, reply_markup=watermark_keyboard(chat_id, cfg))
    elif action.startswith("wm_"):
        wm = copy.deepcopy(cfg.get("watermark", DEFAULT_WATERMARK_CONFIG))
        if action == "wm_tgl":
            modes = ["off", "text", "logo", "both"]
            wm["mode"] = modes[(modes.index(wm.get("mode", "off")) + 1) % len(modes)]
            await db.update_channel(chat_id, {"watermark": wm})
            await query.edit_message_reply_markup(reply_markup=watermark_keyboard(chat_id, cfg))
        elif action == "wm_sty":
            styles = ["corner", "banner", "diagonal", "tiled"]
            wm["style"] = styles[(styles.index(wm.get("style", "corner")) + 1) % len(styles)]
            await db.update_channel(chat_id, {"watermark": wm})
            await query.edit_message_reply_markup(reply_markup=watermark_keyboard(chat_id, cfg))
        elif action == "wm_pos":
            poses = ["br", "bl", "tr", "tl", "center"]
            wm["position"] = poses[(poses.index(wm.get("position", "br")) + 1) % len(poses)]
            await db.update_channel(chat_id, {"watermark": wm})
            await query.edit_message_reply_markup(reply_markup=watermark_keyboard(chat_id, cfg))
        elif action == "wm_opa":
            opas = [35, 55, 75, 95]
            curr = wm.get("opacity", 75)
            wm["opacity"] = opas[(opas.index(curr) + 1) % len(opas)] if curr in opas else 75
            await db.update_channel(chat_id, {"watermark": wm})
            await query.edit_message_reply_markup(reply_markup=watermark_keyboard(chat_id, cfg))
        elif action == "wm_col":
            cols = ["white", "yellow", "cyan", "red", "black"]
            wm["color"] = cols[(cols.index(wm.get("color", "white")) + 1) % len(cols)]
            await db.update_channel(chat_id, {"watermark": wm})
            await query.edit_message_reply_markup(reply_markup=watermark_keyboard(chat_id, cfg))
        elif action == "wm_siz":
            sizes = [1, 2, 3]
            curr = wm.get("size", 2)
            wm["size"] = sizes[(sizes.index(curr) + 1) % len(sizes)] if curr in sizes else 2
            await db.update_channel(chat_id, {"watermark": wm})
            await query.edit_message_reply_markup(reply_markup=watermark_keyboard(chat_id, cfg))
        elif action == "wm_txt":
            context.user_data["awaiting"] = ("wm_txt", chat_id)
            await query.edit_message_text("✏️ Watermark Text bhejo (e.g. <code>@MyChannel</code>). Cancel: /cancel", parse_mode=ParseMode.HTML)
        elif action == "wm_lgo":
            context.user_data["awaiting"] = ("wm_logo", chat_id)
            await query.edit_message_text("🖼 Apna <b>Logo Photo</b> ya <b>Transparent PNG Document</b> bhejo! (Hatane ke liye `clear` bhejo). Cancel: /cancel", parse_mode=ParseMode.HTML)
        elif action == "wm_cov":
            context.user_data["awaiting"] = ("wm_cover", chat_id)
            await query.edit_message_text("🎬 Agar kisi Video me thumbnail na ho toh uske liye <b>Custom Cover Photo</b> bhejo (ya `clear` to use video's own thumbnail). Cancel: /cancel", parse_mode=ParseMode.HTML)
        elif action == "wm_prv":
            logo_b = await get_cached_tg_image(context.bot, wm.get("logo_file_id", ""))
            sample_bytes = await asyncio.to_thread(generate_preview_sample, wm, logo_b)
            await context.bot.send_photo(
                user.id,
                photo=InputFile(io.BytesIO(sample_bytes), filename="preview.jpg"),
                caption=f"👀 <b>Watermark Preview</b>\nMode: <code>{wm.get('mode')}</code> | Style: <code>{wm.get('style')}</code> | Logo: {'Loaded ✅' if logo_b else 'None ❌'}",
                parse_mode=ParseMode.HTML,
            )

    # ---------- FILTERS & MEDIA ----------
    elif action == "flt":
        rm = ", ".join(cfg.get("remove_words", [])) or "None"
        rep = ", ".join(f"{k}=>{v}" for k, v in cfg.get("replace_words", {}).items()) or "None"
        ign = ", ".join(cfg.get("ignore_words", [])) or "None"
        await query.edit_message_text(
            f"🚫 <b>Advanced Filters</b>\n\n🗑 <b>Remove:</b> <code>{html.escape(rm)}</code>\n✏️ <b>Replace:</b> <code>{html.escape(rep)}</code>\n⏭ <b>Ignore:</b> <code>{html.escape(ign)}</code>",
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
        await query.edit_message_text("🗑 Comma se separate karke words bhejo (ya `clear`):")
    elif action == "set_rep":
        context.user_data["awaiting"] = ("rep_words", chat_id)
        await query.edit_message_text("✏️ Har line me `old => new` bhejo (ya `clear`):")
    elif action == "set_ign":
        context.user_data["awaiting"] = ("ign_words", chat_id)
        await query.edit_message_text("⏭ Ignore words comma se separate karke bhejo (ya `clear`):")
    elif action == "set_min":
        context.user_data["awaiting"] = ("min_size", chat_id)
        await query.edit_message_text("📏 Min File Size **MB** me bhejo (`0` to disable):")
    elif action == "med":
        await query.edit_message_text("🎬 <b>Media Types:</b>", parse_mode=ParseMode.HTML, reply_markup=media_keyboard(chat_id, cfg))
    elif action == "tgl_m":
        mt = cfg.get("media_types", {})
        mt[parts[1]] = not mt.get(parts[1], False)
        await db.update_channel(chat_id, {"media_types": mt})
        await query.edit_message_reply_markup(reply_markup=media_keyboard(chat_id, cfg))
    elif action == "prv":
        cap, mk = build_preview(cfg, cfg.get("title", "Channel"))
        await context.bot.send_message(user.id, f"👀 <b>Caption Preview:</b>\n\n{cap}", parse_mode=ParseMode.HTML, reply_markup=mk)
    elif action == "clone":
        others = [c for c in db.get_user_channels(user.id) if c["_id"] != chat_id]
        if not others:
            await query.answer("Clone ke liye kam se kam 2 channels chahiye!", show_alert=True)
            return
        rows = [[InlineKeyboardButton(f"📥 Copy FROM: {c.get('title')}", callback_data=f"clone_do:{c['_id']}:{chat_id}")] for c in others]
        rows.append([InlineKeyboardButton("🔙 Back", callback_data=f"ch:{chat_id}")])
        await query.edit_message_text("📋 Kis channel ki settings copy karni hain?", reply_markup=InlineKeyboardMarkup(rows))
    elif action == "clone_do":
        src_cfg = db.get_channel_fast(int(parts[1]))
        if src_cfg and (src_cfg.get("owner_id") == user.id or user.id == OWNER_ID):
            fields = ["mode", "font_style", "template", "easy_builder", "buttons", "button_list", "button_cols", "strip_links", "strip_usernames", "remove_words", "replace_words", "ignore_words", "min_size_mb", "media_types", "watermark"]
            await db.update_channel(chat_id, {k: copy.deepcopy(src_cfg[k]) for k in fields if k in src_cfg})
            await query.edit_message_text("✅ Cloned!\n\n" + format_channel_overview(chat_id, cfg), parse_mode=ParseMode.HTML, reply_markup=channel_panel_keyboard(chat_id, cfg))
    elif action == "rst":
        rst_data = copy.deepcopy(DEFAULT_CHANNEL_CONFIG)
        rst_data.pop("captioned_count", None)
        await db.update_channel(chat_id, rst_data)
        await query.edit_message_text("♻️ Reset done!\n\n" + format_channel_overview(chat_id, cfg), parse_mode=ParseMode.HTML, reply_markup=channel_panel_keyboard(chat_id, cfg))
    elif action == "del_ch":
        await query.edit_message_text(
            f"⚠️ Remove <b>{html.escape(cfg.get('title', str(chat_id)))}</b>?",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ Haan", callback_data=f"del_yes:{chat_id}"), InlineKeyboardButton("❌ Nahi", callback_data=f"ch:{chat_id}")]]),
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
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Configure Channel", callback_data=f"ch:{chat.id}")], [InlineKeyboardButton("🏠 Main Menu", callback_data="home")]]),
        )
    except Exception as e:
        await msg.reply_text(f"❌ Error: <code>{html.escape(str(e))}</code>", parse_mode=ParseMode.HTML)


async def run_broadcast(context: ContextTypes.DEFAULT_TYPE, src_msg, status_msg):
    users = await db.get_all_user_ids()
    sent, failed = 0, 0
    for idx, uid in enumerate(users, 1):
        try:
            await context.bot.copy_message(chat_id=uid, from_chat_id=src_msg.chat_id, message_id=src_msg.message_id, reply_markup=src_msg.reply_markup)
            sent += 1
        except RetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
            try:
                await context.bot.copy_message(chat_id=uid, from_chat_id=src_msg.chat_id, message_id=src_msg.message_id)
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

    await status_msg.edit_text(f"✅ <b>Broadcast Complete!</b>\n\n📨 Sent: <code>{sent}</code>\n❌ Failed: <code>{failed}</code>", parse_mode=ParseMode.HTML)


async def handle_private_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user:
        return
    awaiting = context.user_data.get("awaiting")
    if not awaiting or not await ensure_access(update, context):
        return

    action, chat_id = awaiting
    msg = update.message
    uid = update.effective_user.id

    if action == "adm_bcast" and uid == OWNER_ID:
        context.user_data.pop("awaiting", None)
        st_msg = await msg.reply_text("🚀 Broadcast starting...")
        asyncio.create_task(run_broadcast(context, msg, st_msg))
        return

    if action == "adm_fsub" and uid == OWNER_ID:
        target = msg.forward_origin.chat.id if isinstance(msg.forward_origin, MessageOriginChannel) else (msg.text.strip() if msg.text else None)
        if isinstance(target, str) and target.lstrip("-").isdigit():
            target = int(target)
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
            await msg.reply_text(f"✅ FSub Added: <b>{html.escape(chat.title or str(chat.id))}</b>", parse_mode=ParseMode.HTML, reply_markup=admin_panel_keyboard())
        except Exception as e:
            await msg.reply_text(f"❌ Error: <code>{html.escape(str(e))}</code>", parse_mode=ParseMode.HTML)
        return

    if action == "add_ch":
        if isinstance(msg.forward_origin, MessageOriginChannel):
            await connect_channel_helper(update, context, msg.forward_origin.chat.id)
        elif msg.text:
            t = msg.text.strip()
            await connect_channel_helper(update, context, int(t) if t.lstrip("-").isdigit() else t)
        else:
            await msg.reply_text("❌ Channel se post forward karo ya Channel ID bhejo.")
        return

    # Logo OR Custom Video Cover Image Upload
    if action in ("wm_logo", "wm_cover"):
        cfg = db.get_channel_fast(chat_id)
        if not cfg:
            return
        wm = copy.deepcopy(cfg.get("watermark", DEFAULT_WATERMARK_CONFIG))
        wm_kb = InlineKeyboardMarkup([[InlineKeyboardButton("🎨 Back to Watermark", callback_data=f"wm:{chat_id}")]])
        field = "logo_file_id" if action == "wm_logo" else "custom_cover_id"

        if msg.text and msg.text.strip().lower() == "clear":
            wm[field] = ""
            await db.update_channel(chat_id, {"watermark": wm})
            context.user_data.pop("awaiting", None)
            await msg.reply_text("🗑 Cleared!", reply_markup=wm_kb)
            return

        fid = None
        if msg.photo:
            fid = msg.photo[-1].file_id
        elif msg.document and (msg.document.mime_type or "").startswith("image/"):
            fid = msg.document.file_id

        if not fid:
            await msg.reply_text("❌ Photo ya PNG Image bhejo (ya `clear` / `/cancel`).")
            return

        wm[field] = fid
        if action == "wm_logo":
            if wm.get("mode") == "off":
                wm["mode"] = "both" if wm.get("text") else "logo"
            elif wm.get("mode") == "text":
                wm["mode"] = "both"
        await db.update_channel(chat_id, {"watermark": wm})
        img_bytes = await get_cached_tg_image(context.bot, fid)
        context.user_data.pop("awaiting", None)

        if action == "wm_logo":
            logo_b = img_bytes
            sample_b = await asyncio.to_thread(generate_preview_sample, wm, logo_b)
            await msg.reply_photo(
                photo=InputFile(io.BytesIO(sample_b), filename="preview.jpg"),
                caption=f"✅ <b>Logo Saved & Active!</b> (Mode: <code>{wm['mode'].upper()}</code>)\nUpar dekho aapka logo aisa dikhega:",
                parse_mode=ParseMode.HTML,
                reply_markup=wm_kb,
            )
        else:
            await msg.reply_text("✅ Custom Video Cover saved!", reply_markup=wm_kb)
        return

    if not msg.text:
        await msg.reply_text("❌ Sirf text bhejo (ya /cancel).")
        return

    text = msg.text.strip()

    if action in ("adm_ban", "adm_unban") and uid == OWNER_ID:
        if not text.isdigit():
            await msg.reply_text("❌ Numeric User ID bhejo.")
            return
        await db.ban_user(int(text), ban=(action == "adm_ban"))
        context.user_data.pop("awaiting", None)
        await msg.reply_text("✅ Done!")
        return

    cfg = db.get_channel_fast(chat_id)
    back_kb = InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Back to Channel", callback_data=f"ch:{chat_id}")]])

    # Easy Caption Builder Header/Footer
    if action in ("eb_hdr", "eb_ftr"):
        eb = copy.deepcopy(cfg.get("easy_builder", DEFAULT_EASY_BUILDER))
        key = "header" if action == "eb_hdr" else "footer"
        eb[key] = "" if text.lower() == "clear" else text
        await db.update_channel(chat_id, {"easy_builder": eb})
        context.user_data.pop("awaiting", None)
        await msg.reply_text(
            "✅ Saved!\n\n" + format_easy_builder_text(eb),
            parse_mode=ParseMode.HTML,
            reply_markup=easy_builder_keyboard(chat_id, eb),
        )
        return

    # 2-Step Easy Button Builder
    if action == "btn_step1":
        context.user_data["btn_tmp_name"] = text
        context.user_data["awaiting"] = ("btn_step2", chat_id)
        await msg.reply_text(
            f"🔘 <b>Step 2/2: Ab Link ya @Username Bhejo</b>\n\n"
            f"Button Name: <b>{html.escape(text)}</b>\n"
            f"Ab apne Channel/Group ka <code>@username</code> (jaise <code>@MyChannel</code>) ya <code>https://t.me/...</code> link bhejo!\n\nCancel: /cancel",
            parse_mode=ParseMode.HTML,
        )
        return

    if action == "btn_step2":
        url = normalize_tg_url(text)
        if not url:
            await msg.reply_text("❌ Sahi `@username` (e.g. `@MyChannel`) ya `https://t.me/...` link bhejo:")
            return
        btn_name = context.user_data.pop("btn_tmp_name", "Join")
        bl = list(cfg.get("button_list", []))
        bl.append({"text": btn_name, "url": url})
        await db.update_channel(chat_id, {"button_list": bl})
        context.user_data.pop("awaiting", None)
        await msg.reply_text(
            f"✅ <b>Button Added!</b>\n\n" + format_buttons_overview(cfg),
            parse_mode=ParseMode.HTML,
            reply_markup=buttons_menu_keyboard(chat_id, cfg),
        )
        return

    if action == "wm_txt":
        wm = copy.deepcopy(cfg.get("watermark", DEFAULT_WATERMARK_CONFIG))
        wm["text"] = text
        if wm.get("mode") == "off":
            wm["mode"] = "both" if wm.get("logo_file_id") else "text"
        elif wm.get("mode") == "logo":
            wm["mode"] = "both"
        await db.update_channel(chat_id, {"watermark": wm})
        context.user_data.pop("awaiting", None)
        await msg.reply_text(f"✅ Watermark Text saved! (Mode: `{wm['mode'].upper()}`)", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎨 Back to Watermark", callback_data=f"wm:{chat_id}")]]))
    elif action == "tpl":
        await db.update_channel(chat_id, {"template": msg.text_html if msg.entities else msg.text})
        context.user_data.pop("awaiting", None)
        await msg.reply_text("✅ Template updated!", reply_markup=back_kb)
    elif action == "btn":
        if text.lower() == "clear":
            await db.update_channel(chat_id, {"buttons": "", "button_list": []})
            context.user_data.pop("awaiting", None)
            await msg.reply_text("🗑 Buttons cleared!", reply_markup=back_kb)
            return
        if not parse_buttons(text):
            await msg.reply_text("❌ Format galat hai! Example:\n<code>Join - @MyChannel</code>", parse_mode=ParseMode.HTML)
            return
        await db.update_channel(chat_id, {"buttons": text, "button_list": []})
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
            await msg.reply_text("❌ Sirf number (MB) bhejo:")
            return
        await db.update_channel(chat_id, {"min_size_mb": int(text)})
        context.user_data.pop("awaiting", None)
        await msg.reply_text(f"✅ Min Size: {text} MB!", reply_markup=back_kb)


# ----------------- CHANNEL AUTO-CAPTION & WATERMARK ENGINE -----------------

async def edit_caption_safe(bot, chat_id, msg_id, caption, reply_markup):
    for _ in range(3):
        try:
            await bot.edit_message_caption(
                chat_id=chat_id,
                message_id=msg_id,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
            return True
        except RetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except BadRequest as e:
            err = str(e).lower()
            if "message is not modified" in err:
                return False
            if "can't parse entities" in err:
                try:
                    await bot.edit_message_caption(chat_id=chat_id, message_id=msg_id, caption=caption, reply_markup=reply_markup)
                    return True
                except Exception:
                    return False
            return False
        except (Forbidden, Exception):
            return False
    return False


async def handle_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.channel_post
    if not msg:
        return

    chat_id = msg.chat.id
    cfg = db.get_channel_fast(chat_id)
    if not cfg or not cfg.get("enabled", True):
        return

    new_caption, reply_markup = build_caption_and_markup(msg, cfg)
    if new_caption is None:
        return

    wm = cfg.get("watermark", {})
    wm_active = wm.get("mode", "off") != "off"

    # 1. WATERMARK ON PHOTO POSTS
    if wm_active and msg.photo:
        try:
            tg_file = await context.bot.get_file(msg.photo[-1].file_id)
            raw_bytes = bytes(await tg_file.download_as_bytearray())
            logo_b = await get_cached_tg_image(context.bot, wm.get("logo_file_id", "")) if wm.get("mode") in ("logo", "both") else None
            wm_bytes = await asyncio.to_thread(apply_watermark, raw_bytes, wm, logo_b)
            await context.bot.edit_message_media(
                chat_id=chat_id,
                message_id=msg.message_id,
                media=InputMediaPhoto(
                    media=InputFile(io.BytesIO(wm_bytes), filename="photo.jpg"),
                    caption=new_caption,
                    parse_mode=ParseMode.HTML,
                ),
                reply_markup=reply_markup,
            )
            asyncio.create_task(db.increment_captioned(chat_id))
            return
        except Exception as e:
            logger.warning(f"Photo watermark fallback in {chat_id}: {e}")

    # 2. WATERMARK ON VIDEO COVER / THUMBNAIL (Or Custom Video Cover)
    elif wm_active and msg.video:
        raw_bytes = None
        if wm.get("custom_cover_id"):
            raw_bytes = await get_cached_tg_image(context.bot, wm["custom_cover_id"])
        if not raw_bytes:
            thumb_obj = (msg.video.cover[-1] if getattr(msg.video, "cover", None) else None) or msg.video.thumbnail
            if thumb_obj:
                raw_bytes = await get_cached_tg_image(context.bot, thumb_obj.file_id)

        if raw_bytes:
            try:
                logo_b = await get_cached_tg_image(context.bot, wm.get("logo_file_id", "")) if wm.get("mode") in ("logo", "both") else None
                wm_bytes = await asyncio.to_thread(apply_watermark, raw_bytes, wm, logo_b)
                await context.bot.edit_message_media(
                    chat_id=chat_id,
                    message_id=msg.message_id,
                    media=InputMediaVideo(
                        media=msg.video.file_id,
                        cover=InputFile(io.BytesIO(wm_bytes), filename="cover.jpg"),
                        caption=new_caption,
                        parse_mode=ParseMode.HTML,
                        width=msg.video.width,
                        height=msg.video.height,
                        duration=msg.video.duration,
                        supports_streaming=True,
                    ),
                    reply_markup=reply_markup,
                )
                asyncio.create_task(db.increment_captioned(chat_id))
                return
            except Exception as e:
                logger.warning(f"Video cover watermark fallback in {chat_id}: {e}")

    # 3. INSTANT CAPTION + BUTTONS (Documents, Audio, or fallback)
    if await edit_caption_safe(context.bot, chat_id, msg.message_id, new_caption, reply_markup):
        asyncio.create_task(db.increment_captioned(chat_id))


# ----------------- WEB SERVER + STARTUP -----------------

async def health_check(request):
    return web.Response(text="Advanced Auto Caption & Watermark Bot Running!")


async def main():
    await db.init_db(OWNER_ID)

    app_web = web.Application()
    app_web.router.add_get("/", health_check)
    app_web.router.add_get("/health", health_check)
    runner = web.AppRunner(app_web)
    await runner.setup()
    port = int(os.environ.get("PORT", 8080))
    await web.TCPSite(runner, "0.0.0.0", port).start()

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
    logger.info("Bot v3.2 (Easy Builder + Easy Buttons + Fixed Watermark) started!")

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
