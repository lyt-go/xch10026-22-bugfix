import { computed, onMounted, ref, watch, type Ref } from 'vue'

import {
  createEntry,
  claimRecheck,
  deactivateEquipment,
  downloadEntries,
  fetchDeactivationReceipt,
  fetchEquipmentReceipts,
  fetchIntake,
  fetchInstrumentStatus,
  fetchRecheckForTest,
  fetchRechecks,
  listEntries,
  moduleMeta,
  runAction as applyAction,
  fetchCrossSummary,
  fetchCrossChain,
} from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

const RETRY_KEY_PREFIX = 'geotech:deactivation-request:'

function newRequestKey(): string {
  return `dct-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
}

/** 每台仪器一份未完成申请号：接口中断后重试仍复用同一个 request_key。 */
function loadPendingKey(entryId: number): string {
  try {
    const stored = localStorage.getItem(RETRY_KEY_PREFIX + entryId)
    if (stored) return stored
  } catch {
    /* 隐私模式下忽略 */
  }
  const created = newRequestKey()
  try {
    localStorage.setItem(RETRY_KEY_PREFIX + entryId, created)
  } catch {
    /* ignore */
  }
  return created
}

function clearPendingKey(entryId: number) {
  try {
    localStorage.removeItem(RETRY_KEY_PREFIX + entryId)
  } catch {
    /* ignore */
  }
}

export function useWorkbench(moduleKey: Ref<string>) {
  const meta = moduleMeta(moduleKey.value)
  const rows = ref<EntryRow[]>([])
  const total = ref(0)
  const errorMessage = ref('')
  const filters = ref<Record<string, string>>({})
  const filterFields = meta.fields.slice(0, 3)
  const showCreate = ref(false)
  const creating = ref(false)
  const createValues = ref<Record<string, string>>({})

  const showCrossFeatures = computed(() =>
    ['borehole_record', 'stratum_layer', 'soil_sample', 'lab_test',
     'in_situ_test', 'bearing_capacity', 'survey_report', 'project_register',
     'profile_section', 'parameter_stat', 'quality_check', 'data_archive']
     .includes(meta.key),
  )

  const crossSummary = ref<any>(null)
  const selectedRow = ref<EntryRow | null>(null)
  const rowCrossChain = ref<any>(null)

  // ---- 停用回执 / 设备状态 / 测试复查 ----
  const deactivationReceipt = ref<any>(null)
  const deactivating = ref(false)
  const retryPending = ref(false)
  const instrumentCode = ref('')
  const instrumentStatus = ref<any>(null)
  const receiptLookup = ref('')

  const stats = computed(() => [
    { label: meta.metrics[0], value: total.value },
    { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
    {
      label: meta.metrics[2],
      value: rows.value.filter(
        (row) => row.status === (meta.statuses.includes('已确认')
          ? '已确认' : meta.statuses[meta.statuses.length - 1])
      ).length,
    },
  ])

  const statusSummary = computed(() =>
    meta.statuses.map((status) => ({
      status,
      count: rows.value.filter((row) => String(row.status) === status).length,
    })),
  )

  const boreholeProgress = computed(() => {
    if (meta.key !== 'borehole_record') return []
    return rows.value.map((row) => {
      const statusIdx = meta.statuses.indexOf(String(row.status))
      const pct = Math.max(statusIdx * 33, 10)
      const colors = ['#9ca3af', '#3b82f6', '#22c55e', '#8b5cf6']
      return {
        id: String(row['钻孔编号'] || ''),
        status: String(row.status || ''),
        depth: String(row['钻孔深度'] || ''),
        pct: Math.min(pct, 100),
        color: colors[statusIdx] || '#9ca3af',
      }
    })
  })

  const stratumVisualData = computed(() => {
    if (meta.key !== 'stratum_layer') return []
    const soilColors: Record<string, string> = {
      '填土': '#d4a574', '粉质粘土': '#c9a96e', '粘土': '#b8860b',
      '砂土': '#f4a460', '卵石': '#808080', '基岩': '#2f4f4f',
      '粉土': '#deb887', '淤泥': '#2e4057', '圆砾': '#a0a0a0',
    }
    return rows.value.map((row) => {
      const depth = parseFloat(String(row['层底深度'] || '0').replace('m', '')) || 10
      const soil = String(row['岩土名称'] || '')
      const color = soilColors[soil] || '#c9a96e'
      return { name: soil, depth: String(row['层底深度'] || ''), height: Math.max(depth * 6, 40), color }
    })
  })

  const testLinkageData = computed(() => {
    if (meta.key !== 'lab_test') return []
    return rows.value.map((row) => ({
      id: String(row['试验编号'] || ''),
      sampleId: String(row['样品编号'] || ''),
      project: String(row['试验项目'] || ''),
      result: String(row['试验结果'] || ''),
      status: String(row.status || ''),
      statusClass:
        String(row.status) === '已报告'
          ? 'done'
          : String(row.status) === '试验中'
            ? 'in-progress'
            : 'pending',
    }))
  })

  function statusBadge(status: string): string {
    const map: Record<string, string> = {
      '待立项': 'badge-pending', '已立项': 'badge-active', '勘察中': 'badge-progress', '已结题': 'badge-done',
      '待开孔': 'badge-pending', '钻进中': 'badge-progress', '已终孔': 'badge-active', '已封孔': 'badge-done',
      '已报告': 'badge-done', '已通过': 'badge-done', '已发布': 'badge-done',
      '已归档': 'badge-done', '已备份': 'badge-done',
    }
    return map[status] || ''
  }

  function resetFilters() {
    filters.value = {}
    void reload()
  }

  async function exportRows() {
    errorMessage.value = ''
    try {
      await downloadEntries(meta.key, filters.value)
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '导出失败'
    }
  }

  function openCreate() {
    createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
    errorMessage.value = ''
    intakeResult.value = null
    showCreate.value = true
  }

  async function submitCreate() {
    creating.value = true
    errorMessage.value = ''
    try {
      const result = await createEntry(meta.key, createValues.value)
      if (!result.ok) {
        // 设备已停用等受理拒绝：保留表单和申请号，重试仍落到同一张停用回执。
        await checkIntake()
        throw new Error(result.message)
      }
      showCreate.value = false
      intakeResult.value = null
      await reload()
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '登记失败'
    } finally {
      creating.value = false
    }
  }

  async function runAction(action: string, row: EntryRow) {
    errorMessage.value = ''
    try {
      const result = await applyAction(meta.key, Number(row.id), action)
      if (!result.ok) throw new Error(result.message)
      if (meta.key === 'equipment_calib' && action === '停用设备') {
        // 通用动作接口也带回执；优先用它，避免再发一次停用申请。
        deactivationReceipt.value =
          result.receipt ?? (await fetchEquipmentReceipts(Number(row.id))).latest
        clearPendingKey(Number(row.id))
        instrumentCode.value = String(
          deactivationReceipt.value?.['仪器编号'] ?? row['仪器编号'] ?? '',
        )
        await reload()
        await loadInstrumentStatus()
        return
      }
      await reload()
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '操作失败'
    }
  }

  // ---- 设备停用：带持久化申请号，中断后重试复用同一回执 ----
  async function deactivateRow(row: EntryRow) {
    const entryId = Number(row.id)
    errorMessage.value = ''
    deactivating.value = true
    retryPending.value = false
    try {
      const requestKey = loadPendingKey(entryId)
      const result = await deactivateEquipment(entryId, {
        requestKey,
        operator: '设备管理员',
        remark: '工作台停用设备',
      })
      deactivationReceipt.value = result.receipt ?? null
      clearPendingKey(entryId)
      await reload()
      instrumentCode.value = String(
        result.receipt?.['仪器编号'] ?? row['仪器编号'] ?? '',
      )
      await loadInstrumentStatus()
    } catch (error) {
      // 响应中断：保留申请号，重试时会拿回同一张回执。
      retryPending.value = true
      errorMessage.value = error instanceof Error ? error.message : '停用失败'
    } finally {
      deactivating.value = false
    }
  }

  async function retryDeactivation() {
    if (!selectedRow.value) return
    await deactivateRow(selectedRow.value)
  }

  async function lookupReceipt() {
    if (!receiptLookup.value.trim()) return
    errorMessage.value = ''
    try {
      deactivationReceipt.value = await fetchDeactivationReceipt(receiptLookup.value.trim())
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '回执查询失败'
    }
  }

  async function loadInstrumentStatus() {
    if (!instrumentCode.value.trim()) {
      instrumentStatus.value = null
      return
    }
    errorMessage.value = ''
    try {
      instrumentStatus.value = await fetchInstrumentStatus(instrumentCode.value.trim())
    } catch (error) {
      instrumentStatus.value = null
      errorMessage.value = error instanceof Error ? error.message : '仪器状态读取失败'
    }
  }

  // ---- 登记入口：先核查设备能否受理 ----
  const intakeResult = ref<any>(null)
  async function checkIntake() {
    const code = String(createValues.value['仪器编号'] ?? '').trim()
    if (!code) {
      intakeResult.value = null
      return
    }
    try {
      intakeResult.value = await fetchIntake(code)
    } catch {
      intakeResult.value = null
    }
  }

  // ---- 复查事项 ----
  const rowRecheck = ref<any>(null)
  const recheckList = ref<any[]>([])
  const claimedRechecks = ref<Record<string, any>>({})

  async function loadRechecks() {
    try {
      const payload = await fetchRechecks()
      recheckList.value = payload.items
    } catch {
      recheckList.value = []
    }
  }

  async function loadRecheckForRow(row: EntryRow) {
    try {
      rowRecheck.value = await fetchRecheckForTest(Number(row.id))
    } catch {
      rowRecheck.value = null
    }
  }

  async function claimRecheckByTest(row: EntryRow) {
    errorMessage.value = ''
    try {
      const result = await claimRecheck({
        reviewer: '复核员',
        test_ref: Number(row.id),
      })
      if (!result.ok) throw new Error(result.message)
      claimedRechecks.value = { ...claimedRechecks.value, [String(row.id)]: result }
      await loadRechecks()
      await loadRecheckForRow(row)
      await reload()
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '复查领取失败'
    }
  }

  async function claimRecheckByReceipt(receiptNo: string, testID?: number) {
    errorMessage.value = ''
    try {
      const result = await claimRecheck({
        reviewer: '复核员',
        receipt_no: receiptNo,
        ...(testID ? { test_ref: testID } : {}),
      })
      if (!result.ok) throw new Error(result.message)
      if (testID) {
        claimedRechecks.value = { ...claimedRechecks.value, [String(testID)]: result }
      }
      await loadRechecks()
      await reload()
      return result
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '复查领取失败'
      return null
    }
  }

  async function loadCrossSummary() {
    errorMessage.value = ''
    try {
      crossSummary.value = await fetchCrossSummary(meta.key)
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '链路摘要加载失败'
    }
  }

  async function rowClick(row: EntryRow) {
    selectedRow.value = row
    errorMessage.value = ''
    deactivationReceipt.value = null
    retryPending.value = false
    rowRecheck.value = null
    if (meta.key === 'equipment_calib') {
      instrumentCode.value = String(row['仪器编号'] ?? '')
      try {
        const receipts = await fetchEquipmentReceipts(Number(row.id))
        deactivationReceipt.value = receipts.latest
      } catch {
        deactivationReceipt.value = null
      }
    }
    if (meta.key === 'in_situ_test') {
      await loadRecheckForRow(row)
    }
    try {
      rowCrossChain.value = await fetchCrossChain(meta.key, Number(row.id))
    } catch {
      rowCrossChain.value = null
    }
  }

  let requestNumber = 0
  async function reload() {
    const current = ++requestNumber
    errorMessage.value = ''
    try {
      const payload = await listEntries(meta.key, filters.value)
      if (current !== requestNumber) return
      rows.value = payload.items
      total.value = payload.total
    } catch (error) {
      if (current === requestNumber)
        errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
    }
  }

  onMounted(() => {
    void reload()
    void loadCrossSummary()
    if (meta.key === 'in_situ_test') void loadRechecks()
  })
  watch(moduleKey, () => {
    void reload()
    void loadCrossSummary()
    if (meta.key === 'in_situ_test') void loadRechecks()
  })

  return {
    meta,
    rows,
    total,
    errorMessage,
    filters,
    filterFields,
    showCreate,
    creating,
    createValues,
    showCrossFeatures,
    crossSummary,
    selectedRow,
    rowCrossChain,
    stats,
    statusSummary,
    boreholeProgress,
    stratumVisualData,
    testLinkageData,
    statusBadge,
    resetFilters,
    exportRows,
    openCreate,
    submitCreate,
    runAction,
    loadCrossSummary,
    rowClick,
    reload,
    // 停用 / 回执 / 复查
    deactivationReceipt,
    deactivating,
    retryPending,
    instrumentCode,
    instrumentStatus,
    receiptLookup,
    deactivateRow,
    retryDeactivation,
    lookupReceipt,
    loadInstrumentStatus,
    intakeResult,
    checkIntake,
    rowRecheck,
    recheckList,
    claimedRechecks,
    loadRechecks,
    claimRecheckByTest,
    claimRecheckByReceipt,
  }
}