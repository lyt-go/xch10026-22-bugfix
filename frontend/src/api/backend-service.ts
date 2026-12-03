import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters)
  query.set('size', '200')
  const items: EntryRow[] = []
  for (let page = 1; ; page++) {
    query.set('page', String(page))
    const response = await request(`/api/${key}?${query}`)
    if (!response.ok) throw new Error('业务数据读取失败')
    const result: PageResult = await response.json()
    items.push(...result.items)
    if (!result.items.length || items.length >= result.total) {
      return { ...result, items, total: items.length }
    }
  }
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

// ---- 设备停用 / 停用回执 / 测试复查 ----

export type DeactivationReceipt = {
  id: number
  receipt_no: string
  ['仪器编号']: string
  ['仪器名称']?: string
  status: string
  request_key?: string | null
  operator?: string | null
  dispatch_owner?: string
  already_deactivated?: boolean
  already_deactivated_before?: boolean
  recovered?: boolean
  affected_records: Array<Record<string, any>>
  preserved_records: Array<Record<string, any>>
  rechecks: Array<Record<string, any>>
  recheck_ids?: number[]
  received_at?: string
}

export type Recheck = Record<string, any>

export async function deactivateEquipment(
  entryId: number,
  options: { requestKey?: string; operator?: string; remark?: string } = {},
): Promise<{ ok: boolean; message: string; receipt_no?: string; already_deactivated?: boolean; receipt?: DeactivationReceipt }> {
  const response = await request(`/api/equipment/${entryId}/deactivate`, {
    method: 'POST',
    body: JSON.stringify({
      request_key: options.requestKey ?? null,
      operator: options.operator ?? null,
      remark: options.remark ?? null,
    }),
  })
  if (!response.ok) throw new Error(`停用申请失败（${response.status}），数据未更新`)
  return await response.json()
}

export async function fetchDeactivationReceipt(receiptNo: string): Promise<DeactivationReceipt> {
  const response = await request(`/api/equipment/deactivation-receipts/${encodeURIComponent(receiptNo)}`)
  if (!response.ok) throw new Error('停用回执未找到')
  return await response.json()
}

export async function fetchEquipmentReceipts(entryId: number): Promise<{ items: DeactivationReceipt[]; total: number; latest: DeactivationReceipt | null }> {
  const response = await request(`/api/equipment/${entryId}/deactivation-receipts`)
  if (!response.ok) throw new Error('停用回执读取失败')
  return await response.json()
}

export async function fetchInstrumentStatus(code: string): Promise<any> {
  const response = await request(`/api/equipment/instruments/${encodeURIComponent(code)}/status`)
  if (!response.ok) throw new Error(`仪器 ${code} 状态读取失败`)
  return await response.json()
}

export async function fetchIntake(instrument: string): Promise<any> {
  const query = new URLSearchParams({ instrument })
  const response = await request(`/api/in-situ/intake?${query}`)
  if (!response.ok) throw new Error('受理核查失败')
  return await response.json()
}

export async function fetchRechecks(instrument = '', status = ''): Promise<{ items: Recheck[]; total: number }> {
  const query = new URLSearchParams()
  if (instrument) query.set('instrument', instrument)
  if (status) query.set('status', status)
  const response = await request(`/api/in-situ/rechecks?${query}`)
  if (!response.ok) throw new Error('复查事项读取失败')
  return await response.json()
}

export async function fetchRecheckForTest(testRef: string | number): Promise<any> {
  const response = await request(`/api/in-situ/tests/${encodeURIComponent(String(testRef))}/recheck`)
  if (!response.ok) throw new Error('原测试复查信息读取失败')
  return await response.json()
}

export async function claimRecheck(payload: {
  reviewer: string
  receipt_no?: string
  test_ref?: string | number
  recheck_ref?: string | number
}): Promise<any> {
  const response = await request('/api/in-situ/rechecks/claim', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
  if (!response.ok) throw new Error('复查领取失败')
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

// ---- 跨模块增强 API ----

export async function fetchCrossChain(module: string, entryId: number): Promise<any> {
  const response = await request(`/api/cross/chain/${module}/${entryId}`)
  if (!response.ok) throw new Error('链路追溯失败')
  return await response.json()
}

export async function fetchCrossSummary(module: string, entryId?: number): Promise<any> {
  const query = entryId ? `?entry_id=${entryId}` : ''
  const response = await request(`/api/cross/summary/${module}${query}`)
  if (!response.ok) throw new Error('链路摘要失败')
  return await response.json()
}

export async function fetchBoreholeChain(boreholeId: string): Promise<any> {
  const response = await request(`/api/borehole/${boreholeId}/chain`)
  if (!response.ok) throw new Error('钻孔链路查询失败')
  return await response.json()
}

export async function fetchReportCompleteness(reportId: number): Promise<any> {
  const response = await request(`/api/report/${reportId}/completeness`)
  if (!response.ok) throw new Error('报告完备度查询失败')
  return await response.json()
}

export async function fetchEquipmentReadiness(): Promise<any> {
  const response = await request('/api/equipment/readiness')
  if (!response.ok) throw new Error('设备就绪查询失败')
  return await response.json()
}

export async function fetchQualityAudit(): Promise<any> {
  const response = await request('/api/quality/audit')
  if (!response.ok) throw new Error('质量审计失败')
  return await response.json()
}