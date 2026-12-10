import hashlib
import json
from ai_agent.config import FIXTURES_DIR


def compute_sha256(content: str | bytes) -> str:
    """Tính mã băm SHA-256 cho chuỗi văn bản hoặc dữ liệu nhị phân của slide."""
    raw = content.encode("utf-8") if isinstance(content, str) else content
    return hashlib.sha256(raw).hexdigest()


def load_fixture_slides(fixture_filename: str = "sample_slides.json") -> list[dict]:
    """Đọc danh sách slide mẫu từ thư mục fixtures/."""
    fixture_path = FIXTURES_DIR / fixture_filename
    if not fixture_path.exists():
        raise FileNotFoundError(f"Missing fixture file: {fixture_path}")

    data = json.loads(fixture_path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"Fixture {fixture_filename} must contain a JSON list of slide objects.")
    return data


def verify_slide_in_db(
    slide_id: str,
    page: int,
    file_hash: str | None = None,
    db_records: list[dict] | None = None,
    *,
    slide_text: str | None = None,
) -> tuple[bool, str]:
    """
    Đối chiếu bản ghi DB để xác thực trích dẫn (fail-closed):
    1. Từ chối ngay nếu không có db_records (không fallback sang fixture mẫu).
    2. Kiểm tra slide_id có tồn tại trong DB hay không.
    3. Kiểm tra số trang (page) có khớp chính xác với bản ghi DB hay không.
    4. Đối chiếu SHA-256 của file nguồn và văn bản trích xuất nếu DB có lưu văn bản.
    """
    clean_id = (slide_id or "").strip()
    if not clean_id:
        return False, "Missing slide_id in slide metadata"

    if not db_records:
        return False, "No database records provided for slide verification"

    matched_record = next(
        (rec for rec in db_records if str(rec.get("slide_id", "")).strip() == clean_id),
        None,
    )

    if matched_record is None:
        return False, f"slide_id '{clean_id}' does not exist in database"

    db_page = int(matched_record.get("page", -1))
    if db_page != int(page):
        return False, f"Page mismatch for '{clean_id}': database has p.{db_page}, cited p.{page}"

    db_hash = (matched_record.get("file_hash") or "").strip().lower()
    if not db_hash or not file_hash:
        return False, f"Missing SHA-256 file_hash for '{clean_id}'"
    if file_hash.strip().lower() != db_hash:
        return False, f"SHA-256 hash mismatch for '{clean_id}' (slide integrity check failed)"

    stored_text = matched_record.get("text")
    if stored_text is not None and slide_text is not None and slide_text != stored_text:
        return False, f"Extracted slide text mismatch for '{clean_id}'"

    return True, f"Verified slide '{clean_id}' (p. {page}) and SHA-256 integrity"