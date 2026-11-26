"""装配质量闸专用接口：校验执行（含断线模拟）、回执核对/确认、装载窗口放行资格。

通用资源路由 /api/quality_gate 仍负责列表与登记；本路由承载有状态的校验链路，
路由层不做业务判断，只把传输层故障翻译成值班员可区分的 HTTP 语义：
- 送达前断开 -> 503（服务端未写入，可安全重发）
- 接受后断开 -> 502（服务端已写入，须走回执核对，不能重试成第二笔）
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.errors import ReplyLostError
from app.schemas import (
    ActionResult, GateCheckPayload, GateRecovery, ReleaseReadiness,
)
from app.services.load_window import LoadWindowService
from app.services.quality_gate import QualityGateService

router = APIRouter(prefix="/api/quality-gate", tags=["装配质量闸"])

_gate_service = QualityGateService()
_window_service = LoadWindowService()


@router.post("/{entry_id}/check", response_model=ActionResult)
def run_gate_check(entry_id: int, payload: GateCheckPayload) -> ActionResult:
    try:
        entry, receipt = _gate_service.run_check(
            entry_id,
            payload.measured,
            break_before_delivery=payload.break_before_delivery,
            break_after_accept=payload.break_after_accept,
        )
    except ReplyLostError as exc:
        if exc.written:
            # 接受后断开：结论已写妥，提示前端走回执核对，禁止重复执行
            raise HTTPException(
                status_code=502,
                detail={
                    "code": "REPLY_LOST_AFTER_ACCEPT",
                    "message": str(exc),
                    "written": True,
                    "receipt": exc.receipt,
                },
            ) from exc
        # 送达前断开：零写入，可安全重发
        raise HTTPException(
            status_code=503,
            detail={"code": "REPLY_LOST_BEFORE_DELIVERY", "message": str(exc), "written": False},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ActionResult(ok=True, message="校验已执行，等待回执确认", entry=entry, receipt=receipt)


@router.get("/{entry_id}/recovery", response_model=GateRecovery)
def recover_gate_check(entry_id: int) -> GateRecovery:
    try:
        result = _gate_service.recover_check(entry_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return GateRecovery(
        gate_id=str(result["闸口编号"]),
        receipt_phase=result["receipt_phase"],
        executed=result["executed"],
        outcome=result["outcome"],
        message=result["message"],
        receipt=result["receipt"],
        entry=result["entry"],
    )


@router.post("/{entry_id}/confirm", response_model=ActionResult)
def confirm_gate_receipt(entry_id: int) -> ActionResult:
    try:
        entry, receipt = _gate_service.confirm_receipt(entry_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ActionResult(ok=True, message=f"回执 {receipt['回执编号']} 已确认", entry=entry, receipt=receipt)


@router.get("/todos")
def gate_todos(fact_table: str | None = None) -> dict[str, object]:
    """同步到装载窗口待办：未形成有效结论的质量闸。"""
    return {"items": _gate_service.pending_gate_todos(fact_table)}


@router.get("/load-windows/{entry_id}/readiness", response_model=ReleaseReadiness)
def window_release_readiness(entry_id: int) -> ReleaseReadiness:
    """装载入口核对实际是否可放行。"""
    try:
        result = _window_service.release_readiness(entry_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ReleaseReadiness(
        window_id=str(result["窗口编号"]),
        fact_table=result["所属事实表"],
        eligible=result["eligible"],
        reason=result["reason"],
        pending_todos=result["pending_todos"],
        window_status=result["window_status"],
    )
