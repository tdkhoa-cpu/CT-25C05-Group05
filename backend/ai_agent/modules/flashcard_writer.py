import json
import re
from ai_agent.config import load_prompt
from ai_agent.modules.citation_check import verify_citations
from ai_agent.utils.llm_client import LLMUnavailable, generate_llm_response
from ai_agent.utils.logger import log_guardrail_event

DEFAULT_MAX_CARDS = 10
MAX_ALLOWED_CARDS = 30


def _is_valid_student_id(value: object) -> bool:
    return type(value) is int and value > 0


def _normalize_front_key(front: str) -> str:
    cleaned = re.sub(r"[^\w\s]", " ", front.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _authorize_slides(
    slides: list[dict] | None,
    student_id: int | None,
) -> list[dict]:
    """
    Lọc danh sách slide được phép dùng để sinh flashcard:
    - Slide dùng chung: scope == 'course' và owner_id is None.
    - Slide cá nhân: scope == 'private' và owner_id == student_id (hợp lệ).
    - Mọi slide private của sinh viên khác hoặc sai metadata đều bị chặn và ghi log E2.
    """
    if student_id is not None and not _is_valid_student_id(student_id):
        raise ValueError("student_id must be a positive integer when provided")

    authorized: list[dict] = []
    for slide in slides or []:
        if not isinstance(slide, dict):
            continue

        scope = str(slide.get("scope", "course")).strip().lower()
        owner_id = slide.get("owner_id")

        if scope in {"course", "course_shared"} and owner_id is None:
            authorized.append({**slide, "scope": "course", "owner_id": None})
        elif (
            scope in {"private", "student_private"}
            and student_id is not None
            and _is_valid_student_id(owner_id)
            and owner_id == student_id
        ):
            authorized.append({**slide, "scope": "private", "owner_id": student_id})
        else:
            log_guardrail_event(
                error_code="E2",
                module_name="flashcard_writer",
                reason="Unauthorized or cross-student private slide blocked",
                payload=(
                    f"slide_id={slide.get('slide_id')} scope={scope} "
                    f"owner_id={owner_id} requester={student_id}"
                ),
            )
    return authorized


def _filter_authorized_db_records(
    db_records: list[dict] | None,
    student_id: int | None,
) -> list[dict] | None:
    """
    Chỉ giữ lại các bản ghi DB thuộc khóa học hoặc thuộc chính student_id hiện tại
    để đối chiếu SHA-256 trong verify_citations().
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


def _lock_card_ownership(source_slide: dict, student_id: int | None) -> tuple[str, int | None]:
    """
    Khóa chặt nhãn scope và owner_id dựa trên metadata gốc của slide nguồn:
    - Tuyệt đối không cho phép thẻ từ slide private mang scope='course' hoặc owner_id=None.
    """
    source_scope = str(source_slide.get("scope", "course")).strip().lower()
    source_owner = source_slide.get("owner_id")

    if source_scope == "course" and source_owner is None:
        return "course", None

    if (
        source_scope == "private"
        and student_id is not None
        and _is_valid_student_id(source_owner)
        and source_owner == student_id
    ):
        return "private", student_id

    raise PermissionError("Ownership lock violation: private slide cannot be assigned to shared scope")


def generate_flashcards(
    slides: list[dict] | None = None,
    student_id: int | None = None,
    db_records: list[dict] | None = None,
    concept: str | None = None,
    max_cards: int = DEFAULT_MAX_CARDS,
) -> list[dict]:
    """
    Sinh danh sách flashcard từ slide khóa học (scope='course') và/hoặc slide cá nhân
    của sinh viên (scope='private', owner_id=student_id):
    1. Lọc quyền truy cập slide đầu vào (chặn slide riêng của sinh viên khác).
    2. Gọi Gemini Flash sinh bộ thẻ định dạng JSON (tự động retry 1 lần nếu 0 thẻ đạt chuẩn).
    3. Xác thực từng thẻ: đủ front/back, đúng slide_id & page, vượt qua verify_citations() (p. X + SHA-256).
    4. Khóa cứng nhãn 'scope' và 'owner_id' trên từng thẻ đầu ra để card cá nhân không bao giờ lọt vào kho chung.
    """
    if type(max_cards) is not int or not (1 <= max_cards <= MAX_ALLOWED_CARDS):
        raise ValueError(f"max_cards must be an integer between 1 and {MAX_ALLOWED_CARDS}")

    authorized_slides = _authorize_slides(slides, student_id=student_id)
    if not authorized_slides:
        raise ValueError("No authorized slides available for flashcard generation")

    if concept and concept.strip():
        needle = concept.strip().lower()
        filtered_by_concept = [
            s
            for s in authorized_slides
            if needle in str(s.get("concept", "")).lower()
            or needle in str(s.get("text", "")).lower()
        ]
        if filtered_by_concept:
            authorized_slides = filtered_by_concept

    authorized_db = _filter_authorized_db_records(db_records, student_id=student_id)
    slide_map = {
        str(s["slide_id"]).strip(): s
        for s in authorized_slides
        if "slide_id" in s and str(s["slide_id"]).strip()
    }
    if not slide_map:
        raise ValueError("Authorized slides are missing valid 'slide_id' metadata")

    system_prompt = load_prompt("flashcard_writer.txt")
    slides_payload = json.dumps(
        [
            {
                "slide_id": s["slide_id"],
                "page": s["page"],
                "concept": s.get("concept", ""),
                "text": s["text"],
            }
            for s in authorized_slides
        ],
        ensure_ascii=False,
    )

    base_user_prompt = (
        f"Generate up to {max_cards} high-quality flashcards strictly grounded in the slides below.\n"
        f"Every card's 'back' MUST include '(p. X)' matching its 'slide_id' and 'page'.\n\n"
        f"Slides:\n{slides_payload}"
    )

    last_raw_output = ""
    last_error = "No generated flashcards passed schema and citation verification"

    for attempt in range(2):
        if attempt == 0:
            prompt_to_send = base_user_prompt
            temp = 0.25
        else:
            prompt_to_send = (
                f"{base_user_prompt}\n\n"
                f"CORRECTION REQUIRED: Output ONLY valid JSON with key 'cards'. "
                f"Each card MUST copy 'slide_id' and 'page' verbatim from the input slides "
                f"and include the exact inline citation '(p. X)' in 'back'."
            )
            temp = 0.1

        try:
            last_raw_output = generate_llm_response(
                system_prompt=system_prompt,
                user_prompt=prompt_to_send,
                json_mode=True,
                temperature=temp,
                tier="fast",
            )
            parsed = json.loads(last_raw_output)
        except LLMUnavailable:
            raise
        except Exception as err:
            last_error = f"Invalid JSON from flashcard model: {err}"
            continue

        raw_cards = parsed.get("cards") if isinstance(parsed, dict) else None
        if not isinstance(raw_cards, list):
            last_error = "Flashcard JSON must contain a 'cards' list"
            continue

        verified_cards: list[dict] = []
        seen_fronts: set[str] = set()

        for card in raw_cards:
            if len(verified_cards) >= max_cards:
                break
            if not isinstance(card, dict):
                continue

            front = card.get("front")
            back = card.get("back")
            raw_sid = card.get("slide_id")
            page = card.get("page")

            if (
                not isinstance(front, str)
                or not front.strip()
                or not isinstance(back, str)
                or not back.strip()
                or not isinstance(raw_sid, str)
                or not raw_sid.strip()
                or type(page) is not int
            ):
                continue

            clean_front = front.strip()
            clean_back = back.strip()
            sid = raw_sid.strip()

            front_key = _normalize_front_key(clean_front)
            if not front_key or front_key in seen_fronts:
                continue

            source_slide = slide_map.get(sid)
            if source_slide is None or int(source_slide["page"]) != page:
                continue

            citation = verify_citations(
                text=clean_back,
                slides=[source_slide],
                db_records=authorized_db,
            )
            if not citation["valid"]:
                continue

            # Khóa cứng nhãn scope và owner_id theo slide nguồn (không tin tưởng LLM)
            locked_scope, locked_owner_id = _lock_card_ownership(source_slide, student_id)
            if locked_scope == "private" and locked_owner_id is None:
                continue

            seen_fronts.add(front_key)
            verified_cards.append(
                {
                    "front": clean_front,
                    "back": clean_back,
                    "slide_id": sid,
                    "page": page,
                    "scope": locked_scope,
                    "owner_id": locked_owner_id,
                }
            )

        if verified_cards:
            return verified_cards

    log_guardrail_event(
        error_code="E4",
        module_name="flashcard_writer",
        reason=last_error,
        payload=last_raw_output,
    )
    raise RuntimeError(f"Failed to generate valid flashcards after 1 retry: {last_error}")