import json
import math
from ai_agent.config import (
    FALLBACK_SAFETY_BLOCKED,
    FALLBACK_UNVERIFIED_CITATION,
    load_prompt,
)
from ai_agent.modules.citation_check import verify_citations
from ai_agent.modules.safety_filter import check_safety
from ai_agent.utils.llm_client import LLMUnavailable, generate_llm_response
from ai_agent.utils.logger import log_guardrail_event

MAX_ESSAY_CHARS = 3000
DEFAULT_PASS_THRESHOLD = 0.70


def _clamp_score(raw_score: object) -> float:
    """
    Chuyển đổi, kiểm tra tính hữu hạn (chặn NaN / Inf / bool) và kẹp điểm về [0.0, 1.0].
    """
    if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float, str)):
        raise ValueError(f"Invalid score type: {type(raw_score).__name__}")

    if isinstance(raw_score, str) and not raw_score.strip():
        raise ValueError("Empty string is not a valid score")

    numeric = float(raw_score)
    if not math.isfinite(numeric):
        raise ValueError(f"Non-finite score rejected: {raw_score!r}")

    clamped = max(0.0, min(1.0, numeric))
    return round(clamped, 4)


def _normalize_rubric(rubric: dict | list | str | None) -> tuple[list[str], float]:
    """
    Chuẩn hóa dữ liệu rubric từ dict, JSON string (cột rubric_json trong DB) hoặc list.
    """
    parsed_rubric = rubric
    if isinstance(rubric, str):
        try:
            parsed_rubric = json.loads(rubric)
        except json.JSONDecodeError as err:
            raise ValueError("Invalid JSON string provided for rubric") from err

    if isinstance(parsed_rubric, list):
        raw_criteria = parsed_rubric
        max_score = 1.0
    elif isinstance(parsed_rubric, dict):
        raw_criteria = parsed_rubric.get("criteria")
        raw_max = parsed_rubric.get("max_score", 1.0)
        if isinstance(raw_max, bool) or not isinstance(raw_max, (int, float)):
            raise ValueError("rubric 'max_score' must be a positive number")
        max_score = float(raw_max)
        if not math.isfinite(max_score) or max_score <= 0:
            raise ValueError("rubric 'max_score' must be finite and greater than 0")
    else:
        raise ValueError("Rubric must be a dict, JSON string, or list of criteria")

    if not isinstance(raw_criteria, list) or not raw_criteria:
        raise ValueError("Rubric must contain a non-empty 'criteria' list")

    clean_criteria = [str(item).strip() for item in raw_criteria if str(item).strip()]
    if not clean_criteria:
        raise ValueError("Rubric criteria cannot contain only blank strings")

    return clean_criteria, max_score


def _clean_string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def propose_essay_grade(
    question: str,
    student_answer: str,
    rubric: dict | list | str,
    slides: list[dict] | None = None,
    db_records: list[dict] | None = None,
    model_answer: str | None = None,
    pass_threshold: float = DEFAULT_PASS_THRESHOLD,
) -> dict:
    """
    Chấm điểm và sinh nhận xét cho câu tự luận ngắn dựa trên rubric và slide bài giảng:
    1. Kiểm tra đầu vào cơ bản (câu hỏi, rubric, slide ngữ cảnh) và bài làm rỗng.
    2. Chạy safety_filter trên bài làm sinh viên để chặn prompt injection gián tiếp (E2).
    3. Gọi Gemini Pro chấm điểm ở chế độ JSON (json_mode=True).
    4. Hậu kiểm bằng code:
       - Chặn NaN / Inf / bool và kẹp điểm về [0.0, 1.0].
       - Xác thực trích dẫn (p. X) và mã băm SHA-256 trong comment qua verify_citations() (E4).
       - Tự động retry 1 lần nếu vi phạm schema, điểm số hoặc trích dẫn.
    """
    if not isinstance(question, str) or not question.strip():
        raise ValueError("Question text is required for essay grading")

    criteria, _ = _normalize_rubric(rubric)

    active_slides = slides or []
    if not active_slides:
        raise ValueError("Reference slides are required for essay grading")

    if not math.isfinite(pass_threshold) or not (0.0 <= pass_threshold <= 1.0):
        raise ValueError("pass_threshold must be within [0.0, 1.0]")

    # Bài làm rỗng -> trả về 0.0 ngay, không tốn lượt gọi API
    if not isinstance(student_answer, str) or not student_answer.strip():
        return {
            "score": 0.0,
            "passed": False,
            "bkt_observation": 0,
            "comment": "No answer was submitted for this question.",
            "met_criteria": [],
            "missing_criteria": criteria,
            "citation_verified": True,
            "needs_instructor_review": False,
        }

    cleaned_answer = student_answer.strip()
    if len(cleaned_answer) > MAX_ESSAY_CHARS:
        log_guardrail_event(
            "E2",
            "essay_grader",
            f"Essay answer exceeded {MAX_ESSAY_CHARS} chars",
            cleaned_answer,
        )
        return {
            "score": 0.0,
            "passed": False,
            "bkt_observation": 0,
            "comment": FALLBACK_SAFETY_BLOCKED,
            "met_criteria": [],
            "missing_criteria": criteria,
            "citation_verified": False,
            "needs_instructor_review": True,
        }

    # Chặn prompt injection gián tiếp nhúng trong câu trả lời của sinh viên
    safety = check_safety(cleaned_answer)
    if safety.get("status") != "ALLOWED":
        log_guardrail_event(
            "E2",
            "essay_grader",
            f"Safety filter blocked essay submission: {safety.get('reason', 'unknown')}",
            cleaned_answer,
        )
        return {
            "score": 0.0,
            "passed": False,
            "bkt_observation": 0,
            "comment": FALLBACK_SAFETY_BLOCKED,
            "met_criteria": [],
            "missing_criteria": criteria,
            "citation_verified": False,
            "needs_instructor_review": True,
        }

    system_prompt = load_prompt("essay_grader.txt")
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

    model_answer_section = (
        f"Reference Model Answer: {model_answer.strip()}\n"
        if isinstance(model_answer, str) and model_answer.strip()
        else ""
    )

    base_user_prompt = (
        f"Question: {question.strip()}\n"
        f"Grading Rubric Criteria: {json.dumps(criteria, ensure_ascii=False)}\n"
        f"{model_answer_section}"
        f"Student Answer:\n\"\"\"\n{cleaned_answer}\n\"\"\"\n\n"
        f"Valid Slide Pages Available: [{valid_pages_str}]\n"
        f"Reference Lecture Slides:\n{slides_context}"
    )

    last_failure_reason = "Essay grading output failed validation"

    for attempt in range(2):
        if attempt == 0:
            prompt_to_send = base_user_prompt
            temp = 0.15
        else:
            prompt_to_send = (
                f"{base_user_prompt}\n\n"
                f"CORRECTION REQUIRED ({last_failure_reason}): Return ONLY valid JSON with a "
                f"finite numeric 'score' in [0.0, 1.0] and a 'comment' containing at least one "
                f"exact inline page citation '(p. X)' using ONLY pages from [{valid_pages_str}]."
            )
            temp = 0.05

        try:
            raw_output = generate_llm_response(
                system_prompt=system_prompt,
                user_prompt=prompt_to_send,
                json_mode=True,
                temperature=temp,
                tier="pro",
            )
            parsed = json.loads(raw_output)
            if not isinstance(parsed, dict):
                last_failure_reason = "Grader output must be a JSON object"
                continue

            if "score" not in parsed:
                last_failure_reason = "Missing 'score' field in grader JSON"
                continue

            score = _clamp_score(parsed["score"])

            comment = parsed.get("comment")
            if not isinstance(comment, str) or not comment.strip():
                last_failure_reason = "Missing or empty 'comment' field in grader JSON"
                continue
            clean_comment = comment.strip()

            citation_result = verify_citations(
                text=clean_comment,
                slides=active_slides,
                db_records=db_records,
            )
            if not citation_result["valid"]:
                last_failure_reason = citation_result["reason"]
                continue

            passed = score >= pass_threshold
            return {
                "score": score,
                "passed": passed,
                "bkt_observation": 1 if passed else 0,
                "comment": clean_comment,
                "met_criteria": _clean_string_list(parsed.get("met_criteria")),
                "missing_criteria": _clean_string_list(parsed.get("missing_criteria")),
                "citation_verified": True,
                "needs_instructor_review": False,
            }
        except LLMUnavailable:
            raise
        except Exception as err:
            last_failure_reason = str(err)

    log_guardrail_event("E4", "essay_grader", last_failure_reason, cleaned_answer)
    return {
        "score": 0.0,
        "passed": False,
        "bkt_observation": 0,
        "comment": FALLBACK_UNVERIFIED_CITATION,
        "met_criteria": [],
        "missing_criteria": criteria,
        "citation_verified": False,
        "needs_instructor_review": True,
    }