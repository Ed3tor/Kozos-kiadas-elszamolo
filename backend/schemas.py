"""Pydantic-modellek a kérés- és választörzsekhez."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.rules import SplitMode

CATEGORIES = ("étel", "lakhatás", "rezsi", "közlekedés", "szórakozás", "egyéb")


class MemberCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("A név nem lehet üres.")
        return value


class MemberOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str


class GroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    members: list[str] = Field(default_factory=list, description="Kezdő tagok nevei")


class GroupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    created_at: datetime
    members: list[MemberOut]


class ParticipantIn(BaseModel):
    member_id: int
    value: int | None = Field(
        default=None,
        description="SHARES módban súly, EXACT módban forintösszeg, EQUAL módban üres.",
    )


class ExpenseCreate(BaseModel):
    payer_id: int
    description: str = Field(min_length=1, max_length=200)
    category: str = "egyéb"
    amount_huf: int = Field(gt=0, le=100_000_000)
    split_mode: SplitMode = SplitMode.EQUAL
    participants: list[ParticipantIn] = Field(min_length=1)
    spent_on: date | None = None
    client_request_id: str | None = Field(
        default=None, max_length=64,
        description="Ismételt beküldés kiszűrésére (ugyanaz az azonosító → ugyanaz a kiadás).",
    )

    @field_validator("category")
    @classmethod
    def known_category(cls, value: str) -> str:
        if value not in CATEGORIES:
            raise ValueError(f"Ismeretlen kategória. Lehetséges: {', '.join(CATEGORIES)}")
        return value


class ShareOut(BaseModel):
    member_id: int
    member_name: str
    weight: int | None
    amount_huf: int


class ExpenseOut(BaseModel):
    id: int
    group_id: int
    payer_id: int
    payer_name: str
    description: str
    category: str
    amount_huf: int
    split_mode: SplitMode
    spent_on: date
    created_at: datetime
    shares: list[ShareOut]


class BalanceOut(BaseModel):
    member_id: int
    name: str
    paid_huf: int
    owed_huf: int
    balance_huf: int


class TransferOut(BaseModel):
    from_member_id: int
    from_name: str
    to_member_id: int
    to_name: str
    amount_huf: int


class CategoryStat(BaseModel):
    category: str
    total_huf: int
    count: int


class StatsOut(BaseModel):
    total_huf: int
    expense_count: int
    by_category: list[CategoryStat]
