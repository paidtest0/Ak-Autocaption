import copy
import os
import time
from motor.motor_asyncio import AsyncIOMotorClient

MONGO_URI = os.environ.get("MONGO_URI", "")

TEMPLATE_PRESETS = [
    {
        "name": "🎬 Movie / Series Pro (Title Only)",
        "template": (
            "<b>🎬 {title}</b>\n\n"
            "<blockquote>"
            "<b>📦 Size:</b> <code>{file_size}</code>\n"
            "<b>🎞 Quality:</b> <code>{quality}</code> | <b>🧬 Codec:</b> <code>{codec}</code>\n"
            "<b>🌐 Audio:</b> <code>{language}</code>\n"
            "<b>⏱ Duration:</b> <code>{duration}</code>"
            "</blockquote>\n\n"
            "<b>{hashtags}</b>\n"
            "<b>📢 Join: {channel_title}</b>"
        ),
    },
    {
        "name": "📺 Anime / Episode Style",
        "template": (
            "<b>⚡ {title}</b>\n"
            "<b>🔖 Episode:</b> <code>{season_ep}</code> | <b>🎞 {quality}</b>\n"
            "<b>📦 Size:</b> <code>{file_size}</code> | <b>🌐 {language}</b>\n\n"
            "<b>📌 Channel: {channel_title}</b>"
        ),
    },
    {
        "name": "📚 Study / PDF / Course",
        "template": (
            "<b>📁 {title}</b>\n\n"
            "<b>📄 Type:</b> <code>{ext}</code>\n"
            "<b>📦 Size:</b> <code>{file_size}</code>\n\n"
            "<b>🔔 Uploaded By: {channel_title}</b>"
        ),
    },
    {
        "name": "⚡ Clean Minimalist",
        "template": (
            "<b>{title}</b>\n"
            "<code>[{file_size} • {quality} • {language}]</code>"
        ),
    },
    {
        "name": "🔥 Title + Your Footer",
        "template": (
            "<b>{title}</b>\n\n"
            "<b>📦 {file_size} | 🎞 {quality}</b>\n"
            "<b>🚀 Powered By: {channel_title}</b>"
        ),
    },
]

DEFAULT_WATERMARK_CONFIG = {
    "mode": "off",          # "off", "text", "logo", "both"
    "style": "corner",      # "corner", "banner", "diagonal", "tiled"
    "position": "br",       # "tl", "tr", "bl", "br", "center"
    "opacity": 75,          # 35, 55, 75, 95
    "color": "white",       # "white", "yellow", "cyan", "red", "black"
    "size": 2,              # 1=Small, 2=Medium, 3=Large
    "text": "",
    "logo_file_id": "",
    "custom_cover_id": "",  # Optional fallback cover if video has no thumbnail
}

DEFAULT_EASY_BUILDER = {
    "header": "",
    "title": True,
    "size": True,
    "quality": True,
    "codec": False,
    "language": True,
    "duration": False,
    "hashtags": False,
    "footer": "",
}

DEFAULT_CHANNEL_CONFIG = {
    "enabled": True,
    "mode": "replace",
    "font_style": "normal",
    "template": TEMPLATE_PRESETS[0]["template"],
    "easy_builder": copy.deepcopy(DEFAULT_EASY_BUILDER),
    "buttons": "",
    "button_list": [],        # [{"text": "Join", "url": "https://t.me/..."}]
    "button_cols": 1,         # 1 or 2 buttons per row
    "strip_links": True,
    "strip_usernames": True,
    "remove_words": [],
    "replace_words": {},
    "ignore_words": [],
    "min_size_mb": 0,
    "captioned_count": 0,
    "watermark": copy.deepcopy(DEFAULT_WATERMARK_CONFIG),
    "media_types": {
        "video": True,
        "document": True,
        "photo": True,
        "audio": True,
        "animation": False,
    },
}


class Database:
    def __init__(self):
        if not MONGO_URI:
            raise ValueError("MONGO_URI environment variable missing hai!")
        self.client = AsyncIOMotorClient(MONGO_URI)
        self.db = self.client["AutoCaptionBot"]
        self.channels = self.db["channels"]
        self.users = self.db["users"]
        self.settings = self.db["settings"]

        self.channel_cache = {}
        self.fsub_channels = []
        self.banned_users = set()
        self.known_users = set()
        self.total_captioned = 0

    async def init_db(self, owner_id: int):
        self.channel_cache.clear()
        async for doc in self.channels.find({}):
            if "owner_id" not in doc:
                doc["owner_id"] = owner_id
                await self.channels.update_one({"_id": doc["_id"]}, {"$set": {"owner_id": owner_id}})
            if "watermark" not in doc:
                doc["watermark"] = copy.deepcopy(DEFAULT_WATERMARK_CONFIG)
            if "easy_builder" not in doc:
                doc["easy_builder"] = copy.deepcopy(DEFAULT_EASY_BUILDER)
            if "button_list" not in doc:
                doc["button_list"] = []
            if "button_cols" not in doc:
                doc["button_cols"] = 1
            self.channel_cache[doc["_id"]] = doc

        self.banned_users.clear()
        self.known_users.clear()
        async for u in self.users.find({}, {"_id": 1, "banned": 1}):
            self.known_users.add(u["_id"])
            if u.get("banned"):
                self.banned_users.add(u["_id"])

        fsub_doc = await self.settings.find_one({"_id": "fsub"})
        self.fsub_channels = fsub_doc.get("channels", []) if fsub_doc else []

        g_doc = await self.settings.find_one({"_id": "global"})
        self.total_captioned = g_doc.get("total_captioned", 0) if g_doc else 0

    async def register_user(self, user_id: int, name: str, username: str = ""):
        if user_id in self.known_users:
            return
        self.known_users.add(user_id)
        await self.users.update_one(
            {"_id": user_id},
            {
                "$set": {"name": name, "username": username or ""},
                "$setOnInsert": {"joined_at": int(time.time()), "banned": False},
            },
            upsert=True,
        )

    async def ban_user(self, user_id: int, ban: bool = True):
        if ban:
            self.banned_users.add(user_id)
        else:
            self.banned_users.discard(user_id)
        await self.users.update_one({"_id": user_id}, {"$set": {"banned": ban}}, upsert=True)

    async def get_all_user_ids(self):
        return await self.users.distinct("_id", {"banned": {"$ne": True}})

    async def remove_user(self, user_id: int):
        self.known_users.discard(user_id)
        await self.users.delete_one({"_id": user_id})

    def get_channel_fast(self, chat_id: int):
        return self.channel_cache.get(chat_id)

    async def add_channel(self, chat_id: int, title: str, owner_id: int, username: str = ""):
        existing = self.channel_cache.get(chat_id) or await self.channels.find_one({"_id": chat_id})
        if existing:
            upd = {"title": title, "username": username or "", "owner_id": owner_id}
            await self.channels.update_one({"_id": chat_id}, {"$set": upd})
            existing.update(upd)
            self.channel_cache[chat_id] = existing
            return existing

        doc = copy.deepcopy(DEFAULT_CHANNEL_CONFIG)
        doc["_id"] = chat_id
        doc["owner_id"] = owner_id
        doc["title"] = title
        doc["username"] = username or ""
        doc["watermark"]["text"] = f"@{username}" if username else title
        await self.channels.insert_one(doc)
        self.channel_cache[chat_id] = doc
        return doc

    def get_user_channels(self, user_id: int):
        return [c for c in self.channel_cache.values() if c.get("owner_id") == user_id]

    async def update_channel(self, chat_id: int, data: dict):
        if chat_id in self.channel_cache:
            self.channel_cache[chat_id].update(data)
        await self.channels.update_one({"_id": chat_id}, {"$set": data})

    async def delete_channel(self, chat_id: int):
        self.channel_cache.pop(chat_id, None)
        await self.channels.delete_one({"_id": chat_id})

    async def increment_captioned(self, chat_id: int):
        self.total_captioned += 1
        if chat_id in self.channel_cache:
            self.channel_cache[chat_id]["captioned_count"] = (
                self.channel_cache[chat_id].get("captioned_count", 0) + 1
            )
        await self.channels.update_one({"_id": chat_id}, {"$inc": {"captioned_count": 1}})
        await self.settings.update_one(
            {"_id": "global"}, {"$inc": {"total_captioned": 1}}, upsert=True
        )

    async def add_fsub_channel(self, chat_id: int, title: str, url: str):
        self.fsub_channels = [c for c in self.fsub_channels if c["id"] != chat_id]
        self.fsub_channels.append({"id": chat_id, "title": title, "url": url})
        await self.settings.update_one(
            {"_id": "fsub"}, {"$set": {"channels": self.fsub_channels}}, upsert=True
        )

    async def remove_fsub_channel(self, chat_id: int):
        self.fsub_channels = [c for c in self.fsub_channels if c["id"] != chat_id]
        await self.settings.update_one(
            {"_id": "fsub"}, {"$set": {"channels": self.fsub_channels}}, upsert=True
        )

    def get_global_stats(self):
        return {
            "total_users": len(self.known_users),
            "total_channels": len(self.channel_cache),
            "total_captioned": self.total_captioned,
            "fsub_count": len(self.fsub_channels),
        }
