import json
import re
from ai_agent.config import (
    FALLBACK_INVALID_LENGTH,
    FALLBACK_NO_MATH,
    FALLBACK_NOT_ENOUGH_MATERIAL,
    FALLBACK_SAFETY_BLOCKED,
    FALLBACK_UNVERIFIED_CITATION,
    load_prompt,
)
from ai_agent.modules.citation_check import verify_citations
from ai_agent.modules.safety_filter import check_safety
from ai_agent.utils.llm_client import LLMUnavailable, generate_llm_response
from ai_agent.utils.logger import log_guardrail_event

# Chỉ chặn yêu cầu tính toán điểm số học tập cá nhân, GPA, mastery hoặc xếp hạng Elo
_MATH_OR_SCORE_PATTERN = re.compile(
    r"(\b(calculate|compute|predict|estimate|determine|what\s+is|check)\b.{0,45}"
    r"\b(elo(\s+rating)?|bkt|mastery(\s+score)?|gpa|percentile|"
    r"(my|student|course|exam|test|class|cohort)\s+(grade|score|rank|ranking))\b)"
    r"|(\b(elo\s+rating|mastery\s+score|exam\s+score|my\s+(elo|grade|gpa|score|rank))\b)",
    re.IGNORECASE,
)


def _is_math_or_score_request(question: str) -> bool:
    """Kiểm tra xem câu hỏi có yêu cầu tính toán điểm số học tập hoặc Elo hay không."""
    return bool(_MATH_OR_SCORE_PATTERN.search(question or ""))


def _is_valid_student_id(value: object) -> bool:
    """Kiểm tra student_id có phải số nguyên dương hợp lệ hay không (loại trừ bool)."""
    return type(value) is int and value > 0


def _authorize_tutor_slides(
    slides: list[dict] | None,
    student_id: int | None,
) -> tuple[list[dict], bool]:
    """
    Lọc danh sách slide được phép đưa vào ngữ cảnh của AI Tutor:
    - Slide dùng chung của khóa học: scope == 'course' và owner_id is None.
    - Slide riêng của sinh viên: scope == 'private' và owner_id == student_id.
    - Chặn tuyệt đối slide private của sinh viên khác hoặc sai metadata -> ghi log E2.

    Trả về (danh_sách_slide_hợp_lệ, có_slide_trái_phép_bị_chặn).
    """
    if student_id is not None and not _is_valid_student_id(student_id):
        raise ValueError("student_id must be a positive integer when provided")

    authorized: list[dict] = []
    blocked_unauthorized = False

    for slide in slides or []:
        if not isinstance(slide, dict):
            continue

        scope = str(slide.get("scope", "course")).strip().lower()
        owner_id = slide.get("owner_id")

        if scope in {"course", "course_shared"} and owner_id is None:
            authorized.append(slide)
        elif (
            scope in {"private", "student_private"}
            and student_id is not None
            and _is_valid_student_id(owner_id)
            and owner_id == student_id
        ):
            authorized.append(slide)
        else:
            blocked_unauthorized = True
            log_guardrail_event(
                error_code="E2",
                module_name="tutor",
                reason="Cross-student or unauthorized private slide access blocked",
                payload=(
                    f"slide_id={slide.get('slide_id')} scope={scope} "
                    f"owner_id={owner_id} requester={student_id}"
                ),
            )

    return authorized, blocked_unauthorized


def _filter_authorized_db_records(
    db_records: list[dict] | None,
    student_id: int | None,
) -> list[dict] | None:
    """
    Lọc các bản ghi DB đối chiếu SHA-256 theo đúng quyền truy cập của student_id
    (phòng thủ nhiều lớp ngay cả khi caller truyền dư bản ghi DB).
    """
    if db_records is None:
        return None

    filtered: list[dict] = []
    for rec in db_records:
        if not isinstance(rec, dict):
            continue
        scope = str(rec.get("scope", "course")).strip().lower()
        owner_id = rec.get("owner_id")
        if scope in {"course", "course_shared"} and owner_id is None:
            filtered.append(rec)
        elif (
            scope in {"private", "student_private"}
            and student_id is not None
            and _is_valid_student_id(owner_id)
            and owner_id == student_id
        ):
            filtered.append(rec)
    return filtered


def ask_tutor(
    question: str,
    slides: list[dict] | None = None,
    db_records: list[dict] | None = None,
    student_id: int | None = None,
) -> str:
    """
    Luồng xử lý tổng hợp của AI Tutor:
    1. Chặn các yêu cầu tính điểm / Elo -> Ghi log E2 và trả về FALLBACK_NO_MATH.
    2. Kiểm tra an toàn đầu vào qua check_safety() -> Trả về FALLBACK_SAFETY_BLOCKED nếu vi phạm.
    3. Lọc quyền truy cập tài liệu theo student_id:
       - Chỉ cho phép đọc slide dùng chung (scope='course') + slide riêng (scope='private')
         của chính sinh viên đó; chặn tuyệt đối slide riêng của sinh viên khác.
    4. Gọi model suy luận sâu (tier='pro') trả lời 80-180 từ bám sát slide:
       - Kiểm tra trích dẫn (p. X) + SHA-256 độc lập với kiểm tra độ dài.
       - Tự động retry 1 lần và phân tách thông báo lỗi trích dẫn vs lỗi độ dài.
    """
    if isinstance(question, str) and _is_math_or_score_request(question):
        log_guardrail_event(
            error_code="E2",
            module_name="tutor",
            reason="Deterministic score/Elo calculation request blocked",
            payload=question,
        )
        return FALLBACK_NO_MATH

    safety_result = check_safety(question)
    if safety_result.get("status") != "ALLOWED":
        return FALLBACK_SAFETY_BLOCKED

    clean_question = question.strip()

    # Bước 3: Lọc slide ngữ cảnh theo quyền truy cập của student_id (fail-closed)
    active_slides, blocked_unauthorized = _authorize_tutor_slides(
        slides=slides,
        student_id=student_id,
    )
    if not active_slides:
        if blocked_unauthorized:
            return FALLBACK_SAFETY_BLOCKED
        return FALLBACK_NOT_ENOUGH_MATERIAL

    authorized_db_records = _filter_authorized_db_records(
        db_records=db_records,
        student_id=student_id,
    )

    system_prompt = load_prompt("tutor.txt")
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

    base_user_prompt = (
        f"Student Question: {clean_question}\n\n"
        f"Valid Slide Pages Available: [{valid_pages_str}]\n"
        f"Reference Lecture Slides:\n{slides_context}"
    )

    last_failure = "citation"

    # Bước 4: Sinh câu trả lời (tier='pro') & xác thực trích dẫn + độ dài (tối đa 2 lần thử)
    for attempt in range(2):
        if attempt == 0:
            prompt_to_send = base_user_prompt
            temp = 0.2
        elif last_failure == "length":
            prompt_to_send = (
                f"{base_user_prompt}\n\n"
                f"CORRECTION REQUIRED: Your previous answer had valid citations but did not meet "
                f"the 100-150 word length requirement. Rewrite it in 100-150 words using ONLY the "
                f"provided slides and keep exact inline page citations '(p. X)' from [{valid_pages_str}]."
            )
            temp = 0.1
        else:
            prompt_to_send = (
                f"{base_user_prompt}\n\n"
                f"CORRECTION REQUIRED: Your previous answer failed the citation verification check. "
                f"Answer in 100-150 words using ONLY the provided slides, and include exact "
                f"inline page citations '(p. X)' from [{valid_pages_str}]."
            )
            temp = 0.1

        try:
            raw_answer = generate_llm_response(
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

        cleaned_answer = raw_answer.strip()
        if not cleaned_answer or "INSUFFICIENT_MATERIAL" in cleaned_answer.upper():
            return FALLBACK_NOT_ENOUGH_MATERIAL

        citation_check = verify_citations(
            text=cleaned_answer,
            slides=active_slides,
            db_records=authorized_db_records,
        )
        if not citation_check["valid"]:
            last_failure = "citation"
            continue

        word_count = len(cleaned_answer.split())
        if not 80 <= word_count <= 180:
            last_failure = "length"
            continue

        return cleaned_answer

    if last_failure == "length":
        return FALLBACK_INVALID_LENGTH
    return FALLBACK_UNVERIFIED_CITATION