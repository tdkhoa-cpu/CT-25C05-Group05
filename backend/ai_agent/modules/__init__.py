"""
Package chứa toàn bộ chức năng AI của hệ thống trợ lý học tập (Member 3):
1. safety_filter        : Kiểm duyệt an toàn đầu vào (ALLOWED / BLOCKED) & ghi log E2
2. citation_check       : Kiểm tra trích dẫn (p. X) và đối chiếu toàn vẹn SHA-256 (ghi log E4)
3. quiz_maker           : Sinh câu hỏi (mcq, fill_blank, short_essay) & pool 50 câu (refill < 40)
4. explanation_writer   : Viết giải thích lỗi sai ~200 từ kèm trích dẫn và nhãn chẩn đoán
5. tutor                : Hỏi đáp AI Tutor (đọc slide course + slide private của chính SV)
6. essay_grader         : Chấm câu tự luận ngắn theo rubric, ép điểm [0.0, 1.0] & xác thực trích dẫn
7. concept_map_proposer : Đề xuất sơ đồ khái niệm DAG từ slide dùng chung (scope='course')
8. flashcard_writer     : Sinh flashcard từ slide khóa học & cá nhân, khóa chặt scope/owner_id
"""
from ai_agent.modules.safety_filter import check_safety
from ai_agent.modules.citation_check import extract_cited_pages, verify_citations
from ai_agent.modules.quiz_maker import generate_quiz, generate_question_pool
from ai_agent.modules.explanation_writer import write_explanation
from ai_agent.modules.tutor import ask_tutor
from ai_agent.modules.essay_grader import propose_essay_grade
from ai_agent.modules.concept_map_proposer import propose_concept_map
from ai_agent.modules.flashcard_writer import generate_flashcards

__all__ = [
    "check_safety",
    "extract_cited_pages",
    "verify_citations",
    "generate_quiz",
    "generate_question_pool",
    "write_explanation",
    "ask_tutor",
    "propose_essay_grade",
    "propose_concept_map",
    "generate_flashcards",
]