import html
import re
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

QUALITY_PATTERNS = [
    (r"\b(2160p|4k|uhd)\b", "4K UHD"),
    (r"\b(1080p|fhd)\b", "1080p"),
    (r"\b(720p|hd)\b", "720p"),
    (r"\b(480p|sd)\b", "480p"),
    (r"\b(360p)\b", "360p"),
    (r"\b(web[-_.]?dl|webrip)\b", "WEB-DL"),
    (r"\b(bluray|bdrip)\b", "BluRay"),
    (r"\b(hdrip|camrip|hdts)\b", "HDRip"),
]

CODEC_PATTERNS = [
    (r"\b(hevc|x265|h\.?265)\b", "HEVC"),
    (r"\b(x264|h\.?264|avc)\b", "x264"),
    (r"\b(10[-_ ]?bit)\b", "10bit"),
    (r"\b(av1)\b", "AV1"),
    (r"\b(ddp?5\.1|dolby|atmos)\b", "DD+5.1"),
]

LANGUAGE_KEYWORDS = [
    "Dual Audio", "Multi Audio", "Hindi", "English", "Tamil",
    "Telugu", "Malayalam", "Kannada", "Bengali", "Punjabi",
    "Marathi", "Japanese", "Korean", "ESub", "Subtitled",
]

PROMO_LINE_RE = re.compile(
    r"^(join|backup|channel|uploaded\s*by|credit|follow|share|download\s*(here|now|link)|"
    r"click\s*here|subscribe|powered\s*by|mirror|visit|for\s*more)\b[\s:👉🔗⚡🚀📢]*$",
    re.IGNORECASE,
)

PROMO_LINK_ANCHOR_RE = re.compile(
    r"\b(join|click\s*here|download|backup|channel|telegram|subscribe|watch\s*now|link)\b",
    re.IGNORECASE,
)

SMALL_CAPS_MAP = str.maketrans(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "ᴀʙᴄᴅᴇғɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢᴀʙᴄᴅᴇғɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢ",
)


def to_small_caps(text: str) -> str:
    return text.translate(SMALL_CAPS_MAP)


def normalize_tg_url(raw: str):
    """Converts @username or t.me/xyz automatically into valid https://t.me/xyz URL."""
    raw = raw.strip()
    if raw.startswith("@") and len(raw) > 2:
        return f"https://t.me/{raw[1:]}"
    if raw.startswith(("t.me/", "telegram.me/")):
        return f"https://{raw}"
    if raw.startswith(("http://", "https://", "tg://")):
        return raw
    return None


def build_easy_template(eb: dict) -> str:
    lines = []
    if eb.get("header"):
        lines.append(f"<b>{html.escape(eb['header'])}</b>")
    if eb.get("title", True):
        lines.append("<b>🎬 {title}</b>")

    info_parts = []
    if eb.get("size", True):
        info_parts.append("<b>📦 Size:</b> <code>{file_size}</code>")
    if eb.get("quality", True):
        info_parts.append("<b>🎞 Quality:</b> <code>{quality}</code>")
    if eb.get("codec", False):
        info_parts.append("<b>🧬 Codec:</b> <code>{codec}</code>")
    if eb.get("language", True):
        info_parts.append("<b>🌐 Audio:</b> <code>{language}</code>")
    if eb.get("duration", False):
        info_parts.append("<b>⏱ Duration:</b> <code>{duration}</code>")

    if info_parts:
        lines.append("")
        lines.append("<blockquote>" + "\n".join(info_parts) + "</blockquote>")

    if eb.get("hashtags", False):
        lines.append("\n<b>{hashtags}</b>")
    if eb.get("footer"):
        lines.append(f"\n<b>{html.escape(eb['footer'])}</b>")

    return "\n".join(lines).strip() or "<b>{title}</b>"


def format_bytes(size: int) -> str:
    if not size:
        return "N/A"
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if size < 1024:
            return f"{size:.2f} {unit}" if unit != "B" else f"{size} B"
        size /= 1024
    return f"{size:.2f} PB"


def format_duration(seconds: int) -> str:
    if not seconds:
        return "N/A"
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def detect_quality(text: str, height: int = 0) -> str:
    if text:
        for pattern, label in QUALITY_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                return label
    if height:
        if height >= 2000:
            return "4K UHD"
        if height >= 1000:
            return "1080p"
        if height >= 700:
            return "720p"
        if height >= 450:
            return "480p"
        return f"{height}p"
    return "N/A"


def detect_codec(text: str) -> str:
    if not text:
        return "N/A"
    found = []
    for pattern, label in CODEC_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE) and label not in found:
            found.append(label)
    return " ".join(found) if found else "N/A"


def detect_year(text: str) -> str:
    if not text:
        return "N/A"
    m = re.search(r"\b(19\d{2}|20[0-3]\d)\b", text)
    return m.group(1) if m else "N/A"


def detect_season_ep(text: str) -> str:
    if not text:
        return "N/A"
    m = re.search(r"\b(S\d{1,2}\s*E\d{1,3}|Season\s*\d+|Ep?\s*\d{1,3})\b", text, re.IGNORECASE)
    return m.group(1).upper().replace(" ", "") if m else "N/A"


def detect_language(text: str) -> str:
    if not text:
        return "N/A"
    found = []
    for lang in LANGUAGE_KEYWORDS:
        if re.search(rf"\b{re.escape(lang)}\b", text, re.IGNORECASE):
            if lang not in found:
                found.append(lang)
    return ", ".join(found) if found else "N/A"


def build_hashtags(quality: str, language: str, year: str, ext: str) -> str:
    tags = []
    for item in [quality, year, ext]:
        if item and item != "N/A":
            clean = re.sub(r"[^a-zA-Z0-9]", "", item)
            if clean:
                tags.append(f"#{clean}")
    if language and language != "N/A":
        for lang in language.split(",")[:2]:
            clean = re.sub(r"[^a-zA-Z0-9]", "", lang.strip())
            if clean:
                tags.append(f"#{clean}")
    return " ".join(tags) if tags else "#Media"


def strip_caption_entities(raw_text: str, entities, config: dict) -> str:
    if not raw_text or not entities:
        return raw_text or ""
    strip_links = config.get("strip_links", True)
    strip_users = config.get("strip_usernames", True)

    chars = list(raw_text)
    for ent in entities:
        etype = ent.type
        start, end = ent.offset, ent.offset + ent.length
        snippet = raw_text[start:end]
        remove_span = False
        if etype == "url" and strip_links:
            remove_span = True
        elif etype == "mention" and strip_users:
            remove_span = True
        elif etype == "text_link" and strip_links:
            if PROMO_LINK_ANCHOR_RE.search(snippet) and len(snippet) < 40:
                remove_span = True
        if remove_span:
            for i in range(start, min(end, len(chars))):
                chars[i] = " "
    return "".join(chars)


def apply_text_filters(text: str, config: dict) -> str:
    if not text:
        return ""
    if config.get("strip_usernames", True):
        text = re.sub(r"@\w+", "", text)
    if config.get("strip_links", True):
        text = re.sub(r"(https?://\S+|t\.me/\S+|telegram\.me/\S+|www\.\S+)", "", text, flags=re.IGNORECASE)

    for word in config.get("remove_words", []):
        if word.strip():
            text = re.sub(re.escape(word.strip()), "", text, flags=re.IGNORECASE)

    for old, new in config.get("replace_words", {}).items():
        if old.strip():
            text = re.sub(re.escape(old.strip()), new, text, flags=re.IGNORECASE)

    text = re.sub(r"\[\s*[-|_•]*\s*\]|\(\s*[-|_•]*\s*\)|\{\s*[-|_•]*\s*\}", "", text)

    clean_lines = []
    for line in text.splitlines():
        line = re.sub(r"[ \t]{2,}", " ", line).strip()
        line = re.sub(r"^(join|backup|link|credit|uploaded\s*by|channel)\s*[:\-–|👉🔗]*\s*$", "", line, flags=re.IGNORECASE)
        line = line.strip(" |-–•:")
        if line and not PROMO_LINE_RE.match(line):
            clean_lines.append(line)
    return "\n".join(clean_lines).strip()


def clean_filename(filename: str, config: dict) -> str:
    if not filename:
        return "Media File"
    name = re.sub(r"\.[a-zA-Z0-9]{2,5}$", "", filename)
    name = apply_text_filters(name, config)
    name = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", name)
    name = re.sub(r"_+", " ", name)
    name = re.sub(r"\s{2,}", " ", name).strip(" -_")
    return name or "Media File"


def extract_clean_title(raw_caption: str, entities, file_name: str, config: dict) -> str:
    if raw_caption and raw_caption.strip():
        no_ent = strip_caption_entities(raw_caption, entities, config)
        filtered = apply_text_filters(no_ent, config)
        if filtered:
            return filtered.splitlines()[0].strip()
    return clean_filename(file_name, config)


def parse_buttons(btn_text: str):
    if not btn_text or not btn_text.strip():
        return None
    keyboard = []
    for line in btn_text.strip().splitlines():
        row = []
        for part in line.split("|"):
            part = part.strip()
            if " - " in part:
                text, raw_url = part.split(" - ", 1)
                text = text.strip()
                url = normalize_tg_url(raw_url)
                if text and url:
                    row.append(InlineKeyboardButton(text=text, url=url))
        if row:
            keyboard.append(row)
    return InlineKeyboardMarkup(keyboard) if keyboard else None


def get_channel_markup(config: dict):
    btn_list = config.get("button_list", [])
    if btn_list:
        cols = config.get("button_cols", 1)
        keyboard = []
        row = []
        for b in btn_list:
            url = normalize_tg_url(b.get("url", ""))
            if b.get("text") and url:
                row.append(InlineKeyboardButton(text=b["text"], url=url))
                if len(row) >= cols:
                    keyboard.append(row)
                    row = []
        if row:
            keyboard.append(row)
        if keyboard:
            return InlineKeyboardMarkup(keyboard)
    return parse_buttons(config.get("buttons", ""))


def extract_media_info(message):
    media_type = None
    file_name = ""
    file_size = 0
    duration = 0
    height = 0

    if message.video:
        media_type = "video"
        v = message.video
        file_name = v.file_name or f"Video_{v.file_unique_id}.mp4"
        file_size = v.file_size or 0
        duration = v.duration or 0
        height = v.height or 0
    elif message.document:
        media_type = "document"
        d = message.document
        file_name = d.file_name or f"Document_{d.file_unique_id}"
        file_size = d.file_size or 0
    elif message.photo:
        media_type = "photo"
        p = message.photo[-1]
        file_name = f"Photo_{p.file_unique_id}.jpg"
        file_size = p.file_size or 0
        height = p.height or 0
    elif message.audio:
        media_type = "audio"
        a = message.audio
        file_name = a.file_name or a.title or f"Audio_{a.file_unique_id}.mp3"
        file_size = a.file_size or 0
        duration = a.duration or 0
    elif message.animation:
        media_type = "animation"
        an = message.animation
        file_name = an.file_name or f"GIF_{an.file_unique_id}.mp4"
        file_size = an.file_size or 0
        duration = an.duration or 0
        height = an.height or 0

    ext = file_name.rsplit(".", 1)[-1].upper() if "." in file_name else (media_type.upper() if media_type else "FILE")
    return {
        "media_type": media_type,
        "file_name": file_name,
        "file_size": file_size,
        "duration": duration,
        "height": height,
        "ext": ext,
    }


def apply_font_style(text: str, style: str) -> str:
    safe = html.escape(text)
    if style == "smallcaps":
        return html.escape(to_small_caps(text))
    if style == "bold":
        return f"<b>{safe}</b>"
    if style == "mono":
        return f"<code>{safe}</code>"
    return safe


def render_caption(template: str, variables: dict, config: dict, orig_caption: str = "") -> str:
    font_style = config.get("font_style", "normal")
    mode = config.get("mode", "replace")
    result = template

    for key, val in variables.items():
        if key in ("title", "clean_name", "file_name"):
            formatted_val = apply_font_style(str(val), font_style)
        else:
            formatted_val = html.escape(str(val))
        result = result.replace(f"{{{key}}}", formatted_val)

    if mode == "append" and orig_caption and "{caption}" not in template:
        result = f"{html.escape(orig_caption)}\n\n{result}"

    if len(result) > 1024:
        result = result[:1020] + "..."
    return result


def build_caption_and_markup(message, config: dict):
    info = extract_media_info(message)
    mtype = info["media_type"]
    if not mtype or not config.get("media_types", {}).get(mtype, False):
        return None, None

    min_mb = config.get("min_size_mb", 0)
    if min_mb and info["file_size"] and info["file_size"] < (min_mb * 1024 * 1024):
        return None, None

    raw_caption = message.caption or ""
    check_str = f"{info['file_name']} {raw_caption}".lower()
    for iw in config.get("ignore_words", []):
        if iw.strip() and iw.strip().lower() in check_str:
            return None, None

    no_ent_caption = strip_caption_entities(raw_caption, message.caption_entities, config)
    filtered_caption = apply_text_filters(no_ent_caption, config)
    clean_title = extract_clean_title(raw_caption, message.caption_entities, info["file_name"], config)
    clean_fn = clean_filename(info["file_name"], config)
    search_text = f"{info['file_name']} {raw_caption}"

    quality = detect_quality(search_text, info["height"])
    language = detect_language(search_text)
    year = detect_year(search_text)

    variables = {
        "title": clean_title,
        "file_name": info["file_name"],
        "clean_name": clean_fn,
        "small_name": to_small_caps(clean_title),
        "file_size": format_bytes(info["file_size"]),
        "duration": format_duration(info["duration"]),
        "quality": quality,
        "codec": detect_codec(search_text),
        "year": year,
        "season_ep": detect_season_ep(search_text),
        "language": language,
        "ext": info["ext"],
        "hashtags": build_hashtags(quality, language, year, info["ext"]),
        "caption": filtered_caption,
        "channel_title": message.chat.title or "Channel",
        "channel_username": f"@{message.chat.username}" if message.chat.username else (message.chat.title or "Channel"),
    }

    final_caption = render_caption(
        config.get("template", ""), variables, config, orig_caption=filtered_caption
    )
    markup = get_channel_markup(config)
    return final_caption, markup


def build_preview(config: dict, channel_title: str):
    sample_title = "Pushpa 2 The Rule (2024) Hindi Dubbed 1080p WEB-DL"
    variables = {
        "title": sample_title,
        "file_name": "Pushpa.2.The.Rule.2024.1080p.Hindi.WEB-DL.HEVC.mkv",
        "clean_name": "Pushpa 2 The Rule 2024 1080p Hindi WEB-DL HEVC",
        "small_name": to_small_caps(sample_title),
        "file_size": "2.45 GB",
        "duration": "03:01:12",
        "quality": "1080p",
        "codec": "HEVC",
        "year": "2024",
        "season_ep": "N/A",
        "language": "Hindi",
        "ext": "MKV",
        "hashtags": "#1080p #2024 #MKV #Hindi",
        "caption": sample_title,
        "channel_title": channel_title,
        "channel_username": "@MyChannel",
    }
    final_caption = render_caption(
        config.get("template", ""), variables, config, orig_caption=sample_title
    )
    markup = get_channel_markup(config)
    return final_caption, markup
