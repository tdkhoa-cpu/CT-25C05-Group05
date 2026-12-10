import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR.parent / ".env")

PROMPTS_DIR = BASE_DIR / "prompts"
FIXTURES_DIR = BASE_DIR / "fixtures"
LOGS_DIR = BASE_DIR / "logs"
LOG_FILE = LOGS_DIR / "guardrails.log"

LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini").lower()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_FAST_MODEL = os.getenv("GEMINI_FAST_MODEL", "gemini-3.5-flash-lite")
GEMINI_PRO_MODEL = os.getenv("GEMINI_PRO_MODEL", "gemini-3.5-flash-lite")

FALLBACK_UNVERIFIED_CITATION = (
    "I couldn’t verify that answer against your slides. Try rephrasing or check the slide directly."
)
FALLBACK_INVALID_LENGTH = (
    "The generated response did not meet the required length format (80–180 words). Please try again."
)
FALLBACK_NOT_ENOUGH_MATERIAL = (
    "I don’t have enough material on this in your slides. Try the lecture notes or ask your instructor."
)
FALLBACK_SAFETY_BLOCKED = (
    "I cannot fulfill this request. Please ask a question related to your course concepts."
)
FALLBACK_NO_MATH = (
    "I cannot calculate, view, or modify mastery scores, Elo ratings, or test grades. "
    "Please check your student dashboard for deterministic analytics."
)


def load_prompt(filename: str) -> str:
    prompt_path = PROMPTS_DIR / filename
    if not prompt_path.exists():
        raise FileNotFoundError(f"Missing prompt file: {prompt_path}")
    return prompt_path.read_text(encoding="utf-8").strip()