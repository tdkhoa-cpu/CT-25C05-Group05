from google import genai
from google.genai import errors, types
from httpx import TransportError
from ai_agent.config import (
    GEMINI_API_KEY,
    GEMINI_FAST_MODEL,
    GEMINI_PRO_MODEL,
)


class LLMUnavailable(RuntimeError):
    """The application cannot reach its configured Gemini models."""


def _strip_markdown_fences(text: str) -> str:
    """Loại bỏ cặp dấu ```json ... ``` nếu model vô tình bọc quanh chuỗi JSON."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned


def generate_llm_response(
    system_prompt: str,
    user_prompt: str,
    json_mode: bool = False,
    temperature: float = 0.2,
    tier: str = "fast",
) -> str:
    """
    Hàm gọi Gemini API thống nhất cho toàn bộ hệ thống:
    - tier='fast': dùng GEMINI_FAST_MODEL (gemini-2.5-flash) cho safety_filter & quiz_maker.
    - tier='pro' : dùng GEMINI_PRO_MODEL (gemini-2.5-pro) cho tutor & explanation_writer.
    """
    if not GEMINI_API_KEY or GEMINI_API_KEY.startswith("your_"):
        raise LLMUnavailable("Gemini API key is missing")

    model_name = GEMINI_PRO_MODEL if tier == "pro" else GEMINI_FAST_MODEL
    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        temperature=temperature,
        response_mime_type="application/json" if json_mode else "text/plain",
    )
    try:
        with genai.Client(api_key=GEMINI_API_KEY, http_options=types.HttpOptions(timeout=120_000)) as client:
            response = client.models.generate_content(
                model=model_name, contents=user_prompt, config=config,
            )
    except errors.APIError as err:
        raise LLMUnavailable(f"Gemini API request failed (HTTP {err.code})") from None
    except TransportError:
        raise LLMUnavailable("Gemini API connection failed") from None
    result = (response.text or "").strip()
    return _strip_markdown_fences(result) if json_mode else result
