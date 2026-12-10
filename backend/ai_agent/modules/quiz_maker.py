import json
import re
from collections import Counter
from ai_agent.config import load_prompt
from ai_agent.modules.citation_check import verify_citations
from ai_agent.utils.llm_client import LLMUnavailable, generate_llm_response

_REQUIRED_KEYS = {
    "question_type",
    "difficulty",
    "question",
    "options",
    "correct_answer",
    "accepted_answers",
    "rubric",
    "explanation",
    "slide_id",
    "page",
}
_OPTION_KEYS = {"A", "B", "C", "D"}
_VALID_TYPES = {"mcq", "fill_blank", "short_essay"}
_VALID_DIFFICULTIES = {"easy", "medium", "hard"}

DEFAULT_POOL_TARGET_SIZE = 50
DEFAULT_POOL_MIN_ACCEPTABLE = 40
DEFAULT_POOL_MAX_ATTEMPTS = 80


def _normalize_stem_key(stem: str) -> str:
    """Chuẩn hóa câu dẫn để phát hiện câu hỏi trùng lặp chính xác."""
    cleaned = stem.lower().replace("____", " blank ").replace("___", " blank ")
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _is_duplicate_stem(
    candidate_stem: str,
    seen_exact_keys: set[str],
    seen_token_sets: list[set[str]],
    similarity_threshold: float = 0.85,
) -> bool:
    """
    Kiểm tra trùng lặp câu hỏi theo 2 mức:
    1. Trùng khớp hoàn toàn sau chuẩn hóa dấu câu & khoảng trắng.
    2. Trùng lặp gần đúng (Jaccard similarity >= 0.85 trên tập từ khóa >= 3 ký tự).
    """
    norm_key = _normalize_stem_key(candidate_stem)
    if not norm_key or norm_key in seen_exact_keys:
        return True

    tokens = {tok for tok in norm_key.split() if len(tok) >= 3 and tok != "blank"}
    if len(tokens) >= 4:
        for existing_tokens in seen_token_sets:
            if not existing_tokens:
                continue
            union_size = len(tokens | existing_tokens)
            if union_size > 0:
                jaccard = len(tokens & existing_tokens) / union_size
                if jaccard >= similarity_threshold:
                    return True

    return False


def validate_quiz_payload(
    data: dict,
    slides: list[dict],
    db_records: list[dict] | None,
    expected_type: str | None = None,
) -> dict:
    """
    Kiểm tra toàn diện cấu trúc JSON thống nhất cho 3 dạng câu hỏi (mcq, fill_blank, short_essay),
    kiểm tra đáp án/rubric, trích dẫn trang (p. X) và tính toàn vẹn SHA-256 trong DB.
    """
    if not isinstance(data, dict):
        raise ValueError("Quiz output must be a JSON object")

    missing = _REQUIRED_KEYS - set(data.keys())
    if missing:
        raise ValueError(f"Missing required JSON keys: {sorted(missing)}")

    q_type = str(data["question_type"]).strip().lower()
    if q_type not in _VALID_TYPES:
        raise ValueError(f"Unsupported question_type '{q_type}'; must be one of {sorted(_VALID_TYPES)}")
    if expected_type and q_type != expected_type:
        raise ValueError(f"Expected question_type '{expected_type}', got '{q_type}'")

    difficulty = str(data.get("difficulty", "medium")).strip().lower()
    if difficulty not in _VALID_DIFFICULTIES:
        raise ValueError(f"Invalid difficulty '{difficulty}'; must be easy, medium, or hard")

    for key in ("question", "explanation", "slide_id"):
        if not isinstance(data[key], str) or not data[key].strip():
            raise ValueError(f"Field '{key}' must be a non-empty string")
    question = data["question"].strip()
    explanation = data["explanation"].strip()

    if not isinstance(data["correct_answer"], str) or not data["correct_answer"].strip():
        raise ValueError("Field 'correct_answer' must be a non-empty string")
    correct_answer = data["correct_answer"].strip()

    cleaned_options: dict[str, str] | None = None
    cleaned_accepted: list[str] | None = None
    cleaned_rubric: dict | None = None

    if q_type == "mcq":
        options = data["options"]
        if not isinstance(options, dict) or set(options.keys()) != _OPTION_KEYS:
            raise ValueError("MCQ 'options' must be an object with exact keys A, B, C, D")

        cleaned_options = {}
        for key, value in options.items():
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Option '{key}' must be a non-empty string")
            cleaned_options[key] = value.strip()

        correct_answer = correct_answer.upper()
        if correct_answer not in _OPTION_KEYS:
            raise ValueError(f"Invalid MCQ correct_answer '{correct_answer}'; must be A, B, C, or D")

    elif q_type == "fill_blank":
        if "____" not in question and "___" not in question:
            raise ValueError("fill_blank stem must contain a blank placeholder '____'")

        raw_accepted = data.get("accepted_answers")
        if not isinstance(raw_accepted, list) or not raw_accepted:
            raise ValueError("fill_blank requires a non-empty 'accepted_answers' list")

        dedup_accepted: list[str] = []
        seen_lower: set[str] = set()
        for ans in [correct_answer, *raw_accepted]:
            if not isinstance(ans, str) or not ans.strip():
                raise ValueError("Every accepted answer must be a non-empty string")
            clean_ans = ans.strip()
            if clean_ans and clean_ans.lower() not in seen_lower:
                seen_lower.add(clean_ans.lower())
                dedup_accepted.append(clean_ans)

        if not dedup_accepted:
            raise ValueError("fill_blank 'accepted_answers' must contain valid strings")
        cleaned_accepted = dedup_accepted

    elif q_type == "short_essay":
        rubric = data.get("rubric")
        if not isinstance(rubric, dict):
            raise ValueError("short_essay requires a 'rubric' object")

        raw_criteria = rubric.get("criteria")
        if not isinstance(raw_criteria, list) or len(raw_criteria) < 2:
            raise ValueError("short_essay rubric must contain at least 2 grading criteria")

        clean_criteria = [c.strip() for c in raw_criteria if isinstance(c, str) and c.strip()]
        if len(clean_criteria) != len(raw_criteria):
            raise ValueError("short_essay rubric criteria must be non-empty strings")

        cleaned_rubric = {
            "criteria": clean_criteria,
            "max_score": 1.0,
        }

    slide_map = {str(s["slide_id"]).strip(): s for s in slides if "slide_id" in s}
    slide_id = str(data["slide_id"]).strip()
    if slide_id not in slide_map:
        raise ValueError(f"Hallucinated or unknown slide_id '{slide_id}'")

    page = data["page"]
    if type(page) is not int or page < 1:
        raise ValueError("Field 'page' must be a positive integer")

    target_slide = slide_map[slide_id]
    expected_page = int(target_slide["page"])
    if page != expected_page:
        raise ValueError(f"Page mismatch for '{slide_id}': got {page}, expected {expected_page}")

    citation = verify_citations(explanation, slides=[target_slide], db_records=db_records)
    if not citation["valid"]:
        raise ValueError(citation["reason"])

    return {
        "question_type": q_type,
        "difficulty": difficulty,
        "question": question,
        "options": cleaned_options,
        "correct_answer": correct_answer,
        "accepted_answers": cleaned_accepted,
        "rubric": cleaned_rubric,
        "explanation": explanation,
        "slide_id": slide_id,
        "page": page,
    }


def generate_quiz(
    slides: list[dict] | None = None,
    concept: str | None = None,
    db_records: list[dict] | None = None,
    question_type: str = "mcq",
    difficulty: str = "medium",
    avoid_stems: list[str] | None = None,
) -> dict:
    """
    Sinh 1 câu hỏi (mcq | fill_blank | short_essay) định dạng JSON chuẩn bám sát nội dung slide.
    - Chỉ sử dụng slide dùng chung của môn học (scope == 'course').
    - Cơ chế chịu lỗi: Gọi lần 1 -> Nếu sai JSON/schema/trích dẫn -> Tự động retry 1 lần.
    """
    q_type = question_type.strip().lower()
    if q_type not in _VALID_TYPES:
        raise ValueError(f"Unsupported question_type '{question_type}'; must be mcq, fill_blank, or short_essay")

    diff = difficulty.strip().lower()
    if diff not in _VALID_DIFFICULTIES:
        raise ValueError(f"Unsupported difficulty '{difficulty}'; must be easy, medium, or hard")

    active_slides = [
        s for s in (slides or [])
        if s.get("scope", "course") in {"course", "course_shared"} and s.get("owner_id") is None
    ]
    if not active_slides:
        raise ValueError("No course-scoped slides provided to generate_quiz")

    if concept:
        filtered = [
            s for s in active_slides
            if concept.strip().lower() in str(s.get("concept", "")).lower()
            or concept.strip().lower() in str(s.get("text", "")).lower()
        ]
        if filtered:
            active_slides = filtered

    prompt_file = {
        "mcq": "quiz_maker.txt", "fill_blank": "quiz_fill_blank.txt", "short_essay": "quiz_short_essay.txt",
    }[q_type]
    system_prompt = load_prompt(prompt_file)
    if avoid_stems is not None:
        system_prompt += "\n\n" + load_prompt("quiz_daily_pool.txt")
    slides_payload = json.dumps(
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

    avoid_section = ""
    if avoid_stems:
        recent_stems = [st.strip() for st in avoid_stems[-12:] if str(st).strip()]
        if recent_stems:
            avoid_section = (
                "Avoid repeating or closely paraphrasing any of these already-generated questions:\n"
                + "\n".join(f"- {st}" for st in recent_stems)
                + "\n\n"
            )

    base_user_prompt = (
        f"Generate ONE assessment item with question_type='{q_type}' and difficulty='{diff}' "
        f"strictly from the slides below.\n"
        f"Remember to copy the exact 'slide_id' and 'page', and include '(p. X)' in 'explanation'.\n\n"
        f"{avoid_section}"
        f"Slides:\n{slides_payload}"
    )

    last_error: Exception | None = None
    for attempt in range(2):
        if attempt == 0:
            prompt_to_send = base_user_prompt
            temp = 0.35
        else:
            prompt_to_send = (
                f"{base_user_prompt}\n\n"
                f"CORRECTION REQUIRED ({last_error}): Output ONLY valid JSON matching the exact schema "
                f"for question_type='{q_type}'. Use only the selected slide's page in 'explanation'."
            )
            temp = 0.1

        try:
            raw_output = generate_llm_response(
                system_prompt=system_prompt,
                user_prompt=prompt_to_send,
                json_mode=True,
                temperature=temp,
                tier="fast",
            )
            parsed_json = json.loads(raw_output)
            if not isinstance(parsed_json, dict):
                raise ValueError("Quiz output must be a JSON object")

            # Tương thích ngược nếu mock hoặc phản hồi cũ lược bỏ các trường mở rộng
            parsed_json.setdefault("question_type", q_type)
            parsed_json.setdefault("difficulty", diff)
            parsed_json.setdefault("accepted_answers", None)
            parsed_json.setdefault("rubric", None)

            return validate_quiz_payload(
                parsed_json,
                active_slides,
                db_records,
                expected_type=q_type,
            )
        except LLMUnavailable:
            raise
        except Exception as err:
            last_error = err

    raise RuntimeError(f"Failed to generate valid quiz JSON after 1 retry: {last_error}")


def _pick_next_type_and_difficulty(
    accepted_items: list[dict],
    step_index: int,
) -> tuple[str, str]:
    """
    Chọn dạng câu hỏi đang có số lượng thấp nhất để cân bằng pool 3 loại
    (mcq, fill_blank, short_essay) và xoay vòng 3 mức độ khó (easy, medium, hard).
    """
    type_order = ("mcq", "fill_blank", "short_essay")
    diff_order = ("easy", "medium", "hard")

    counts = Counter(item["question_type"] for item in accepted_items)
    min_count = min(counts[t] for t in type_order)
    underrepresented = [t for t in type_order if counts[t] == min_count]

    chosen_type = underrepresented[step_index % len(underrepresented)]
    chosen_diff = diff_order[(len(accepted_items) + step_index) % len(diff_order)]
    return chosen_type, chosen_diff


def generate_question_pool(
    slides: list[dict],
    concept: str | None = None,
    db_records: list[dict] | None = None,
    target_size: int = DEFAULT_POOL_TARGET_SIZE,
    min_acceptable: int = DEFAULT_POOL_MIN_ACCEPTABLE,
    max_attempts: int = DEFAULT_POOL_MAX_ATTEMPTS,
    fill_to_target_on_refill: bool = False,
) -> dict:
    """
    Sinh ngân hàng câu hỏi hằng ngày (tối đa target_size=50 câu/concept) gồm đủ 3 dạng
    (mcq, fill_blank, short_essay) và 3 mức độ khó:
    - Mỗi câu đều qua kiểm tra JSON schema, đáp án/rubric, lọc trùng và xác thực trích dẫn SHA-256.
    - Giai đoạn 1: Thực hiện tối đa `target_size` (50) lượt sinh câu hỏi cân bằng 3 dạng.
    - Giai đoạn 2 (Refill): Nếu số câu hợp lệ sau Giai đoạn 1 < `min_acceptable` (40),
      tự động sinh bù (refill) cho đến khi đạt >= 40 câu hợp lệ (hoặc tới `target_size` nếu
      `fill_to_target_on_refill=True`) trong giới hạn `max_attempts`.
    """
    if not isinstance(target_size, int) or not (1 <= target_size <= 50):
        raise ValueError("target_size must be an integer between 1 and 50")
    if not isinstance(min_acceptable, int) or not (1 <= min_acceptable <= target_size):
        raise ValueError("min_acceptable must be an integer between 1 and target_size")
    if not isinstance(max_attempts, int) or max_attempts < target_size:
        raise ValueError("max_attempts must be at least target_size")

    shared_slides = [
        s for s in (slides or [])
        if s.get("scope", "course") in {"course", "course_shared"} and s.get("owner_id") is None
    ]
    if not shared_slides:
        raise ValueError("No course-scoped slides provided to generate_question_pool")

    accepted_items: list[dict] = []
    seen_exact_keys: set[str] = set()
    seen_token_sets: list[set[str]] = []

    total_attempts = 0
    rejected_count = 0
    duplicate_count = 0
    refill_triggered = False
    refill_attempts = 0

    def _run_single_slot(slot_idx: int, is_refill: bool) -> None:
        nonlocal total_attempts, rejected_count, duplicate_count, refill_attempts

        q_type, difficulty = _pick_next_type_and_difficulty(accepted_items, slot_idx)
        total_attempts += 1
        if is_refill:
            refill_attempts += 1

        try:
            item = generate_quiz(
                slides=shared_slides,
                concept=concept,
                db_records=db_records,
                question_type=q_type,
                difficulty=difficulty,
                avoid_stems=[q["question"] for q in accepted_items[-12:]],
            )
        except LLMUnavailable:
            raise
        except Exception:
            rejected_count += 1
            return

        if _is_duplicate_stem(item["question"], seen_exact_keys, seen_token_sets):
            duplicate_count += 1
            rejected_count += 1
            return

        norm_key = _normalize_stem_key(item["question"])
        seen_exact_keys.add(norm_key)
        seen_token_sets.append(
            {tok for tok in norm_key.split() if len(tok) >= 3 and tok != "blank"}
        )
        accepted_items.append(item)

    # Giai đoạn 1: Sinh tối đa target_size (50) câu ban đầu
    for step in range(target_size):
        if len(accepted_items) >= target_size or total_attempts >= max_attempts:
            break
        _run_single_slot(step, is_refill=False)

    # Giai đoạn 2: Tự động sinh bù (Refill) nếu số câu đạt chuẩn < min_acceptable (40)
    refill_goal = target_size if fill_to_target_on_refill else min_acceptable
    if len(accepted_items) < min_acceptable and total_attempts < max_attempts:
        refill_triggered = True
        refill_step = 0
        while len(accepted_items) < refill_goal and total_attempts < max_attempts:
            _run_single_slot(refill_step, is_refill=True)
            refill_step += 1

    type_counts = Counter(item["question_type"] for item in accepted_items)
    diff_counts = Counter(item["difficulty"] for item in accepted_items)

    return {
        "concept": concept.strip() if isinstance(concept, str) and concept.strip() else "ALL_COURSE",
        "target_size": target_size,
        "min_acceptable": min_acceptable,
        "generated_count": len(accepted_items),
        "refill_triggered": refill_triggered,
        "refill_attempts": refill_attempts,
        "total_attempts": total_attempts,
        "rejected_count": rejected_count,
        "duplicate_count": duplicate_count,
        "type_breakdown": {
            "mcq": type_counts["mcq"],
            "fill_blank": type_counts["fill_blank"],
            "short_essay": type_counts["short_essay"],
        },
        "difficulty_breakdown": {
            "easy": diff_counts["easy"],
            "medium": diff_counts["medium"],
            "hard": diff_counts["hard"],
        },
        "status": "READY" if len(accepted_items) >= min_acceptable else "NEEDS_REFILL",
        "items": accepted_items,
    }