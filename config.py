import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
OWNER_ID = int(os.getenv("OWNER_ID", "8641593284"))
SUPPORT_USERNAME = os.getenv("SUPPORT_USERNAME", "DarkEmperorX11").lstrip("@")
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()  # e.g. @scangptwork or -100xxxxxxxxxx
LOG_CHAT_ID = os.getenv("LOG_CHAT_ID", str(OWNER_ID)).strip()
DB_PATH = os.getenv("DB_PATH", "bot_data.db").strip()

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is missing. Add it in your hosting Environment/Secrets tab or .env file.")
