"""The shapes everything else passes around."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class PallasError(Exception):
    """An error a caller can act on. `code` is one of TOOLS 1's errors."""

    def __init__(self, code: str, message: str, field: str | None = None):
        super().__init__(message)
        self.code, self.message, self.field = code, message, field


class Principal(BaseModel):
    """Who is calling: a person, or an agent acting for one."""

    id: str
    human: bool = False
    job_id: str | None = None
    # The agent acting, where one is: the client its token was issued to, or
    # the token's `act` subject (STACK 16). Recorded on each ledger entry.
    agent: str | None = None


class Op(BaseModel):
    """One change to a versioned record. `put` says what holds from `start`
    (until `end`, or for good); `end` says the thing stops applying at `start`.
    A `start` left out means the moment the entry is recorded."""

    op: Literal["put", "end"]
    kind: str
    id: str
    data: dict[str, Any] | None = None
    start: datetime | None = None
    end: datetime | None = None


class Entry(BaseModel):
    """One ledger entry. The record ops it carries are what `rebuild` replays."""

    seq: int = 0
    id: str
    type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    ops: list[Op] = Field(default_factory=list)
    principal: str
    rationale: str
    idempotency_key: str | None = None
    recorded_at: datetime
    job_id: str | None = None
    agent: str | None = None


class Version(BaseModel):
    """One row of the record table."""

    kind: str
    id: str
    data: dict[str, Any]
    effective_from: datetime
    effective_to: datetime | None
    recorded_from: datetime
    recorded_to: datetime | None
    seq: int
    closed_seq: int | None
