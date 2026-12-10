# Chạy Marginalia với AI

M3 nằm trong `backend/ai_agent`. Backend dùng SQLite của Marginalia để chọn nguồn cho Tutor, lưu quiz và lấy lại lựa chọn sai khi giải thích. Upload PDF hoặc PPTX có văn bản để bổ sung slide cho từng môn. Tài liệu scan cần OCR trước khi upload.

## Khởi động

Từ thư mục `backend`, tạo môi trường Python riêng. Nếu bản tải xuống có sẵn `.venv` từ máy khác, hãy dùng môi trường mới.

```powershell
py -3.10 -m venv .venv-local
.\.venv-local\Scripts\python.exe -m pip install -r requirements.txt
.\.venv-local\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Thêm Gemini API key có quyền gọi model vào file `.env` trong `backend`. Khởi động lại backend sau khi chỉnh cấu hình.

```dotenv
GEMINI_API_KEY=AQ.Ab8RN6Klwsinq4BBgvirOfDoQkZifzMtiuHLIAarIdmJ2hHObQ
GEMINI_FAST_MODEL=gemini-3.5-flash-lite
GEMINI_PRO_MODEL=gemini-4-hydrogen
MARGINALIA_INSTRUCTOR_ACCESS_CODE=
```

Từ một cửa sổ PowerShell khác tại thư mục `backend`, phục vụ frontend:

```powershell
.\.venv-local\Scripts\python.exe -m http.server 8765 --bind 127.0.0.1 --directory ../frontend
```

Mở [Marginalia](http://127.0.0.1:8765/index.html?mock=0), tạo tài khoản và đăng nhập. Nếu Gemini không khả dụng, Practice Arena có thể lấy câu hỏi đã lưu đúng môn và chủ đề. Tutor báo lỗi dịch vụ khi có slide phù hợp nhưng Gemini không gọi được. Để xem demo mock có sẵn, dùng `?mock=1`.

## Kiểm thử

```powershell
.\.venv-local\Scripts\python.exe -m pytest -q
```

Test dùng FastAPI và SQLite tạm với phản hồi Gemini mô phỏng. Mỗi trích dẫn hiển thị dựa trên trang và hash đã lưu khi upload, cùng văn bản trích xuất của SQLite. Backend lưu văn bản và metadata của bản upload. Tài liệu demo và hash mẫu được nạp từ migration.

## AI workflows

- Instructor can select a concept and use **Generate pool for selected concept** in Practice. The `POST /pools/generate` request takes `course` and `concept`. A pool is published atomically after at least 40 questions pass validation, with up to 50 per concept per Vietnam study date. Repeating the request for a ready pool reuses it. Daily Sets prefer the date's ready pools. Seeded shared questions can still be used when a pool is unavailable.
- Daily Sets accept multiple-choice, fill-in-the-blank, and short essays. Quiz prompts live in `ai_agent/prompts`. Essay feedback with a verified citation is saved with the score. If Gemini is unavailable or the citation fails, the answer is stored for review and mastery is unchanged.
- **Generate / Upgrade Concept Map** tries Gemini using only shared materials. If the provider is unavailable, it uses the existing rule-based builder. The draft identifies which method produced it. Instructor approval is still required.
- Open **Flashcards** after selecting a concept. Cards use shared material and only the current student's own notes. The cards are returned to the current session and are not published to the shared library.
- The mastery threshold is `tauMastery` (default 0.85). The retrieval threshold remains `tau`. Daily Sets close at 23:59:59 in `Asia/Ho_Chi_Minh`. Stored timestamps remain in UTC.

## Live Gemini benchmark

Run from `backend` after configuring an authorized Gemini key and quota:

    .\.venv-local\Scripts\python.exe -X utf8 scripts/benchmark_ai.py

The script records the UTC date, model names, JSON validity, citation verification, calls and latency. Outputs are written to `ai_agent/logs`. Citation verification checks source identity and page against the fixture. Semantic accuracy requires independent review against the source.

**30/11/2026** — Live Gemini results are unavailable. The main working copy had no configured Gemini key and no live requests ran. Automated tests use simulated provider responses.
