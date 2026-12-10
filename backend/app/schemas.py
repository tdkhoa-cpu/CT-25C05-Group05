"""Pydantic request and response schemas for the Marginalia API."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _validate_email_format(value: str) -> str:
    cleaned = value.strip().lower()
    if not cleaned or len(cleaned) > 254 or not _EMAIL_RE.match(cleaned):
        raise ValueError("Please provide a valid email address.")
    return cleaned


def _normalize_role(value: object) -> object:
    if isinstance(value, str):
        return value.strip().lower()
    return value


class SignupRequest(BaseModel):
    """Account registration payload. Instructor signup requires an access code."""

    email: str = Field(..., min_length=5, max_length=254)
    password: str = Field(..., min_length=8, max_length=128)
    name: str = Field(..., min_length=1, max_length=120)
    role: Literal["student", "instructor"] = "student"
    access_code: str | None = Field(default=None, max_length=128)

    @field_validator("email")
    @classmethod
    def check_email(cls, value: str) -> str:
        return _validate_email_format(value)

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Name must not be empty.")
        return cleaned

    @field_validator("role", mode="before")
    @classmethod
    def check_role(cls, value: object) -> object:
        return _normalize_role(value)


class LoginRequest(BaseModel):
    """Email + password + chosen role login payload."""

    email: str = Field(..., min_length=1, max_length=254)
    password: str = Field(..., min_length=1, max_length=128)
    role: Literal["student", "instructor"] = "student"

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("role", mode="before")
    @classmethod
    def check_role(cls, value: object) -> object:
        return _normalize_role(value)


class UserPublic(BaseModel):
    """Public user profile returned to the frontend and Member 2 math consumers."""

    id: int
    student_id: int | None
    email: str
    name: str
    role: Literal["student", "instructor"]


class LoginResponse(BaseModel):
    """Response returned on successful authentication."""

    session_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_at: str
    user: UserPublic


class DetailResponse(BaseModel):
    """Simple status/detail response."""

    detail: str


class ParametersResponse(BaseModel):
    """Current adaptive model parameters."""

    k_factor: float
    half_life_days: float
    tau: float
    tau_slip: float
    tau_gap: float
    gamma: float
    updated_by: int | None
    updated_at: str


class ParametersUpdateRequest(BaseModel):
    """Full parameter replacement payload (instructor only)."""

    k_factor: float = Field(..., gt=0, le=200)
    half_life_days: float = Field(..., gt=0, le=365)
    tau: float = Field(..., ge=0, le=365)
    tau_slip: float = Field(..., ge=0.0, le=1.0)
    tau_gap: float = Field(..., ge=0.0, le=1.0)
    gamma: float = Field(..., ge=0.0, le=10.0)


class ParametersPatchRequest(BaseModel):
    """Partial parameter update payload (instructor only)."""

    k_factor: float | None = Field(default=None, gt=0, le=200)
    half_life_days: float | None = Field(default=None, gt=0, le=365)
    tau: float | None = Field(default=None, ge=0, le=365)
    tau_slip: float | None = Field(default=None, ge=0.0, le=1.0)
    tau_gap: float | None = Field(default=None, ge=0.0, le=1.0)
    gamma: float | None = Field(default=None, ge=0.0, le=10.0)


class ConceptMasteryItem(BaseModel):
    concept_id: str
    course_code: str
    label: str
    p_learn: float
    mastery_label: Literal["Mastered", "Developing", "Needs Review"] = "Needs Review"
    complete_days: int = 0
    days_required: int = 4
    updated_at: str


class StudentMasteryResponse(BaseModel):
    student_id: int
    mastery: list[ConceptMasteryItem]


class StudentEloResponse(BaseModel):
    student_id: int
    elo: float
    updated_at: str


class MatchRecord(BaseModel):
    id: int
    opponent_label: str
    student_score: int
    opponent_score: int
    elo_before: float
    elo_after: float
    outcome: Literal["win", "draw", "loss"]
    played_at: str


class StudentMatchesResponse(BaseModel):
    student_id: int
    matches: list[MatchRecord]


class ClassTestScoreRecord(BaseModel):
    id: int
    test_name: str
    total_score: float
    breakdown_json: str
    submitted_at: str


class StudentTestScoresResponse(BaseModel):
    student_id: int
    test_scores: list[ClassTestScoreRecord]


class CourseItem(BaseModel):
    code: str
    title: str


class ConceptItem(BaseModel):
    id: str
    course_code: str
    label: str
    description: str
    slides: str


class TutorAskRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=1000)
    course_code: str = Field(default="CSC10007", min_length=1, max_length=32)


class TutorAskResponse(BaseModel):
    greeting: str
    reply: str


class PoolDrawRequest(BaseModel):
    """Request to draw up to 10 unseen verified questions from a daily pool."""

    course: str = Field(default="CSC10007", min_length=1, max_length=32)
    concept: str = Field(default="ALL_COURSE", min_length=1, max_length=120)
    pool_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    pool_id: str | None = Field(default=None, min_length=1, max_length=120)
    count: int = Field(default=10, ge=1, le=50)


class PoolQuestionChoice(BaseModel):
    id: str
    text: str


class PoolQuestionItem(BaseModel):
    """Public question payload without answer keys, accepted answers, or rubrics."""

    item_id: int
    question_type: Literal["mcq", "fill_blank", "short_essay"]
    concept_id: str
    concept: str
    difficulty: Literal["easy", "medium", "hard"]
    title: str
    choices: list[PoolQuestionChoice] | None = None
    time_limit_s: int
    citation: str


class PoolDrawResponse(BaseModel):
    pool_id: str
    draw_id: int
    course_code: str
    concept_id: str
    pool_date: str
    draw: list[int]
    items: list[PoolQuestionItem]
    remaining_unseen: int


class PoolSummaryItem(BaseModel):
    pool_id: str
    course_code: str
    concept_id: str
    pool_date: str
    target_size: int
    status: str
    total_questions: int
    seen_count: int
    remaining_unseen: int


class PoolDrawHistoryItem(BaseModel):
    draw_id: int
    pool_id: str
    course_code: str
    concept_id: str
    pool_date: str
    draw: list[int]
    drawn_at: str
