<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <!-- 质量闸有效结论同步到装载窗口的待办 -->
    <section v-if="meta.key === 'load_window'" class="todo-panel" data-testid="gate-todos">
      <header class="todo-head">
        <h3>质量闸待办（有效结论同步）</h3>
        <button class="btn ghost" type="button" @click="loadTodos">刷新待办</button>
      </header>
      <p v-if="!gateTodos.length" class="todo-empty">暂无待办：相关质量闸均已形成有效结论。</p>
      <ul v-else class="todo-list">
        <li v-for="todo in gateTodos" :key="String(todo.id)" class="todo-item" :data-testid="`todo-${todo.id}`">
          <strong>{{ todo.闸口编号 }}</strong>
          <span>{{ todo.所属事实表 }} · {{ todo.校验项 }} · {{ todo.status }}</span>
          <em>{{ todo.待办说明 }}</em>
        </li>
      </ul>
      <div v-if="readiness" class="readiness-panel" data-testid="readiness-panel" :data-eligible="String(readiness.eligible)">
        <strong>
          窗口 {{ readiness.window_id }} 放行资格：
          <span :class="readiness.eligible ? 'ok-text' : 'warn-text'">
            {{ readiness.eligible ? '具备受理资格，可确认放行' : '暂不具备受理资格，只能暂存待校验结论' }}
          </span>
        </strong>
        <p>{{ readiness.reason }}</p>
      </div>
    </section>

    <table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>
            {{ row.status }}
            <span v-if="receiptBadge(row)" class="receipt-badge" :data-testid="`receipt-badge-${row.id}`">
              {{ receiptBadge(row) }}
            </span>
          </td>
          <td class="row-actions">
            <template v-if="availableActions(row).length">
              <button
                v-for="action in availableActions(row)"
                :key="action"
                class="link"
                type="button"
                :data-testid="`action-${row.id}-${action}`"
                @click="handleAction(action, row)"
              >
                {{ action }}
              </button>
            </template>
            <button
              v-else-if="meta.key === 'load_window' && row.status === '已装载'"
              class="link"
              type="button"
              :data-testid="`readiness-${row.id}`"
              @click="checkReadiness(row)"
            >
              核对放行资格
            </button>
            <span v-else-if="meta.key === 'quality_gate'" class="closed-text">操作已关闭</span>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" required />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <!-- 质量闸校验：录入实测读数，可模拟两类回包断开 -->
    <div v-if="showCheckModal" class="modal-backdrop" data-testid="gate-check-modal">
      <form class="modal" @submit.prevent="submitGateCheck">
        <h3>执行校验 · {{ checkRow?.['闸口编号'] }}</h3>
        <label class="create-field">
          <span>实测读数</span>
          <input v-model="checkMeasured" data-testid="gate-measured" type="number" step="0.01" required />
        </label>
        <label class="create-field check-option">
          <input v-model="simBeforeDelivery" data-testid="sim-before-delivery" type="checkbox" />
          <span>模拟送达前断开（服务端不写入，可安全重发）</span>
        </label>
        <label class="create-field check-option">
          <input v-model="simAfterAccept" data-testid="sim-after-accept" type="checkbox" />
          <span>模拟接受后断开（已写入但回包丢失，须核对回执）</span>
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="closeCheckModal">取消</button>
          <button class="btn primary" data-testid="submit-gate-check" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '执行校验' }}
          </button>
        </div>
      </form>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="infoMessage" class="info-text" data-testid="info-banner">{{ infoMessage }}</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  confirmGateReceipt,
  createEntry,
  downloadEntries,
  listEntries,
  loadGateTodos,
  loadReleaseReadiness,
  moduleMeta,
  recoverGateCheck,
  runAction as applyAction,
  runGateCheck,
} from '@/api/backend-service'
import type { EntryRow, GateTodo, ReleaseReadiness } from '@/data/types'
import { ReplyLostError } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const infoMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})

const showCheckModal = ref(false)
const checkRow = ref<EntryRow | null>(null)
const checkMeasured = ref('')
const simBeforeDelivery = ref(false)
const simAfterAccept = ref(false)

const gateTodos = ref<GateTodo[]>([])
const readiness = ref<ReleaseReadiness | null>(null)

const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === meta.statuses[meta.statuses.length - 1]).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

/** 质量闸按回执阶段收敛可执行动作：终态关闭，待确认只能核对/确认回执。 */
function availableActions(row: EntryRow): string[] {
  if (meta.key !== 'quality_gate') return meta.actions
  switch (row.status) {
    case '待确认':
      return ['核对回执', '确认回执']
    case '已放行':
    case '已阻断':
      return []
    case '待执行':
    case '执行中':
    default:
      return ['执行校验']
  }
}

/** 状态旁的回执徽标：帮助值班员分清“结论未明”与“有效结论”。 */
function receiptBadge(row: EntryRow): string {
  if (meta.key === 'quality_gate') {
    if (row.receipt_phase === 'accepted') return '回包丢失·待核对'
    if (row.receipt_phase === 'confirmed') return '回执已确认'
    return ''
  }
  if (meta.key === 'load_window' && row.status === '待校验结论') return '暂存·待校验结论'
  return ''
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
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  infoMessage.value = ''
  try {
    const result = await applyAction(meta.key, Number(row.id), action)
    if (!result.ok) throw new Error(result.message)
    infoMessage.value = result.message
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

function handleAction(action: string, row: EntryRow) {
  if (meta.key === 'quality_gate') return handleGateAction(action, row)
  return runAction(action, row)
}

function handleGateAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  infoMessage.value = ''
  if (action === '执行校验') {
    checkRow.value = row
    checkMeasured.value = ''
    simBeforeDelivery.value = false
    simAfterAccept.value = false
    showCheckModal.value = true
    return
  }
  if (action === '核对回执') {
    void handleRecover(row)
    return
  }
  if (action === '确认回执') {
    void handleConfirmReceipt(row)
    return
  }
  return runAction(action, row)
}

function closeCheckModal() {
  showCheckModal.value = false
  checkRow.value = null
}

async function submitGateCheck() {
  if (checkRow.value === null) return
  creating.value = true
  errorMessage.value = ''
  infoMessage.value = ''
  try {
    const result = await runGateCheck(Number(checkRow.value.id), {
      measured: Number(checkMeasured.value),
      breakBeforeDelivery: simBeforeDelivery.value,
      breakAfterAccept: simAfterAccept.value,
    })
    infoMessage.value = result.message
    closeCheckModal()
    await reload()
  } catch (error) {
    if (error instanceof ReplyLostError) {
      if (error.written) {
        // 接受后断开：服务端已写妥，不能重试，只能核对回执
        errorMessage.value = `${error.message}。请勿重复执行，请使用「核对回执」恢复这一笔。`
      } else {
        // 送达前断开：服务端零写入，可安全重发
        infoMessage.value = `${error.message}。本次请求未执行，可重新发起校验。`
      }
      closeCheckModal()
      await reload()
    } else {
      errorMessage.value = error instanceof Error ? error.message : '校验失败'
    }
  } finally {
    creating.value = false
  }
}

async function handleRecover(row: EntryRow) {
  errorMessage.value = ''
  infoMessage.value = ''
  try {
    const recovery = await recoverGateCheck(Number(row.id))
    if (recovery.executed) {
      infoMessage.value = recovery.message
    } else {
      // 未执行：与“已写入但回包丢失”明确区分开
      errorMessage.value = recovery.message
    }
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '回执核对失败'
  }
}

async function handleConfirmReceipt(row: EntryRow) {
  errorMessage.value = ''
  infoMessage.value = ''
  try {
    const result = await confirmGateReceipt(Number(row.id))
    infoMessage.value = result.message
    await reload()
    await loadTodos()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '回执确认失败'
  }
}

async function checkReadiness(row: EntryRow) {
  errorMessage.value = ''
  infoMessage.value = ''
  try {
    readiness.value = await loadReleaseReadiness(Number(row.id))
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '放行资格核对失败'
  }
}

async function loadTodos() {
  try {
    const payload = await loadGateTodos()
    gateTodos.value = payload.items
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '质量闸待办读取失败'
  }
}

async function reload() {
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    rows.value = payload.items
    total.value = payload.total
    if (meta.key === 'load_window') await loadTodos()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(reload)
</script>
