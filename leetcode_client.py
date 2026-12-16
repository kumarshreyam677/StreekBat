import time
from curl_cffi import requests as cffi_requests

GRAPHQL_URL = "https://leetcode.com/graphql"
RETRY_STATUSES = {429, 500, 502, 503, 504}


def _build_session(lc_session: str, csrf_token: str):
    sess = cffi_requests.Session(impersonate="chrome")
    headers = {
        "Content-Type": "application/json",
        "Origin": "https://leetcode.com",
        "Referer": "https://leetcode.com/",
        "x-csrftoken": csrf_token,
    }
    cookies = {
        "LEETCODE_SESSION": lc_session,
        "csrftoken": csrf_token,
    }
    return sess, headers, cookies


def _post_with_retry(
    url: str,
    payload: dict,
    lc_session: str,
    csrf_token: str,
    referer: str | None = None,
    timeout: int = 20,
):
    last_res = None
    for attempt in range(1, 4):
        sess, headers, cookies = _build_session(lc_session, csrf_token)
        if referer:
            headers["Referer"] = referer
        res = sess.post(url, json=payload, headers=headers, cookies=cookies, timeout=timeout)
        last_res = (sess, headers, cookies, res)
        if res.status_code not in RETRY_STATUSES:
            return sess, headers, cookies, res
        if attempt < 3:
            time.sleep(3 * attempt)
    return last_res


def check_session_health(lc_session: str, csrf_token: str) -> dict:
    payload = {
        "query": "query globalData { userStatus { username isSignedIn } }"
    }
    sess, _, _, res = _post_with_retry(GRAPHQL_URL, payload, lc_session, csrf_token)
    if res.status_code != 200:
        return {"ok": False, "status_code": res.status_code, "error": res.text[:200]}

    user_status = res.json().get("data", {}).get("userStatus", {})
    return {
        "ok": True,
        "is_signed_in": bool(user_status.get("isSignedIn")),
        "username": user_status.get("username"),
        "refreshed_session": sess.cookies.get("LEETCODE_SESSION"),
        "refreshed_csrf": sess.cookies.get("csrftoken"),
    }


def fetch_daily_problem(lc_session: str, csrf_token: str) -> dict:
    payload = {
        "query": """
        query questionOfToday {
          activeDailyCodingChallengeQuestion {
            date
            userStatus
            question {
              questionId
              title
              titleSlug
              difficulty
              content
              codeSnippets {
                langSlug
                code
              }
            }
          }
        }
        """
    }
    sess, _, _, res = _post_with_retry(GRAPHQL_URL, payload, lc_session, csrf_token)
    res.raise_for_status()
    daily = res.json()["data"]["activeDailyCodingChallengeQuestion"]
    q = daily["question"]
    return {
        "date": daily["date"],
        "user_status": daily["userStatus"],
        "question_id": q["questionId"],
        "title": q["title"],
        "slug": q["titleSlug"],
        "difficulty": q["difficulty"],
        "content": q["content"],
        "snippets": {s["langSlug"]: s["code"] for s in q["codeSnippets"]},
        "refreshed_session": sess.cookies.get("LEETCODE_SESSION"),
        "refreshed_csrf": sess.cookies.get("csrftoken"),
    }


def submit_and_poll(
    lc_session: str,
    csrf_token: str,
    slug: str,
    question_id: str,
    lang: str,
    typed_code: str,
) -> dict:
    submit_url = f"https://leetcode.com/problems/{slug}/submit/"
    body = {
        "lang": lang,
        "question_id": str(question_id),
        "typed_code": typed_code,
    }
    sess, headers, cookies, res = _post_with_retry(
        submit_url,
        body,
        lc_session,
        csrf_token,
        referer=f"https://leetcode.com/problems/{slug}/",
        timeout=25,
    )
    if res.status_code != 200:
        return {"ok": False, "status_code": res.status_code, "error": res.text[:250]}

    sub_id = res.json().get("submission_id")
    if not sub_id:
        return {"ok": False, "error": "No submission_id returned"}

    check_url = f"https://leetcode.com/submissions/detail/{sub_id}/check/"
    for _ in range(15):
        time.sleep(2)
        chk = sess.get(check_url, headers=headers, cookies=cookies, timeout=20)
        if chk.status_code == 200:
            data = chk.json()
            if data.get("state") == "SUCCESS":
                return {
                    "ok": True,
                    "submission_id": sub_id,
                    "verdict": data.get("status_msg"),
                    "runtime": data.get("status_runtime"),
                    "memory": data.get("status_memory"),
                }

    return {"ok": False, "submission_id": sub_id, "error": "Polling timed out"}
