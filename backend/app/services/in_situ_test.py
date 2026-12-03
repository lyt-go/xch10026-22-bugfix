"""原位测试领域服务：跨模块约束 — 测试以钻孔为操作场地，测试数据联动承载力分析。

设备停用后，本模块按停用回执核查每一张测试记录：
  - 停用生效前已受理且未确认的记录 → 进入复查（不是重新登记）；
  - 已确认的记录 → 原始证据保留，不进入复查；
  - 停用生效后提交、使用已停用设备的新测试 → 不予受理。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class InSituTestService(BaseModuleService):
    MODULE = "in_situ_test"
    ENTITY = "测试记录"
    OPERATION_TERM = "开始测试"
    ACTION_HOLD = None
    LIST_FIELDS = ["测试编号", "测试钻孔", "测试类型", "仪器编号", "测试深度", "测试结果", "操作人", "测试日期", "备注说明"]
    REQUIRED_FIELDS = ["测试编号", "测试钻孔", "测试类型"]
    STATUS_ORDER = ["待测试", "已测试", "已记录", "异常数据"]
    ACTION_RULES = {"开始测试": "已测试", "记录数据": "已记录", "标记异常": "异常数据"}
    NEGATIVE_ACTIONS = []

    # ---- 设备引用归一 ----

    def _create_entry(self, values: dict[str, Any]):
        from app.services.equipment_deactivation import equipment_code

        values = dict(values)
        if not str(values.get("仪器编号") or "").strip():
            alias = equipment_code(values)
            if alias:
                values["仪器编号"] = alias
        return super()._create_entry(values)

    def _check_cross_constraint(
        self, entry: dict[str, Any], action: str, target: str
    ) -> str | None:
        """开始测试前钻孔须已钻进；开始/记录前所用的那台设备须未被停用。"""
        from app.services.equipment_deactivation import (
            equipment_is_deactivated,
            equipment_records_for_code,
            test_equipment_code,
        )

        code = test_equipment_code(entry)
        if action in ("开始测试", "记录数据") and code:
            records = equipment_records_for_code(code)
            if records and all(equipment_is_deactivated(row) for row in records):
                return f"cross_constraint_in_situ_{entry.get('测试编号')}_equipment_deactivated_{code}"

        if action == "开始测试":
            bh_id = entry.get("测试钻孔", "")
            bh_rows = store.rows("borehole_record")
            bh = next((r for r in bh_rows if r.get("钻孔编号") == bh_id), None)
            if not bh:
                return f"cross_constraint_in_situ_{bh_id}_borehole_not_found"
            if bh.get("status") == "待开孔":
                return f"cross_constraint_in_situ_{bh_id}_borehole_not_started"
        if action == "记录数据" and not code:
            equip_rows = store.rows("equipment_calib")
            valid_equip = any(not equipment_is_deactivated(row) for row in equip_rows)
            if not valid_equip and equip_rows:
                return "cross_constraint_in_situ_no_valid_equipment"
        return None

    def _propagate_status_change(
        self, entry: dict[str, Any], action: str, target: str
    ) -> None:
        """标记异常时，联动将钻孔标记为异常。"""
        if action == "标记异常":
            bh_id = entry.get("测试钻孔", "")
            with store.edit("borehole_record"):
                bh_rows = store.rows("borehole_record")
                for bh in bh_rows:
                    if bh.get("钻孔编号") == bh_id:
                        bh["abnormal"] = True
                        break

    # ---- 设备受理核查 ----

    def intake_decision(self, values: dict[str, Any]) -> dict[str, Any]:
        """在不落库的前提下判断一张新测试能否受理。"""
        from app.services.equipment_deactivation import (
            equipment_is_deactivated,
            equipment_records_for_code,
            equipment_code,
            latest_receipt_for_code,
        )

        code = equipment_code(values)
        result: dict[str, Any] = {
            "仪器编号": code,
            "accepted": True,
            "decision": "accepted",
            "can_register": True,
            "reason": "设备状态正常，可以登记",
            "receipt_no": None,
        }
        if not code:
            return result

        records = equipment_records_for_code(code)
        receipt = latest_receipt_for_code(code)
        if not records:
            result.update(
                accepted=False,
                can_register=False,
                decision="cannot_register",
                reason=f"未找到仪器 {code} 的标定记录，不能登记",
            )
            return result

        deactivated = all(equipment_is_deactivated(row) for row in records)
        if deactivated:
            receipt_no = receipt.get("receipt_no") if receipt else None
            result.update(
                accepted=False,
                can_register=False,
                decision="cannot_register",
                deactivated=True,
                equipment_status=records[-1].get("status"),
                receipt_no=receipt_no,
                reason=(
                    f"仪器 {code} 已停用（回执 {receipt_no or '—'}），新测试不予受理"
                ),
            )
            return result

        result.update(
            deactivated=False,
            equipment_status=records[-1].get("status"),
        )
        return result

    def equipment_overview(self, code: str) -> dict[str, Any]:
        """按仪器编号核查设备状态、回执和原测试记录的处理结果。"""
        from app.services.equipment_deactivation import (
            equipment_is_deactivated,
            equipment_records_for_code,
            latest_receipt_for_code,
            normalize,
            receipt_view,
            test_is_confirmed,
        )

        records = equipment_records_for_code(code)
        receipt = latest_receipt_for_code(code)
        deactivated = bool(records) and all(
            equipment_is_deactivated(row) for row in records
        )
        intake = self.intake_decision({"仪器编号": code})
        tests = []
        for row in store.rows(self.MODULE):
            row_code = str(row.get("仪器编号") or "").strip()
            if normalize(row_code) != normalize(code):
                continue
            recheck = row.get("recheck") if isinstance(row.get("recheck"), dict) else None
            if recheck:
                decision = "needs_recheck"
                reason = f"停用生效前受理，转入复查（{recheck.get('复查编号')}）"
            elif test_is_confirmed(row):
                decision = "confirmed"
                reason = "已确认，原始测试证据保留，无需复查"
            elif deactivated:
                decision = "needs_recheck"
                reason = "设备停用，待按停用回执复查"
            else:
                decision = "accepted"
                reason = "已受理"
            tests.append(
                {
                    "id": row.get("id"),
                    "测试编号": row.get("测试编号"),
                    "仪器编号": row_code,
                    "status": row.get("status"),
                    "pending": bool(row.get("pending")),
                    "decision": decision,
                    "reason": reason,
                    "recheck": recheck,
                    "recheck_no": recheck.get("复查编号") if recheck else None,
                    "recheck_status": recheck.get("status") if recheck else None,
                    "dispatch_owner": recheck.get("dispatch_owner") if recheck else None,
                    "claimed_by": recheck.get("claimed_by") if recheck else None,
                }
            )
        return {
            "仪器编号": code,
            "exists": bool(records),
            "deactivated": deactivated,
            "equipment_status": records[-1].get("status") if records else None,
            "receipt": receipt_view(receipt) if receipt else None,
            "receipt_no": receipt.get("receipt_no") if receipt else None,
            "new_test": intake,
            "tests": tests,
        }

    def get_tests_for_bearing_capacity(self, borehole_id: str) -> list[dict[str, Any]]:
        """获取可用于承载力分析的测试数据。"""
        rows = store.rows(self.MODULE)
        return [
            r for r in rows
            if r.get("测试钻孔") == borehole_id and r.get("status") == "已记录"
        ]
