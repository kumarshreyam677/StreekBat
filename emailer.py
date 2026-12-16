import html
import os
import httpx

RESEND_URL = "https://api.resend.com/emails"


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
    api_key = os.getenv("RESEND_API_KEY", "").strip()
    from_email = os.getenv("FROM_EMAIL", "StreekBat <onboarding@resend.dev>").strip()
    if not api_key or not to_email:
        return False

    escaped_code = html.escape(submitted_code or "")
    problem_url = f"https://leetcode.com/problems/{problem_slug}/"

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
        Aap is code ko review kar sakte hain aur agar chahein toh Telegram bot se auto-rescue kabhi bhi pause kar sakte hain.
      </p>
    </div>
    """

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "from": from_email,
        "to": [to_email],
        "subject": f"Streak Saved: {problem_title} ({verdict})",
        "html": body_html,
    }
    async with httpx.AsyncClient(timeout=20) as client:
        res = await client.post(RESEND_URL, json=payload, headers=headers)
        return res.status_code in (200, 201)
