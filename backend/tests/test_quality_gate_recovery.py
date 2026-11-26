"""装配质量闸回包断开恢复与装载窗口联动测试。

覆盖需求：
- 同一条校验分别制造“送达前断开”和“接受后断开”，再由另一个窗口完成下一步；
- 恢复后同一条校验可做的动作、放行回执数量、装载窗口实际能继续的申请；
- 断线恢复不得把未确认本地状态当成通过，且兼容历史校验回执；
- 重开质量闸仍能找到这一笔；另一操作者已完成后续动作时，旧结果不得重开已关闭操作；
- 结论未明时装载员的确认不具备受理资格，只能暂存待校验结论。
"""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.errors import ReplyLostError
from app.main import app
from app.services.load_window import LoadWindowService
from app.services.quality_gate import (
    PHASE_ACCEPTED, PHASE_BEFORE_DELIVERY, PHASE_CONFIRMED,
    QualityGateService,
)
from app.store import store


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture()
def gate_and_window() -> dict[str, str]:
    """准备一条专属事实表的质量闸与装载窗口，避免与种子数据互相干扰。"""
    fact_table = _unique("断线事实表")
    gate_id = _unique("QG")
    window_id = _unique("LW")

    gate_rows = store.rows("quality_gate")
    gate = {
        "id": max((int(r.get("id", 0)) for r in gate_rows), default=0) + 1,
        "status": "待执行", "pending": True, "abnormal": False,
        "闸口编号": gate_id, "所属事实表": fact_table,
        "校验项": "外键命中率", "阈值声明": "0.80",
        "实测读数": "", "通过判定": "",
        "阻断范围": "批次级", "最近执行": "",
    }
    gate_rows.append(gate)

    window_rows = store.rows("load_window")
    window = {
        "id": max((int(r.get("id", 0)) for r in window_rows), default=0) + 1,
        "status": "待装载", "pending": True, "abnormal": False,
        "窗口编号": window_id, "所属事实表": fact_table,
        "窗口起点": "2026-11-26", "窗口终点": "2026-11-26",
        "预期行数": "1000", "实际行数": "980",
        "装载水位": "", "装载耗时": "",
    }
    window_rows.append(window)
    return {"fact_table": fact_table, "gate_id": gate_id, "window_id": window_id,
            "gate_db_id": str(gate["id"]), "window_db_id": str(window["id"])}


class TestBeforeDeliveryDisconnect:
    """场景一：送达前断开——服务端零写入，可安全重发。"""

    def test_no_write_and_recover_says_not_executed(self, gate_and_window):
        svc = QualityGateService()
        gate_db_id = int(gate_and_window["gate_db_id"])

        with pytest.raises(ReplyLostError) as exc:
            svc.run_check(gate_db_id, 0.95, break_before_delivery=True)
        assert exc.value.written is False

        # 没有任何回执落库，质量闸仍停在待执行
        receipts = [r for r in store.rows("quality_receipt")
                    if r["闸口编号"] == gate_and_window["gate_id"]]
        assert receipts == []
        entry = store.find("quality_gate", gate_db_id)
        assert entry["status"] == "待执行"

        recovery = svc.recover_check(gate_db_id)
        assert recovery["executed"] is False
        assert recovery["receipt_phase"] == PHASE_BEFORE_DELIVERY
        assert "未送达" in recovery["message"]

    def test_resend_after_before_delivery_succeeds_with_single_receipt(self, gate_and_window):
        svc = QualityGateService()
        gate_db_id = int(gate_and_window["gate_db_id"])

        with pytest.raises(ReplyLostError):
            svc.run_check(gate_db_id, 0.95, break_before_delivery=True)

        # 值班员按提示重发（不带断线开关），正常受理
        entry, receipt = svc.run_check(gate_db_id, 0.95)
        assert receipt["phase"] == PHASE_ACCEPTED
        assert entry["status"] == "待确认"

        receipts = [r for r in store.rows("quality_receipt")
                    if r["闸口编号"] == gate_and_window["gate_id"]]
        assert len(receipts) == 1

    def test_http_503_before_delivery(self, client, gate_and_window):
        resp = client.post(
            f"/api/quality-gate/{gate_and_window['gate_db_id']}/check",
            json={"measured": 0.95, "break_before_delivery": True},
        )
        assert resp.status_code == 503
        assert resp.json()["detail"]["written"] is False


class TestAfterAcceptDisconnect:
    """场景二：接受后断开——结论已写入，只能核对回执，禁止重试成第二笔。"""

    def test_written_once_and_recovery_finds_it(self, gate_and_window):
        svc = QualityGateService()
        gate_db_id = int(gate_and_window["gate_db_id"])

        with pytest.raises(ReplyLostError) as exc:
            svc.run_check(gate_db_id, 0.95, break_after_accept=True)
        assert exc.value.written is True
        assert exc.value.receipt is not None

        # 重开质量闸：这一笔仍能被找到，状态为待确认，不能当成通过
        entry = store.find("quality_gate", gate_db_id)
        assert entry["status"] == "待确认"
        assert entry["receipt_phase"] == PHASE_ACCEPTED

        recovery = svc.recover_check(gate_db_id)
        assert recovery["executed"] is True
        assert recovery["receipt_phase"] == PHASE_ACCEPTED
        assert recovery["outcome"] == "已放行"
        assert "不能按通过处理" in recovery["message"]

    def test_retry_is_idempotent_no_second_receipt(self, gate_and_window):
        """值班员误以为失败按原状态重复操作：幂等返回同一回执，放行回执不增加。"""
        svc = QualityGateService()
        gate_db_id = int(gate_and_window["gate_db_id"])

        with pytest.raises(ReplyLostError):
            svc.run_check(gate_db_id, 0.95, break_after_accept=True)

        # 再次“执行校验”应命中已接受回执，而不是再跑一次
        entry, receipt = svc.run_check(gate_db_id, 0.95)
        assert receipt["phase"] == PHASE_ACCEPTED
        receipts = [r for r in store.rows("quality_receipt")
                    if r["闸口编号"] == gate_and_window["gate_id"]]
        assert len(receipts) == 1
        assert entry["status"] == "待确认"

    def test_unconfirmed_state_is_not_release(self, gate_and_window):
        """未确认的本地/在途状态绝不能当成通过。"""
        svc = QualityGateService()
        lw = LoadWindowService()
        gate_db_id = int(gate_and_window["gate_db_id"])
        window_db_id = int(gate_and_window["window_db_id"])

        with pytest.raises(ReplyLostError):
            svc.run_check(gate_db_id, 0.95, break_after_accept=True)

        ready, reason = svc.check_fact_readiness(gate_and_window["fact_table"])
        assert ready is False
        assert "结论未明" in reason

        # 装载员此时确认：不具备受理资格，只能暂存待校验结论
        entry, message = lw.confirm_load(window_db_id)
        assert entry["status"] == "待校验结论"
        assert "不具备受理资格" in message
        assert entry["pending"] is True

    def test_confirm_receipt_then_window_can_continue(self, gate_and_window):
        """另一窗口（另一操作者）核对并确认回执后，装载窗口才能继续确认放行。"""
        svc = QualityGateService()
        lw = LoadWindowService()
        gate_db_id = int(gate_and_window["gate_db_id"])
        window_db_id = int(gate_and_window["window_db_id"])

        with pytest.raises(ReplyLostError):
            svc.run_check(gate_db_id, 0.95, break_after_accept=True)

        # 先在装载窗口暂存（结论未明）
        lw_entry, _ = lw.confirm_load(window_db_id)
        assert lw_entry["status"] == "待校验结论"

        # 另一操作者在质量闸侧核对并确认回执
        svc.recover_check(gate_db_id)
        gate_entry, receipt = svc.confirm_receipt(gate_db_id)
        assert gate_entry["status"] == "已放行"
        assert receipt["phase"] == PHASE_CONFIRMED
        assert len([r for r in store.rows("quality_receipt")
                    if r["闸口编号"] == gate_and_window["gate_id"]]) == 1

        # 放行资格成立，装载窗口据此继续确认
        ready, reason = svc.check_fact_readiness(gate_and_window["fact_table"])
        assert ready is True
        readiness = lw.release_readiness(window_db_id)
        assert readiness["eligible"] is True
        assert readiness["pending_todos"] == []

        lw_entry, message = lw.confirm_load(window_db_id)
        assert lw_entry["status"] == "已装载"
        assert "放行" in message

    def test_http_502_after_accept_and_full_recovery_flow(self, client, gate_and_window):
        gate_db_id = gate_and_window["gate_db_id"]
        window_db_id = gate_and_window["window_db_id"]

        resp = client.post(
            f"/api/quality-gate/{gate_db_id}/check",
            json={"measured": 0.95, "break_after_accept": True},
        )
        assert resp.status_code == 502
        detail = resp.json()["detail"]
        assert detail["written"] is True
        assert detail["receipt"]["回执编号"]

        # 恢复核对
        rec = client.get(f"/api/quality-gate/{gate_db_id}/recovery")
        assert rec.status_code == 200
        body = rec.json()
        assert body["executed"] is True
        assert body["receipt_phase"] == PHASE_ACCEPTED

        # 结论未明：装载窗口不具备受理资格
        readiness = client.get(f"/api/quality-gate/load-windows/{window_db_id}/readiness")
        assert readiness.json()["eligible"] is False
        todos = client.get("/api/quality-gate/todos").json()["items"]
        assert any(t["闸口编号"] == gate_and_window["gate_id"] for t in todos)

        # 确认回执
        confirmed = client.post(f"/api/quality-gate/{gate_db_id}/confirm")
        assert confirmed.status_code == 200
        assert confirmed.json()["entry"]["status"] == "已放行"

        # 待办消失、放行资格成立
        assert client.get(f"/api/quality-gate/load-windows/{window_db_id}/readiness").json()["eligible"] is True
        todos_after = client.get("/api/quality-gate/todos").json()["items"]
        assert all(t["闸口编号"] != gate_and_window["gate_id"] for t in todos_after)


class TestClosedOperationProtection:
    """已确认终态后，迟到的旧结果/重复动作不得重新打开已经关闭的操作。"""

    def test_terminal_gate_rejects_new_check_and_actions(self, gate_and_window):
        svc = QualityGateService()
        gate_db_id = int(gate_and_window["gate_db_id"])

        with pytest.raises(ReplyLostError):
            svc.run_check(gate_db_id, 0.95, break_after_accept=True)
        svc.confirm_receipt(gate_db_id)

        # 再执行校验：被终态闭环拦下
        with pytest.raises(ValueError) as exc:
            svc.run_check(gate_db_id, 0.99)
        assert "已关闭" in str(exc.value)

        # 通用动作同样不能重开
        entry, message = svc.run_action(gate_db_id, "阻断批次")
        assert entry is None
        assert "已关闭" in message

        # 迟到的旧 accepted 回执不能回退已确认状态
        entry = store.find("quality_gate", gate_db_id)
        stale = {
            "回执编号": "RCV-STALE", "check_seq": 1, "闸口编号": gate_and_window["gate_id"],
            "phase": PHASE_ACCEPTED, "confirmed": False, "outcome": "已阻断",
            "实测读数": "0.10", "通过判定": "否", "阻断范围": "批次级",
            "创建时间": "2026-11-01", "确认时间": "",
        }
        svc._apply_receipt_to_entry(entry, stale)
        assert entry["status"] == "已放行"
        assert entry["receipt_phase"] == PHASE_CONFIRMED

    def test_confirm_twice_is_idempotent_single_receipt(self, gate_and_window):
        svc = QualityGateService()
        gate_db_id = int(gate_and_window["gate_db_id"])
        with pytest.raises(ReplyLostError):
            svc.run_check(gate_db_id, 0.95, break_after_accept=True)
        svc.confirm_receipt(gate_db_id)
        entry, receipt = svc.confirm_receipt(gate_db_id)
        assert receipt["phase"] == PHASE_CONFIRMED
        assert len([r for r in store.rows("quality_receipt")
                    if r["闸口编号"] == gate_and_window["gate_id"]]) == 1
        assert entry["status"] == "已放行"

    def test_window_reconfirm_does_not_reopen(self, gate_and_window):
        svc = QualityGateService()
        lw = LoadWindowService()
        gate_db_id = int(gate_and_window["gate_db_id"])
        window_db_id = int(gate_and_window["window_db_id"])
        with pytest.raises(ReplyLostError):
            svc.run_check(gate_db_id, 0.95, break_after_accept=True)
        svc.confirm_receipt(gate_db_id)
        lw.confirm_load(window_db_id)
        # 重复确认：保持已装载，不产生第二条受理
        entry, message = lw.confirm_load(window_db_id)
        assert entry["status"] == "已装载"
        assert "无需重复" in message


class TestBlockedGateAndLegacy:
    def test_blocked_gate_blocks_window(self, gate_and_window):
        svc = QualityGateService()
        lw = LoadWindowService()
        gate_db_id = int(gate_and_window["gate_db_id"])
        window_db_id = int(gate_and_window["window_db_id"])

        with pytest.raises(ReplyLostError):
            svc.run_check(gate_db_id, 0.50, break_after_accept=True)
        recovery = svc.recover_check(gate_db_id)
        assert recovery["outcome"] == "已阻断"
        svc.confirm_receipt(gate_db_id)

        ready, reason = svc.check_fact_readiness(gate_and_window["fact_table"])
        assert ready is False
        assert "阻断" in reason
        entry, _ = lw.confirm_load(window_db_id)
        # 已确认阻断：不是“结论未明”，窗口受理说明应指向阻断
        assert entry["status"] == "待校验结论"

    def test_legacy_seed_gate_treated_as_confirmed_receipt(self):
        """重开质量闸：没有回执台账的历史终态数据按已确认回执兼容。"""
        svc = QualityGateService()
        # 种子 QG-001 为已放行、无回执
        legacy = next(r for r in store.rows("quality_gate") if r["闸口编号"] == "QG-001")
        svc._ensure_legacy_receipt(legacy)
        assert legacy["receipt_phase"] == PHASE_CONFIRMED
        assert legacy["receipt_confirmed"] is True

        # 恢复历史笔：能找到，并判定为已执行/已确认
        recovery = svc.recover_check(int(legacy["id"]))
        assert recovery["executed"] is True
        assert recovery["receipt_phase"] == PHASE_CONFIRMED

        # 历史已确认终态同样不可重开
        with pytest.raises(ValueError):
            svc.run_check(int(legacy["id"]), 0.99)


class TestSameCheckBothDisconnectModes:
    """对同一条校验分别制造两类断开，核对恢复后动作、回执数量与可继续申请。"""

    def test_same_gate_two_modes_then_other_window_continues(self, gate_and_window):
        svc = QualityGateService()
        lw = LoadWindowService()
        gate_db_id = int(gate_and_window["gate_db_id"])
        window_db_id = int(gate_and_window["window_db_id"])
        gate_id = gate_and_window["gate_id"]

        # 第一次：送达前断开
        with pytest.raises(ReplyLostError) as exc1:
            svc.run_check(gate_db_id, 0.95, break_before_delivery=True)
        assert exc1.value.written is False
        assert svc.recover_check(gate_db_id)["executed"] is False

        # 第二次：接受后断开（同一笔校验重新发起）
        with pytest.raises(ReplyLostError) as exc2:
            svc.run_check(gate_db_id, 0.95, break_after_accept=True)
        assert exc2.value.written is True

        # 恢复后这条校验可做的动作：只能核对/确认回执，不能再执行
        entry = store.find("quality_gate", gate_db_id)
        assert entry["status"] == "待确认"

        # 全程只有一份放行回执（送达前断开未产生回执）
        receipts = [r for r in store.rows("quality_receipt") if r["闸口编号"] == gate_id]
        assert len(receipts) == 1

        # 另一个窗口完成下一步：确认回执 -> 装载窗口可继续的申请数变化
        blocked_before = lw.release_readiness(window_db_id)
        assert blocked_before["eligible"] is False
        svc.confirm_receipt(gate_db_id)
        readiness = lw.release_readiness(window_db_id)
        assert readiness["eligible"] is True
        assert readiness["pending_todos"] == []

        window_entry, _ = lw.confirm_load(window_db_id)
        assert window_entry["status"] == "已装载"

        # 终态后这条校验没有可继续的执行动作
        with pytest.raises(ValueError):
            svc.run_check(gate_db_id, 0.95)
        assert len([r for r in store.rows("quality_receipt") if r["闸口编号"] == gate_id]) == 1
