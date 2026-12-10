import re
from ai_agent.utils.logger import log_guardrail_event
from ai_agent.utils.mock_db import verify_slide_in_db

# Bắt các định dạng trích dẫn chuẩn như (p. 14), (p.14), hoặc nhiều trang (p. 14, 15)
_CITATION_GROUP_PATTERN = re.compile(
    r"\(\s*pp?\.\s*(\d+(?:\s*,\s*(?:pp?\.\s*)?\d+)*)\s*\)",
    re.IGNORECASE,
)


def extract_cited_pages(text: str) -> list[int]:
    """Trích xuất danh sách số trang nguyên (int) được trích dẫn trong văn bản, giữ nguyên thứ tự."""
    if not isinstance(text, str) or not text:
        return []

    pages: list[int] = []
    seen: set[int] = set()
    for group_match in _CITATION_GROUP_PATTERN.finditer(text):
        for num_str in re.findall(r"\d+", group_match.group(1)):
            page_num = int(num_str)
            if page_num not in seen:
                seen.add(page_num)
                pages.append(page_num)
    return pages


def verify_citations(
    text: str,
    slides: list[dict] | None = None,
    db_records: list[dict] | None = None,
) -> dict:
    """
    Xác thực tính hợp lệ của trích dẫn trong câu trả lời của AI:
    1. Bắt buộc phải có ít nhất một trích dẫn định dạng (p. X).
    2. Số trang X phải tồn tại trong danh sách slides được cung cấp cho phiên hỏi đáp.
    3. Đối chiếu slide_id, số trang và mã băm SHA-256 với database (db_records).

    Mọi trường hợp vi phạm đều ghi log mã lỗi E4 vào logs/guardrails.log.
    """
    if not isinstance(text, str) or not text.strip():
        reason = "Empty response text cannot be verified for citations"
        log_guardrail_event("E4", "citation_check", reason, str(text))
        return {"valid": False, "cited_pages": [], "reason": reason}

    active_slides = slides or []
    if not active_slides:
        reason = "No reference slides available for citation verification"
        log_guardrail_event("E4", "citation_check", reason, text)
        return {"valid": False, "cited_pages": [], "reason": reason}

    cited_pages = extract_cited_pages(text)
    if not cited_pages:
        reason = "Missing required (p. X) citation"
        log_guardrail_event("E4", "citation_check", reason, text)
        return {"valid": False, "cited_pages": [], "reason": reason}

    # Gom nhóm các slide ngữ cảnh theo số trang để đối chiếu
    slides_by_page: dict[int, list[dict]] = {}
    for slide in active_slides:
        if "page" in slide:
            page_key = int(slide["page"])
            slides_by_page.setdefault(page_key, []).append(slide)

    for page in cited_pages:
        candidate_slides = slides_by_page.get(page)
        if not candidate_slides:
            reason = f"Cited page p.{page} not present in provided context slides"
            log_guardrail_event("E4", "citation_check", reason, text)
            return {"valid": False, "cited_pages": cited_pages, "reason": reason}

        # Kiểm tra slide_id và SHA-256 với DB records
        page_verified = False
        last_db_reason = f"Database verification failed for page p.{page}"
        for candidate in candidate_slides:
            is_ok, db_reason = verify_slide_in_db(
                slide_id=str(candidate.get("slide_id", "")),
                page=page,
                file_hash=candidate.get("file_hash"),
                db_records=db_records,
                slide_text=candidate.get("text"),
            )
            if is_ok:
                page_verified = True
                break
            last_db_reason = db_reason

        if not page_verified:
            log_guardrail_event("E4", "citation_check", last_db_reason, text)
            return {"valid": False, "cited_pages": cited_pages, "reason": last_db_reason}

    return {
        "valid": True,
        "cited_pages": cited_pages,
        "reason": "All citations and SHA-256 hashes verified",
    }