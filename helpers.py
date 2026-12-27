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
    (r"\b(hdrip)\b", "HDRip"),
]

LANGUAGE_KEYWORDS = [
    "Dual Audio",
    "Multi Audio",
    "Hindi",
    "English",
    "Tamil",
    "Telugu",
    "Malayalam",
    "Kannada",
    "Bengali",
    "Punjabi",
    "Marathi",
    "Japanese",
    "Korean",
    "ESub",
    "Subtitled",
]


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
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def detect_quality(text: str, height: int = 0) -> str:
    if text:
        for pattern, label in QUALITY_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                return label
    if height:
        if height >= 2000:
            return "4K UHD"
        elif height >= 1000:
            return "1080p"
        elif height >= 700:
            return "720p"
        elif height >= 450:
            return "480p"
        return f"{height}p"
    return "N/A"


def detect_language(text: str) -> str:
    if not text:
        return "N/A"
    found = []
    for lang in LANGUAGE_KEYWORDS:
        if re.search(rf"\b{re.escape(lang)}\b", text, re.IGNORECASE):
            if lang not in found:
                found.append(lang)
    return ", ".join(found) if found else "N/A"


def apply_text_filters(text: str, config: dict) -> str:
    if not text:
        return ""
    if config.get("strip_usernames", True):
        text = re.sub(r"@\w+", "", text)
    if config.get("strip_links", True):
        text = re.sub(r"(https?://\S+|t\.me/\S+|www\.\S+)", "", text, flags=re.IGNORECASE)

    for word in config.get("remove_words", []):
        if word.strip():
            text = re.sub(re.escape(word.strip()), "", text, flags=re.IGNORECASE)

    for old, new in config.get("replace_words", {}).items():
        if old.strip():
            text = re.sub(re.escape(old.strip()), new, text, flags=re.IGNORECASE)

    lines = [re.sub(r"[ \t]{2,}", " ", line).strip() for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    return cleaned.strip()


def clean_filename(filename: str, config: dict) -> str:
    if not filename:
        return "Media File"
    name = re.sub(r"\.[a-zA-Z0-9]{2,5}$", "", filename)
    name = apply_text_filters(name, config)
    name = re.sub(r"[._]+", " ", name)
    name = re.sub(r"\s{2,}", " ", name).strip(" -_")
    return name or "Media File"


def parse_buttons(btn_text: str):
    if not btn_text or not btn_text.strip():
        return None
    keyboard = []
    for line in btn_text.strip().splitlines():
        row = []
        for part in line.split("|"):
            part = part.strip()
            if " - " in part:
                text, url = part.split(" - ", 1)
                text, url = text.strip(), url.strip()
                if text and url.startswith(("http://", "https://", "tg://")):
                    row.append(InlineKeyboardButton(text=text, url=url))
        if row:
            keyboard.append(row)
    return InlineKeyboardMarkup(keyboard) if keyboard else None


def extract_media_info(message):
    media_type = None
    file_name = ""
    file_size = 0
    duration = 0
    height = 0
    ext = ""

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

    if "." in file_name:
        ext = file_name.rsplit(".", 1)[-1].upper()
    else:
        ext = media_type.upper() if media_type else "FILE"

    return {
        "media_type": media_type,
        "file_name": file_name,
        "file_size": file_size,
        "duration": duration,
        "height": height,
        "ext": ext,
    }


def render_caption(template: str, variables: dict, mode: str = "replace", orig_caption: str = "") -> str:
    result = template
    for key, val in variables.items():
        result = result.replace(f"{{{key}}}", html.escape(str(val)))

    if mode == "append" and orig_caption and "{caption}" not in template:
        safe_orig = html.escape(orig_caption)
        result = f"{safe_orig}\n\n{result}"

    if len(result) > 1024:
        result = result[:1020] + "..."
    return result


def build_caption_and_markup(message, config: dict):
    info = extract_media_info(message)
    mtype = info["media_type"]
    if not mtype:
        return None, None

    allowed_media = config.get("media_types", {})
    if not allowed_media.get(mtype, False):
        return None, None

    raw_caption = message.caption or ""
    filtered_caption = apply_text_filters(raw_caption, config)
    search_text = f"{info['file_name']} {raw_caption}"

    variables = {
        "file_name": info["file_name"],
        "clean_name": clean_filename(info["file_name"], config),
        "file_size": format_bytes(info["file_size"]),
        "duration": format_duration(info["duration"]),
        "quality": detect_quality(search_text, info["height"]),
        "language": detect_language(search_text),
        "ext": info["ext"],
        "caption": filtered_caption,
        "channel_title": message.chat.title or "Channel",
    }

    final_caption = render_caption(
        config.get("template", ""),
        variables,
        mode=config.get("mode", "replace"),
        orig_caption=filtered_caption,
    )
    markup = parse_buttons(config.get("buttons", ""))
    return final_caption, markup


def build_preview(config: dict, channel_title: str):
    variables = {
        "file_name": "Avengers.Endgame.2019.1080p.Hindi.Dual.Audio.x264.mkv",
        "clean_name": "Avengers Endgame 2019 1080p Hindi Dual Audio x264",
        "file_size": "2.45 GB",
        "duration": "03:01:12",
        "quality": "1080p",
        "language": "Dual Audio, Hindi",
        "ext": "MKV",
        "caption": "Sample Original Filtered Caption",
        "channel_title": channel_title,
    }
    final_caption = render_caption(
        config.get("template", ""),
        variables,
        mode=config.get("mode", "replace"),
        orig_caption="Sample Original Filtered Caption",
    )
    markup = parse_buttons(config.get("buttons", ""))
    return final_caption, markup
