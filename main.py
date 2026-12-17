import os

import inngest
import inngest.fast_api
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from crypto import encrypt_text
from db import get_capacity_snapshot, get_db, today_ist
from leetcode_client import check_session_health
from notify import answer_callback, get_admin_chat_id, send_telegram
from workflows import ALL_FUNCTIONS, inngest_client, is_dry_run

load_dotenv()

app = FastAPI(title="StreekBat API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def verify_secret(x_cron_secret: str | None):
    secret = os.getenv("CRON_SECRET", "").strip()
    if secret and x_cron_secret != secret:
        raise HTTPException(status_code=401, detail="Invalid secret")


class ConnectPayload(BaseModel):
    email: str
    telegram_chat_id: int
    leetcode_session: str
    csrf_token: str
    preferred_lang: str = "python3"
    auto_fallback_consent: bool = True


@app.get("/health")
def health_ping():
    return {"status": "ok", "dry_run": is_dry_run(), "ist_date": str(today_ist())}


@app.post("/connect")
def connect_user(data: ConnectPayload):
    health = check_session_health(data.leetcode_session, data.csrf_token)
    if not health.get("ok") or not health.get("is_signed_in"):
        return {"connected": False, "detail": health}

    enc_sess = encrypt_text(data.leetcode_session)
    enc_csrf = encrypt_text(data.csrf_token)

    with get_db() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO users (
                email, leetcode_username, telegram_chat_id,
                enc_session, enc_csrf, preferred_lang,
                auto_fallback_consent, session_valid, session_synced_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE, NOW())
            ON CONFLICT (email) DO UPDATE SET
                leetcode_username = EXCLUDED.leetcode_username,
                telegram_chat_id = EXCLUDED.telegram_chat_id,
                enc_session = EXCLUDED.enc_session,
                enc_csrf = EXCLUDED.enc_csrf,
                preferred_lang = EXCLUDED.preferred_lang,
                auto_fallback_consent = EXCLUDED.auto_fallback_consent,
                session_valid = TRUE,
                session_synced_at = NOW(),
                updated_at = NOW();
            """,
            (
                data.email,
                health["username"],
                data.telegram_chat_id,
                enc_sess,
                enc_csrf,
                data.preferred_lang,
                data.auto_fallback_consent,
            ),
        )

    return {"connected": True, "username": health["username"]}


@app.post("/telegram/webhook")
async def telegram_webhook(req: Request):
    update = await req.json()
    cb = update.get("callback_query")
    if not cb:
        return {"ok": True}

    cb_id = cb["id"]
    chat_id = cb["message"]["chat"]["id"]
    action, ref = cb["data"].split(":", 1)

    await answer_callback(cb_id)

    # Admin-only manual override buttons
    if action in ("admin_retry", "admin_done"):
        if chat_id != get_admin_chat_id():
            return {"ok": False, "error": "unauthorized"}
        target_uid = int(ref)
        if action == "admin_retry":
            await inngest_client.send(
                inngest.Event(
                    name="streekbat/rescue.requested",
                    data={
                        "user_id": target_uid,
                        "reason": "Admin manual retry",
                        "jitter": False,
                        "force": True,
                    },
                )
            )
            await send_telegram(chat_id, f"Retry queued for user_id={target_uid}.")
        else:
            rdate = today_ist()
            with get_db() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE daily_runs
                    SET status='RESCUED', reason='Solved manually by admin', verdict='Manual', updated_at=NOW()
                    WHERE user_id=%s AND run_date=%s
                    """,
                    (target_uid, rdate),
                )
            await send_telegram(chat_id, f"Marked user_id={target_uid} as manually solved for {rdate}.")
        return {"ok": True, "action": action}

    if ref == "test":
        msg = "Test mode: Yes click hua!" if action.endswith("yes") else "Test mode: No click hua!"
        await send_telegram(chat_id, msg)
        return {"ok": True, "action": action, "test": True}

    with get_db() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM users WHERE telegram_chat_id=%s", (chat_id,))
        user = cur.fetchone()

    if not user:
        await send_telegram(chat_id, "Account nahi mila. Please pehle StreekBat par connect kijiye.")
        return {"ok": False}

    rdate = today_ist()
    if action in ("busy_yes", "grant_yes"):
        reason = "User confirmed busy at 10:30 PM" if action == "busy_yes" else "User granted access at 11:00 PM"
        await inngest_client.send(
            inngest.Event(
                name="streekbat/rescue.requested",
                data={
                    "user_id": int(user["id"]),
                    "reason": reason,
                    "jitter": False,
                    "force": False,
                },
            )
        )
        await send_telegram(chat_id, "Thik hai, agent background mein aapka streak rescue kar raha hai...")
    elif action in ("busy_no", "grant_no"):
        with get_db() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE daily_runs SET status='USER_DECLINED', updated_at=NOW() WHERE user_id=%s AND run_date=%s",
                (user["id"], rdate),
            )
        await send_telegram(chat_id, "Done! Aaj ka auto-rescue cancel kar diya gaya hai. All the best!")

    return {"ok": True, "action": action}


@app.get("/admin/capacity")
def admin_capacity(x_cron_secret: str | None = Header(default=None)):
    verify_secret(x_cron_secret)
    return get_capacity_snapshot()


@app.post("/admin/retry-rescue/{user_id}")
async def admin_retry_rescue(user_id: int, x_cron_secret: str | None = Header(default=None)):
    verify_secret(x_cron_secret)
    await inngest_client.send(
        inngest.Event(
            name="streekbat/rescue.requested",
            data={
                "user_id": user_id,
                "reason": "Admin API manual retry",
                "jitter": False,
                "force": True,
            },
        )
    )
    return {"queued": True, "user_id": user_id}


# Mounts /api/inngest automatically for Inngest Cloud & Dev Server
inngest.fast_api.serve(app, inngest_client, ALL_FUNCTIONS)
