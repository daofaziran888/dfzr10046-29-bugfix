"""装配质量闸领域服务：阈值校验、断线回执恢复与阻断放行决策。

请求回包断开的处理约定（与装载窗口共用同一套语义）：
- 送达前断开（before_delivery）：服务端不产生任何写入，客户端可安全重发原请求；
- 接受后断开（after_accept）：校验结论已写入并登记回执，但客户端没收到回包，
  只能走 recover_check 核对回执，禁止凭本地未确认状态当作"通过"；
- 回执只有在客户端确认收到（confirmed）后才同步为装载窗口可消费的"有效结论"；
- 已确认的放行/阻断为终态，任何迟到的旧回执都不能重新打开已经关闭的操作。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.errors import ReplyLostError
from app.services.base import BaseModuleService
from app.store import store

# 回执阶段：送达前断开 / 已接受待确认 / 客户端已确认
PHASE_BEFORE_DELIVERY = "before_delivery"
PHASE_ACCEPTED = "accepted"
PHASE_CONFIRMED = "confirmed"

# 校验结论
OUTCOME_PASSED = "已放行"
OUTCOME_BLOCKED = "已阻断"
OUTCOME_UNKNOWN = "结论未明"

FINAL_STATUSES = (OUTCOME_PASSED, OUTCOME_BLOCKED)


class QualityGateService(BaseModuleService):
    MODULE = "quality_gate"
    ENTITY = "质量闸条目"
    LIST_FIELDS = ["闸口编号", "所属事实表", "校验项", "阈值声明", "实测读数", "通过判定", "阻断范围", "最近执行"]
    REQUIRED_FIELDS = ["闸口编号", "所属事实表", "校验项"]
    # “待确认”是接受后断线、回执尚未被客户端确认时的中间态
    STATUS_ORDER = ["待执行", "执行中", "待确认", "已放行", "已阻断"]
    ACTION_RULES = {"执行校验": "执行中", "放行批次": "已放行", "阻断批次": "已阻断"}
    NEGATIVE_ACTIONS = []

    # ------------------------------------------------------------------ #
    # 兼容历史校验回执：种子/历史数据没有回执台账，重开质量闸时按当前终态补登
    # ------------------------------------------------------------------ #
    def _ensure_legacy_receipt(self, entry: dict[str, Any]) -> None:
        status = entry.get("status")
        if status not in FINAL_STATUSES:
            return
        if entry.get("receipt_phase") == PHASE_CONFIRMED:
            return
        entry["receipt_phase"] = PHASE_CONFIRMED
        entry["receipt_outcome"] = status
        entry["receipt_confirmed"] = True
        if not entry.get("回执编号"):
            entry["回执编号"] = f"RCV-{entry['闸口编号']}-legacy"
        if not entry.get("回执时间"):
            entry["回执时间"] = str(entry.get("最近执行") or "")
        entry["pending"] = False

    def _gate_receipts(self) -> list[dict[str, Any]]:
        return store.rows("quality_receipt")

    def _find_receipt(self, gate_id: str, check_seq: int) -> dict[str, Any] | None:
        for receipt in self._gate_receipts():
            if receipt.get("闸口编号") == gate_id and int(receipt.get("check_seq", 0)) == check_seq:
                return receipt
        return None

    def _next_check_seq(self, gate_id: str) -> int:
        seqs = [
            int(r.get("check_seq", 0))
            for r in self._gate_receipts()
            if r.get("闸口编号") == gate_id
        ]
        return max(seqs, default=0) + 1

    @staticmethod
    def _now() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # ------------------------------------------------------------------ #
    # 执行校验：支持模拟“送达前断开 / 接受后断开”
    # ------------------------------------------------------------------ #
    def run_check(
        self,
        entry_id: int,
        measured: float | None,
        *,
        break_before_delivery: bool = False,
        break_after_accept: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """执行一次质量闸校验。

        返回 (质量闸条目, 回执)。断线时抛 ReplyLostError：
        送达前断开不带任何写入；接受后断开已完成写入并带回执。
        """
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            raise ValueError(f"{self.ENTITY} {entry_id} 不存在或已归档")

        # 终态闭环：已确认的结论不再接受新的执行动作，旧结果不得重开已关闭操作
        self._ensure_legacy_receipt(entry)
        if entry.get("receipt_phase") == PHASE_CONFIRMED and entry.get("status") in FINAL_STATUSES:
            raise ValueError(
                f"质量闸 {entry['闸口编号']} 结论为{entry['status']}且回执已确认，操作已关闭，不能重复执行"
            )

        gate_id = str(entry["闸口编号"])

        # 已有“已接受待确认”回执（上次接受后断线）：幂等返回该回执，不重复执行、不产生第二份回执
        existing = None
        for receipt in self._gate_receipts():
            if (
                receipt.get("闸口编号") == gate_id
                and receipt.get("phase") == PHASE_ACCEPTED
            ):
                existing = receipt
                break
        if existing is not None:
            self._apply_receipt_to_entry(entry, existing)
            return entry, existing

        # 场景一：送达前断开——服务端零写入
        if break_before_delivery:
            raise ReplyLostError(
                f"质量闸 {gate_id} 校验请求在送达前断开，服务端未执行，请确认后重新发起",
                written=False,
            )

        if measured is None:
            raise ValueError("缺少实测读数，无法执行校验")

        threshold = float(entry.get("阈值声明") or 0)
        passed = float(measured) >= threshold
        outcome = OUTCOME_PASSED if passed else OUTCOME_BLOCKED
        check_seq = self._next_check_seq(gate_id)
        receipt_no = f"RCV-{gate_id}-{check_seq}"

        entry["阈值声明"] = str(threshold)
        entry["实测读数"] = str(measured)
        entry["通过判定"] = "是" if passed else "否"
        entry["阻断范围"] = "" if passed else str(entry.get("阻断范围") or "批次级")
        entry["最近执行"] = self._now()
        # 接受后、客户端确认前：页面显示“待确认（结论未明）”，不能当成通过
        entry["status"] = "待确认"
        entry["receipt_phase"] = PHASE_ACCEPTED
        entry["receipt_outcome"] = outcome
        entry["receipt_confirmed"] = False
        entry["回执编号"] = receipt_no
        entry["回执时间"] = entry["最近执行"]
        entry["pending"] = True
        entry["abnormal"] = False

        receipt = {
            "id": max((int(r.get("id", 0)) for r in self._gate_receipts()), default=0) + 1,
            "status": "待确认",
            "回执编号": receipt_no,
            "check_seq": check_seq,
            "闸口编号": gate_id,
            "所属事实表": entry.get("所属事实表", ""),
            "校验项": entry.get("校验项", ""),
            "阈值声明": str(threshold),
            "实测读数": str(measured),
            "outcome": outcome,
            "通过判定": "是" if passed else "否",
            "阻断范围": entry["阻断范围"],
            "phase": PHASE_ACCEPTED,
            "confirmed": False,
            "创建时间": entry["最近执行"],
            "确认时间": "",
        }
        self._gate_receipts().append(receipt)

        # 场景二：接受后断开——写入完成，但回包丢失
        if break_after_accept:
            raise ReplyLostError(
                f"质量闸 {gate_id} 校验已写入（回执 {receipt_no}），但回包断开，请核对回执",
                written=True,
                receipt=dict(receipt),
            )

        return entry, receipt

    # ------------------------------------------------------------------ #
    # 断线恢复：核对回执，让值班员分清“未执行”与“已执行”
    # ------------------------------------------------------------------ #
    def recover_check(self, entry_id: int) -> dict[str, Any]:
        """按质量闸条目核对最近一次校验的回执状态。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            raise ValueError(f"{self.ENTITY} {entry_id} 不存在或已归档")
        self._ensure_legacy_receipt(entry)

        gate_id = str(entry["闸口编号"])
        receipts = [r for r in self._gate_receipts() if r.get("闸口编号") == gate_id]

        # 兼容历史校验回执：条目已按终态补登为已确认，即使回执台账没有行也能找回
        if not receipts and entry.get("receipt_phase") == PHASE_CONFIRMED:
            return {
                "闸口编号": gate_id,
                "receipt_phase": PHASE_CONFIRMED,
                "executed": True,
                "outcome": entry.get("receipt_outcome") or entry.get("status", ""),
                "message": f"历史校验回执：质量闸 {gate_id} 已{entry.get('status')}，结论持续有效",
                "receipt": None,
                "entry": entry,
            }

        if not receipts:
            # 没有任何回执：上次请求未送达、服务端未执行，可安全重发
            entry["status"] = "待执行"
            entry["pending"] = True
            return {
                "闸口编号": gate_id,
                "receipt_phase": PHASE_BEFORE_DELIVERY,
                "executed": False,
                "outcome": OUTCOME_UNKNOWN,
                "message": "未找到校验回执：请求未送达或未执行，可安全重新发起校验",
                "receipt": None,
                "entry": entry,
            }

        latest = max(receipts, key=lambda r: int(r.get("check_seq", 0)))
        self._apply_receipt_to_entry(entry, latest)
        if latest["phase"] == PHASE_CONFIRMED:
            message = f"回执 {latest['回执编号']} 已确认，结论为{latest['outcome']}"
        else:
            message = (
                f"校验已执行但回包丢失：回执 {latest['回执编号']} 已接受、结论{latest['outcome']}，"
                "请确认回执后再继续，当前不能按通过处理"
            )
        return {
            "闸口编号": gate_id,
            "receipt_phase": latest["phase"],
            "executed": True,
            "outcome": latest["outcome"],
            "message": message,
            "receipt": dict(latest),
            "entry": entry,
        }

    def confirm_receipt(self, entry_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
        """值班员核对后确认回执：accepted -> confirmed，结论才成为可消费的有效结论。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            raise ValueError(f"{self.ENTITY} {entry_id} 不存在或已归档")
        self._ensure_legacy_receipt(entry)

        gate_id = str(entry["闸口编号"])
        receipts = [r for r in self._gate_receipts() if r.get("闸口编号") == gate_id]
        if not receipts:
            raise ValueError(f"质量闸 {gate_id} 没有可确认的校验回执")
        latest = max(receipts, key=lambda r: int(r.get("check_seq", 0)))
        if latest["phase"] == PHASE_CONFIRMED:
            self._apply_receipt_to_entry(entry, latest)
            return entry, latest

        latest["phase"] = PHASE_CONFIRMED
        latest["confirmed"] = True
        latest["status"] = "已确认"
        latest["确认时间"] = self._now()
        self._apply_receipt_to_entry(entry, latest)
        return entry, latest

    def _apply_receipt_to_entry(self, entry: dict[str, Any], receipt: dict[str, Any]) -> None:
        """把回执阶段同步到质量闸条目；终态一旦确认即关闭，迟到旧回执无法回退。"""
        # 已确认终态优先，迟到的旧回执不得重新打开已关闭操作
        if entry.get("receipt_phase") == PHASE_CONFIRMED and entry.get("status") in FINAL_STATUSES:
            if receipt.get("phase") != PHASE_CONFIRMED:
                return
        entry["实测读数"] = receipt.get("实测读数", entry.get("实测读数", ""))
        entry["通过判定"] = receipt.get("通过判定", entry.get("通过判定", ""))
        entry["阻断范围"] = receipt.get("阻断范围", entry.get("阻断范围", ""))
        entry["回执编号"] = receipt["回执编号"]
        entry["回执时间"] = receipt.get("确认时间") or receipt.get("创建时间", "")
        entry["receipt_phase"] = receipt["phase"]
        entry["receipt_outcome"] = receipt["outcome"]
        entry["receipt_confirmed"] = receipt["phase"] == PHASE_CONFIRMED
        if receipt["phase"] == PHASE_CONFIRMED:
            entry["status"] = receipt["outcome"]
            entry["pending"] = False
            entry["abnormal"] = receipt["outcome"] == OUTCOME_BLOCKED
        else:
            entry["status"] = "待确认"
            entry["pending"] = True
            entry["abnormal"] = False

    # ------------------------------------------------------------------ #
    # 供装载窗口核对：放行资格与待办
    # ------------------------------------------------------------------ #
    def check_fact_readiness(self, fact_table: str) -> tuple[bool, str]:
        """事实表是否可放行：存在已确认阻断则不可放行；结论未明不等于通过。"""
        rows = store.rows(self.MODULE)
        for r in rows:
            if r.get("所属事实表") != fact_table:
                continue
            self._ensure_legacy_receipt(r)
            if r.get("status") == OUTCOME_BLOCKED and r.get("receipt_phase") == PHASE_CONFIRMED:
                return False, f"事实表 {fact_table} 存在已确认阻断的质量闸 {r['闸口编号']}"
            if r.get("receipt_phase") != PHASE_CONFIRMED:
                return False, (
                    f"事实表 {fact_table} 的质量闸 {r['闸口编号']} 校验结论未明（回执未确认），"
                    "暂不具备放行资格"
                )
        return True, f"事实表 {fact_table} 质量闸全部确认放行"

    def pending_gate_todos(self, fact_table: str | None = None) -> list[dict[str, Any]]:
        """同步到装载窗口待办：所有未形成有效结论（待执行/执行中/待确认）的质量闸。"""
        todos: list[dict[str, Any]] = []
        for r in store.rows(self.MODULE):
            if fact_table is not None and r.get("所属事实表") != fact_table:
                continue
            self._ensure_legacy_receipt(r)
            if r.get("receipt_phase") != PHASE_CONFIRMED:
                todos.append({
                    "id": r.get("id"),
                    "闸口编号": r.get("闸口编号"),
                    "所属事实表": r.get("所属事实表"),
                    "校验项": r.get("校验项"),
                    "status": r.get("status"),
                    "receipt_phase": r.get("receipt_phase", PHASE_BEFORE_DELIVERY),
                    "待办说明": self._todo_text(r),
                })
        return todos

    @staticmethod
    def _todo_text(row: dict[str, Any]) -> str:
        phase = row.get("receipt_phase")
        if phase == PHASE_ACCEPTED:
            return "校验已执行、回包丢失，待核对确认回执"
        if row.get("status") == "执行中":
            return "校验执行中，等待结论"
        return "校验尚未执行，待发起校验"

    # ------------------------------------------------------------------ #
    # 通用动作接口收口：放行/阻断必须基于已确认回执，且终态不可重开
    # ------------------------------------------------------------------ #
    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        self._ensure_legacy_receipt(entry)

        if action == "执行校验":
            return None, "执行校验请使用质量闸校验接口（含实测读数与断线恢复）"

        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if entry.get("status") in FINAL_STATUSES and entry.get("receipt_phase") == PHASE_CONFIRMED:
            return None, (
                f"质量闸 {entry['闸口编号']} 结论为{entry['status']}且回执已确认，操作已关闭，"
                "旧结果不能重新打开该操作"
            )
        if action in ("放行批次", "阻断批次") and entry.get("receipt_phase") != PHASE_CONFIRMED:
            return None, f"质量闸 {entry['闸口编号']} 回执尚未确认，不能凭未确认状态{action}"

        entry["status"] = target
        entry["pending"] = False
        entry["abnormal"] = action == "阻断批次"
        return entry, f"{self.ENTITY}已{action}"

    # 保留原领域方法签名，供既有管线/测试调用
    def evaluate_gate(
        self, gate_id: str, fact_table: str, check_item: str,
        threshold: float, measured: float, block_scope: str,
    ) -> tuple[bool, str, dict[str, Any]]:
        """执行质量闸校验并直接登记为已确认结论（无断线场景的便捷入口）。"""
        rows = store.rows(self.MODULE)
        passed = measured >= threshold
        status = OUTCOME_PASSED if passed else OUTCOME_BLOCKED
        check_seq = self._next_check_seq(gate_id)
        receipt_no = f"RCV-{gate_id}-{check_seq}"
        now = self._now()
        entry = {
            "闸口编号": gate_id, "所属事实表": fact_table,
            "校验项": check_item, "阈值声明": str(threshold),
            "实测读数": str(measured), "通过判定": "是" if passed else "否",
            "阻断范围": block_scope if not passed else "",
            "最近执行": now,
            "status": status, "pending": False,
            "abnormal": not passed,
            "receipt_phase": PHASE_CONFIRMED, "receipt_confirmed": True,
            "receipt_outcome": status,
            "回执编号": receipt_no, "回执时间": now,
        }
        entry["id"] = max((int(r.get("id", 0)) for r in rows), default=0) + 1
        rows.append(entry)
        self._gate_receipts().append({
            "id": max((int(r.get("id", 0)) for r in self._gate_receipts()), default=0) + 1,
            "status": "已确认",
            "回执编号": receipt_no, "check_seq": check_seq,
            "闸口编号": gate_id, "所属事实表": fact_table, "校验项": check_item,
            "阈值声明": str(threshold), "实测读数": str(measured),
            "outcome": status, "通过判定": "是" if passed else "否",
            "阻断范围": entry["阻断范围"],
            "phase": PHASE_CONFIRMED, "confirmed": True,
            "创建时间": now, "确认时间": now,
        })

        if passed:
            return True, f"质量闸 {gate_id} 放行：{check_item}={measured} >= 阈值{threshold}", entry
        return False, (
            f"质量闸 {gate_id} 阻断：{check_item}={measured} < 阈值{threshold}，阻断范围 {block_scope}"
        ), entry
