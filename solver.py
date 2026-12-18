import html
import os
import re
from groq import Groq


def _html_to_text(raw_html: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw_html or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _clean_code(text: str) -> str:
    # Strip reasoning blocks if a reasoning model is configured in GROQ_MODEL
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL).strip()

    # Match all fenced code blocks (tolerant of trailing spaces and \r\n)
    blocks = re.findall(r"```[^\n]*\r?\n(.*?)```", text, re.DOTALL)
    if blocks:
        sol_blocks = [b.strip() for b in blocks if "Solution" in b]
        candidates = sol_blocks or [b.strip() for b in blocks if b.strip()]
        code = max(candidates, key=len) if candidates else ""
    else:
        # Handle unclosed code fence or raw code
        code = re.sub(r"^```[^\n]*\r?\n?", "", text).strip()
        code = re.sub(r"\r?\n?```$", "", code).strip()

    code = re.split(r"\n\s*if\s+__name__\s*==", code)[0].strip()
    return code


def _is_valid_code(code: str, starter_code: str) -> bool:
    if not code or len(code) < 20:
        return False
    if "class Solution" in (starter_code or "") and "Solution" not in code:
        return False
    return True


def _call_groq(client: Groq, model: str, prompt: str) -> str:
    resp = client.chat.completions.create(
        model=model,
        temperature=0.2,
        max_tokens=4096,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are an expert competitive programmer. Output ONLY valid, "
                    "compilable LeetCode Solution class code with zero explanation or driver code."
                ),
            },
            {"role": "user", "content": prompt},
        ],
    )
    raw = resp.choices[0].message.content or ""
    return _clean_code(raw)


def generate_styled_solution(
    title: str,
    problem_html: str,
    starter_code: str,
    lang: str,
    style_notes: str,
) -> str:
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        raise ValueError("GROQ_API_KEY missing in .env")

    client = Groq(api_key=api_key)
    primary_model = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip()
    fallback_model = os.getenv("GROQ_FALLBACK_MODEL", "llama-3.3-70b-versatile").strip()

    models_to_try = [primary_model]
    if fallback_model and fallback_model != primary_model:
        models_to_try.append(fallback_model)
    else:
        models_to_try.append(primary_model)

    problem_text = _html_to_text(problem_html)
    prompt = f"""
Solve this LeetCode problem in {lang}.

Title: {title}
Problem Description:
{problem_text}

Starter Code (keep exact class and method signature):
{starter_code}

Strict Rules:
- Output ONLY the LeetCode class/function code matching the starter code inside a single fenced code block.
- NEVER include if __name__ == "__main__", sys.stdin, input(), print(), or test/driver code.
- Follow this personal style: {style_notes}
- Do NOT write any comments or docstrings.
- Handle all edge cases with optimal time and space complexity.
"""

    last_code = ""
    for idx, m in enumerate(models_to_try):
        try:
            code = _call_groq(client, m, prompt)
            if _is_valid_code(code, starter_code):
                return code
            last_code = code
        except Exception:
            if idx == len(models_to_try) - 1:
                raise

    raise RuntimeError(
        f"Groq returned empty or invalid solution for '{title}' (len={len(last_code)}). Refusing to submit."
    )
