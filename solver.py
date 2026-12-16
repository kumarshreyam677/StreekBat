import os
import re
from groq import Groq


def _clean_code(text: str) -> str:
    text = text.strip()
    match = re.search(r"```[a-zA-Z0-9_+]*\n(.*?)```", text, re.DOTALL)
    code = match.group(1).strip() if match else text
    code = re.split(r'\n\s*if\s+__name__\s*==', code)[0].strip()
    return code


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
    model = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")

    prompt = f"""
Solve this LeetCode problem in {lang}.

Title: {title}
Problem Description (HTML):
{problem_html}

Starter Code (keep exact class and method signature):
{starter_code}

Strict Rules:
- Output ONLY the LeetCode class/function code matching the starter code.
- NEVER include if __name__ == "__main__", sys.stdin, input(), print(), or test/driver code.
- Follow this personal style: {style_notes}
- Do NOT write any comments or docstrings.
- Handle all edge cases with optimal time and space complexity.
"""

    resp = client.chat.completions.create(
        model=model,
        temperature=0.35,
        messages=[
            {
                "role": "system",
                "content": "You solve LeetCode problems cleanly in the exact LeetCode Solution class format with zero driver code.",
            },
            {"role": "user", "content": prompt},
        ],
    )
    return _clean_code(resp.choices[0].message.content or "")
