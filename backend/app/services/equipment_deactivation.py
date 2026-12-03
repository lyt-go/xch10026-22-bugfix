"""仪器停用回执与测试复查事项。

停用设备是一次跨模块写入：仪器本身转为「不合格」，同时为所有**确实使用了这台
仪器**且尚未确认的测试记录建立复查事项。回执随仪器记录一起持久化，设备管理员、
原位试验员和复核员都可以按回执号或仪器编号回查。

数据都嵌在已有模块记录里（`equipment_calib.deactivation_receipts`、
`in_situ_test.recheck`），不新增存储模块，概览里的模块数量保持不变。
"""
from __future__ import annotations

from datetime import datetime, timezone

from app.store import store

# 测试记录里可能出现的设备引用字段（按顺序取第一个有值的）。
EQUIPMENT_REF_FIELDS = (
    "仪器编号",
    "设备编号",
    "测试设备",
    "使用仪器",
    "equipment_id",
    "equipment",
)

# 视为已停用的仪器状态。
DEACTIVATED_STATUSES = ("不合格", "停用", "已停用")

# 原位测试里已经确认、证据需要保留的终态。基类只把“已确认/最后一个状态”当作
# 终态，但原位测试的实际终态是“已记录”，这里按领域语义补齐。
CONFIRMED_TEST_STATUSES = ("已记录", "异常数据")

# 回执 / 复查事项的初始状态。
RECHECK_PENDING = "待复查"
RECHECK_DISPATCHING = "待派发"
RECHECK_UNCLAIMED = "待领取"
RECHECK_CLAIMED = "已领取"
RECHECK_COMPLETED = "已完成"
RECHECK_STATES = (
    RECHECK_PENDING,
    RECHECK_DISPATCHING,
    RECHECK_UNCLAIMED,
    RECHECK_CLAIMED,
    RECHECK_COMPLETED,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize(value: object) -> str:
    return str(value or "").strip().casefold()


def equipment_code(values: dict) -> str | None:
    """从登记值里取出设备编号（T9/T8 这样的仪器编号）。"""
    for field in EQUIPMENT_REF_FIELDS:
        value = values.get(field)
        if str(value or "").strip():
            return str(value).strip()
    return None


def test_equipment_code(row: dict) -> str | None:
    return equipment_code(row)


def equipment_records_for_code(code: str) -> list[dict]:
    target = normalize(code)
    return [
        row
        for row in store.rows("equipment_calib")
        if normalize(row.get("仪器编号")) == target
    ]


def equipment_is_deactivated(row: dict) -> bool:
    return bool(row.get("abnormal")) or row.get("status") in DEACTIVATED_STATUSES


def receipts_for_entry(entry: dict) -> list[dict]:
    return list(entry.get("deactivation_receipts") or [])


def latest_receipt_for_entry(entry: dict) -> dict | None:
    receipts = receipts_for_entry(entry)
    return receipts[-1] if receipts else None


def latest_receipt_for_code(code: str) -> dict | None:
    latest = None
    for equip in equipment_records_for_code(code):
        for receipt in receipts_for_entry(equip):
            if latest is None or int(receipt.get("id", 0)) > int(latest.get("id", 0)):
                latest = receipt
    return latest


def all_receipts() -> list[tuple[dict, dict]]:
    result: list[tuple[dict, dict]] = []
    for equip in store.rows("equipment_calib"):
        for receipt in receipts_for_entry(equip):
            result.append((equip, receipt))
    return result


def find_receipt(ref: object) -> tuple[dict, dict] | None:
    """按回执号、数字 id 或 request_key 找回执。"""
    text = str(ref or "").strip()
    if not text:
        return None
    for equip, receipt in all_receipts():
        if str(receipt.get("receipt_no")) == text:
            return equip, receipt
        if str(receipt.get("id")) == text and str(receipt.get("receipt_no")) != "":
            return equip, receipt
        if receipt.get("request_key") and str(receipt["request_key"]) == text:
            return equip, receipt
    return None


# ---------------------------------------------------------------------------
# 复查事项
# ---------------------------------------------------------------------------

def _test_rows_for_code(code: str) -> list[dict]:
    target = normalize(code)
    return [
        row for row in store.rows("in_situ_test")
        if normalize(test_equipment_code(row)) == target
    ]


def _next_recheck_id(rows: list[dict]) -> int:
    ids = [
        int(row["recheck"].get("id", 0))
        for row in rows
        if isinstance(row.get("recheck"), dict)
    ]
    return max(ids, default=0) + 1


def _new_recheck(
    row: dict, receipt: dict, dispatch_owner: str, sequence: int
) -> dict:
    evidence = {
        key: value
        for key, value in row.items()
        if key not in ("recheck", "recheck_status", "recheck_id", "abnormal")
    }
    return {
        "id": sequence,
        "复查编号": f"RCHK-{sequence:04d}",
        "recheck_no": f"RCHK-{sequence:04d}",
        "source_test_id": row.get("id"),
        "测试编号": row.get("测试编号"),
        "测试钻孔": row.get("测试钻孔"),
        "仪器编号": receipt.get("仪器编号"),
        "receipt_no": receipt.get("receipt_no"),
        "receipt_id": receipt.get("id"),
        "status": RECHECK_DISPATCHING,
        "state": RECHECK_DISPATCHING,
        "dispatch_owner": dispatch_owner,
        "claimed_by": None,
        "claimed_at": None,
        "created_at": _now(),
        "updated_at": _now(),
        "source_status": row.get("status"),
        "evidence_preserved": True,
        "evidence_snapshot": evidence,
        "history": [
            {
                "at": _now(),
                "event": "created",
                "detail": f"停用回执 {receipt.get('receipt_no')} 建立复查事项",
            }
        ],
    }


def recheck_equal(left: dict, right: dict) -> dict[str, bool]:
    return {
        "same_recheck": left.get("复查编号") == right.get("复查编号"),
        "same_receipt": left.get("receipt_no") == right.get("receipt_no"),
    }


def test_is_confirmed(row: dict) -> bool:
    """测试是否已经确认：数据已记录，或已不处于待处理状态。"""
    return (not bool(row.get("pending"))) or row.get("status") in CONFIRMED_TEST_STATUSES


def apply_rechecks(receipt: dict) -> dict:
    """按停用回执为准，为实际使用该仪器且仍待处理的测试建立（或复用）复查。

    已确认（数据已记录）的记录只进保留清单，不改动任何原始字段。
    ``baseline_test_ids`` 记录停用生效那一刻已存在的测试；重试只以这份基线为准，
    停用之后被拒绝的登记不会反过来生成复查。
    """
    code = receipt.get("仪器编号")
    baseline = receipt.get("baseline_test_ids")
    if baseline is None:
        baseline = [
            row.get("id") for row in _test_rows_for_code(code) if row.get("id") is not None
        ]
        receipt["baseline_test_ids"] = baseline
    baseline_ids = {int(item) for item in baseline}
    affected: list[dict] = []
    preserved: list[dict] = []
    dispatch_owner = receipt.get("dispatch_owner") or receipt.get("operator") or "设备管理员"

    with store.edit("in_situ_test"):
        rows = store.rows("in_situ_test")
        sequence = _next_recheck_id(rows)
        for row in _test_rows_for_code(code):
            if int(row.get("id", -1)) not in baseline_ids:
                # 停用生效后才出现的测试不在本次回执的复查范围。
                continue
            if not test_is_confirmed(row):
                recheck = row.get("recheck")
                if not isinstance(recheck, dict):
                    recheck = _new_recheck(row, receipt, dispatch_owner, sequence)
                    sequence += 1
                    row["recheck"] = recheck
                    row["recheck_id"] = recheck["id"]
                    row["recheck_status"] = recheck["status"]
                    # 复查只是加待办标记，不改动原始测试证据字段。
                    row["abnormal"] = True
                affected.append(
                    {
                        "module": "in_situ_test",
                        "id": row.get("id"),
                        "测试编号": row.get("测试编号"),
                        "status": row.get("status"),
                        "pending": bool(row.get("pending")),
                        "recheck_id": recheck.get("id"),
                        "recheck_no": recheck.get("复查编号"),
                        "recheck_status": recheck.get("status"),
                        "evidence_preserved": True,
                    }
                )
            else:
                preserved.append(
                    {
                        "module": "in_situ_test",
                        "id": row.get("id"),
                        "测试编号": row.get("测试编号"),
                        "status": row.get("status"),
                        "pending": False,
                        "evidence_preserved": True,
                    }
                )

    receipt["affected_records"] = affected
    receipt["affected_test_ids"] = [item["id"] for item in affected]
    receipt["preserved_records"] = preserved
    receipt["recheck_ids"] = [item["recheck_id"] for item in affected]
    receipt["recheck_created"] = bool(affected)
    return receipt


# ---------------------------------------------------------------------------
# 停用入口
# ---------------------------------------------------------------------------

def deactivate(
    entry: dict,
    *,
    request_key: str | None = None,
    operator: str | None = None,
    remark: str | None = None,
) -> dict:
    """在仪器记录的写事务里执行停用，返回可回查的回执。

    - 带有相同 ``request_key`` 的重复申请复用原回执，并标记 ``already_deactivated``；
    - 响应中断后没有 request_key 的重试也复用最近回执，不会重复建复查；
    - 复查事项按来源测试唯一，重复执行不会另开一条。
    """
    code = str(entry.get("仪器编号") or "").strip()
    receipts = entry.setdefault("deactivation_receipts", [])
    prior = [receipt for receipt in receipts if receipt.get("completed_at")]
    recovered_receipt = None
    if request_key:
        # 同一申请号始终找回同一张回执（即使之后重新标定过）。
        recovered_receipt = next(
            (receipt for receipt in prior if str(receipt.get("request_key")) == str(request_key)),
            None,
        )
    if recovered_receipt is None and prior and equipment_is_deactivated(entry):
        # 响应中断后没带申请号的重试：设备仍处停用状态，复用最近一张回执。
        recovered_receipt = prior[-1]

    if recovered_receipt is not None:
        recovered_receipt["recovered"] = True
        recovered_receipt["already_deactivated"] = True
        recovered_receipt["already_deactivated_before"] = True
        recovered_receipt["request_replayed"] = True
        recovered_receipt["last_retry_at"] = _now()
        receipt = recovered_receipt
    else:
        receipt_id = max(
            (
                int(item.get("id", 0))
                for _equip, item in all_receipts()
            ),
            default=0,
        ) + 1
        dispatch_owner = operator or str(entry.get("标定人") or "").strip() or "设备管理员"
        receipt = {
            "id": receipt_id,
            "receipt_no": f"DEACT-{receipt_id:04d}",
            "仪器编号": code,
            "仪器名称": entry.get("仪器名称"),
            "equipment_entry_id": entry.get("id"),
            "action": "停用设备",
            "status": "已停用",
            "request_key": request_key,
            "operator": operator,
            "remark": remark,
            "requested_at": _now(),
            "completed_at": _now(),
            "already_deactivated": False,
            "already_deactivated_before": False,
            # 若这台仪器以前另有停用记录（之后重新标定过），回执会指向前一张。
            "previous_receipt_no": prior[-1].get("receipt_no") if prior else None,
            "request_replayed": False,
            "recovered": False,
            "dispatch_owner": dispatch_owner,
        }
        receipts.append(receipt)

    # 新停用建立复查；重试只补齐/复用，不扩大范围，也不会另开一条。
    apply_rechecks(receipt)
    entry["deactivation_receipt"] = receipt
    entry["deactivation_receipt_id"] = receipt["id"]
    return receipt


# ---------------------------------------------------------------------------
# 查询视图
# ---------------------------------------------------------------------------

def recheck_view(row: dict) -> dict | None:
    recheck = row.get("recheck")
    if not isinstance(recheck, dict):
        return None
    view = dict(recheck)
    view["测试记录id"] = row.get("id")
    view["测试记录状态"] = row.get("status")
    view["测试记录待处理"] = bool(row.get("pending"))
    view["原始证据保留"] = bool(recheck.get("evidence_preserved"))
    view["当前状态"] = recheck.get("status")
    view["派发负责人"] = recheck.get("dispatch_owner")
    view["领取人"] = recheck.get("claimed_by")
    return view


def receipt_view(receipt: dict) -> dict:
    """回执的实时视图：把复查事项的最新领取状态合并进来。"""
    view = dict(receipt)
    live_rows = {
        row.get("id"): row for row in store.rows("in_situ_test")
    }
    records = []
    for item in receipt.get("affected_records") or []:
        row = live_rows.get(item.get("id")) or {}
        recheck = row.get("recheck") if isinstance(row.get("recheck"), dict) else {}
        merged = dict(item)
        merged["recheck_status"] = recheck.get("status", item.get("recheck_status"))
        merged["dispatch_owner"] = recheck.get("dispatch_owner")
        merged["claimed_by"] = recheck.get("claimed_by")
        merged["测试记录状态"] = row.get("status", item.get("status"))
        records.append(merged)
    view["affected_records"] = records
    view["rechecks"] = [
        recheck_view(live_rows[item["id"]])
        for item in records
        if item.get("id") in live_rows
    ]
    view["preserved_records"] = list(receipt.get("preserved_records") or [])
    return view


def rechecks_for_code(
    code: str | None = None, status: str | None = None
) -> list[dict]:
    result = []
    for row in store.rows("in_situ_test"):
        view = recheck_view(row)
        if not view:
            continue
        if code and normalize(view.get("仪器编号")) != normalize(code):
            continue
        if status and view.get("status") != status:
            continue
        result.append(view)
    return result


def find_test(ref: object) -> dict | None:
    text = str(ref or "").strip()
    if not text:
        return None
    if text.isdigit():
        row = next(
            (row for row in store.rows("in_situ_test") if str(row.get("id")) == text),
            None,
        )
        if row is not None:
            return row
    return next(
        (
            row for row in store.rows("in_situ_test")
            if str(row.get("测试编号")) == text
        ),
        None,
    )


def find_recheck(ref: object) -> tuple[dict, dict] | None:
    text = str(ref or "").strip()
    if not text:
        return None
    for row in store.rows("in_situ_test"):
        recheck = row.get("recheck")
        if not isinstance(recheck, dict):
            continue
        if str(recheck.get("id")) == text or str(recheck.get("复查编号")) == text:
            return row, recheck
    row = find_test(ref)
    if row is not None and isinstance(row.get("recheck"), dict):
        return row, row["recheck"]
    return None


def claim_recheck(row: dict, recheck: dict, reviewer: str) -> tuple[dict, bool, str]:
    """领取复查。重复领取返回同一个事项，绝不另建。"""
    reviewer = str(reviewer or "").strip()
    if not reviewer:
        return recheck, False, "领取人不能为空"
    if recheck.get("status") == RECHECK_CLAIMED and recheck.get("claimed_by") == reviewer:
        recheck["already_claimed"] = True
        return recheck, True, "该复查已在你名下，继续办理即可"
    if recheck.get("status") == RECHECK_CLAIMED:
        return recheck, False, f"该复查已由 {recheck.get('claimed_by')} 领取"
    if recheck.get("status") == RECHECK_COMPLETED:
        return recheck, False, "该复查已完成，无需重复领取"

    recheck["claimed_by"] = reviewer
    recheck["claimed_at"] = _now()
    recheck["status"] = RECHECK_CLAIMED
    recheck["state"] = RECHECK_CLAIMED
    recheck["updated_at"] = _now()
    recheck["already_claimed"] = False
    recheck.setdefault("history", []).append(
        {"at": _now(), "event": "claimed", "detail": f"复核员 {reviewer} 领取"}
    )
    row["recheck_status"] = RECHECK_CLAIMED
    return recheck, True, "复查已领取"


def claim_in_transaction(
    test_ref: object,
    reviewer: str,
    *,
    receipt_ref: str | None = None,
    recheck_ref: object | None = None,
) -> tuple[dict | None, str, bool]:
    """按原测试或回执领取复查；整段在 in_situ_test 写事务内完成。"""
    with store.edit("in_situ_test"):
        if recheck_ref:
            found = find_recheck(recheck_ref)
        else:
            row = find_test(test_ref)
            found = (row, row.get("recheck")) if row and isinstance(row.get("recheck"), dict) else None
        if found is None and receipt_ref:
            found = _recheck_from_receipt(receipt_ref, reviewer)
        if found is None:
            return None, "未找到对应的复查事项", False
        row, recheck = found
        if not isinstance(recheck, dict):
            return None, "原测试没有复查事项", False
        recheck, ok, message = claim_recheck(row, recheck, reviewer)
        view = recheck_view(row)
        return view, message, ok


def _recheck_from_receipt(receipt_ref: str, reviewer: str) -> tuple[dict, dict] | None:
    found = find_receipt(receipt_ref)
    if found is None:
        return None
    _equip, receipt = found
    rows = [
        row for row in store.rows("in_situ_test")
        if isinstance(row.get("recheck"), dict)
        and row["recheck"].get("receipt_no") == receipt.get("receipt_no")
    ]
    # 已由本人领取的优先返回，保证“中断后继续领取”落到同一条。
    for row in rows:
        if row["recheck"].get("claimed_by") == str(reviewer or "").strip():
            return row, row["recheck"]
    for row in rows:
        if row["recheck"].get("status") in (RECHECK_DISPATCHING, RECHECK_UNCLAIMED, RECHECK_PENDING):
            return row, row["recheck"]
    # 全部有主：返回第一条，由 claim_recheck 给出明确的占用说明。
    return (rows[0], rows[0]["recheck"]) if rows else None
