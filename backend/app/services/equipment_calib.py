"""仪器标定领域服务：跨模块约束 — 标定状态影响 in_situ_test/lab_test/drilling_log 操作。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class EquipmentCalibService(BaseModuleService):
    MODULE = "equipment_calib"
    ENTITY = "标定记录"
    OPERATION_TERM = "确认标定"
    ACTION_HOLD = None
    LIST_FIELDS = ["仪器名称", "仪器编号", "标定日期", "标定结果", "有效期至", "标定人", "标定机构", "备注说明"]
    REQUIRED_FIELDS = ["仪器名称", "仪器编号", "标定日期"]
    STATUS_ORDER = ["待标定", "已标定", "已过期", "不合格"]
    ACTION_RULES = {"确认标定": "已标定", "标记过期": "已过期", "停用设备": "不合格"}
    NEGATIVE_ACTIONS = ["停用设备"]

    def _propagate_status_change(
        self, entry: dict[str, Any], action: str, target: str
    ) -> None:
        """停用设备时，只对本台仪器实际使用到的待处理测试建立复查事项。

        回执的建立与测试复查的联动在 equipment_deactivation 里完成；这里只
        处理非停用动作的清理。已经确认过的原始测试记录不在此范围内。
        """
        if action == "停用设备":
            return
        entry.pop("deactivation_receipt", None)

    def deactivate(
        self,
        entry_id: int,
        *,
        request_key: str | None = None,
        operator: str | None = None,
        remark: str | None = None,
    ) -> dict[str, Any] | None:
        """停用设备并返回可回查的回执（含受影响的测试记录）。"""
        from app.services.equipment_deactivation import deactivate

        with store.edit(self.MODULE):
            entry = self.get_entry(entry_id)
            if entry is None:
                return None
            receipt = deactivate(
                entry,
                request_key=request_key,
                operator=operator,
                remark=remark,
            )
            # 复用基类动作状态机，保持 pending/abnormal 语义一致。
            entry["status"] = self.ACTION_RULES["停用设备"]
            entry["pending"] = False
            entry["abnormal"] = True
            return receipt

    def get_valid_equipment(self) -> list[dict[str, Any]]:
        """获取所有有效标定的设备（供其他模块检查）。"""
        rows = store.rows(self.MODULE)
        return [
            r for r in rows
            if r.get("status") == "已标定" and not r.get("abnormal")
        ]

    def check_equipment_readiness(self) -> dict[str, Any]:
        """检查设备就绪状态，供工作台看板展示。"""
        rows = store.rows(self.MODULE)
        total = len(rows)
        valid = sum(1 for r in rows if r.get("status") == "已标定" and not r.get("abnormal"))
        expired = sum(1 for r in rows if r.get("status") == "已过期")
        abnormal = sum(1 for r in rows if r.get("abnormal"))
        return {
            "total_equipment": total,
            "valid": valid,
            "expired": expired,
            "abnormal": abnormal,
            "readiness_pct": round(valid / total * 100, 1) if total else 0,
            "can_operate": valid > 0,
        }