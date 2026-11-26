/** 纯前端数据层的公共类型：与全栈版后端返回的结构保持一致，换回后端时页面不用改。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  [field: string]: string | number | boolean
}

export type ModuleMeta = {
  key: string
  name: string
  entity: string
  desc: string
  fields: string[]
  statuses: string[]
  actions: string[]
  actionTargets: Record<string, string>
  metrics: string[]
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type ActionResult = {
  ok: boolean
  message: string
  entry?: EntryRow
  receipt?: GateReceipt
}

export type GateReceipt = {
  回执编号: string
  check_seq: number
  闸口编号: string
  outcome: string
  phase: 'before_delivery' | 'accepted' | 'confirmed'
  confirmed: boolean
  [field: string]: string | number | boolean
}

export type GateRecovery = {
  gate_id: string
  receipt_phase: 'before_delivery' | 'accepted' | 'confirmed'
  executed: boolean
  outcome: string
  message: string
  receipt: GateReceipt | null
  entry: EntryRow | null
}

export type GateTodo = {
  id: number
  闸口编号: string
  所属事实表: string
  校验项: string
  status: string
  receipt_phase: string
  待办说明: string
}

export type ReleaseReadiness = {
  window_id: string
  fact_table: string
  eligible: boolean
  reason: string
  pending_todos: GateTodo[]
  window_status: string | null
}

/** 回包断开的两类传输故障：送达前断开可重发，接受后断开须核对回执。 */
export class ReplyLostError extends Error {
  written: boolean
  receipt: GateReceipt | null

  constructor(message: string, written: boolean, receipt: GateReceipt | null = null) {
    super(message)
    this.name = 'ReplyLostError'
    this.written = written
    this.receipt = receipt
  }
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}
