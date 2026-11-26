"""装载窗口领域服务：装载区间、偏差检测，以及放行前的质量闸资格核对。

与装配质量闸的协作约定：
- 装载员“确认装载”前必须用质量闸核对实际是否可放行；
- 校验回执未确认（结论未明）时，本次确认不具备受理资格，只能暂存为“待校验结论”，
  绝不能把未确认的本地状态当成通过；
- 质量闸同步过来的待办在窗口清单里可见，装载员据此继续确认。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.quality_gate import QualityGateService
from app.store import store


class LoadWindowService(BaseModuleService):
    MODULE = "load_window"
    ENTITY = "装载窗口"
    LIST_FIELDS = ["窗口编号", "所属事实表", "窗口起点", "窗口终点", "预期行数", "实际行数", "装载水位", "装载耗时"]
    REQUIRED_FIELDS = ["窗口编号", "所属事实表", "窗口起点"]
    STATUS_ORDER = ["待装载", "装载中", "待校验结论", "已装载", "装载中断"]
    ACTION_RULES = {"启动装载": "装载中", "确认装载": "已装载", "标记中断": "装载中断"}
    NEGATIVE_ACTIONS = ["标记中断"]

    def __init__(self) -> None:
        self._quality_gate = QualityGateService()

    def advance_window(
        self, window_id: str, fact_table: str, start: str, end: str,
        expected_rows: int, actual_rows: int,
    ) -> tuple[bool, str, dict[str, Any] | None]:
        """推进装载窗口：实际行数与预期行数偏差超过 20% 时窗口不得推进。"""
        if expected_rows <= 0:
            return False, f"预期行数 {expected_rows} 无效", None

        deviation = abs(actual_rows - expected_rows) / expected_rows
        if deviation > 0.20:
            rows = store.rows(self.MODULE)
            entry = {
                "窗口编号": window_id, "所属事实表": fact_table,
                "窗口起点": start, "窗口终点": end,
                "预期行数": expected_rows, "实际行数": actual_rows,
                "装载水位": start, "装载耗时": "",
                "status": "装载中断", "pending": False, "abnormal": True,
                "偏差率": f"{deviation:.1%}",
            }
            entry["id"] = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            rows.append(entry)
            return False, (
                f"实际行数 {actual_rows} 与预期 {expected_rows} 偏差 {deviation:.1%}，窗口不得推进"
            ), entry

        rows = store.rows(self.MODULE)
        entry = {
            "窗口编号": window_id, "所属事实表": fact_table,
            "窗口起点": start, "窗口终点": end,
            "预期行数": expected_rows, "实际行数": actual_rows,
            "装载水位": end, "装载耗时": "1.5s",
            "status": "已装载", "pending": False, "abnormal": False,
        }
        entry["id"] = max((int(r.get("id", 0)) for r in rows), default=0) + 1
        rows.append(entry)
        return True, f"装载窗口 [{start}, {end}] 已推进，水位 {end}", entry

    def detect_dirty_window(self, fact_table: str) -> list[dict[str, Any]]:
        """检测脏数据窗口：偏差超阈值或中断的窗口。"""
        rows = store.rows(self.MODULE)
        return [dict(r) for r in rows if r.get("所属事实表") == fact_table
                and (r.get("status") == "装载中断" or r.get("abnormal"))]

    # ------------------------------------------------------------------ #
    # 放行资格核对：装载入口用质量闸结论判断本次确认能否受理
    # ------------------------------------------------------------------ #
    def release_readiness(self, entry_id: int) -> dict[str, Any]:
        """核对装载窗口对应事实表的质量闸有效结论，给出受理资格与待办。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            raise ValueError(f"{self.ENTITY} {entry_id} 不存在或已归档")
        fact_table = str(entry.get("所属事实表", ""))
        ready, reason = self._quality_gate.check_fact_readiness(fact_table)
        todos = self._quality_gate.pending_gate_todos(fact_table)
        return {
            "窗口编号": entry.get("窗口编号"),
            "所属事实表": fact_table,
            "eligible": ready,
            "reason": reason,
            "pending_todos": todos,
            "window_status": entry.get("status"),
        }

    def confirm_load(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """确认装载：先过质量闸放行资格；结论未明只能暂存“待校验结论”。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        # 已装载为终态，重复确认不重复受理，避免旧结果重开已关闭操作
        if entry.get("status") == "已装载":
            return entry, f"装载窗口 {entry['窗口编号']} 已确认装载，无需重复操作"

        fact_table = str(entry.get("所属事实表", ""))
        ready, reason = self._quality_gate.check_fact_readiness(fact_table)
        if not ready:
            entry["status"] = "待校验结论"
            entry["pending"] = True
            entry["abnormal"] = False
            entry["受理说明"] = f"暂存待校验结论：{reason}"
            return entry, (
                f"装载窗口 {entry['窗口编号']} 本次确认不具备受理资格，已暂存为待校验结论：{reason}"
            )

        entry["status"] = "已装载"
        entry["pending"] = False
        entry["abnormal"] = False
        entry["受理说明"] = f"质量闸全部确认放行：{reason}"
        return entry, f"装载窗口 {entry['窗口编号']} 已确认装载并放行"

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "确认装载":
            return self.confirm_load(entry_id)
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if entry.get("status") == "已装载":
            return None, f"装载窗口 {entry['窗口编号']} 已关闭，不能重复{action}"
        entry["status"] = target
        entry["pending"] = target != "已装载"
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"
