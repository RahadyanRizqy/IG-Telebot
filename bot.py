import os
import asyncio
import re
import json
import ssl
from io import BytesIO
from urllib.parse import urlparse

import pillow_heif
from PIL import Image
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from dotenv import load_dotenv

# Load variabel dari .env
load_dotenv()

pillow_heif.register_heif_opener()

API_ID = int(os.getenv("API_ID"))
API_HASH = os.getenv("API_HASH")

USE_SOCKET = os.getenv("USE_SOCKET", "false").lower() == "true"
USE_RESTAPI = os.getenv("USE_RESTAPI", "false").lower() == "true"

API_ENDPOINT = os.getenv("API_ENDPOINT")
SOCKET_PATH = os.getenv("WIN_SOCKET_PATH") if os.name == "nt" else os.getenv("UNIX_SOCKET_PATH")

TOKEN = os.getenv("TOKEN", "your-default-token")

from message import ADMIN_MESSAGES  # pastikan file message.py ada dan variabel ini tersedia

# Load session dari file
with open("session.txt", "r") as f:
    session_string = f.read().strip()

client = TelegramClient(StringSession(session_string), API_ID, API_HASH)

# Tentukan endpoint dan tipe berdasarkan env
if USE_RESTAPI:
    if not API_ENDPOINT:
        raise ValueError("API_ENDPOINT environment variable not set but USE_RESTAPI=true")
    ENDPOINT_TYPE = "restapi"
    ENDPOINT = API_ENDPOINT
elif USE_SOCKET:
    if not SOCKET_PATH:
        raise ValueError("SOCKET_PATH environment variable not set but USE_SOCKET=true")
    ENDPOINT_TYPE = "socket"
    ENDPOINT = SOCKET_PATH
else:
    raise RuntimeError("No endpoint is used: set USE_SOCKET or USE_RESTAPI to true in environment variables")

# FIFO Queue
queue = asyncio.Queue()


# --- Fungsi bantu
def extract_instagram_links(text):
    return re.findall(r"https?://(?:www\.)?instagram\.com/(?:p|reel)/[A-Za-z0-9_-]+", text)


def fetch_and_convert_media(url: str) -> BytesIO:
    """Unduh media dari URL dan konversi jika perlu."""
    import requests  # ini tetap sync, karena fetching media tidak diminta socket async

    response = requests.get(url, stream=True)
    response.raise_for_status()

    filename = url.split("/")[-1].split("?")[0].lower()
    ext = os.path.splitext(filename)[1]

    file_bytes = BytesIO(response.content)

    if ext in (".webp", ".heic", ".heif"):
        try:
            with Image.open(file_bytes).convert("RGB") as img:
                output = BytesIO()
                output_filename = filename.rsplit(".", 1)[0] + ".jpg"
                img.save(output, format="JPEG")
                output.name = output_filename
                output.seek(0)
                return output
        except Exception as e:
            raise RuntimeError(f"Gagal konversi {ext} ke JPEG: {e}")
    else:
        file_bytes.name = filename
        file_bytes.seek(0)
        return file_bytes


async def http_post_via_unix_socket(path_socket, http_path, json_body, headers):
    """
    path_socket: string, path ke unix socket, contoh "/tmp/igscrapi.sock"
    http_path: string, path HTTP endpoint, contoh "/api" atau "/"
    json_body: dict, data JSON yang dikirim POST
    headers: dict, header tambahan (Authorization, Content-Type, dll)
    """
    import json

    reader, writer = await asyncio.open_unix_connection(path_socket)

    body_bytes = json.dumps(json_body).encode("utf-8")

    req_headers = [
        f"POST {http_path} HTTP/1.1",
        "Host: localhost",
        "Content-Type: application/json",
        f"Content-Length: {len(body_bytes)}",
    ]

    for k, v in headers.items():
        req_headers.append(f"{k}: {v}")

    req_headers.append("")  # blank line before body
    req_headers.append("")

    request_data = "\r\n".join(req_headers).encode("utf-8") + body_bytes

    writer.write(request_data)
    await writer.drain()

    # Baca status line HTTP response
    status_line = await reader.readline()
    status_line = status_line.decode().strip()

    # Baca headers response
    response_headers = {}
    while True:
        line = await reader.readline()
        line = line.decode().strip()
        if not line:
            break
        if ":" in line:
            k, v = line.split(":", 1)
            response_headers[k.strip().lower()] = v.strip()

    # Baca body response sesuai Content-Length
    length = int(response_headers.get("content-length", "0"))
    body = await reader.readexactly(length) if length > 0 else b""

    writer.close()
    await writer.wait_closed()

    return json.loads(body.decode())


@client.on(events.NewMessage)
async def handler(event):
    msg = event.message.message.strip()
    urls = extract_instagram_links(msg)

    if not urls:
        await event.respond("Send valid Instagram post/reel URL")
        return

    await event.respond("⏳ Processing...")

    for url in urls:
        await queue.put((event.chat_id, url))


async def process_queue():
    import aiohttp

    while True:
        chat_id, url = await queue.get()
        try:
            headers = {
                "Authorization": f"Bearer {TOKEN}",
                "Content-Type": "application/json",
            }

            if ENDPOINT_TYPE == "socket":
                result = await http_post_via_unix_socket(
                    ENDPOINT,
                    "/api/posts",
                    {"url": url},
                    headers,
                )
            elif ENDPOINT_TYPE == "restapi":
                async with aiohttp.ClientSession() as session:
                    async with session.post(
                        f"{ENDPOINT}/api/posts", json={"url": url}, headers=headers
                    ) as resp:
                        result = await resp.json()
            else:
                raise RuntimeError("Invalid endpoint type")

            print(result)
            if not result.get("success") or "data" not in result:
                await client.send_message(chat_id, f"❌ Gagal mengambil data untuk {url}")
                continue

            media_list = result["data"].get("media", [])
            if isinstance(media_list, dict):
                media_list = [media_list]

            files = []
            for media in media_list:
                media_url = media.get("url")
                if not media_url:
                    continue
                try:
                    file_obj = fetch_and_convert_media(media_url)
                    files.append(file_obj)
                except Exception as e:
                    print(f"⚠️ Gagal konversi: {e}")

            if files:
                await client.send_file(
                    entity=chat_id,
                    file=files,
                    allow_cache=False,
                    force_document=False,
                    supports_streaming=True,
                )
                await client.send_message(
                    chat_id, f"{url}\n{ADMIN_MESSAGES}", parse_mode="markdown"
                )
            else:
                await client.send_message(chat_id, "❌ Failed to send. Report to admin.")
        except Exception as e:
            print("❌ ERROR:", e)
            await client.send_message(chat_id, f"❌ Failed to process: {e}. Report to admin.")
        finally:
            queue.task_done()


async def main():
    await client.start()
    print("🤖 Bot aktif...")
    asyncio.create_task(process_queue())
    await client.run_until_disconnected()


asyncio.run(main())
