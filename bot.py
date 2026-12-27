import asyncio
import html
import logging
import os
import signal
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
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from database import Database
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


# ----------------- UI BUILDERS -----------------

def main_menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⚙️ Channels Panel", callback_data="panel")],
        [InlineKeyboardButton("➕ Add New Channel", callback_data="add_ch")],
        [
            InlineKeyboardButton("📊 Stats", callback_data="stats"),
            InlineKeyboardButton("📖 Help & Tags", callback_data="help"),
        ],
    ])


def channel_panel_keyboard(chat_id: int, cfg: dict):
    status_txt = "🟢 Auto-Caption: ON" if cfg.get("enabled", True) else "🔴 Auto-Caption: OFF"
    mode_txt = "🔄 Mode: Replace" if cfg.get("mode", "replace") == "replace" else "➕ Mode: Append"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(status_txt, callback_data=f"tgl_en:{chat_id}"),
            InlineKeyboardButton(mode_txt, callback_data=f"tgl_mode:{chat_id}"),
        ],
        [
            InlineKeyboardButton("📝 Set Template", callback_data=f"set_tpl:{chat_id}"),
            InlineKeyboardButton("🔘 Set Buttons", callback_data=f"set_btn:{chat_id}"),
        ],
        [
            InlineKeyboardButton("🚫 Word/Link Filters", callback_data=f"flt:{chat_id}"),
            InlineKeyboardButton("🎬 Media Types", callback_data=f"med:{chat_id}"),
        ],
        [
            InlineKeyboardButton("👀 Live Preview", callback_data=f"prv:{chat_id}"),
            InlineKeyboardButton("🗑 Remove Channel", callback_data=f"del_ch:{chat_id}"),
        ],
        [InlineKeyboardButton("🔙 Back to Channels", callback_data="panel")],
    ])


def filters_keyboard(chat_id: int, cfg: dict):
    lnk = "✅" if cfg.get("strip_links", True) else "❌"
    usr = "✅" if cfg.get("strip_usernames", True) else "❌"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"🔗 Strip Links: {lnk}", callback_data=f"tgl_lnk:{chat_id}")],
        [InlineKeyboardButton(f"👤 Strip @Usernames: {usr}", callback_data=f"tgl_usr:{chat_id}")],
        [
            InlineKeyboardButton("🗑 Remove Words", callback_data=f"set_rm:{chat_id}"),
            InlineKeyboardButton("✏️ Replace Words", callback_data=f"set_rep:{chat_id}"),
        ],
        [InlineKeyboardButton("🔙 Back", callback_data=f"ch:{chat_id}")],
    ])


def media_keyboard(chat_id: int, cfg: dict):
    m = cfg.get("media_types", {})
    def ic(key):
        return "✅" if m.get(key, False) else "❌"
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


# ----------------- COMMANDS -----------------

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not db.is_admin(user.id):
        await update.message.reply_text("🚫 Ye private Advanced Auto-Caption Bot hai.")
        return

    context.user_data.pop("awaiting", None)
    await update.message.reply_text(
        f"👋 <b>Welcome {html.escape(user.first_name)}!</b>\n\n"
        "Ye aapka <b>Advanced Auto-Caption Bot</b> hai.\n"
        "Niche diye buttons se channels aur templates control karo:",
        parse_mode=ParseMode.HTML,
        reply_markup=main_menu_keyboard(),
    )


async def cmd_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not db.is_admin(update.effective_user.id):
        return
    channels = await db.get_all_channels()
    rows = [
        [InlineKeyboardButton(f"📢 {ch.get('title', ch['_id'])}", callback_data=f"ch:{ch['_id']}")]
        for ch in channels
    ]
    rows.append([InlineKeyboardButton("➕ Add New Channel", callback_data="add_ch")])
    rows.append([InlineKeyboardButton("🏠 Main Menu", callback_data="home")])
    text = "📢 <b>Connected Channels:</b>\nSetting edit karne ke liye channel select karo:" if channels else "❌ Abhi koi channel connected nahi hai."
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows))


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not db.is_admin(update.effective_user.id):
        return
    await update.message.reply_text(get_help_text(), parse_mode=ParseMode.HTML)


def get_help_text():
    return (
        "📖 <b>Available Placeholders (Variables):</b>\n\n"
        "• <code>{file_name}</code> — Original file name\n"
        "• <code>{clean_name}</code> — Clean name (dots/links removed)\n"
        "• <code>{file_size}</code> — File size (MB/GB)\n"
        "• <code>{duration}</code> — Video/Audio duration\n"
        "• <code>{quality}</code> — Auto-detected quality (1080p, 720p...)\n"
        "• <code>{language}</code> — Auto-detected language\n"
        "• <code>{ext}</code> — File extension (MKV, MP4...)\n"
        "• <code>{caption}</code> — Filtered original caption\n"
        "• <code>{channel_title}</code> — Channel ka naam\n\n"
        "🎨 <b>HTML Tags Supported:</b>\n"
        "<code>&lt;b&gt;Bold&lt;/b&gt;</code>, <code>&lt;i&gt;Italic&lt;/i&gt;</code>, "
        "<code>&lt;code&gt;Mono&lt;/code&gt;</code>, <code>&lt;blockquote&gt;Quote&lt;/blockquote&gt;</code>\n\n"
        "👮 <b>Owner Commands:</b>\n"
        "<code>/addadmin USER_ID</code> | <code>/deladmin USER_ID</code> | <code>/admins</code>\n"
        "<code>/addchannel -100xxxx</code> | <code>/cancel</code>"
    )


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not db.is_admin(update.effective_user.id):
        return
    st = await db.get_stats()
    await update.message.reply_text(
        f"📊 <b>Bot Statistics</b>\n\n"
        f"📢 Connected Channels: <code>{st['total_channels']}</code>\n"
        f"✍️ Total Posts Captioned: <code>{st['total_captioned']}</code>\n"
        f"👮 Total Admins: <code>{len(db.admin_cache)}</code>",
        parse_mode=ParseMode.HTML,
    )


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not db.is_admin(update.effective_user.id):
        return
    context.user_data.pop("awaiting", None)
    await update.message.reply_text("❌ Current action cancel kar diya gaya.", reply_markup=main_menu_keyboard())


async def cmd_addchannel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not db.is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("Usage: <code>/addchannel -1001234567890</code> (ya @username)", parse_mode=ParseMode.HTML)
        return
    await connect_channel_helper(update, context, context.args[0])


async def cmd_addadmin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: <code>/addadmin 123456789</code>", parse_mode=ParseMode.HTML)
        return
    uid = int(context.args[0])
    await db.add_admin(uid)
    await update.message.reply_text(f"✅ User <code>{uid}</code> ko Admin bana diya.", parse_mode=ParseMode.HTML)


async def cmd_deladmin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: <code>/deladmin 123456789</code>", parse_mode=ParseMode.HTML)
        return
    uid = int(context.args[0])
    if uid == OWNER_ID:
        await update.message.reply_text("❌ Owner ko remove nahi kar sakte!")
        return
    await db.remove_admin(uid)
    await update.message.reply_text(f"🗑 User <code>{uid}</code> admin list se hata diya.", parse_mode=ParseMode.HTML)


async def cmd_admins(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    admins = await db.get_admins()
    txt = "\n".join(f"• <code>{a}</code>" for a in admins)
    await update.message.reply_text(f"👮 <b>Authorized Admins:</b>\n{txt}", parse_mode=ParseMode.HTML)


# ----------------- CALLBACK HANDLER -----------------

async def handle_callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not db.is_admin(query.from_user.id):
        await query.answer("Unauthorized!", show_alert=True)
        return
    await query.answer()
    data = query.data

    if data == "home":
        context.user_data.pop("awaiting", None)
        await query.edit_message_text(
            "🏠 <b>Main Menu</b>\nNiche options choose karo:",
            parse_mode=ParseMode.HTML,
            reply_markup=main_menu_keyboard(),
        )
        return

    if data == "panel":
        context.user_data.pop("awaiting", None)
        channels = await db.get_all_channels()
        rows = [
            [InlineKeyboardButton(f"📢 {ch.get('title', ch['_id'])}", callback_data=f"ch:{ch['_id']}")]
            for ch in channels
        ]
        rows.append([InlineKeyboardButton("➕ Add New Channel", callback_data="add_ch")])
        rows.append([InlineKeyboardButton("🏠 Main Menu", callback_data="home")])
        text = "📢 <b>Connected Channels:</b>\nSetting edit karne ke liye channel select karo:" if channels else "❌ Abhi koi channel connected nahi hai."
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows))
        return

    if data == "add_ch":
        context.user_data["awaiting"] = ("add_ch", None)
        await query.edit_message_text(
            "➕ <b>Channel Connect Karo</b>\n\n"
            "1️⃣ Pehle Bot ko apne channel me <b>Admin</b> banao (<i>Edit Messages</i> permission ON rakhna).\n"
            "2️⃣ Phir apne channel se koi bhi ek post mujhe yahan <b>Forward</b> kar do (ya channel ID `-100xxxx` / `@username` bhejo).\n\n"
            "Cancel karne ke liye /cancel bhejo.",
            parse_mode=ParseMode.HTML,
        )
        return

    if data == "stats":
        st = await db.get_stats()
        await query.edit_message_text(
            f"📊 <b>Bot Statistics</b>\n\n"
            f"📢 Connected Channels: <code>{st['total_channels']}</code>\n"
            f"✍️ Total Posts Captioned: <code>{st['total_captioned']}</code>\n"
            f"👮 Authorized Admins: <code>{len(db.admin_cache)}</code>",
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

    # Channel-specific callbacks
    parts = data.split(":")
    action = parts[0]

    if action == "tgl_m":
        mtype = parts[1]
        chat_id = int(parts[2])
        cfg = await db.get_channel(chat_id)
        if not cfg:
            return
        media_types = cfg.get("media_types", {})
        media_types[mtype] = not media_types.get(mtype, False)
        await db.update_channel(chat_id, {"media_types": media_types})
        cfg["media_types"] = media_types
        await query.edit_message_reply_markup(reply_markup=media_keyboard(chat_id, cfg))
        return

    chat_id = int(parts[1])
    cfg = await db.get_channel(chat_id)
    if not cfg:
        await query.edit_message_text("❌ Channel database me nahi mila.", reply_markup=main_menu_keyboard())
        return

    if action == "ch":
        context.user_data.pop("awaiting", None)
        title = html.escape(cfg.get("title", str(chat_id)))
        rm_count = len(cfg.get("remove_words", []))
        rep_count = len(cfg.get("replace_words", {}))
        btn_status = "Set ✅" if cfg.get("buttons") else "None ❌"
        await query.edit_message_text(
            f"⚙️ <b>Channel Settings:</b> {title}\n"
            f"🆔 <code>{chat_id}</code>\n\n"
            f"🔘 <b>Buttons:</b> {btn_status}\n"
            f"🚫 <b>Remove Words:</b> {rm_count} | <b>Replace:</b> {rep_count}\n\n"
            f"📝 <b>Current Template:</b>\n<pre>{html.escape(cfg.get('template', ''))}</pre>",
            parse_mode=ParseMode.HTML,
            reply_markup=channel_panel_keyboard(chat_id, cfg),
        )

    elif action == "tgl_en":
        new_val = not cfg.get("enabled", True)
        await db.update_channel(chat_id, {"enabled": new_val})
        cfg["enabled"] = new_val
        await query.edit_message_reply_markup(reply_markup=channel_panel_keyboard(chat_id, cfg))

    elif action == "tgl_mode":
        new_mode = "append" if cfg.get("mode", "replace") == "replace" else "replace"
        await db.update_channel(chat_id, {"mode": new_mode})
        cfg["mode"] = new_mode
        await query.edit_message_reply_markup(reply_markup=channel_panel_keyboard(chat_id, cfg))

    elif action == "set_tpl":
        context.user_data["awaiting"] = ("tpl", chat_id)
        await query.edit_message_text(
            "📝 <b>Naya Caption Template Bhejo:</b>\n\n"
            "Available tags: <code>{file_name}</code>, <code>{clean_name}</code>, <code>{file_size}</code>, "
            "<code>{duration}</code>, <code>{quality}</code>, <code>{language}</code>, <code>{ext}</code>, "
            "<code>{caption}</code>, <code>{channel_title}</code>\n\n"
            "HTML tags ya Telegram Bold/Italic formatting dono chalegi. Cancel ke liye /cancel bhejo.",
            parse_mode=ParseMode.HTML,
        )

    elif action == "set_btn":
        context.user_data["awaiting"] = ("btn", chat_id)
        await query.edit_message_text(
            "🔘 <b>Auto URL Buttons Format:</b>\n\n"
            "Ek button per line aise bhejo:\n"
            "<code>Join Main - https://t.me/channel1</code>\n"
            "Same row me 2 buttons ke liye <code>|</code> use karo:\n"
            "<code>Updates - https://t.me/c1 | Backup - https://t.me/c2</code>\n\n"
            "Buttons hatane ke liye <code>clear</code> bhejo. Cancel ke liye /cancel.",
            parse_mode=ParseMode.HTML,
        )

    elif action == "flt":
        rm = ", ".join(cfg.get("remove_words", [])) or "None"
        rep = ", ".join(f"{k} => {v}" for k, v in cfg.get("replace_words", {}).items()) or "None"
        await query.edit_message_text(
            f"🚫 <b>Word & Link Filters</b>\n\n"
            f"🗑 <b>Remove Words:</b> <code>{html.escape(rm)}</code>\n"
            f"✏️ <b>Replace Rules:</b> <code>{html.escape(rep)}</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=filters_keyboard(chat_id, cfg),
        )

    elif action == "tgl_lnk":
        val = not cfg.get("strip_links", True)
        await db.update_channel(chat_id, {"strip_links": val})
        cfg["strip_links"] = val
        await query.edit_message_reply_markup(reply_markup=filters_keyboard(chat_id, cfg))

    elif action == "tgl_usr":
        val = not cfg.get("strip_usernames", True)
        await db.update_channel(chat_id, {"strip_usernames": val})
        cfg["strip_usernames"] = val
        await query.edit_message_reply_markup(reply_markup=filters_keyboard(chat_id, cfg))

    elif action == "set_rm":
        context.user_data["awaiting"] = ("rm_words", chat_id)
        await query.edit_message_text(
            "🗑 <b>Remove Words Set Karo:</b>\n\n"
            "Comma (<code>,</code>) se separate karke words bhejo jo caption/filename se hatane hain:\n"
            "Example: <code>@OldChannel, www.site.com, HindiDubbed</code>\n\n"
            "List khali karne ke liye <code>clear</code> bhejo. Cancel: /cancel",
            parse_mode=ParseMode.HTML,
        )

    elif action == "set_rep":
        context.user_data["awaiting"] = ("rep_words", chat_id)
        await query.edit_message_text(
            "✏️ <b>Replace Words Set Karo:</b>\n\n"
            "Har line me <code>old => new</code> format me bhejo:\n"
            "Example:\n<code>x264 => HEVC\nOldBrand => MyChannel</code>\n\n"
            "Rules hatane ke liye <code>clear</code> bhejo. Cancel: /cancel",
            parse_mode=ParseMode.HTML,
        )

    elif action == "med":
        await query.edit_message_text(
            "🎬 <b>Kis Media Pe Auto-Caption Lage?</b>\nTap karke ON/OFF karo:",
            parse_mode=ParseMode.HTML,
            reply_markup=media_keyboard(chat_id, cfg),
        )

    elif action == "prv":
        caption_txt, markup = build_preview(cfg, cfg.get("title", "Channel"))
        await context.bot.send_message(
            chat_id=query.from_user.id,
            text=f"👀 <b>Live Caption Preview:</b>\n\n{caption_txt}",
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )

    elif action == "del_ch":
        await query.edit_message_text(
            f"⚠️ Pakka <b>{html.escape(cfg.get('title', str(chat_id)))}</b> ko remove karna hai?",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("✅ Haan, Delete", callback_data=f"del_yes:{chat_id}"),
                    InlineKeyboardButton("❌ Cancel", callback_data=f"ch:{chat_id}"),
                ]
            ]),
        )

    elif action == "del_yes":
        await db.delete_channel(chat_id)
        await query.edit_message_text("🗑 Channel remove kar diya gaya!", reply_markup=main_menu_keyboard())


# ----------------- INPUT & CHANNEL CONNECT -----------------

async def connect_channel_helper(update: Update, context: ContextTypes.DEFAULT_TYPE, identifier):
    msg = update.message
    try:
        chat = await context.bot.get_chat(identifier)
        member = await context.bot.get_chat_member(chat.id, context.bot.id)
        if member.status not in ("administrator", "creator"):
            await msg.reply_text("❌ Bot is channel me Admin nahi hai! Pehle Admin banao aur Edit Messages permission do.")
            return
        if member.status == "administrator" and not getattr(member, "can_edit_messages", False):
            await msg.reply_text("⚠️ Bot ko <b>Edit Messages</b> permission nahi mili hai! Permission ON karo.", parse_mode=ParseMode.HTML)
            return

        await db.add_channel(chat.id, chat.title or str(chat.id))
        context.user_data.pop("awaiting", None)
        await msg.reply_text(
            f"✅ <b>Channel Connected:</b> {html.escape(chat.title or str(chat.id))}\n🆔 <code>{chat.id}</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⚙️ Open Channel Settings", callback_data=f"ch:{chat.id}")],
                [InlineKeyboardButton("🏠 Main Menu", callback_data="home")],
            ]),
        )
    except Exception as e:
        await msg.reply_text(f"❌ Channel connect nahi ho paya: <code>{html.escape(str(e))}</code>", parse_mode=ParseMode.HTML)


async def handle_private_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or not db.is_admin(update.effective_user.id):
        return
    awaiting = context.user_data.get("awaiting")
    if not awaiting:
        return

    action, chat_id = awaiting
    msg = update.message

    if action == "add_ch":
        if isinstance(msg.forward_origin, MessageOriginChannel):
            await connect_channel_helper(update, context, msg.forward_origin.chat.id)
        elif msg.text:
            target = msg.text.strip()
            if target.lstrip("-").isdigit():
                target = int(target)
            await connect_channel_helper(update, context, target)
        else:
            await msg.reply_text("❌ Channel se post forward karo ya Channel ID bhejo.")
        return

    if not msg.text:
        await msg.reply_text("❌ Sirf text bhejo (ya /cancel karo).")
        return

    text = msg.text.strip()
    back_kb = InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Back to Channel", callback_data=f"ch:{chat_id}")]])

    if action == "tpl":
        # Agar user ne Telegram formatting (bold/italic) use ki hai toh text_html lo, warna raw text
        final_tpl = msg.text_html if msg.entities else msg.text
        await db.update_channel(chat_id, {"template": final_tpl})
        context.user_data.pop("awaiting", None)
        await msg.reply_text("✅ Caption template update ho gaya!", reply_markup=back_kb)

    elif action == "btn":
        if text.lower() == "clear":
            await db.update_channel(chat_id, {"buttons": ""})
            context.user_data.pop("awaiting", None)
            await msg.reply_text("🗑 Buttons clear kar diye gaye!", reply_markup=back_kb)
            return
        if not parse_buttons(text):
            await msg.reply_text("❌ Format galat hai! Example:\n<code>Join - https://t.me/mychannel</code>", parse_mode=ParseMode.HTML)
            return
        await db.update_channel(chat_id, {"buttons": text})
        context.user_data.pop("awaiting", None)
        await msg.reply_text("✅ Auto URL Buttons save ho gaye!", reply_markup=back_kb)

    elif action == "rm_words":
        if text.lower() == "clear":
            words = []
        else:
            words = [w.strip() for w in text.split(",") if w.strip()]
        await db.update_channel(chat_id, {"remove_words": words})
        context.user_data.pop("awaiting", None)
        await msg.reply_text(f"✅ {len(words)} Remove Words save ho gaye!", reply_markup=back_kb)

    elif action == "rep_words":
        if text.lower() == "clear":
            rep_dict = {}
        else:
            rep_dict = {}
            for line in text.splitlines():
                if "=>" in line:
                    old, new = line.split("=>", 1)
                    if old.strip():
                        rep_dict[old.strip()] = new.strip()
        await db.update_channel(chat_id, {"replace_words": rep_dict})
        context.user_data.pop("awaiting", None)
        await msg.reply_text(f"✅ {len(rep_dict)} Replace Rules save ho gaye!", reply_markup=back_kb)


# ----------------- CHANNEL AUTO-CAPTION ENGINE -----------------

async def handle_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.channel_post
    if not msg:
        return

    chat_id = msg.chat.id
    cfg = await db.get_channel(chat_id)
    if not cfg or not cfg.get("enabled", True):
        return

    new_caption, reply_markup = build_caption_and_markup(msg, cfg)
    if new_caption is None:
        return

    for attempt in range(3):
        try:
            await context.bot.edit_message_caption(
                chat_id=chat_id,
                message_id=msg.message_id,
                caption=new_caption,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
            await db.increment_captioned()
            break
        except RetryAfter as e:
            logger.warning(f"FloodWait {e.retry_after}s in {chat_id}")
            await asyncio.sleep(e.retry_after + 1)
        except BadRequest as e:
            err = str(e).lower()
            if "message is not modified" in err:
                break
            elif "can't parse entities" in err:
                # HTML tag broken ho toh plain text fallback
                try:
                    await context.bot.edit_message_caption(
                        chat_id=chat_id,
                        message_id=msg.message_id,
                        caption=new_caption,
                        reply_markup=reply_markup,
                    )
                    await db.increment_captioned()
                except Exception as ex:
                    logger.error(f"Fallback failed: {ex}")
                break
            else:
                logger.error(f"BadRequest in {chat_id}: {e}")
                break
        except Forbidden:
            logger.error(f"No permission in {chat_id}")
            break
        except Exception as e:
            logger.error(f"Unexpected error in {chat_id}: {e}")
            break


# ----------------- WEB SERVER + STARTUP -----------------

async def health_check(request):
    return web.Response(text="Advanced Auto Caption Bot is Running!")


async def main():
    await db.init_db(OWNER_ID)

    app_web = web.Application()
    app_web.router.add_get("/", health_check)
    app_web.router.add_get("/health", health_check)
    runner = web.AppRunner(app_web)
    await runner.setup()
    port = int(os.environ.get("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info(f"Web server listening on port {port}")

    bot_app = Application.builder().token(BOT_TOKEN).build()

    bot_app.add_handler(CommandHandler("start", cmd_start))
    bot_app.add_handler(CommandHandler(["panel", "settings"], cmd_panel))
    bot_app.add_handler(CommandHandler("help", cmd_help))
    bot_app.add_handler(CommandHandler("stats", cmd_stats))
    bot_app.add_handler(CommandHandler("cancel", cmd_cancel))
    bot_app.add_handler(CommandHandler("addchannel", cmd_addchannel))
    bot_app.add_handler(CommandHandler("addadmin", cmd_addadmin))
    bot_app.add_handler(CommandHandler("deladmin", cmd_deladmin))
    bot_app.add_handler(CommandHandler("admins", cmd_admins))

    bot_app.add_handler(CallbackQueryHandler(handle_callbacks))
    bot_app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, handle_private_input))
    bot_app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST, handle_channel_post))

    await bot_app.initialize()
    await bot_app.start()
    await bot_app.updater.start_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)
    logger.info("Bot polling started successfully!")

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
