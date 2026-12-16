import asyncio
import os
import random
from datetime import date, datetime, timedelta, timezone

import httpx
import psycopg2
from psycopg2.extras import RealDictCursor
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from crypto import encrypt_text, decrypt_text
from emailer import send_audit_email
from leetcode_client import check_session_health, fetch_daily_problem, submit_and_poll
from solver import generate_styled_solution

load_dotenv()

app = FastAPI(title="StreekBat MVP")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TG_API = f"https://api.telegram.org/bot{BOT_TOKEN}"
DRY_RUN = os.getenv("DRY_RUN", "true").lower() == "true"
CRON_SECRET = os.getenv("CRON_SECRET", "").strip()
IST = timezone(timedelta(hours=5, minutes=30))


def today_ist() -> date:
    return datetime.now(IST).date()


def get_db():
    return psycopg2.connect(os.getenv("DATABASE_URL"), cursor_factory=RealDictCursor)


def verify_cron(x_cron_secret: str | None):
    if CRON_SECRET and x_cron_secret != CRON_SECRET:
        raise HTTPException(status_code=401, detail="Invalid cron secret")


async def send_telegram(chat_id: int, text: str, buttons: list | None = None):
    if not BOT_TOKEN or not chat_id:
        return
    payload = {"chat_id": chat_id, "text": text}
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    async with httpx.AsyncClient(timeout=15) as client:
        await client.post(f"{TG_API}/sendMessage", json=payload)


def maybe_update_refreshed_cookies(conn, user_id: int, new_sess: str | None, new_csrf: str | None):
    if not new_sess and not new_csrf:
        return
    with conn.cursor() as cur:
        if new_sess and new_csrf:
            cur.execute(
                "UPDATE users SET enc_session=%s, enc_csrf=%s, session_synced_at=NOW(), updated_at=NOW() WHERE id=%s",
                (encrypt_text(new_sess), encrypt_text(new_csrf), user_id),
            )
        elif new_sess:
            cur.execute(
                "UPDATE users SET enc_session=%s, session_synced_at=NOW(), updated_at=NOW() WHERE id=%s",
                (encrypt_text(new_sess), user_id),
            )
        elif new_csrf:
            cur.execute(
                "UPDATE users SET enc_csrf=%s, session_synced_at=NOW(), updated_at=NOW() WHERE id=%s",
                (encrypt_text(new_csrf), user_id),
            )
    conn.commit()


def ensure_daily_run(conn, user_id: int, run_date: date, slug: str, title: str):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO daily_runs (user_id, run_date, problem_slug, problem_title, status)
            VALUES (%s, %s, %s, %s, 'PENDING')
            ON CONFLICT (user_id, run_date) DO NOTHING;
            """,
            (user_id, run_date, slug, title),
        )
        cur.execute(
            "SELECT * FROM daily_runs WHERE user_id=%s AND run_date=%s",
            (user_id, run_date),
        )
        row = cur.fetchone()
    conn.commit()
    return row


async def execute_rescue_for_user(user: dict, reason: str):
    lc_sess = decrypt_text(user["enc_session"])
    csrf = decrypt_text(user["enc_csrf"])
    daily = fetch_daily_problem(lc_sess, csrf)
    rdate = today_ist()

    with get_db() as conn:
        maybe_update_refreshed_cookies(conn, user["id"], daily.get("refreshed_session"), daily.get("refreshed_csrf"))
        ensure_daily_run(conn, user["id"], rdate, daily["slug"], daily["title"])

        if daily["user_status"] == "Finish":
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE daily_runs SET status='ALREADY_SOLVED', updated_at=NOW() WHERE user_id=%s AND run_date=%s",
                    (user["id"], rdate),
                )
            conn.commit()
            return {"status": "ALREADY_SOLVED"}

        lang = user.get("preferred_lang") or "python3"
        starter = daily["snippets"].get(lang) or daily["snippets"].get("python3", "")
        code = generate_styled_solution(
            title=daily["title"],
            problem_html=daily["content"],
            starter_code=starter,
            lang=lang,
            style_notes=user.get("style_notes") or "short variable names; zero comments",
        )

        if DRY_RUN:
            res = {"ok": True, "verdict": "DRY_RUN_ACCEPTED", "runtime": "0 ms", "memory": "0 MB"}
        else:
            res = submit_and_poll(lc_sess, csrf, daily["slug"], daily["question_id"], lang, code)

        status = "RESCUED" if res.get("ok") and res.get("verdict") in ("Accepted", "DRY_RUN_ACCEPTED") else "FAILED"
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE daily_runs
                SET status=%s, reason=%s, submitted_code=%s, verdict=%s, runtime=%s, memory=%s, updated_at=NOW()
                WHERE user_id=%s AND run_date=%s
                """,
                (
                    status,
                    reason,
                    code,
                    res.get("verdict") or res.get("error"),
                    res.get("runtime"),
                    res.get("memory"),
                    user["id"],
                    rdate,
                ),
            )
        conn.commit()

    if user.get("telegram_chat_id"):
        if status == "RESCUED":
            await send_telegram(
                user["telegram_chat_id"],
                f"Streak saved! {daily['title']} ({res.get('verdict')}). Kal subah 8 baje full code review email aa jayega.",
            )
        else:
            await send_telegram(
                user["telegram_chat_id"],
                f"Auto-rescue fail ho gaya ({res.get('verdict') or res.get('error')}). Please manually check kar lijiye.",
            )
    return {"status": status, "result": res}


class ConnectPayload(BaseModel):
    email: str
    telegram_chat_id: int
    leetcode_session: str
    csrf_token: str
    preferred_lang: str = "python3"
    auto_fallback_consent: bool = True


@app.get("/health")
def health_ping():
    return {"status": "ok", "dry_run": DRY_RUN, "ist_date": str(today_ist())}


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
        conn.commit()

    return {"connected": True, "username": health["username"]}


@app.get("/test-poc")
async def test_poc():
    """Local testing: .env cookie se auth, daily fetch, AI solve aur Telegram button test."""
    lc_sess = os.getenv("TEST_LEETCODE_SESSION", "").strip()
    csrf = os.getenv("TEST_CSRF_TOKEN", "").strip()
    raw_chat_id = os.getenv("TEST_TELEGRAM_CHAT_ID", "").strip()
    chat_id = int(raw_chat_id) if raw_chat_id.lstrip("-").isdigit() else 0

    if not lc_sess or not csrf:
        return {"step": "config_error", "error": "TEST_LEETCODE_SESSION ya TEST_CSRF_TOKEN missing hai"}

    health = check_session_health(lc_sess, csrf)
    if not health.get("ok") or not health.get("is_signed_in"):
        return {"step": "health_check_failed", "result": health}

    daily = fetch_daily_problem(lc_sess, csrf)
    starter = daily["snippets"].get("python3", "")

    code = generate_styled_solution(
        title=daily["title"],
        problem_html=daily["content"],
        starter_code=starter,
        lang="python3",
        style_notes="short variable names like mp, res, ans; zero comments",
    )

    submit_result = {"dry_run": True, "note": "DRY_RUN=true hai, actual submit skip kiya"}
    if not DRY_RUN:
        submit_result = submit_and_poll(
            lc_sess, csrf, daily["slug"], daily["question_id"], "python3", code
        )

    if chat_id:
        await send_telegram(
            chat_id,
            (
                f"StreekBat Test:\n"
                f"Aaj ka problem: {daily['title']} ({daily['difficulty']})\n"
                f"Status: {daily['user_status']}\n\n"
                f"Kya aap kahin busy hain?"
            ),
            buttons=[
                [
                    {"text": "Yes, solve kar do", "callback_data": "busy_yes:test"},
                    {"text": "No, main khud karunga", "callback_data": "busy_no:test"},
                ]
            ],
        )

    return {
        "username": health["username"],
        "problem": daily["title"],
        "already_solved": daily["user_status"] == "Finish",
        "generated_code": code,
        "submit_result": submit_result,
    }


@app.post("/telegram/webhook")
async def telegram_webhook(req: Request):
    update = await req.json()
    cb = update.get("callback_query")
    if not cb:
        return {"ok": True}

    cb_id = cb["id"]
    chat_id = cb["message"]["chat"]["id"]
    action, run_ref = cb["data"].split(":", 1)

    async with httpx.AsyncClient(timeout=15) as client:
        await client.post(f"{TG_API}/answerCallbackQuery", json={"callback_query_id": cb_id})

    if run_ref == "test":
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
        await send_telegram(chat_id, "Thik hai, agent aapka aaj ka streak rescue kar raha hai...")
        reason = "User confirmed busy at 10:30 PM" if action == "busy_yes" else "User granted access at 11:00 PM"
        await execute_rescue_for_user(user, reason)
    elif action in ("busy_no", "grant_no"):
        with get_db() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE daily_runs SET status='USER_DECLINED', updated_at=NOW() WHERE user_id=%s AND run_date=%s",
                (user["id"], rdate),
            )
            conn.commit()
        await send_telegram(chat_id, "Done! Aaj ka auto-rescue cancel kar diya gaya hai. All the best!")

    return {"ok": True, "action": action}


@app.post("/cron/health-check")
async def cron_health_check(x_cron_secret: str | None = Header(default=None)):
    """10:00 AM & 5:00 PM IST: Session health check."""
    verify_cron(x_cron_secret)
    checked = 0
    expired = 0
    with get_db() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM users")
        users = cur.fetchall()

    for u in users:
        checked += 1
        h = check_session_health(decrypt_text(u["enc_session"]), decrypt_text(u["enc_csrf"]))
        with get_db() as conn:
            if h.get("ok") and h.get("is_signed_in"):
                maybe_update_refreshed_cookies(conn, u["id"], h.get("refreshed_session"), h.get("refreshed_csrf"))
            else:
                expired += 1
                with conn.cursor() as cur:
                    cur.execute("UPDATE users SET session_valid=FALSE, updated_at=NOW() WHERE id=%s", (u["id"],))
                conn.commit()
                await send_telegram(
                    u["telegram_chat_id"],
                    "Alert: Aapka LeetCode session expire ho gaya hai. Laptop par Chrome extension se 10 second mein refresh kar lijiye warna raat ko streak rescue nahi ho payega. (Missed day ke liye LeetCoins se Time Travel Ticket use kar sakte hain.)",
                )
    return {"checked": checked, "expired": expired}


@app.post("/cron/stage/{stage}")
async def cron_stage(stage: str, x_cron_secret: str | None = Header(default=None)):
    """Stages: remind (10:00 PM), busy_check (10:30 PM), grant_check (11:00 PM), auto_rescue (11:30 PM)."""
    verify_cron(x_cron_secret)
    rdate = today_ist()
    with get_db() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM users WHERE session_valid=TRUE")
        users = cur.fetchall()

    processed = 0
    for u in users:
        lc_sess = decrypt_text(u["enc_session"])
        csrf = decrypt_text(u["enc_csrf"])
        daily = fetch_daily_problem(lc_sess, csrf)

        with get_db() as conn:
            maybe_update_refreshed_cookies(conn, u["id"], daily.get("refreshed_session"), daily.get("refreshed_csrf"))
            run = ensure_daily_run(conn, u["id"], rdate, daily["slug"], daily["title"])

            if daily["user_status"] == "Finish":
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE daily_runs SET status='ALREADY_SOLVED', updated_at=NOW() WHERE id=%s",
                        (run["id"],),
                    )
                conn.commit()
                continue

            if run["status"] in ("USER_DECLINED", "RESCUED", "ALREADY_SOLVED"):
                continue

            on_vacation = u.get("vacation_until") and u["vacation_until"] >= rdate

            if stage == "remind" and not on_vacation:
                await send_telegram(
                    u["telegram_chat_id"],
                    f"10:00 PM Reminder: Aaj ka LeetCode Daily ({daily['title']}) abhi pending hai. Streak bachane ke liye solve kar lijiye!",
                )
                with conn.cursor() as cur:
                    cur.execute("UPDATE daily_runs SET status='REMINDED', updated_at=NOW() WHERE id=%s", (run["id"],))
                conn.commit()
                processed += 1

            elif stage == "busy_check" and not on_vacation:
                await send_telegram(
                    u["telegram_chat_id"],
                    f"10:30 PM Check: {daily['title']} abhi unsolved hai. Are you busy somewhere?",
                    buttons=[
                        [
                            {"text": "Yes, solve kar do", "callback_data": f"busy_yes:{run['id']}"},
                            {"text": "No, main kar lunga", "callback_data": f"busy_no:{run['id']}"},
                        ]
                    ],
                )
                with conn.cursor() as cur:
                    cur.execute("UPDATE daily_runs SET status='BUSY_ASKED', updated_at=NOW() WHERE id=%s", (run["id"],))
                conn.commit()
                processed += 1

            elif stage == "grant_check" and not on_vacation and run["status"] == "BUSY_ASKED":
                await send_telegram(
                    u["telegram_chat_id"],
                    "11:00 PM Final Prompt: Koi response nahi mila. Kya hum aapka session access karke streak bacha dein?",
                    buttons=[
                        [
                            {"text": "Grant Access", "callback_data": f"grant_yes:{run['id']}"},
                            {"text": "Deny", "callback_data": f"grant_no:{run['id']}"},
                        ]
                    ],
                )
                with conn.cursor() as cur:
                    cur.execute("UPDATE daily_runs SET status='GRANT_ASKED', updated_at=NOW() WHERE id=%s", (run["id"],))
                conn.commit()
                processed += 1

            elif stage == "auto_rescue":
                if on_vacation or (u["auto_fallback_consent"] and run["status"] in ("PENDING", "REMINDED", "BUSY_ASKED", "GRANT_ASKED")):
                    await asyncio.sleep(random.randint(3, 8) if DRY_RUN else random.randint(45, 120))
                    reason = "Travel/Vacation mode active" if on_vacation else "No response by 11:30 PM (onboarding fallback consent)"
                    await execute_rescue_for_user(u, reason)
                    processed += 1

    return {"stage": stage, "processed": processed}


@app.post("/cron/morning-email")
async def cron_morning_email(x_cron_secret: str | None = Header(default=None)):
    """8:00 AM IST: Morning audit email for yesterday's rescued users."""
    verify_cron(x_cron_secret)
    yesterday = today_ist() - timedelta(days=1)

    with get_db() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT dr.*, u.email, u.leetcode_username
            FROM daily_runs dr
            JOIN users u ON u.id = dr.user_id
            WHERE dr.run_date = %s AND dr.status = 'RESCUED' AND dr.emailed_at IS NULL
            """,
            (yesterday,),
        )
        rows = cur.fetchall()

    sent = 0
    for row in rows:
        ok = await send_audit_email(
            to_email=row["email"],
            username=row["leetcode_username"],
            problem_title=row["problem_title"] or row["problem_slug"],
            problem_slug=row["problem_slug"],
            reason=row["reason"] or "Auto-rescue triggered",
            verdict=row["verdict"] or "Accepted",
            runtime=row["runtime"] or "-",
            memory=row["memory"] or "-",
            submitted_code=row["submitted_code"] or "",
        )
        if ok:
            with get_db() as conn, conn.cursor() as cur:
                cur.execute("UPDATE daily_runs SET emailed_at=NOW() WHERE id=%s", (row["id"],))
                conn.commit()
            sent += 1

    return {"date": str(yesterday), "emails_sent": sent}
