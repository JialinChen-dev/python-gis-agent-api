<script setup>
import { ref, computed, nextTick, onMounted, watch } from 'vue'
import { ElMessage } from 'element-plus'
import config from '../../config'
import {
  store, runActions, applyParseResult, clearParseResult,
  applyPlan, applyWorkflowPlan, approveAndExecute, approveWorkflow,
  stopExecution, startWorkflowExecution, cancelPlan, refreshTask,
  ensureConversation, loadConversations, loadConversation,
  startNewConversation, manualSummarize, removeConversation, restoreConversation,
  openReportDialog,
} from '../../store'
import { parseParams, cancelParse, generateReport, submitTaskReview, fetchReviewEvidence } from '../../api'
import { getModule, requiredFilesFor } from '../../modules'
import { mockReply } from '../../mock/chat'

const input = ref('')
const listRef = ref(null)
// 当前轮请求的中止控制器：aiThinking 期间非空，点击「停止」时 abort
let currentAbort = null

const quickChips = [
  '帮我分析太湖西北部叶绿素浓度',
  '识别黑臭水体',
  '分析耕地侵占',
  '介绍一下工作流节点',
]

// ---- 参数解析结果卡片 ----
const paramEntries = computed(() => {
  const p = store.parseResult?.params || {}
  return Object.entries(p).filter(([, v]) => v !== undefined && v !== '' && v !== null)
})

// 从执行轨迹条目中提取参数（llm_param 委派步骤回写的 params），回退对话解析卡片
function tracedParams(t) {
  const src = (t && t.params) || store.parseResult?.params || {}
  return Object.entries(src)
    .filter(([, v]) => v !== undefined && v !== '' && v !== null)
    .map(([k, v]) => [k, typeof v === 'object' ? JSON.stringify(v) : String(v)])
}

// 模块 key → 中文展示名（执行循环卡片参数提取结果）
function moduleLabel(key) {
  return getModule(key)?.label || key
}

// agent key → 展示名（执行循环卡片步骤）
const stepLabel = (k) => ({ lead: '执行算法任务', llm_param: '参数提取' }[k] || k || '')

// 执行概览：agent 参数提取结果的参数条目。
// 方案一：来源优先 parseResult，回退计划卡已带的 module/params（plan / plan_workflow），
// 保证计划流程确认后执行概览与计划卡都能显示参数。
const execParamSource = computed(() => {
  if (store.parseResult?.params) return store.parseResult
  if (store.plan?.params) return store.plan
  if (store.pendingWorkflow?.params) return store.pendingWorkflow
  // 执行中（approveWorkflow/approveAndExecute 已清空计划状态）：回退任一已带 module/params 的
  // 步骤 trace（工作流 parse、委派 llm_param；后端已把 module/params 随 agent_trace 下发）。
  const paramStep = store.execStepStates.find(
    (s) => s.trace?.params && Object.keys(s.trace.params).length)
  if (paramStep?.trace) return { module: paramStep.trace.module, params: paramStep.trace.params }
  return null
})
const hasExecParams = computed(() =>
  !!(execParamSource.value?.params && Object.keys(execParamSource.value.params).length))
const execModule = computed(() => execParamSource.value?.module)
const overviewEntries = computed(() => tracedParams(execParamSource.value))

// ---- 计划卡早期门禁（仅前端）----
// 模块所需 TIF 张数 vs 已上传张数：不足 → 禁用「确认执行」+ 醒目提示。
// 核心诉求：双时相模块（est_ph/forest/vgt runtask）只传 1 张时，在计划确认前就明确告知
// 「需要双时相」，不委派 planner/vlm、不烧 token、也看不到「lead_review 系统原因终止」。
const planGateModule = computed(() => store.plan?.module || store.pendingWorkflow?.module)
const planFileLimit = computed(() => {
  const m = planGateModule.value
  if (!m) return null
  return requiredFilesFor(m, store.params?.algo || 'runtask')
})
const planFileGateFail = computed(() => {
  const r = planFileLimit.value
  if (!r) return false
  const n = store.uploadFiles?.length || 0
  return n < r.min || (r.max != null && n > r.max)
})
const planFileGateMsg = computed(() => {
  const r = planFileLimit.value
  if (!r) return ''
  const m = planGateModule.value
  const label = getModule(m)?.label || m
  const n = store.uploadFiles?.length || 0
  const need = r.min === r.max ? `恰好 ${r.min}` : `至少 ${r.min}`
  return `「${label}」需要 ${need} 张时相 TIF 影像，当前已上传 ${n} 张，当前影像无法执行该模块。请在上传节点上传 ${r.min} 张对应的时相影像后再确认。`
})

// 计划卡「参数提取（第一步）」条目：仅读各计划状态自身 params（不跨源回退）
function entriesOf(obj) {
  const p = (obj && obj.params) || {}
  return Object.entries(p)
    .filter(([, v]) => v !== undefined && v !== '' && v !== null)
    .map(([k, v]) => [k, typeof v === 'object' ? JSON.stringify(v) : String(v)])
}
const planParamsEntries = computed(() => entriesOf(store.plan))
const wfParamsEntries = computed(() => entriesOf(store.pendingWorkflow))

// 规划参数/其它对象字段的紧凑展示
function fmtObj(obj) {
  if (obj == null) return ''
  if (typeof obj === 'string') return obj
  if (Array.isArray(obj)) return obj.join('，')
  return Object.entries(obj)
    .filter(([, v]) => v !== undefined && v !== '' && v !== null)
    .map(([k, v]) => `${k}=${typeof v === 'object' ? JSON.stringify(v) : v}`)
    .join('，')
}

// 格式化审核建议数组：结构化 {target,value,action} → "目标=值(动作)" 文本
function fmtSuggestions(list) {
  if (!Array.isArray(list)) return list ? String(list) : ''
  return list.map((s) => {
    if (!s || typeof s !== 'object') return String(s)
    const t = s.target || ''
    const action = s.action ? `(${s.action})` : ''
    if (s.value !== undefined && s.value !== null && s.value !== '') return `${t}=${s.value}${action}`
    return `${t}${action}`
  }).filter(Boolean).join('；')
}

const confidenceText = computed(() => {
  const c = store.parseResult?.confidence
  return { high: '置信度高', medium: '置信度中', low: '置信度低' }[c] || ''
})

function buildParseReply(res) {
  // Lead 计划循环：展示计划描述（计划卡片由 store.plan 渲染，含确认按钮）
  if (res.mode === 'plan') {
    return res.plan || '已生成委派计划，请确认。'
  }
  // R1 通用流水线计划：展示计划描述（计划卡片由 store.pendingWorkflow 渲染，含确认/修改）
  if (res.mode === 'plan_workflow') {
    return res.plan || '已生成 AI 工作流计划，请确认或修改。'
  }
  // kb / direct / search 等对话类：直接展示模型回复文本（无参数卡片）
  if (res.mode && res.mode !== 'parse') {
    return res.reply || '（无回复内容）'
  }
  if (!res.module) {
    return res.errors?._message || '未能解析出可用参数，请换一种描述方式。'
  }
  const mod = getModule(res.module)
  const lines = [`已将你的需求解析为：`, `- 模块：${mod?.label || res.module}（${res.module}）`]
  if (res.region?.length) {
    const r = res.region[0]
    lines.push(`- 区域：${r.name}（bbox: ${r.bbox.join(',')}）`)
  }
  const entries = paramEntries.value
  if (entries.length) {
    lines.push(`- 参数：${entries.map(([k, v]) => `${k}=${v}`).join('，')}`)
  } else {
    lines.push('- 参数：暂未提取到')
  }
  lines.push(`- 置信度：${confidenceText.value || res.confidence}`)
  // bbox 本地轻量判断（零 VLM token）+ 参照矢量面精修状态
  const bc = res.bbox_check
  if (bc) {
    lines.push(bc.valid ? `- bbox：已核对（${bc.bbox}）` : `- bbox：${bc.reason}`)
  }
  const vr = res.vector_refinement
  if (vr && !vr.skipped) {
    const n = (g) => { try { return (JSON.parse(g)?.features || []).length } catch { return 0 } }
    const o = n(vr.orig_polygons)
    const r = n(vr.refined_polygons)
    if (vr.degraded) {
      lines.push(`\n⚠ VLM 矢量面精修降级（${vr.reason || '未知原因'}），请核对后决定`)
    } else {
      const confText = { high: '高', medium: '中', low: '低' }[vr.confidence] || vr.confidence
      lines.push(`\nVLM 参照矢量面精修：${o} 面 → ${r} 面（置信度${confText}）`)
    }
  } else if (vr?.skipped) {
    lines.push(`\n（矢量面精修跳过：${vr.reason || '未知原因'}）`)
  }
  if (res.missing_fields?.length) {
    lines.push(`\n⚠ 缺少必填：${res.missing_fields.join('、')}，可在右侧表单补充后提交。`)
  }
  return lines.join('\n')
}

function scrollBottom() {
  nextTick(() => {
    if (listRef.value) listRef.value.scrollTop = listRef.value.scrollHeight
  })
}

// ---- 跨节点追问（ResultNode「追问」）----
// ResultNode 报告面板把追问文本写入 store.pendingQuestion，本节点 watch 到后跳转并发送
watch(
  () => store.pendingQuestion,
  (q) => {
    if (q) {
      const text = store.pendingQuestion
      store.pendingQuestion = null
      send({ text })
    }
  }
)

// ---- 报告就绪自动展开内联面板（Q2=C：report_ready 事件到来，仅在对话节点展开不抢大弹窗）----
watch(
  () => store.reportReadyTick,
  () => { if (store.reportReadyTick && store.report) showReportPanel.value = true }
)

// ---- 对话记忆（长期记忆：恢复/历史/摘要）----
onMounted(() => {
  restoreConversation()
})

async function onManualSummarize() {
  try {
    await manualSummarize()
    ElMessage.success('已手动摘要')
    scrollBottom()
  } catch (e) {
    ElMessage.error(e.message || '手动摘要失败')
  }
}

function onNewConversation() {
  startNewConversation().then(() => {
    ElMessage.success('已开始新会话')
    scrollBottom()
  }).catch((e) => {
    ElMessage.error(e.message || '创建新会话失败')
  })
}

async function onDeleteConv(id) {
  try {
    await removeConversation(id)
    ElMessage.success('已删除会话')
  } catch (e) {
    ElMessage.error(e.message || '删除失败')
  }
}

async function onHistoryCommand(cmd) {
  try {
    await loadConversation(cmd.id)
    ElMessage.success(`已恢复会话 ${cmd.id}`)
    scrollBottom()
  } catch (e) {
    ElMessage.error(e.message || '会话恢复失败')
  }
}

async function send(payload) {
  // 支持跨节点追问（ResultNode「追问」→ store.pendingQuestion）：payload.text 为预填消息
  const text = (payload?.text ?? input.value).trim()
  if (!text || store.aiThinking) return
  input.value = ''
  store.messages.push({ role: 'user', content: text })
  scrollBottom()
  store.aiThinking = true
  const abort = new AbortController()
  currentAbort = abort
  try {
    if (config.LLM_PARSE_ENABLED) {
      const files = store.uploadFiles.map((f) => {
        const raw = f.raw || f
        return { name: raw.name || '', size: raw.size || 0 }
      })
      const cid = await ensureConversation()
      const tifRaw = store.uploadFiles[0]?.raw
      const tifFile = tifRaw instanceof File ? tifRaw : null
      const tifRef = tifFile ? null : (store.uploadFiles[0]?.__previewRef || null)
      const res = await parseParams({
        module: store.moduleLocked ? store.moduleKey : '',
        message: text,
        history: store.messages
          .filter((m) => m.role !== 'system')
          .map(({ role, content }) => ({ role, content }))
          .slice(-8),
        files,
        conversationId: cid,
        tifFile: store.vectorRefineEnabled ? tifFile : null,
        tifRef: store.vectorRefineEnabled ? tifRef : null,
        signal: abort.signal,
      })
      store.conversationId = res.conversation_id || cid
      store.contextPercent = res.context_percent ?? store.contextPercent
      if (res.summary_triggered) {
        store.summaryTriggered = true
        store.messages.push({ role: 'system', content: '系统已将较早对话压缩为摘要，以保持上下文高效。' })
        ElMessage.info('较早对话已自动摘要')
      }
      // 降级/异常告知（如意图识别不可用、向量检索降级等），一律展示给用户，绝不静默
      ;(res.notices || []).forEach((n) => {
        store.messages.push({ role: 'system', content: `⚠ ${n}` })
      })
      if (res.mode === 'plan') {
        applyPlan(res) // Lead 计划循环：填待确认计划卡片（不推算法节点）
      } else if (res.mode === 'plan_workflow') {
        // R1 通用流水线计划提案：渲染待确认卡片（无 run_id，不启动），确认/修改再走
        applyWorkflowPlan(res)
      } else if (res.mode === 'parse') {
        applyParseResult(res)
      } else if (res.mode === 'workflow' && res.run_id) {
        // WorkflowTool 流水线（前端最小配合）：识别 run_id → 自动接续 SSE 执行
        clearParseResult()
        store.workflowRunId = res.run_id
        store.messages.push({ role: 'system', content: `⏳ 工作流「${res.workflow_id}」已排队，正在接续执行…` })
        startWorkflowExecution(res.run_id)
      } else {
        clearParseResult() // 对话类回复不保留参数卡片
      }
      store.messages.push({ role: 'ai', content: buildParseReply(res) })
      loadConversations() // 刷新历史会话列表的条数
    } else {
      const r = await mockReply(text, { moduleKey: store.moduleKey })
      store.messages.push({ role: 'ai', content: r.reply })
      runActions(r.actions)
    }
  } catch (e) {
    // 用户点击「停止」：已中止请求，不降级本地规则引擎，直接提示已停止
    if (e.name === 'AbortError') {
      store.messages.push({ role: 'system', content: '已停止本轮思考' })
      return
    }
    // 后端未配置 LLM / 服务异常 → 降级本地规则引擎
    try {
      const r = await mockReply(text, { moduleKey: store.moduleKey })
      store.messages.push({
        role: 'ai',
        content: `${r.reply}\n\n（智能参数解析服务暂不可用：${e.message}，已降级为本地规则引擎）`,
      })
      runActions(r.actions)
    } catch {
      store.messages.push({ role: 'ai', content: `请求 AI 服务失败：${e.message}` })
    }
  } finally {
    if (currentAbort === abort) currentAbort = null
    store.aiThinking = false
    scrollBottom()
  }
}

// 点击「停止」：断开前端请求 + 通知后端写入取消令牌（后端线程在下一检查点真正中断）
// 执行循环（SSE）进行中时停执行循环（scope=loop，已完成子 agent 结果保留）
function stopThinking() {
  if (store.executing) {
    stopExecution()
    return
  }
  if (!store.aiThinking || !currentAbort) return
  currentAbort.abort()
  cancelParse({ conversationId: store.conversationId, scope: 'round' }).catch(() => {})
}

function confirmAndSubmit() {
  if (!store.uploadReady) {
    ElMessage.warning('请先在「数据准备」节点上传 TIF 影像')
    return
  }
  clearParseResult()
  store.submit()
}

// 通用流水线计划确认（R1）：带 approved_workflow 重发 → 启动流水线（run_id）自动接续 /stream
async function onApproveWorkflow() {
  const res = await approveWorkflow()
  if (!res) return
  store.messages.push({ role: 'ai', content: buildParseReply(res) })
  scrollBottom()
  loadConversations() // 刷新历史会话列表的条数
}

// 执行出结果后，一键生成 AI 报告（四段式）：写入任务 result_data.report 并回显摘要
const reportGenerating = ref(false)
const showReportPanel = ref(false)
const reportQuestionInput = ref('')

// 识别 chat 中的「报告已生成」提示消息（后端推送 ai 消息）：气泡下挂查看/下载报告入口
const isReportMessage = (m) =>
  m && m.role === 'ai' && typeof m.content === 'string' && m.content.includes('已生成报告')

async function onGenerateReport() {
  const tid = store.task?.task_id
  if (!tid || reportGenerating.value) return
  reportGenerating.value = true
  try {
    const task = await generateReport(tid)
    await refreshTask()
    const report = task?.result_data?.report
    store.report = report || null
    if (report?.summary) {
      store.messages.push({ role: 'ai', content: `📄 已生成报告：${report.summary}` })
    } else {
      store.messages.push({ role: 'ai', content: '📄 已生成报告，可在「结果」节点查看完整内容' })
    }
    scrollBottom()
    ElMessage.success('报告已生成')
  } catch (e) {
    ElMessage.error(e.message || '生成报告失败')
  } finally {
    reportGenerating.value = false
  }
}

// ---- 人工复核（对话模式补齐，plan §10.9/UX7）：任务停在 pending_review（转人工待定夺）时，
// ---- 对话结果卡同样提供「人工复核」入口 —— 工作流结果节点已有，对话节点此前缺失（v4 修复）。
const reviewDialog = ref(false)
const reviewBusy = ref(false)
const reviewDecision = ref('approve')
const reviewFeedback = ref('')
const reviewCorrected = ref('')
const evidenceImg = ref('')
const evidenceLoading = ref(false)

const reviewPendingReason = computed(() => store.task?.review_data?.pending_review_reason || '')
const reviewTriggers = computed(() => store.task?.review_data?.triggers || [])

async function openReviewDialog() {
  reviewDecision.value = 'approve'
  reviewFeedback.value = ''
  reviewCorrected.value = ''
  reviewDialog.value = true
  await loadEvidence()
}

async function loadEvidence() {
  if (!store.task?.task_id) return
  evidenceLoading.value = true
  evidenceImg.value = ''
  try {
    const res = await fetchReviewEvidence(store.task.module, store.task.task_id)
    evidenceImg.value = res.image || ''
  } catch {
    evidenceImg.value = ''
  } finally {
    evidenceLoading.value = false
  }
}

async function submitReview() {
  if (!store.task?.task_id) return
  reviewBusy.value = true
  let correctedParams
  if (reviewDecision.value === 'reject' && reviewCorrected.value.trim()) {
    try {
      correctedParams = JSON.parse(reviewCorrected.value)
    } catch {
      ElMessage.error('修正参数必须是合法 JSON 对象')
      reviewBusy.value = false
      return
    }
  }
  try {
    await submitTaskReview(store.task.module, store.task.task_id, {
      decision: reviewDecision.value,
      correctedParams,
      feedback: reviewFeedback.value || '',
    })
    reviewDialog.value = false
    ElMessage.success(reviewDecision.value === 'approve' ? '已通过复核' : '已驳回')
    await refreshTask()
  } catch (e) {
    ElMessage.error(e.message)
  } finally {
    reviewBusy.value = false
  }
}

function onDownloadReportInline() {
  const r = store.report
  if (!r || !store.task) {
    ElMessage.info('暂无报告可下载')
    return
  }
  const lines = []
  const push = (t) => { if (t) lines.push(String(t).trim()) }
  push(`# ${store.task.module || ''} 任务报告 #${store.task.task_id}`)
  push('')
  push(`> 任务状态：${store.task.status}`)
  if (r.generated_at) push(`> 生成时间：${r.generated_at}`)
  push('')
  push('## 结论')
  push(r.summary || '')
  push('')
  if (r.spatial_desc) { push('## 空间分布'); push(r.spatial_desc); push('') }
  if (r.confidence) { push('## 置信度'); push(r.confidence); push('') }
  ;(r.sections || []).forEach((s) => {
    if (s?.heading) { push(`## ${s.heading}`); push(s.content || ''); push('') }
  })
  if ((r.appendix || []).length) {
    push('## 附表')
    r.appendix.forEach((a) => {
      if (a?.title) { push(`### ${a.title}`); push(a.content || ''); push('') }
    })
  }
  const name = `${store.task.module}-task-${store.task.task_id}-report.md`
  const blob = new Blob([lines.join('\n')], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url; a.download = name
  document.body.appendChild(a); a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
  ElMessage.success('报告已下载')
}

function onAskQuestionInline() {
  const text = reportQuestionInput.value.trim()
  if (!text || !store.task) return
  store.pendingQuestion = text
  reportQuestionInput.value = ''
  ElMessage.success('已跳转到 AI 对话节点提问')
}
</script>

<template>
  <div class="chat-node">
    <!-- 对话记忆工具条：上下文百分比 + 手动摘要 / 新会话 / 历史会话 -->
    <div class="chat-toolbar" v-if="store.contextPercent > 0 || store.conversations.length">
      <div class="ctx-bar" v-if="store.contextPercent > 0">
        <el-progress class="ctx-progress" :percentage="Math.round(store.contextPercent)" :stroke-width="6" :show-text="false" />
        <span class="ctx-text">上下文 {{ Math.round(store.contextPercent) }}%</span>
      </div>
      <div class="toolbar-actions">
        <el-button size="small" :disabled="!store.conversationId || store.aiThinking" @click="onManualSummarize">手动摘要</el-button>
        <el-button size="small" :disabled="store.aiThinking" @click="onNewConversation">新会话</el-button>
        <el-dropdown trigger="click" @command="onHistoryCommand" v-if="store.conversations.length">
          <el-button size="small">历史会话<span class="caret">▾</span></el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item v-for="c in store.conversations" :key="c.id" :command="{ id: c.id }">
                <span class="conv-title">{{ c.title || ('会话 ' + c.id) }}</span>
                <span class="conv-meta">{{ c.message_count }} 条</span>
                <span class="conv-del" @click.stop="onDeleteConv(c.id)">删除</span>
              </el-dropdown-item>
              <el-dropdown-item v-if="!store.conversations.length" disabled>暂无历史会话</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
    </div>

    <div class="chat-list" ref="listRef">
      <div v-for="(m, i) in store.messages" :key="i" class="msg" :class="m.role">
        <div class="bubble">{{ m.content }}</div>
        <!-- 「报告已生成」提示处直接给查看入口：气泡下挂 查看完整报告/下载报告 按钮 -->
        <div v-if="isReportMessage(m)" class="msg-report-actions">
          <el-button size="small" type="primary" plain @click="openReportDialog">查看完整报告</el-button>
          <el-button size="small" @click="onDownloadReportInline">下载报告</el-button>
        </div>
      </div>
      <div v-if="store.aiThinking" class="msg ai">
        <div class="bubble typing"><span></span><span></span><span></span></div>
      </div>

      <div v-if="store.parseResult" class="param-card">
        <div class="param-title">
          <span>参数解析结果</span>
          <el-tag size="small" effect="plain" type="success" v-if="confidenceText">{{ confidenceText }}</el-tag>
        </div>
        <div class="param-row" v-for="([k, v], i) in paramEntries" :key="i">
          <span class="param-key">{{ k }}</span>
          <span class="param-val">{{ v }}</span>
        </div>
        <div class="param-missing" v-if="store.parseResult.missing_fields?.length">
          ⚠ 缺失：{{ store.parseResult.missing_fields.join('、') }}
        </div>
        <div class="param-actions">
          <el-button size="small" type="primary" @click="confirmAndSubmit">
            确认并提交
          </el-button>
          <el-button size="small" @click="clearParseResult">清空</el-button>
        </div>
      </div>

      <!-- Lead 委派计划卡片：计划循环产出，确认后进入 SSE 执行循环 -->
      <div v-if="store.plan" class="plan-card">
        <div class="param-title">
          <span>委派计划</span>
          <el-tag size="small" effect="plain" type="warning">待确认</el-tag>
        </div>
        <div class="plan-desc">{{ store.plan.plan }}</div>
        <!-- 方案一：计划第一步即返回 llm_param 提取的模块与参数 -->
        <div class="exec-overview plan-params" v-if="planParamsEntries.length">
          <span class="exec-overview-label">参数提取（第一步）</span>
          <code class="exec-overview-module" v-if="store.plan.module">{{ moduleLabel(store.plan.module) }}</code>
          <div class="exec-overview-params">
            <span class="etp" v-for="([k, v], j) in planParamsEntries" :key="j">
              <i class="etp-key">{{ k }}</i>=<b class="etp-val">{{ v }}</b>
            </span>
          </div>
        </div>
        <!-- 工作流式步骤（类比流水线：解析 → 规划 → 精修 → 执行 → 审核 → 报告可选） -->
        <div class="wf-steps" v-if="store.plan.workflow?.length">
          <div class="wf-step" v-for="(w, i) in store.plan.workflow" :key="i">
            <span class="wf-rail"><span class="wf-dot"></span></span>
            <span class="wf-body">
              <span class="wf-stage">{{ w.stage }}</span>
              <code class="wf-agent" v-if="w.agent">{{ w.agent }}</code>
              <span class="wf-desc">{{ w.desc }}</span>
            </span>
          </div>
        </div>
        <div class="plan-step" v-else v-for="(s, i) in store.plan.steps" :key="i">
          <span class="plan-step-idx">{{ i + 1 }}</span>
          <span class="plan-step-body">
            <code class="plan-agent">{{ s.agent }}</code>
            <span class="plan-task">{{ s.task }}</span>
          </span>
        </div>
        <div v-if="planFileGateFail" class="plan-file-gate">
          <span role="img" aria-label="warning">⚠️</span>
          {{ planFileGateMsg }}
        </div>
        <div class="plan-actions">
          <el-button size="small" type="primary" :disabled="store.executing || planFileGateFail" @click="approveAndExecute">
            确认执行
          </el-button>
          <el-button size="small" @click="cancelPlan">取消计划</el-button>
        </div>
      </div>

      <!-- 通用流水线计划卡片（R1，plan_workflow）：确认 → approved_workflow 启动；修改 → 对话输入 -->
      <div v-if="store.pendingWorkflow" class="plan-card wf-card">
        <div class="param-title">
          <span>AI 工作流计划</span>
          <el-tag size="small" effect="plain" :type="store.pendingWorkflow.revised ? 'warning' : 'success'">
            {{ store.pendingWorkflow.revised ? '已修订，待确认' : '待确认' }}
          </el-tag>
        </div>
        <div class="plan-desc">{{ store.pendingWorkflow.plan }}</div>
        <!-- 方案一：计划第一步即返回 llm_param 提取的模块与参数 -->
        <div class="exec-overview plan-params" v-if="wfParamsEntries.length">
          <span class="exec-overview-label">参数提取（第一步）</span>
          <code class="exec-overview-module" v-if="store.pendingWorkflow.module">{{ moduleLabel(store.pendingWorkflow.module) }}</code>
          <div class="exec-overview-params">
            <span class="etp" v-for="([k, v], j) in wfParamsEntries" :key="j">
              <i class="etp-key">{{ k }}</i>=<b class="etp-val">{{ v }}</b>
            </span>
          </div>
        </div>
        <div class="wf-steps" v-if="store.pendingWorkflow.workflow?.length">
          <div class="wf-step" v-for="(w, i) in store.pendingWorkflow.workflow" :key="i">
            <span class="wf-rail"><span class="wf-dot"></span></span>
            <span class="wf-body">
              <span class="wf-stage">{{ w.stage }}</span>
              <code class="wf-agent" v-if="w.agent">{{ w.agent }}</code>
              <span class="wf-desc">{{ w.desc }}</span>
            </span>
          </div>
        </div>
        <div class="plan-step" v-else v-for="(s, i) in store.pendingWorkflow.steps" :key="i">
          <span class="plan-step-idx">{{ i + 1 }}</span>
          <span class="plan-step-body">
            <code class="plan-agent">{{ s.label || s.node }}</code>
          </span>
        </div>
        <div class="plan-actions">
          <el-button
            size="small"
            type="primary"
            :disabled="store.aiThinking || store.executing"
            @click="onApproveWorkflow"
          >
            {{ store.pendingWorkflow.workflow_id ? '确认执行' : '确认按通用编排执行' }}
          </el-button>
          <el-button size="small" :disabled="store.aiThinking || store.executing" @click="cancelPlan">
            取消计划
          </el-button>
        </div>
        <div class="wf-hint" v-if="store.pendingWorkflow.workflow_id">
          不满意？直接在下方对话输入修改意见即可（仅修订计划，不会立即执行）。
        </div>
      </div>

      <!-- Lead 执行循环进度条：SSE 事件流驱动，展示完整步骤与当前执行步 -->
      <div v-if="store.execProgress.total > 0 || store.execStepStates.length" class="exec-card">
        <div class="exec-head">
          <span class="exec-title">执行循环</span>
          <span class="exec-step">
            {{ store.execProgress.current }}/{{ store.execProgress.total }}
            <span class="exec-status" v-if="!store.executing">（已结束）</span>
          </span>
        </div>
        <el-progress
          :percentage="Math.round(store.execProgress.total ? store.execProgress.current / store.execProgress.total * 100 : 0)"
          :stroke-width="8"
          :status="store.executing ? '' : 'success'"
          class="exec-progress"
        />
        <!-- 执行概览：agent 参数提取结果（模块 + 参数）恒展示，来源优先 parseResult、回退计划卡参数 -->
        <div class="exec-overview" v-if="hasExecParams">
          <span class="exec-overview-label">参数提取</span>
          <code class="exec-overview-module" v-if="execModule">{{ moduleLabel(execModule) }}</code>
          <div class="exec-overview-params">
            <span class="etp" v-for="([k, v], j) in overviewEntries" :key="j">
              <i class="etp-key">{{ k }}</i>=<b class="etp-val">{{ v }}</b>
            </span>
          </div>
        </div>
        <!-- 步骤清单：pending / active / done / failed 四态 + 动态细节 -->
        <div class="exec-steps" v-if="store.execStepStates.length">
          <div
            class="exec-step-item"
            v-for="(s, i) in store.execStepStates"
            :key="i"
            :class="s.state"
          >
            <div class="exec-step-row">
              <span class="exec-dot"></span>
              <span class="exec-step-idx">{{ i + 1 }}</span>
              <code class="exec-step-agent" v-if="s.agent">{{ stepLabel(s.agent) }}</code>
              <span class="exec-step-task" v-if="s.task && s.task !== s.agent">{{ s.task }}</span>
              <span class="exec-step-badge rerun" v-if="s.state === 'active' && s.reruns">
                {{ `重跑中 · 第${s.rerunRound || s.reruns}轮` }}
              </span>
              <span class="exec-step-badge" v-else-if="s.state === 'active'">执行中</span>
              <span class="exec-step-badge done" v-else-if="s.state === 'done'">已完成</span>
              <span class="exec-step-badge skipped" v-else-if="s.state === 'skipped'">已跳过</span>
              <span class="exec-step-badge failed" v-else-if="s.state === 'failed'">已降级</span>
              <span class="exec-step-badge pending" v-else>等待中</span>
            </div>
            <!-- 每步动态细节：参数提取结果 / 规划参数 / 参照面精修 / 执行任务号 -->
            <div class="exec-step-detail" v-if="s.trace">
              <div class="exec-step-extra" v-if="s.agent === 'lead' && store.task?.task_id">
                任务号：{{ store.task.task_id }}<span v-if="store.task.module">（{{ store.task.module }}）</span>
              </div>
              <!-- 参数提取步骤（node=parse / agent=llm_param）：模块 + 具体参数。
                   以 trace.node 判定，覆盖工作流 parse 步（agent 为中文 label）与非委派两种形态 -->
              <template v-else-if="s.trace.params && (s.trace.node === 'parse' || s.agent === 'llm_param')">
                <div class="exec-step-module" v-if="s.trace.module">模块：{{ moduleLabel(s.trace.module) }}</div>
                <div class="exec-step-params" v-if="tracedParams(s.trace).length">
                  <span class="etp" v-for="([k, v], j) in tracedParams(s.trace)" :key="j">
                    <i class="etp-key">{{ k }}</i>=<b class="etp-val">{{ v }}</b>
                  </span>
                </div>
              </template>
              <div class="exec-step-extra" v-else-if="s.trace.plan_params">
                规划参数：{{ fmtObj(s.trace.plan_params) }}
              </div>
              <div class="exec-step-extra" v-else-if="s.trace.task_id">已创建任务 #{{ s.trace.task_id }}</div>
              <div class="exec-step-extra" v-else-if="s.trace.refined_polygons">参照面：已勾画/精修</div>
              <div class="exec-step-summary" v-if="s.trace.summary && s.agent !== 'lead'">{{ s.trace.summary }}</div>
              <div class="exec-step-elapsed" v-if="s.trace.elapsed != null">{{ s.trace.elapsed }}s</div>
              <div class="exec-step-error" v-if="s.trace.error">⚠ {{ s.trace.error }}</div>
            </div>
          </div>
        </div>

        <div class="exec-agent" v-else-if="store.execProgress.agent && store.executing">
          正在委派「{{ stepLabel(store.execProgress.agent) }}」：{{ store.execProgress.task }}
        </div>
        <!-- Lead 审核-重跑环（review_loop）：「结果审核」步骤，逐轮展开未达标标准/建议/下轮修正。
             经 confirm_handler 的确认弹窗（LeadConfirmDialog 复用），用户可批/拒/喂『key=值』反馈。 -->
        <div class="exec-review" v-if="store.reviewRounds.length || store.reviewActive || store.reviewDone">
          <div class="exec-review-head" :class="{ active: !!store.reviewActive }">
            <span class="exec-dot"></span>
            <span class="exec-review-title">结果审核</span>
            <span class="exec-step-badge" v-if="store.reviewActive">审核中 · 第{{ store.reviewActive.round }}轮</span>
            <span class="exec-step-badge done" v-else-if="store.reviewDone">审核通过</span>
          </div>
          <div class="exec-review-rounds" v-if="store.reviewRounds.length">
            <div class="exec-review-round" v-for="(r, i) in store.reviewRounds" :key="i">
              <div class="exec-review-rline">
                <span class="exec-review-rno">第 {{ r.round }} 轮 · 任务#{{ r.taskId }}</span>
                <span class="exec-review-verdict">未达标</span>
              </div>
              <div class="exec-review-triggers" v-if="r.triggers && r.triggers.length">
                标准未达：{{ r.triggers.slice(0, 5).join('；') }}
              </div>
              <div class="exec-review-sug" v-if="r.suggestions && r.suggestions.length">
                建议：{{ fmtSuggestions(r.suggestions) }}
              </div>
              <div class="exec-review-delta" v-if="r.params_delta && Object.keys(r.params_delta).length">
                下轮修正：{{ fmtObj(r.params_delta) }}
              </div>
            </div>
          </div>
          <div class="exec-review-result" v-if="store.reviewDone">
            <span v-if="store.reviewDone.conclusion">结论：{{ store.reviewDone.conclusion }}</span>
            <span v-if="store.reviewDone.source === 'user'" class="exec-review-src">（用户确认接受）</span>
          </div>
        </div>
        <!-- 结果反馈：执行出结果后，可生成/查看 AI 报告（四段式，可折叠面板） -->
        <div class="exec-result" v-if="store.task?.task_id && !store.executing">
          <!-- 报告可见性兜底:普通信号链任务(pending_review 等)report 落在 task.result_data.report,
               可能未写 store.report —— hereReport 统一两者,按钮据此显示 -->
          <div class="exec-result-row">
            <el-button
              size="small" type="primary" plain
              :loading="reportGenerating"
              @click="onGenerateReport"
            >{{ store.report || store.task?.result_data?.report ? '重新生成' : '生成报告' }}</el-button>
            <el-button v-if="store.report || store.task?.result_data?.report" size="small" @click="showReportPanel = !showReportPanel">
              {{ showReportPanel ? '收起报告' : '查看报告' }}
            </el-button>
            <el-button v-if="store.report || store.task?.result_data?.report" size="small" @click="onDownloadReportInline">下载报告</el-button>
            <el-button v-if="store.report || store.task?.result_data?.report" size="small" type="primary" plain @click="openReportDialog">查看完整报告</el-button>
            <!-- v4：对话模式人工复核入口——任务停在 pending_review（转人工待定夺）时，
                 结果卡提供「人工复核」按钮（工作流结果节点已有，对话节点此前缺失）。 -->
            <el-button
              v-if="store.task?.status === 'pending_review'"
              size="small" type="warning" plain
              @click="openReviewDialog"
            >人工复核</el-button>
            <span class="exec-result-hint">结果任务号 {{ store.task.task_id }}</span>
            <span v-if="store.task?.status === 'pending_review'" class="exec-result-hint review">结果待人工复核</span>
          </div>
          <transition name="report-slide">
            <div v-if="showReportPanel && store.report" class="report-panel-inline">
              <div class="report-inline-header">
                <span class="report-inline-title">AI 报告</span>
                <span class="report-inline-time" v-if="store.report.generated_at">{{ store.report.generated_at }}</span>
                <el-button size="small" text @click="showReportPanel = false">关闭</el-button>
              </div>
              <div class="report-inline-summary">{{ store.report.summary || '' }}</div>
              <div v-if="store.report.spatial_desc" class="report-inline-block">
                <div class="report-inline-label">空间分布</div>
                <div class="report-inline-text">{{ store.report.spatial_desc }}</div>
              </div>
              <div v-if="store.report.confidence" class="report-inline-block">
                <div class="report-inline-label">置信度</div>
                <div class="report-inline-text">{{ store.report.confidence }}</div>
              </div>
              <div v-for="(s, i) in (store.report.sections || []).filter(s => s?.heading)" :key="'s'+i" class="report-inline-block">
                <div class="report-inline-label">{{ s.heading }}</div>
                <div class="report-inline-text">{{ s.content }}</div>
              </div>
              <div v-if="(store.report.appendix || []).length" class="report-inline-block">
                <div class="report-inline-label">附表</div>
                <div v-for="(a, i) in store.report.appendix" :key="'a'+i" class="report-inline-appendix">
                  <div class="report-inline-app-title">{{ a.title }}</div>
                  <pre class="report-inline-app-content">{{ a.content }}</pre>
                </div>
              </div>
              <div class="report-inline-actions">
                <el-input
                  v-model="reportQuestionInput" size="small" class="report-inline-q-input"
                  placeholder="追问：如「为什么北岸浓度高？」（跳转到 AI 对话）"
                  @keyup.enter="onAskQuestionInline"
                />
                <el-button size="small" :disabled="!reportQuestionInput.trim()" @click="onAskQuestionInline">追问</el-button>
                <el-button size="small" type="primary" plain @click="openReportDialog">查看完整报告</el-button>
              </div>
            </div>
          </transition>
        </div>
      </div>
    </div>

    <div class="chat-chips">
      <button
        v-for="(c, i) in quickChips" :key="i"
        class="chip" type="button"
        @click="input = c"
      >{{ c }}</button>
    </div>

    <div class="chat-input">
      <el-input
        v-model="input"
        placeholder="描述你的检测需求，例如「分析太湖西北部叶绿素浓度」…"
        @keyup.enter="send"
        :disabled="store.aiThinking || store.executing"
      >
        <template #append>
          <el-button
            v-if="store.aiThinking || store.executing"
            type="danger"
            plain
            @click="stopThinking"
          >停止</el-button>
          <el-button v-else @click="send">发送</el-button>
        </template>
      </el-input>
    </div>

    <!-- 人工复核弹窗（对话模式，v4：pending_review 转人工待定夺时的用户审核入口；
         与工作流结果节点 ResultNode 同款：证据图 + 触发项/建议 + approve/reject/修正参数重跑） -->
    <el-dialog v-model="reviewDialog" title="人工复核" width="640px" :close-on-click-modal="false">
      <div class="review-dlg">
        <div class="evidence-box">
          <img v-if="evidenceImg" :src="evidenceImg" alt="审核证据图（结果面叠加）" class="evidence-img" />
          <span v-else-if="evidenceLoading" class="evidence-empty">证据图加载中…</span>
          <span v-else class="evidence-empty">无法生成证据图（任务无输入影像）</span>
        </div>
        <div v-if="reviewPendingReason" class="review-reason warn">{{ reviewPendingReason }}</div>
        <div v-if="reviewTriggers.length" class="review-list">
          <div v-for="(tr, i) in reviewTriggers" :key="i" class="review-item">
            <el-tag size="small" :type="tr.severity === 'hard' ? 'danger' : 'warning'" effect="plain">{{ tr.rule_id }}</el-tag>
            <span class="review-item-name">{{ tr.name }}</span>
          </div>
        </div>
        <el-radio-group v-model="reviewDecision" style="margin: 8px 0">
          <el-radio value="approve">通过（接受当前结果）</el-radio>
          <el-radio value="reject">驳回</el-radio>
        </el-radio-group>
        <el-input
          v-if="reviewDecision === 'reject'" v-model="reviewCorrected"
          type="textarea" :rows="3" placeholder="修正参数（JSON 对象，可选），如 {&quot;min_polygon&quot;: 800}；留空则仅驳回不重跑"
          class="review-input"
        />
        <el-input v-model="reviewFeedback" placeholder="复核意见（可选）" class="review-input" />
      </div>
      <template #footer>
        <el-button @click="reviewDialog = false">取消</el-button>
        <el-button type="primary" :loading="reviewBusy" @click="submitReview">提交</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.chat-node { display: flex; flex-direction: column; flex: 1; min-height: 0; padding: 14px 18px 18px; }

/* 对话记忆工具条：固定在聊天面板顶部，滚动消息时不随之滚动 */
.chat-toolbar {
  position: sticky;
  top: 0;
  z-index: 5;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin: -14px -18px 0;   /* 抵消 .chat-node 顶部内边距，顶到面板顶部 */
  padding: 12px 18px 10px;
  background: var(--surface);
  border-bottom: 1px solid var(--line);
}
.ctx-bar { display: flex; align-items: center; gap: 8px; flex: 1; min-width: 0; }
.ctx-progress { flex: 1; max-width: 220px; }
.ctx-text { font-size: 11px; color: var(--ink-3); white-space: nowrap; }
.toolbar-actions { display: flex; align-items: center; gap: 6px; }
.caret { font-size: 10px; margin-left: 4px; }
.conv-title { max-width: 140px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; display: inline-block; vertical-align: middle; }
.conv-meta { color: var(--ink-3); font-size: 11px; margin-left: 6px; }
.conv-del { color: var(--clay); margin-left: 8px; cursor: pointer; font-size: 12px; }
.conv-del:hover { text-decoration: underline; }

.chat-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 14px;
  background: var(--surface-2);
  border: 1px solid var(--line-2);
  border-radius: 8px;
}
.msg { display: flex; margin-bottom: 12px; }
.msg.user { justify-content: flex-end; }
.msg.system { justify-content: center; }
.msg.system .bubble {
  background: rgba(128, 128, 128, .08);
  color: var(--ink-3);
  font-size: 12px;
  border-style: dashed;
  max-width: 92%;
}
.bubble {
  max-width: 86%;
  padding: 9px 13px;
  border-radius: 8px;
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
  background: var(--surface);
  border: 1px solid var(--line);
  color: var(--ink);
}
.msg.user .bubble { background: var(--pine); color: #f4f2ea; border: none; }
/* 报告提示消息气泡下的操作行（查看完整报告 / 下载报告） */
.msg-report-actions { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
.typing span {
  display: inline-block;
  width: 6px;
  height: 6px;
  margin-right: 4px;
  border-radius: 50%;
  background: var(--ink-3);
  animation: blink 1s infinite;
}
.typing span:nth-child(2) { animation-delay: .2s; }
.typing span:nth-child(3) { animation-delay: .4s; }
@keyframes blink { 0%, 80%, 100% { opacity: .25; } 40% { opacity: 1; } }

/* 参数解析结果卡片 */
.param-card {
  margin-top: 6px;
  padding: 10px 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-left: 3px solid var(--pine);
  border-radius: 8px;
  font-size: 12px;
}
.param-title { display: flex; align-items: center; justify-content: space-between; font-weight: 600; margin-bottom: 6px; }
.param-row { display: flex; gap: 8px; padding: 2px 0; }
.param-key { color: var(--ink-3); font-family: var(--mono); flex-shrink: 0; }
.param-val { color: var(--ink); word-break: break-all; }
.param-missing { color: var(--clay); margin: 6px 0 4px; }
.param-actions { display: flex; gap: 8px; margin-top: 8px; }

/* Lead 委派计划卡片 */
.plan-card {
  margin-top: 6px;
  padding: 10px 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-left: 3px solid var(--ochre);
  border-radius: 8px;
  font-size: 12px;
}
.plan-desc { color: var(--ink-2); line-height: 1.6; margin: 6px 0 8px; }
.plan-step { display: flex; align-items: center; gap: 8px; padding: 3px 0; }
.plan-step-idx {
  width: 18px; height: 18px; flex-shrink: 0;
  display: inline-flex; align-items: center; justify-content: center;
  border-radius: 50%;
  background: var(--surface-2);
  border: 1px solid var(--line);
  color: var(--ink-3);
  font-size: 11px;
}
.plan-step-body { display: flex; align-items: center; gap: 8px; min-width: 0; }
.plan-agent {
  font-family: var(--mono);
  font-size: 11px;
  color: var(--pine);
  background: var(--surface-2);
  border: 1px solid var(--line-2);
  border-radius: 4px;
  padding: 1px 5px;
  flex-shrink: 0;
}
.plan-task { color: var(--ink); word-break: break-word; }
/* 工作流式计划步骤：竖向时间线，体现「计划 → 结果 → 报告」全链路 */
.wf-steps { display: flex; flex-direction: column; margin: 6px 0 2px; }
.wf-step { display: flex; gap: 8px; min-height: 30px; }
.wf-rail {
  position: relative;
  width: 14px; flex-shrink: 0;
  display: flex; justify-content: center;
}
.wf-rail::before {
  content: "";
  position: absolute;
  top: 14px; bottom: -4px; left: 50%;
  width: 2px; transform: translateX(-50%);
  background: var(--line-2);
}
.wf-step:last-child .wf-rail::before { display: none; }
.wf-dot {
  width: 10px; height: 10px; margin-top: 4px;
  border-radius: 50%;
  background: var(--pine);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--pine) 18%, transparent);
  flex-shrink: 0;
}
.wf-body { display: flex; align-items: baseline; flex-wrap: wrap; gap: 6px; padding-bottom: 6px; }
.wf-stage { font-weight: 600; color: var(--ink); }
.wf-agent {
  font-family: var(--mono); font-size: 11px;
  color: var(--pine); background: var(--surface-2);
  border: 1px solid var(--line-2); border-radius: 4px; padding: 0 5px;
}
.wf-desc { color: var(--ink-3); font-size: 12px; }
.plan-actions { display: flex; justify-content: flex-end; margin-top: 8px; }
.plan-file-gate {
  margin-top: 8px; padding: 8px 10px; border-radius: 6px;
  background: var(--flag-bg, #fef3c7); color: #92400e;
  border: 1px solid #f59e0b; font-size: 12px; line-height: 1.5;
}
.wf-card { border-left-color: var(--pine); }
.wf-hint { margin-top: 8px; padding-top: 8px; border-top: 1px dashed var(--line-2); color: var(--ink-3); font-size: 11px; }

/* Lead 执行循环进度条 */
.exec-card {
  margin-top: 6px;
  padding: 10px 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-left: 3px solid var(--pine);
  border-radius: 8px;
  font-size: 12px;
}
.exec-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 6px; }
.exec-title { font-weight: 600; }
.exec-step { font-family: var(--mono); color: var(--ink-3); }
.exec-status { color: var(--ink-3); font-size: 11px; }
.exec-progress { margin-bottom: 8px; }
.exec-steps { display: flex; flex-direction: column; gap: 4px; margin-top: 2px; }
.exec-step-item {
  display: flex;
  flex-direction: column;
  padding: 5px 8px;
  border-radius: 6px;
  background: var(--surface-2);
  border: 1px solid var(--line-2);
  font-size: 12px;
  color: var(--ink-2);
}
.exec-step-row {
  display: flex;
  align-items: center;
  gap: 7px;
}
.exec-dot {
  width: 8px; height: 8px; flex-shrink: 0;
  border-radius: 50%;
  background: var(--ink-3);
  opacity: .5;
}
.exec-step-idx { font-family: var(--mono); font-size: 11px; color: var(--ink-3); width: 14px; flex-shrink: 0; }
.exec-step-agent {
  font-family: var(--mono);
  font-size: 11px;
  color: var(--pine);
  background: var(--surface);
  border: 1px solid var(--line-2);
  border-radius: 4px;
  padding: 1px 5px;
  flex-shrink: 0;
}
.exec-step-task { color: var(--ink); word-break: break-word; flex: 1; min-width: 0; }
.exec-step-badge {
  flex-shrink: 0;
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid var(--line);
  color: var(--ink-3);
}
/* 执行概览：agent 参数提取结果 */
.exec-overview {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 10px;
  margin-bottom: 8px;
  padding: 5px 8px;
  background: var(--surface-2);
  border: 1px solid var(--line-2);
  border-radius: 6px;
  font-size: 11px;
}
.exec-overview-label { color: var(--ink-3); flex-shrink: 0; }
.exec-overview-module {
  font-family: var(--mono);
  font-size: 11px;
  color: #7a5f1e;
  background: var(--surface);
  border: 1px solid color-mix(in srgb, var(--ochre) 45%, var(--line-2));
  border-radius: 4px;
  padding: 1px 5px;
}
.exec-overview-params { display: flex; flex-wrap: wrap; gap: 4px 8px; }

/* 每步动态细节：执行结果 / 参数提取 / 规划参数 / 参照面 */
.exec-step-detail {
  margin-top: 3px;
  padding-top: 3px;
  border-top: 1px dashed var(--line-2);
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
  font-size: 11px;
  color: var(--ink-2);
  line-height: 1.6;
}
.exec-step-module { color: var(--ink); font-weight: 600; }
.exec-step-extra { color: var(--ink-3); }
.exec-step-params { display: flex; flex-wrap: wrap; gap: 4px 8px; }
.etp-key { font-style: normal; color: var(--ink-3); font-family: var(--mono); }
.etp-val { color: var(--pine); font-family: var(--mono); font-weight: 500; }
.exec-step-error { color: var(--clay); width: 100%; }
.exec-step-item.active {
  border-color: var(--pine);
  background: color-mix(in srgb, var(--pine) 10%, var(--surface-2));
}
.exec-step-item.active .exec-dot { background: var(--pine); opacity: 1; animation: blink 1s infinite; }
.exec-step-item.active .exec-step-badge { color: var(--pine); border-color: var(--pine); }
.exec-step-item.active .exec-step-badge.rerun { color: #d97706; border-color: #d97706; }
.exec-step-item.done .exec-step-badge.rerun { display: none; }
.exec-step-item.done .exec-dot { background: var(--pine); opacity: .9; }
.exec-step-item.done .exec-step-badge.done { color: var(--pine); border-color: var(--pine); }
.exec-step-item.failed { border-color: var(--clay); background: color-mix(in srgb, var(--clay) 10%, var(--surface-2)); }
.exec-step-item.failed .exec-dot { background: var(--clay); opacity: 1; }
.exec-step-item.failed .exec-step-badge.failed { color: var(--clay); border-color: var(--clay); }
.exec-step-item.skipped .exec-dot { background: var(--ink-3); opacity: .7; }
.exec-step-item.skipped .exec-step-badge.skipped { color: var(--ink-3); border-color: var(--ink-3); }

/* ---------- Lead 审核-重跑环「结果审核」步骤 ---------- */
.exec-review {
  margin-top: 8px;
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 8px 10px;
  background: var(--surface-2);
}
.exec-review-head { display: flex; align-items: center; gap: 6px; }
.exec-review-head .exec-dot {
  width: 7px; height: 7px; border-radius: 50%;
  background: var(--ink-3); opacity: .7; flex-shrink: 0;
}
.exec-review-head.active .exec-dot { background: var(--pine); animation: blink 1s infinite; }
.exec-review-title { font-size: 12px; font-weight: 600; color: var(--ink); }
.exec-review-rounds { margin-top: 6px; display: flex; flex-direction: column; gap: 5px; }
.exec-review-round {
  border-left: 2px solid var(--clay);
  padding: 4px 8px;
  background: color-mix(in srgb, var(--surface) 60%, transparent);
  border-radius: 0 4px 4px 0;
}
.exec-review-rline { display: flex; align-items: center; gap: 6px; }
.exec-review-rno { font-family: var(--mono); font-size: 11px; color: var(--ink-2); }
.exec-review-verdict {
  font-size: 10px; color: var(--clay);
  border: 1px solid var(--clay); border-radius: 3px; padding: 0 5px; letter-spacing: .06em;
}
.exec-review-triggers { font-size: 11px; color: var(--clay); margin-top: 3px; }
.exec-review-sug { font-size: 11px; color: var(--ink-2); margin-top: 3px; }
.exec-review-delta { font-size: 11px; color: var(--ochre); margin-top: 3px; word-break: break-word; }
.exec-review-result { margin-top: 6px; font-size: 12px; color: var(--ink); }
.exec-review-src { color: var(--ink-3); }
.exec-agent { color: var(--ink-2); }

/* 每步动态细节：完成摘要 / 耗时 */
.exec-step-summary { color: var(--ink-2); word-break: break-word; }
.exec-step-elapsed { font-family: var(--mono); color: var(--ink-3); margin-left: auto; }

.chat-chips { display: flex; flex-wrap: wrap; gap: 6px; padding: 10px 0 8px; }
.chip {
  appearance: none;
  font-family: inherit;
  font-size: 12px;
  color: var(--ink-2);
  background: transparent;
  border: 1px solid var(--line);
  border-radius: 999px;
  padding: 3px 12px;
  cursor: pointer;
  transition: border-color .2s ease, color .2s ease;
}
.chip:hover { border-color: var(--pine); color: var(--pine); }
.chat-input { margin-top: 2px; }

/* 执行结果行 */
.exec-result-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.exec-result-hint { color: var(--ink-3); font-size: 12px; }
.exec-result-hint.review { color: #b7791f; background: rgba(183, 121, 31, .08); border: 1px solid rgba(183, 121, 31, .35); border-radius: 4px; padding: 1px 6px; }

/* 人工复核弹窗（v4 对话模式补齐，与 ResultNode 同款） */
.review-dlg { display: flex; flex-direction: column; gap: 8px; }
.evidence-box {
  border: 1px solid var(--line-2); border-radius: 6px; overflow: hidden;
  background: var(--surface-2); min-height: 120px;
  display: flex; align-items: center; justify-content: center;
}
.evidence-img { max-width: 100%; max-height: 320px; display: block; }
.evidence-empty { color: var(--ink-3); font-size: 12px; }
.review-reason { margin: 4px 0; font-size: 12px; color: var(--ink-2); }
.review-reason.warn { color: #b7791f; }
.review-list { display: flex; flex-direction: column; gap: 4px; margin: 6px 0; max-height: 160px; overflow: auto; }
.review-item { display: flex; align-items: center; gap: 8px; font-size: 12px; }
.review-item-name { color: var(--ink-2); }
.review-input { margin-top: 4px; }

/* 可折叠报告面板 */
.report-panel-inline {
  margin-top: 10px;
  padding: 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-left: 3px solid var(--pine);
  border-radius: 8px;
  font-size: 12px;
}
.report-inline-header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.report-inline-title { font-weight: 600; font-size: 13px; }
.report-inline-time { color: var(--ink-3); font-size: 11px; margin-left: auto; }
.report-inline-summary { font-size: 13px; font-weight: 600; color: var(--ink); line-height: 1.6; }
.report-inline-block { margin-top: 8px; }
.report-inline-label { font-size: 12px; color: var(--ink-3); margin-bottom: 2px; }
.report-inline-text { font-size: 13px; color: var(--ink-2); line-height: 1.7; word-break: break-word; }
.report-inline-appendix { margin-top: 6px; }
.report-inline-app-title { font-size: 12px; color: var(--ink-2); }
.report-inline-app-content {
  margin: 4px 0 0; padding: 8px 10px;
  background: var(--surface-2); border: 1px solid var(--line-2); border-radius: 6px;
  font-family: var(--mono); font-size: 11px; color: var(--ink-2);
  white-space: pre-wrap; word-break: break-word; overflow: auto; max-height: 200px;
}
.report-inline-actions { display: flex; align-items: center; gap: 8px; margin-top: 10px; }
.report-inline-q-input { flex: 1; min-width: 0; }

/* 面板展开/收起动画 */
.report-slide-enter-active,
.report-slide-leave-active {
  transition: max-height .3s ease, opacity .25s ease, margin-top .25s ease;
  overflow: hidden;
}
.report-slide-enter-from,
.report-slide-leave-to {
  max-height: 0;
  opacity: 0;
  margin-top: 0;
}
.report-slide-enter-to,
.report-slide-leave-from {
  max-height: 800px;
  opacity: 1;
}
</style>
