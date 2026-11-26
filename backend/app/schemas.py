"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None
    receipt: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None


class GateCheckPayload(BaseModel):
    """质量闸校验请求：实测读数 + 断线场景模拟开关。"""
    measured: float | None = None
    break_before_delivery: bool = False
    break_after_accept: bool = False


class GateRecovery(BaseModel):
    """断线恢复结论：区分未执行与已执行，并携带回执阶段。"""
    gate_id: str
    receipt_phase: str
    executed: bool
    outcome: str
    message: str
    receipt: dict[str, Any] | None = None
    entry: dict[str, Any] | None = None


class ReleaseReadiness(BaseModel):
    """装载窗口放行资格核对结论。"""
    window_id: str
    fact_table: str
    eligible: bool
    reason: str
    pending_todos: list[dict[str, Any]] = Field(default_factory=list)
    window_status: str | None = None
