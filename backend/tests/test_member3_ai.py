import json
from unittest.mock import Mock

import pytest

from ai_agent.modules import concept_map_proposer, essay_grader, flashcard_writer, quiz_maker


@pytest.fixture
def course_slide():
    return {
        "slide_id": "42", "page": 3, "file_hash": "a" * 64,
        "text": "Paging divides virtual memory into fixed-size pages.",
        "scope": "course_shared", "owner_id": None,
    }


@pytest.mark.parametrize("question_type", ["mcq", "fill_blank", "short_essay"])
def test_question_type_validates_and_retries_bad_source(monkeypatch, course_slide, question_type):
    data = {
        "question_type": question_type, "difficulty": "medium",
        "question": "Virtual memory is divided into ____.",
        "correct_answer": "A" if question_type == "mcq" else "pages",
        "options": {k: f"Option {k}" for k in "ABCD"} if question_type == "mcq" else None,
        "accepted_answers": ["pages"] if question_type == "fill_blank" else None,
        "rubric": {"criteria": ["Define a page", "Describe fixed size"]} if question_type == "short_essay" else None,
        "explanation": "See the paging definition (p. 3).", "slide_id": "42", "page": 3,
    }
    model = Mock(side_effect=[json.dumps({**data, "slide_id": "foreign-course"}), json.dumps(data)])
    monkeypatch.setattr(quiz_maker, "generate_llm_response", model)
    result = quiz_maker.generate_quiz([course_slide], db_records=[course_slide], question_type=question_type)
    assert result["slide_id"] == "42"
    assert result["question_type"] == question_type
    assert model.call_count == 2

    model.side_effect = None
    model.return_value = json.dumps(data)
    with pytest.raises(RuntimeError, match="valid quiz JSON"):
        quiz_maker.generate_quiz(
            [course_slide], db_records=[{**course_slide, "file_hash": "b" * 64}], question_type=question_type,
        )


def test_pool_refills_short_batch_using_shared_sources(monkeypatch, course_slide):
    calls = []

    def generate(**kwargs):
        calls.append(kwargs["slides"])
        if len(calls) == 1:
            raise RuntimeError("Rejected bad question")
        return {"question": f"Question {len(calls)}", "question_type": kwargs["question_type"],
                "difficulty": kwargs["difficulty"]}

    monkeypatch.setattr(quiz_maker, "generate_quiz", generate)
    private = {**course_slide, "slide_id": "43", "scope": "student_private", "owner_id": 5}
    result = quiz_maker.generate_question_pool(
        [course_slide, private], target_size=2, min_acceptable=2, max_attempts=3,
    )
    assert result["status"] == "READY"
    assert result["refill_attempts"] == 1
    assert result["generated_count"] == 2
    assert all(slides == [course_slide] for slides in calls)


def test_essay_clamps_score_and_rejects_unverified_comment(monkeypatch, course_slide):
    monkeypatch.setattr(essay_grader, "check_safety", lambda _: {"status": "ALLOWED"})
    model = Mock(side_effect=["invalid", json.dumps({"score": 1.2, "comment": "Matches the slide (p. 3)."})])
    monkeypatch.setattr(essay_grader, "generate_llm_response", model)
    args = ("Explain paging.", "It uses pages.", {"criteria": ["Defines pages", "Explains use"]})
    verified = essay_grader.propose_essay_grade(*args, slides=[course_slide], db_records=[course_slide])
    assert verified["score"] == 1.0 and verified["citation_verified"]
    model.side_effect = None
    model.return_value = json.dumps({"score": 0.9, "comment": "Wrong source (p. 37)."})
    refused = essay_grader.propose_essay_grade(*args, slides=[course_slide], db_records=[course_slide])
    assert refused["needs_instructor_review"] and not refused["citation_verified"]


def test_map_excludes_private_slides_and_rejects_cycles(monkeypatch, course_slide):
    private = {**course_slide, "slide_id": "43", "text": "PrivateMaterial", "scope": "student_private", "owner_id": 5}
    nodes = [
        {"id": name, "label": name, "description": "Definition", "page_range": [3, 3], "slide_ids": ["42"]}
        for name in ("memory", "paging")
    ]
    edge = {"prereq_id": "memory", "concept_id": "paging"}
    cyclic = {"concepts": nodes, "edges": [edge, {"prereq_id": "paging", "concept_id": "memory"}]}
    model = Mock(side_effect=[json.dumps(cyclic), json.dumps({"concepts": nodes, "edges": [edge]})])
    monkeypatch.setattr(concept_map_proposer, "generate_llm_response", model)
    result = concept_map_proposer.propose_concept_map([course_slide, private], db_records=[course_slide, private])
    assert result["edges"] == [edge]
    assert model.call_count == 2
    assert all("PrivateMaterial" not in call.kwargs["user_prompt"] for call in model.call_args_list)


def test_flashcards_keep_private_ownership_and_drop_wrong_ids(monkeypatch, course_slide):
    own = {**course_slide, "slide_id": "43", "scope": "student_private", "owner_id": 5}
    other = {**own, "slide_id": "44", "owner_id": 6, "text": "OtherPrivateMaterial"}
    data = {"cards": [
        {"front": sid, "back": "Source (p. 3).", "slide_id": sid, "page": 3, "scope": "course"}
        for sid in ("42", "43", "44", "foreign-course")
    ]}
    model = Mock(side_effect=["invalid", json.dumps(data)])
    monkeypatch.setattr(flashcard_writer, "generate_llm_response", model)
    slides = [course_slide, own, other]
    cards = flashcard_writer.generate_flashcards(slides, student_id=5, db_records=slides)
    assert {c["slide_id"]: (c["scope"], c["owner_id"]) for c in cards} == {
        "42": ("course", None), "43": ("private", 5),
    }
    assert all("OtherPrivateMaterial" not in call.kwargs["user_prompt"] for call in model.call_args_list)
