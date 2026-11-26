import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type {
  ActionResult,
  EntryRow,
  GateRecovery,
  GateTodo,
  OverviewResult,
  PageResult,
  ReleaseReadiness,
} from '@/data/types'
import { ReplyLostError } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}?${query}`)
  if (!response.ok) throw new Error('业务数据读取失败')
  return await response.json()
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

type GateCheckOptions = {
  measured: number
  breakBeforeDelivery?: boolean
  breakAfterAccept?: boolean
}

/** 执行质量闸校验；502/503 翻译成可区分“未执行/已执行”的断线错误。 */
export async function runGateCheck(id: number, options: GateCheckOptions): Promise<ActionResult> {
  const response = await request(`/api/quality-gate/${id}/check`, {
    method: 'POST',
    body: JSON.stringify({
      measured: options.measured,
      break_before_delivery: options.breakBeforeDelivery ?? false,
      break_after_accept: options.breakAfterAccept ?? false,
    }),
  })
  if (response.status === 502 || response.status === 503) {
    const payload = (await response.json()) as { detail: { written: boolean; message: string; receipt: never } }
    throw new ReplyLostError(
      payload.detail.message,
      payload.detail.written,
      payload.detail.receipt ?? null,
    )
  }
  if (!response.ok) throw new Error(`接口返回 ${response.status}，校验未受理`)
  return await response.json()
}

/** 断线恢复：核对回执，判断这笔校验到底有没有执行。 */
export async function recoverGateCheck(id: number): Promise<GateRecovery> {
  const response = await request(`/api/quality-gate/${id}/recovery`)
  if (!response.ok) throw new Error('回执核对失败')
  return await response.json()
}

/** 确认回执：accepted -> confirmed，结论才成为装载窗口可消费的有效结论。 */
export async function confirmGateReceipt(id: number): Promise<ActionResult> {
  const response = await request(`/api/quality-gate/${id}/confirm`, { method: 'POST' })
  if (!response.ok) throw new Error(`接口返回 ${response.status}，回执确认失败`)
  return await response.json()
}

/** 质量闸待办：同步给装载窗口，未形成有效结论的闸口都在这里。 */
export async function loadGateTodos(factTable?: string): Promise<{ items: GateTodo[] }> {
  const query = factTable ? `?fact_table=${encodeURIComponent(factTable)}` : ''
  const response = await request(`/api/quality-gate/todos${query}`)
  if (!response.ok) throw new Error('质量闸待办读取失败')
  return await response.json()
}

/** 装载入口核对实际是否可放行。 */
export async function loadReleaseReadiness(windowId: number): Promise<ReleaseReadiness> {
  const response = await request(`/api/quality-gate/load-windows/${windowId}/readiness`)
  if (!response.ok) throw new Error('放行资格核对失败')
  return await response.json()
}
