from telethon.sync import TelegramClient
from telethon.sessions import StringSession
from dotenv import load_dotenv
import os

load_dotenv()

api_id = int(os.getenv("API_ID"))
api_hash = os.getenv("API_HASH")
phone = os.getenv("PHONE_NUMBER")

# Buat client sementara untuk login
with TelegramClient(StringSession(), api_id, api_hash) as client:
    print("🔐 Memulai login...")
    client.start(phone=phone)
    print("✅ Login berhasil!")
    print("🔑 String Session kamu:")
    print(client.session.save())
