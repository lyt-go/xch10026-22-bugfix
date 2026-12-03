"""设备停用 / 停用回执 / 测试复查 的回归测试。

运行：cd backend && .venv/bin/python -m unittest discover -s tests -t .
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

_DB_DIR = tempfile.mkdtemp(prefix="workbench-test-")
os.environ["WORKBENCH_DB"] = str(Path(_DB_DIR) / "test.sqlite3")

from app.services import SERVICES  # noqa: E402,F401
from app.services.equipment_calib import EquipmentCalibService  # noqa: E402
from app.services.equipment_deactivation import (  # noqa: E402
    claim_in_transaction,
    find_recheck,
    find_test,
    latest_receipt_for_code,
    rechecks_for_code,
)
from app.services.in_situ_test import InSituTestService  # noqa: E402
from app.seed import SEED_ROWS  # noqa: E402
from app.store import store  # noqa: E402


def _reset_store() -> None:
    """每个用例从同一份示例数据重新开始，互不干扰。"""
    import json

    with store.connect() as db:
        db.execute("DELETE FROM modules")
        db.executemany(
            "INSERT INTO modules(name, records) VALUES (?, ?)",
            [(name, json.dumps(rows, ensure_ascii=False)) for name, rows in SEED_ROWS.items()],
        )


class EquipmentDeactivationTest(unittest.TestCase):
    def setUp(self) -> None:
        _reset_store()
        self.equip = EquipmentCalibService()
        self.insitu = InSituTestService()
        self.t9 = self._add_equipment("T9")
        self.t8 = self._add_equipment("T8")

    def _add_equipment(self, code: str) -> int:
        entry, errors = self.equip.create_entry(
            {"仪器名称": f"标准贯入仪{code}", "仪器编号": code, "标定日期": "2026-11-01"}
        )
        self.assertEqual(errors, [])
        self.equip.run_action(entry["id"], "确认标定")
        return entry["id"]

    def _add_test(self, test_id: str, code: str) -> dict:
        entry, errors = self.insitu.create_entry(
            {
                "测试编号": test_id,
                "测试钻孔": "BORE-0003",
                "测试类型": "标准贯入",
                "仪器编号": code,
            }
        )
        self.assertEqual(errors, [])
        return entry

    def _confirm(self, entry_id: int) -> None:
        self.insitu.run_action(entry_id, "开始测试")
        self.insitu.run_action(entry_id, "记录数据")

    # -- 停用本身 ---------------------------------------------------------

    def test_deactivation_updates_status_and_returns_receipt(self):
        receipt = self.equip.deactivate(self.t9, request_key="req-1", operator="设备管理员甲")
        self.assertEqual(self.equip.get_entry(self.t9)["status"], "不合格")
        self.assertEqual(latest_receipt_for_code("T9")["receipt_no"], receipt["receipt_no"])
        self.assertEqual(receipt["dispatch_owner"], "设备管理员甲")

    def test_receipt_lists_only_tests_that_used_the_equipment(self):
        pending = self._add_test("T9-A", "T9")
        confirmed = self._add_test("T9-B", "T9")
        self._confirm(confirmed["id"])
        other = self._add_test("T8-C", "T8")

        receipt = self.equip.deactivate(self.t9, operator="设备管理员甲")

        affected = [item["测试编号"] for item in receipt["affected_records"]]
        preserved = [item["测试编号"] for item in receipt["preserved_records"]]
        self.assertEqual(affected, ["T9-A"])
        self.assertEqual(preserved, ["T9-B"])
        self.assertNotIn("T8-C", affected + preserved)
        self.assertIsNone(find_test("T8-C").get("recheck"))
        self.assertEqual(rechecks_for_code("T8"), [])
        self.assertTrue(find_test("T9-A").get("recheck"))
        self.assertEqual(other["id"], find_test("T8-C")["id"])

    def test_confirmed_test_evidence_is_untouched(self):
        confirmed = self._add_test("T9-B", "T9")
        self._confirm(confirmed["id"])
        before = dict(find_test("T9-B"))

        self.equip.deactivate(self.t9)

        after = find_test("T9-B")
        for field in ("测试编号", "测试钻孔", "测试类型", "仪器编号", "status", "pending"):
            self.assertEqual(before[field], after[field], field)
        self.assertIsNone(after.get("recheck"))
        self.assertFalse(after.get("abnormal"))

    def test_new_test_after_deactivation_is_rejected(self):
        self.equip.deactivate(self.t9)
        entry, errors = self.insitu.create_entry(
            {
                "测试编号": "T9-NEW",
                "测试钻孔": "BORE-0003",
                "测试类型": "标准贯入",
                "仪器编号": "T9",
            }
        )
        self.assertIsNone(entry)
        self.assertEqual(errors, ["equip_calib_failed_T9"])

        accepted, errors = self.insitu.create_entry(
            {
                "测试编号": "T8-NEW",
                "测试钻孔": "BORE-0003",
                "测试类型": "标准贯入",
                "仪器编号": "T8",
            }
        )
        self.assertEqual(errors, [])
        self.assertIsNotNone(accepted)

    def test_intake_decision_explains_cannot_register(self):
        self.equip.deactivate(self.t9)
        decision = self.insitu.intake_decision({"仪器编号": "T9"})
        self.assertFalse(decision["can_register"])
        self.assertEqual(decision["decision"], "cannot_register")
        self.assertEqual(decision["receipt_no"], latest_receipt_for_code("T9")["receipt_no"])
        self.assertTrue(self.insitu.intake_decision({"仪器编号": "T8"})["can_register"])

    # -- 重试 / 中断 ------------------------------------------------------

    def test_retry_with_same_request_key_returns_same_receipt(self):
        self._add_test("T9-A", "T9")
        first = self.equip.deactivate(self.t9, request_key="req-42")
        retry = self.equip.deactivate(self.t9, request_key="req-42")

        receipts = self.equip.get_entry(self.t9)["deactivation_receipts"]
        self.assertEqual(len(receipts), 1)
        self.assertEqual(first["receipt_no"], retry["receipt_no"])
        self.assertTrue(retry["already_deactivated"])
        self.assertTrue(retry["request_replayed"])
        self.assertEqual(len(rechecks_for_code("T9")), 1)

    def test_retry_without_request_key_reuses_latest_receipt(self):
        self._add_test("T9-A", "T9")
        first = self.equip.deactivate(self.t9)
        retry = self.equip.deactivate(self.t9)
        self.assertEqual(first["receipt_no"], retry["receipt_no"])
        self.assertEqual(len(self.equip.get_entry(self.t9)["deactivation_receipts"]), 1)
        self.assertEqual(len(rechecks_for_code("T9")), 1)

    def test_tests_registered_after_rejection_do_not_create_rechecks(self):
        self._add_test("T9-A", "T9")
        self.equip.deactivate(self.t9)
        self.insitu.create_entry(
            {
                "测试编号": "T9-NEW",
                "测试钻孔": "BORE-0003",
                "测试类型": "标准贯入",
                "仪器编号": "T9",
            }
        )
        self.equip.deactivate(self.t9)  # 重试
        ids = [item["source_test_id"] for item in rechecks_for_code("T9")]
        self.assertEqual(len(ids), 1)
        self.assertEqual(find_test("T9-A")["id"], ids[0])

    # -- 复查领取 ---------------------------------------------------------

    def test_reviewer_finds_dispatcher_from_original_test(self):
        test = self._add_test("T9-A", "T9")
        self.equip.deactivate(self.t9, operator="设备管理员甲")
        _row, recheck = find_recheck(test["id"])
        self.assertEqual(recheck["dispatch_owner"], "设备管理员甲")
        self.assertEqual(recheck["status"], "待派发")

    def test_claim_by_receipt_is_idempotent(self):
        test = self._add_test("T9-A", "T9")
        receipt = self.equip.deactivate(self.t9)

        view, _message, ok = claim_in_transaction(
            None, "复核员乙", receipt_ref=receipt["receipt_no"], recheck_ref=None
        )
        self.assertTrue(ok)
        self.assertEqual(view["复查编号"], rechecks_for_code("T9")[0]["复查编号"])
        self.assertEqual(view["领取人"], "复核员乙")

        again, message, _ok = claim_in_transaction(test["id"], "复核员乙")
        self.assertEqual(again["复查编号"], view["复查编号"])
        self.assertTrue(again["already_claimed"])
        self.assertEqual(len(rechecks_for_code("T9")), 1)

    def test_claim_by_other_reviewer_is_refused(self):
        test = self._add_test("T9-A", "T9")
        self.equip.deactivate(self.t9)
        claim_in_transaction(test["id"], "复核员乙")
        view, message, ok = claim_in_transaction(test["id"], "复核员丙")
        self.assertFalse(ok)
        self.assertIn("复核员乙", message)
        self.assertEqual(len(rechecks_for_code("T9")), 1)


if __name__ == "__main__":
    unittest.main()
