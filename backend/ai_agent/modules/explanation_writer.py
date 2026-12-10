import json
from ai_agent.config import (
    FALLBACK_NOT_ENOUGH_MATERIAL,
    FALLBACK_UNVERIFIED_CITATION,
    load_prompt,
)
from ai_agent.modules.citation_check import verify_citations
from ai_agent.utils.llm_client import LLMUnavailable, generate_llm_response


def _ensure_diagnostic_tags(text: str, fallback_concept: str) -> str:
    """Đảm bảo phần giải thích luôn có đủ 2 dòng nhãn chẩn đoán ở cuối bài."""
    result = text.strip()
    if "Confidence:" not in result:
        result += "\nConfidence: Medium"
    if "Knowledge Gap:" not in result:
        clean_concept = (fallback_concept or "Core lecture concept").strip()
        result += f"\nKnowledge Gap: {clean_concept}"
    return result


def write_explanation(
    question: str,
    options: dict[str, str],
    student_answer: str,
    correct_answer: str,
    slides: list[dict] | None = None,
    db_records: list[dict] | None = None,
) -> str:
    """
    Viết giải thích lỗi sai (~200 từ) dựa hoàn toàn trên slide bài giảng:
    - Phân tích lý do đáp án sinh viên chọn bị sai và vì sao đáp án đúng chính xác.
    - Bắt buộc có trích dẫn (p. X) và vượt qua kiểm tra SHA-256 trong verify_citations().
    - Kèm 2 nhãn chẩn đoán: 'Confidence:' và 'Knowledge Gap:'.
    """
    active_slides = slides or []
    if not active_slides:
        return FALLBACK_NOT_ENOUGH_MATERIAL

    system_prompt = load_prompt("explanation_writer.txt")

    formatted_options = "\n".join(
        f"  {key.upper()}: {val}" for key, val in sorted(options.items())
    )
    student_choice = str(student_answer).strip().upper()
    right_choice = str(correct_answer).strip().upper()

    slides_context = json.dumps(
        [
            {
                "slide_id": s["slide_id"],
                "page": s["page"],
                "concept": s.get("concept", ""),
                "text": s["text"],
            }
            for s in active_slides
        ],
        ensure_ascii=False,
    )
    valid_pages_str = ", ".join(str(s["page"]) for s in active_slides if "page" in s)
    default_concept = str(active_slides[0].get("concept", "Lecture slide concept"))

    base_user_prompt = (
        f"Question: {question.strip()}\n"
        f"Options:\n{formatted_options}\n"
        f"Student's Selected Answer: {student_choice}\n"
        f"Correct Answer: {right_choice}\n\n"
        f"Valid Slide Pages Available: [{valid_pages_str}]\n"
        f"Reference Lecture Slides:\n{slides_context}"
    )

    for attempt in range(2):
        if attempt == 0:
            prompt_to_send = base_user_prompt
            temp = 0.25
        else:
            prompt_to_send = (
                f"{base_user_prompt}\n\n"
                f"CORRECTION REQUIRED: Your previous draft failed citation verification. "
                f"You MUST include at least one exact inline citation '(p. X)' using ONLY "
                f"page numbers from [{valid_pages_str}], and end with 'Confidence:' and 'Knowledge Gap:'."
            )
            temp = 0.1

        try:
            raw_explanation = generate_llm_response(
                system_prompt=system_prompt,
                user_prompt=prompt_to_send,
                json_mode=False,
                temperature=temp,
                tier="pro",
            )
        except LLMUnavailable:
            raise
        except Exception:
            return FALLBACK_UNVERIFIED_CITATION

        checked_text = _ensure_diagnostic_tags(raw_explanation, default_concept)
        citation_result = verify_citations(
            text=checked_text,
            slides=active_slides,
            db_records=db_records,
        )
        if citation_result["valid"]:
            return checked_text

    return FALLBACK_UNVERIFIED_CITATION