import hashlib
import os
from datetime import datetime
from ai_agent.config import LOGS_DIR, LOG_FILE

_LOG_SALT = os.environ.get("GUARDRAIL_LOG_SALT", "marginalia-guardrail-salt")


def _redact_payload(payload: str | None) -> str:
    if payload is None:
        return "sha256=none len=0"
    text = str(payload)
    digest = hashlib.sha256(f"{_LOG_SALT}:{text}".encode("utf-8")).hexdigest()[:16]
    return f"sha256={digest} len={len(text)}"


def log_guardrail_event(
    error_code: str,
    module_name: str,
    reason: str,
    payload: str | None = None,
) -> None:
    """
    Ghi nhận các sự kiện chặn lỗi vào logs/guardrails.log theo định dạng chuẩn:
    - E2: Vi phạm an toàn / Prompt Injection / Yêu cầu xem hoặc sửa điểm số
    - E4: Thiếu trích dẫn (p. X), bịa số trang hoặc sai mã băm SHA-256
    Nội dung đầu vào luôn được băm SHA-256 rút gọn kèm độ dài, không ghi văn bản thô.
    """
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log_line = (
        f"[{timestamp}] [{error_code.upper()}] [{module_name}] "
        f"Reason: {reason} | Input: {_redact_payload(payload)}\n"
    )
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(log_line)


def read_guardrail_logs(limit: int = 50) -> list[str]:
    """Đọc các dòng log gần nhất phục vụ kiểm tra hoặc gỡ lỗi."""
    if not LOG_FILE.exists():
        return []
    lines = LOG_FILE.read_text(encoding="utf-8").splitlines()
    return lines[-limit:]