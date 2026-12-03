"""设备停用、停用回执与测试复查接口。

固定路径必须注册在通用资源路由 ``/api/{module}/{entry_id}`` 之前，否则会被
动态路径抢先匹配（历史上的 ``/api/equipment/readiness`` 就是这样失效的）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.services import service_for
from app.schemas import DeactivationPayload
from app.services.equipment_calib import EquipmentCalibService
from app.services.equipment_deactivation import (
    all_receipts,
    claim_in_transaction,
    find_receipt,
    find_recheck,
    find_test,
    receipt_view,
    recheck_view,
    rechecks_for_code,
)
from app.store import store

router = APIRouter(prefix="/api", tags=["设备停用与测试复查"])


# ---------------------------------------------------------------------------
# 设备
# ---------------------------------------------------------------------------

@router.get("/equipment/readiness")
def equipment_readiness() -> dict[str, Any]:
    """设备就绪状态（固定路径，注册在动态路径之前）。"""
    return EquipmentCalibService().check_equipment_readiness()


@router.get("/equipment/deactivation-receipts")
def list_deactivation_receipts(
    instrument: str | None = Query(default=None),
) -> dict[str, Any]:
    """停用回执清单，可按仪器编号回查。"""
    items = []
    for equip, receipt in sorted(
        all_receipts(), key=lambda pair: int(pair[1].get("id", 0))
    ):
        if instrument and str(equip.get("仪器编号")) != instrument.strip():
            continue
        items.append(receipt_view(receipt))
    return {"items": items, "total": len(items)}


@router.get("/equipment/deactivation-receipts/{ref}")
def get_deactivation_receipt(ref: str) -> dict[str, Any]:
    """按回执号（或回执 id / 申请号）取回停用回执。"""
    found = find_receipt(ref)
    if found is None:
        raise HTTPException(status_code=404, detail=f"停用回执 {ref} 不存在")
    _equip, receipt = found
    return receipt_view(receipt)


@router.get("/equipment/instruments/{code}/status")
def instrument_status(code: str) -> dict[str, Any]:
    """按仪器编号核查：设备状态、停用回执、原测试记录的处理结果。"""
    service = service_for("in_situ_test")
    result = service.equipment_overview(code)
    if not result.get("exists"):
        raise HTTPException(status_code=404, detail=f"未找到仪器 {code}")
    return result


@router.get("/equipment/{entry_id}/deactivation-receipts")
def receipts_for_equipment(entry_id: int) -> dict[str, Any]:
    """按仪器记录 id 取该设备的全部停用回执。"""
    entry = store.find("equipment_calib", entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"标定记录 {entry_id} 不存在或已归档")
    items = [receipt_view(item) for item in entry.get("deactivation_receipts") or []]
    return {
        "items": items,
        "total": len(items),
        "latest": items[-1] if items else None,
    }


@router.post("/equipment/{entry_id}/deactivate")
def deactivate_equipment(
    entry_id: int,
    payload: DeactivationPayload | None = None,
    request_key: str | None = Query(default=None),
    operator: str | None = Query(default=None),
    remark: str | None = Query(default=None),
) -> dict[str, Any]:
    """停用设备并返回可回查的停用回执。

    请求体和 Query 都能带 ``request_key``（请求体优先）。重复提交同一申请会
    复用原回执，并在回执里标明此前是否已经停用。
    """
    body = payload or DeactivationPayload()
    service = EquipmentCalibService()
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"标定记录 {entry_id} 不存在或已归档")
    receipt = service.deactivate(
        entry_id,
        request_key=body.request_key or request_key,
        operator=body.operator or operator,
        remark=body.remark or remark,
    )
    if receipt is None:
        raise HTTPException(status_code=409, detail=f"标定记录 {entry_id} 停用失败")
    return {
        "ok": True,
        "message": (
            f"仪器 {receipt.get('仪器编号')} 已停用，回执 {receipt.get('receipt_no')}"
            if not receipt.get("already_deactivated")
            else f"仪器 {receipt.get('仪器编号')} 此前已停用，回执 {receipt.get('receipt_no')}"
        ),
        "receipt_no": receipt.get("receipt_no"),
        "already_deactivated": bool(receipt.get("already_deactivated")),
        "receipt": receipt_view(receipt),
        "entry": store.find("equipment_calib", entry_id),
    }


@router.post("/equipment/{entry_id}/deactivate/retry")
def retry_deactivate_equipment(
    entry_id: int,
    payload: DeactivationPayload | None = None,
    request_key: str | None = Query(default=None),
    operator: str | None = Query(default=None),
    remark: str | None = Query(default=None),
) -> dict[str, Any]:
    """回执未到时重试同一停用申请（与首提幂等）。"""
    return deactivate_equipment(
        entry_id,
        payload=payload,
        request_key=request_key,
        operator=operator,
        remark=remark,
    )


# ---------------------------------------------------------------------------
# 原位测试：受理核查与复查
# ---------------------------------------------------------------------------

@router.get("/in-situ/intake")
def intake_check(instrument: str = Query(...)) -> dict[str, Any]:
    """登记入口在提交前核查设备，判断新测试能否受理。"""
    service = service_for("in_situ_test")
    return service.intake_decision({"仪器编号": instrument})


@router.get("/in-situ/rechecks")
def list_rechecks(
    instrument: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    """复查事项清单；可按仪器和状态过滤（如 待领取 / 待派发）。"""
    items = rechecks_for_code(instrument, status)
    return {"items": items, "total": len(items)}


@router.get("/in-situ/tests/{ref}/recheck")
def recheck_for_test(ref: str) -> dict[str, Any]:
    """按原测试（id 或测试编号）查清复查当前由谁负责派发。"""
    row = find_test(ref)
    if row is None:
        raise HTTPException(status_code=404, detail=f"测试记录 {ref} 不存在或已归档")
    view = recheck_view(row)
    if view is None:
        return {
            "test": row,
            "has_recheck": False,
            "recheck": None,
            "dispatch_owner": None,
            "message": "该测试没有复查事项",
        }
    return {
        "test": row,
        "has_recheck": True,
        "recheck": view,
        "recheck_no": view.get("复查编号"),
        "dispatch_owner": view.get("派发负责人"),
        "claimed_by": view.get("领取人"),
        "status": view.get("状态") or view.get("status"),
    }


@router.get("/in-situ/rechecks/{ref}")
def get_recheck(ref: str) -> dict[str, Any]:
    found = find_recheck(ref)
    if found is None:
        raise HTTPException(status_code=404, detail=f"复查事项 {ref} 不存在")
    row, recheck = found
    return {
        "recheck": recheck_view(row),
        "claim": recheck.get("claimed_by"),
        "dispatch_owner": recheck.get("dispatch_owner"),
    }


@router.post("/in-situ/rechecks/{ref}/claim")
def claim_recheck_by_ref(ref: str, payload: dict[str, Any]) -> dict[str, Any]:
    """按复查编号领取（幂等）。"""
    body = dict(payload)
    body.setdefault("recheck_ref", ref)
    return claim_recheck(body)


@router.post("/equipment/deactivation-receipts/{ref}/claim")
def claim_recheck_by_receipt(ref: str, payload: dict[str, Any]) -> dict[str, Any]:
    """按停用回执领取一条在停用前受理、尚未领取的测试复查（幂等）。"""
    body = dict(payload)
    body.setdefault("receipt_no", ref)
    return claim_recheck(body)


@router.post("/in-situ/rechecks/claim")
def claim_recheck(payload: dict[str, Any]) -> dict[str, Any]:
    """复核员领取复查：可按回执、原测试或复查编号定位。

    重复领取返回同一条复查（``duplicate=True``），不会另开一条。
    """
    reviewer = str(payload.get("reviewer") or payload.get("领取人") or "").strip()
    if not reviewer:
        return {
            "ok": False,
            "message": "缺少领取人 reviewer",
            "recheck": None,
        }
    receipt_ref = payload.get("receipt_no") or payload.get("receipt") or payload.get("回执号")
    test_ref = payload.get("test_ref") or payload.get("测试编号") or payload.get("test")
    recheck_ref = payload.get("recheck_ref") or payload.get("复查编号") or payload.get("recheck")

    before_total = len(rechecks_for_code())
    view, message, ok = claim_in_transaction(
        test_ref,
        reviewer,
        receipt_ref=receipt_ref,
        recheck_ref=recheck_ref,
    )
    if view is None:
        return {"ok": False, "message": message or "未找到对应的复查事项", "recheck": None}
    after_total = len(rechecks_for_code())
    already = bool(view.get("already_claimed"))
    return {
        "ok": ok,
        "message": message,
        "recheck": view,
        "recheck_no": view.get("复查编号"),
        "claimed_by": view.get("领取人"),
        "already_claimed": already,
        "duplicate": already,
        "recheck_count": after_total,
        "recheck_count_before": before_total,
    }
