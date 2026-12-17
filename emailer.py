import html
import os
import httpx
from dotenv import load_dotenv

load_dotenv()

BREVO_URL = "https://api.brevo.com/v3/smtp/email"
RESEND_URL = "https://api.resend.com/emails"


def _parse_sender(raw_from: str) -> tuple[str, str]:
    raw_from = raw_from.strip()
    if "<" in raw_from and ">" in raw_from:
        name, addr = raw_from.split("<", 1)
        return name.strip().strip('"') or "StreekBat", addr.split(">", 1)[0].strip()
    return "StreekBat", raw_from


async def send_audit_email(
    to_email: str,
    username: str,
    problem_title: str,
    problem_slug: str,
    reason: str,
    verdict: str,
    runtime: str,
    memory: str,
    submitted_code: str,
) -> bool:
    if not to_email:
        return False

    escaped_code = html.escape(submitted_code or "")
    problem_url = f"https://leetcode.com/problems/{problem_slug}/"
    subject = f"Streak Saved: {problem_title} ({verdict})"

    body_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 640px; margin: auto; color: #111;">
      <h2>StreekBat Morning Audit</h2>
      <p>Hi <strong>{html.escape(username or '')}</strong>,</p>
      <p>Yesterday we accessed your LeetCode session to protect your daily streak.</p>
      <ul>
        <li><strong>Problem:</strong> <a href="{problem_url}">{html.escape(problem_title or problem_slug)}</a></li>
        <li><strong>Reason:</strong> {html.escape(reason)}</li>
        <li><strong>Verdict:</strong> {html.escape(verdict or 'N/A')} ({html.escape(runtime or '-')}, {html.escape(memory or '-')})</li>
      </ul>
      <h3>Submitted Code (Please review)</h3>
      <pre style="background:#f5f5f5; padding:12px; border-radius:6px; overflow-x:auto;"><code>{escaped_code}</code></pre>
      <p style="font-size:13px; color:#555;">
        Review this code to lock in the concept. You can pause auto-rescue anytime via Telegram.
      </p>
    </div>
    """

    provider = os.getenv("EMAIL_PROVIDER", "").strip().lower()
    brevo_key = os.getenv("BREVO_API_KEY", "").strip()
    resend_key = os.getenv("RESEND_API_KEY", "").strip()

    use_brevo = provider == "brevo" or (provider == "" and bool(brevo_key))

    if use_brevo and brevo_key:
        sender_name, sender_email = _parse_sender(
            os.getenv("FROM_EMAIL", "StreekBat <streekbat@gmail.com>")
        )
        headers = {
            "api-key": brevo_key,
            "Content-Type": "application/json",
            "accept": "application/json",
        }
        payload = {
            "sender": {"name": sender_name, "email": sender_email},
            "to": [{"email": to_email, "name": username or to_email}],
            "subject": subject,
            "htmlContent": body_html,
        }
        async with httpx.AsyncClient(timeout=20) as client:
            res = await client.post(BREVO_URL, json=payload, headers=headers)
            return res.status_code in (200, 201, 202)

    if resend_key:
        from_email = os.getenv("FROM_EMAIL", "StreekBat <onboarding@resend.dev>").strip()
        headers = {
            "Authorization": f"Bearer {resend_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "from": from_email,
            "to": [to_email],
            "subject": subject,
            "html": body_html,
        }
        async with httpx.AsyncClient(timeout=20) as client:
            res = await client.post(RESEND_URL, json=payload, headers=headers)
            return res.status_code in (200, 201)

    return False
