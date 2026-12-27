import copy
import os
from motor.motor_asyncio import AsyncIOMotorClient

MONGO_URI = os.environ.get("MONGO_URI", "")

DEFAULT_TEMPLATE = (
    "<b>🎬 {clean_name}</b>\n\n"
    "<b>📦 Size:</b> <code>{file_size}</code>\n"
    "<b>🎞 Quality:</b> <code>{quality}</code> | <b>🌐 Lang:</b> <code>{language}</code>\n"
    "<b>⏱ Duration:</b> <code>{duration}</code>\n\n"
    "<b>📢 Join: {channel_title}</b>"
)

DEFAULT_CHANNEL_CONFIG = {
    "enabled": True,
    "mode": "replace",  # "replace" or "append"
    "template": DEFAULT_TEMPLATE,
    "buttons": "",
    "strip_links": True,
    "strip_usernames": True,
    "remove_words": [],
    "replace_words": {},
    "media_types": {
        "video": True,
        "document": True,
        "photo": False,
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
        self.admins = self.db["admins"]
        self.stats = self.db["stats"]
        self.admin_cache = set()

    async def init_db(self, owner_id: int):
        self.admin_cache = {owner_id}
        async for doc in self.admins.find({}):
            self.admin_cache.add(doc["_id"])

    def is_admin(self, user_id: int) -> bool:
        return user_id in self.admin_cache

    async def add_admin(self, user_id: int):
        await self.admins.update_one({"_id": user_id}, {"$set": {"_id": user_id}}, upsert=True)
        self.admin_cache.add(user_id)

    async def remove_admin(self, user_id: int):
        await self.admins.delete_one({"_id": user_id})
        self.admin_cache.discard(user_id)

    async def get_admins(self) -> list:
        return list(self.admin_cache)

    async def add_channel(self, chat_id: int, title: str):
        existing = await self.channels.find_one({"_id": chat_id})
        if existing:
            await self.channels.update_one({"_id": chat_id}, {"$set": {"title": title}})
            return existing
        doc = copy.deepcopy(DEFAULT_CHANNEL_CONFIG)
        doc["_id"] = chat_id
        doc["title"] = title
        await self.channels.insert_one(doc)
        return doc

    async def get_channel(self, chat_id: int):
        return await self.channels.find_one({"_id": chat_id})

    async def get_all_channels(self):
        return await self.channels.find({}).to_list(length=100)

    async def update_channel(self, chat_id: int, data: dict):
        await self.channels.update_one({"_id": chat_id}, {"$set": data})

    async def delete_channel(self, chat_id: int):
        await self.channels.delete_one({"_id": chat_id})

    async def increment_captioned(self):
        await self.stats.update_one(
            {"_id": "global"}, {"$inc": {"total_captioned": 1}}, upsert=True
        )

    async def get_stats(self) -> dict:
        doc = await self.stats.find_one({"_id": "global"})
        total_channels = await self.channels.count_documents({})
        return {
            "total_captioned": doc.get("total_captioned", 0) if doc else 0,
            "total_channels": total_channels,
        }
