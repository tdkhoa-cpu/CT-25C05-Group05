import json
import re
from collections import deque
from ai_agent.config import load_prompt
from ai_agent.utils.llm_client import LLMUnavailable, generate_llm_response
from ai_agent.utils.logger import log_guardrail_event
from ai_agent.utils.mock_db import verify_slide_in_db

_CONCEPT_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,63}$")


def _filter_shared_course_slides(slides: list[dict] | None) -> list[dict]:
    """
    Chỉ giữ lại slide dùng chung của môn học (scope == 'course' và owner_id is None).
    Loại bỏ và ghi log E2 nếu phát hiện slide cá nhân (scope == 'private').
    """
    shared: list[dict] = []
    for slide in slides or []:
        if not isinstance(slide, dict):
            continue
        scope = str(slide.get("scope", "course")).strip().lower()
        owner_id = slide.get("owner_id")
        if scope in {"course", "course_shared"} and owner_id is None:
            shared.append(slide)
        else:
            log_guardrail_event(
                error_code="E2",
                module_name="concept_map_proposer",
                reason="Non-course/private slide excluded from shared concept map generation",
                payload=f"slide_id={slide.get('slide_id')} scope={scope} owner_id={owner_id}",
            )
    return shared


def _is_valid_dag(concept_ids: set[str], edges: list[tuple[str, str]]) -> bool:
    """
    Kiểm tra tính phi chu trình (Directed Acyclic Graph) bằng thuật toán Kahn.
    Trả về True nếu đồ thị hợp lệ (không có chu trình), False nếu tồn tại chu trình.
    """
    in_degree: dict[str, int] = {cid: 0 for cid in concept_ids}
    adjacency: dict[str, list[str]] = {cid: [] for cid in concept_ids}

    for prereq_id, target_id in edges:
        adjacency[prereq_id].append(target_id)
        in_degree[target_id] += 1

    queue = deque(cid for cid, deg in in_degree.items() if deg == 0)
    visited_count = 0

    while queue:
        current = queue.popleft()
        visited_count += 1
        for neighbor in adjacency[current]:
            in_degree[neighbor] -= 1
            if in_degree[neighbor] == 0:
                queue.append(neighbor)

    return visited_count == len(concept_ids)


def _validate_concept_map_payload(
    data: dict,
    shared_slides: list[dict],
    db_records: list[dict] | None,
) -> dict:
    """
    Xác thực toàn diện JSON concept map:
    1. Đủ 2 khóa 'concepts' và 'edges'.
    2. Mỗi concept có id, label, description, page_range [start, end], slide_ids hợp lệ.
    3. Tất cả trang và slide_id đều thuộc slide dùng chung và khớp DB (SHA-256).
    4. Toàn bộ edges trỏ tới concept tồn tại, không tự lặp và không tạo chu trình (DAG).
    """
    if not isinstance(data, dict):
        raise ValueError("Concept map output must be a JSON object")

    raw_concepts = data.get("concepts")
    raw_edges = data.get("edges")

    if not isinstance(raw_concepts, list) or not raw_concepts:
        raise ValueError("Field 'concepts' must be a non-empty list")
    if not isinstance(raw_edges, list):
        raise ValueError("Field 'edges' must be a list")

    slide_map: dict[str, dict] = {}
    valid_pages: set[int] = set()
    for s in shared_slides:
        if "slide_id" in s and "page" in s:
            sid = str(s["slide_id"]).strip()
            slide_map[sid] = s
            valid_pages.add(int(s["page"]))

    # Chỉ đối chiếu với các bản ghi DB thuộc slide dùng chung
    shared_db_records = (
        [
            rec
            for rec in db_records
            if str(rec.get("scope", "course")).strip().lower() in {"course", "course_shared"}
            and rec.get("owner_id") is None
        ]
        if db_records is not None
        else None
    )

    clean_concepts: list[dict] = []
    concept_ids: set[str] = set()
    verified_slide_cache: dict[str, bool] = {}

    for item in raw_concepts:
        if not isinstance(item, dict):
            raise ValueError("Each entry in 'concepts' must be a JSON object")

        cid = str(item.get("id", "")).strip()
        if not _CONCEPT_ID_PATTERN.match(cid):
            raise ValueError(f"Invalid concept id format: '{cid}'")
        if cid in concept_ids:
            raise ValueError(f"Duplicate concept id detected: '{cid}'")

        label = item.get("label")
        description = item.get("description")
        if not isinstance(label, str) or not label.strip():
            raise ValueError(f"Concept '{cid}' must have a non-empty 'label'")
        if not isinstance(description, str) or not description.strip():
            raise ValueError(f"Concept '{cid}' must have a non-empty 'description'")

        page_range = item.get("page_range")
        if (
            not isinstance(page_range, list)
            or len(page_range) != 2
            or type(page_range[0]) is not int
            or type(page_range[1]) is not int
        ):
            raise ValueError(f"Concept '{cid}' must have 'page_range' as [int, int]")

        start_page, end_page = page_range
        if start_page < 1 or start_page > end_page:
            raise ValueError(f"Invalid page_range [{start_page}, {end_page}] for concept '{cid}'")
        if start_page not in valid_pages or end_page not in valid_pages:
            raise ValueError(
                f"page_range [{start_page}, {end_page}] for '{cid}' references pages absent from course slides"
            )

        raw_slide_ids = item.get("slide_ids")
        if not isinstance(raw_slide_ids, list) or not raw_slide_ids:
            raise ValueError(f"Concept '{cid}' must include a non-empty 'slide_ids' list")

        clean_slide_ids: list[str] = []
        cited_pages_for_concept: set[int] = set()

        for raw_sid in raw_slide_ids:
            sid = str(raw_sid).strip()
            if sid not in slide_map:
                raise ValueError(f"Unknown or unauthorized slide_id '{sid}' in concept '{cid}'")

            slide_obj = slide_map[sid]
            s_page = int(slide_obj["page"])
            if not (start_page <= s_page <= end_page):
                raise ValueError(
                    f"Slide '{sid}' (p.{s_page}) lies outside page_range [{start_page}, {end_page}]"
                )

            if sid not in verified_slide_cache:
                is_ok, db_reason = verify_slide_in_db(
                    slide_id=sid,
                    page=s_page,
                    file_hash=slide_obj.get("file_hash"),
                    db_records=shared_db_records,
                    slide_text=slide_obj.get("text"),
                )
                if not is_ok:
                    raise ValueError(db_reason)
                verified_slide_cache[sid] = True

            if sid not in clean_slide_ids:
                clean_slide_ids.append(sid)
            cited_pages_for_concept.add(s_page)

        if start_page not in cited_pages_for_concept or end_page not in cited_pages_for_concept:
            raise ValueError(
                f"page_range [{start_page}, {end_page}] endpoints for '{cid}' must match cited slide_ids"
            )

        concept_ids.add(cid)
        clean_concepts.append(
            {
                "id": cid,
                "label": label.strip(),
                "description": description.strip(),
                "page_range": [start_page, end_page],
                "slide_ids": clean_slide_ids,
            }
        )

    clean_edges: list[dict] = []
    edge_pairs: list[tuple[str, str]] = []
    seen_edges: set[tuple[str, str]] = set()

    for edge in raw_edges:
        if not isinstance(edge, dict):
            raise ValueError("Each entry in 'edges' must be a JSON object")

        prereq_id = str(edge.get("prereq_id", "")).strip()
        target_id = str(edge.get("concept_id", "")).strip()

        if prereq_id not in concept_ids or target_id not in concept_ids:
            raise ValueError(
                f"Edge ({prereq_id!r} -> {target_id!r}) references an undefined concept id"
            )
        if prereq_id == target_id:
            raise ValueError(f"Self-loop detected in concept map edge: '{prereq_id}' -> '{target_id}'")

        pair = (prereq_id, target_id)
        if pair not in seen_edges:
            seen_edges.add(pair)
            edge_pairs.append(pair)
            clean_edges.append({"prereq_id": prereq_id, "concept_id": target_id})

    if not _is_valid_dag(concept_ids, edge_pairs):
        raise ValueError("Cycle detected: concept map edges do not form a valid DAG")

    return {
        "concepts": clean_concepts,
        "edges": clean_edges,
    }


def propose_concept_map(
    slides: list[dict] | None = None,
    db_records: list[dict] | None = None,
) -> dict:
    """
    Sinh đề xuất sơ đồ khái niệm (concepts, edges, page_range) dưới dạng JSON từ slide dùng chung:
    - Chỉ đọc slide có scope='course' (loại bỏ slide cá nhân của sinh viên).
    - Kiểm tra tính phi chu trình (DAG) bằng topological sort.
    - Xác thực page_range, slide_id và SHA-256 với DB (ghi log E4 và tự retry 1 lần nếu lỗi).
    """
    shared_slides = _filter_shared_course_slides(slides)
    if not shared_slides:
        raise ValueError("No shared course slides (scope='course') provided for concept map")

    system_prompt = load_prompt("concept_map.txt")
    slides_payload = json.dumps(
        [
            {
                "slide_id": s["slide_id"],
                "page": s["page"],
                "concept": s.get("concept", ""),
                "text": s["text"],
            }
            for s in shared_slides
        ],
        ensure_ascii=False,
    )

    base_user_prompt = (
        "Extract a prerequisite Concept DAG ('concepts' and 'edges') strictly from the "
        "shared course lecture slides below. Ensure every concept has accurate 'page_range' "
        "and 'slide_ids', and that 'edges' form a strict cycle-free DAG.\n\n"
        f"Shared Course Slides:\n{slides_payload}"
    )

    last_error: Exception | None = None
    last_raw_output = ""

    for attempt in range(2):
        if attempt == 0:
            prompt_to_send = base_user_prompt
            temp = 0.2
        else:
            prompt_to_send = (
                f"{base_user_prompt}\n\n"
                f"CORRECTION REQUIRED ({last_error}): Return ONLY valid JSON with 'concepts' "
                f"and 'edges'. Ensure all 'page_range' and 'slide_ids' match the input slides "
                f"and 'edges' contain zero cycles or self-loops."
            )
            temp = 0.05

        try:
            last_raw_output = generate_llm_response(
                system_prompt=system_prompt,
                user_prompt=prompt_to_send,
                json_mode=True,
                temperature=temp,
                tier="pro",
            )
            parsed = json.loads(last_raw_output)
            return _validate_concept_map_payload(
                data=parsed,
                shared_slides=shared_slides,
                db_records=db_records,
            )
        except LLMUnavailable:
            raise
        except Exception as err:
            last_error = err

    log_guardrail_event(
        error_code="E4",
        module_name="concept_map_proposer",
        reason=f"Concept map validation failed after retry: {last_error}",
        payload=last_raw_output,
    )
    raise RuntimeError(f"Failed to generate valid concept map DAG after 1 retry: {last_error}")