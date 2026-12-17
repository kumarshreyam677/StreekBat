import os
import httpx
from dotenv import load_dotenv

load_dotenv()


def _tg_url(method: str) -> str:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    return f"https://api.telegram.org/bot{token}/{method}"


def get_admin_chat_id() -> int:
    raw = os.getenv("ADMIN_TELEGRAM_CHAT_ID", os.getenv("TEST_TELEGRAM_CHAT_ID", "")).strip()
    return int(raw) if raw.lstrip("-").isdigit() else 0


async def send_telegram(chat_id: int, text: str, buttons: list | None = None):
    if not os.getenv("TELEGRAM_BOT_TOKEN", "").strip() or not chat_id:
        return
    payload = {"chat_id": chat_id, "text": text}
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    async with httpx.AsyncClient(timeout=15) as client:
        await client.post(_tg_url("sendMessage"), json=payload)


async def answer_callback(callback_query_id: str):
    if not os.getenv("TELEGRAM_BOT_TOKEN", "").strip() or not callback_query_id:
        return
    async with httpx.AsyncClient(timeout=15) as client:
        await client.post(_tg_url("answerCallbackQuery"), json={"callback_query_id": callback_query_id})


async def send_admin_alert(text: str, buttons: list | None = None):
    admin_id = get_admin_chat_id()
    if admin_id:
        await send_telegram(admin_id, text, buttons=buttons)
