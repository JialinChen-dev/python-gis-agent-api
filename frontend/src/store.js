import { reactive, computed } from 'vue'
import { ElMessage } from 'element-plus'
import {
  submitTask, fetchTask,
  listConversations, createConversation, getConversation,
  deleteConversation as deleteConversationApi, summarizeConversation,
  refineVector, streamExecution, confirmPoint, cancelParse, uploadPreview,
  parseParams, generateReport,
} from './api'
import { MODULES, getModule } from './modules'
import config from './config'

const HISTORY_KEY = 'ai_workflow_history'
const CONV_KEY = 'ai_workflow_conversation'
const REFINE_PREF_KEY = 'bbox_refine_enabled'
const UPLOADS_KEY = 'ai_workflow_uploads'
const LAST_TASK_KEY = 'ai_workflow_last_task'

// VLM bbox 精修开关偏好（默认开启；localStorage 持久化，'1'/'0'，缺省 true）
function loadBboxRefinePref() {
  const v = localStorage.getItem(REFINE_PREF_KEY)
  return v === null ? true : v === '1'
}

function loadHistory() {
  try {
    return JSON.parse(localStorage.getItem(HISTORY_KEY) || '[]')
  } catch {
    return []
  }
}

function saveHistory(list) {
  localStorage.setItem(HISTORY_KEY, JSON.stringify(list.slice(0, 20)))
}

function loadConvId() {
  const v = localStorage.getItem(CONV_KEY)
  const n = v ? Number(v) : null
  return n && n > 0 ? n : null
}

function saveConvId(id) {
  if (id) localStorage.setItem(CONV_KEY, String(id))
  else localStorage.removeItem(CONV_KEY)
}

// 对话执行任务的刷新恢复落点：lead_exec/report_ready/review_done 记 {module, task_id}，
// 页面载入时 restoreLastTask 拉任务终态（含 result_data.report）回填 store——
// 否则对话执行的任务刷新后 store.task/report 全空，报告/下载入口彻底消失（518 反馈）。
function saveLastTask(module, taskId) {
  if (!module || !taskId) return
  try {
    localStorage.setItem(LAST_TASK_KEY, JSON.stringify({ module, task_id: taskId }))
  } catch { /* 配额满忽略 */ }
}

function loadLastTask() {
  try {
    const v = JSON.parse(localStorage.getItem(LAST_TASK_KEY) || 'null')
    return v && v.module && v.task_id ? v : null
  } catch {
    return null
  }
}

// ---- 上传文件持久化（刷新恢复，走 preview 落盘 ref + file_refs 免二次上传）----
// data URL 累计超预算时丢弃 url（保留 ref 仍可提交执行），localStorage 配额满则整体降级仅存 ref。
const UPLOADS_URL_BUDGET = 3_500_000

function loadUploads() {
  try {
    const list = JSON.parse(localStorage.getItem(UPLOADS_KEY) || '[]')
    return Array.isArray(list) ? list : []
  } catch {
    return []
  }
}

function saveUploads(list) {
  const meta = []
  let urlBytes = 0
  for (const f of list) {
    if (!f?.__previewRef) continue
    const url = f.__preview?.url || null
    const m = {
      name: f.name,
      size: f.size || 0,
      ref: f.__previewRef,
      bounds: f.__preview?.bounds || null,
      width: f.__preview?.width || null,
      height: f.__preview?.height || null,
      url,
    }
    if (url) {
      if (urlBytes + url.length > UPLOADS_URL_BUDGET) m.url = null
      else urlBytes += url.length
    }
    meta.push(m)
  }
  try {
    localStorage.setItem(UPLOADS_KEY, JSON.stringify(meta))
  } catch {
    try {
      localStorage.setItem(UPLOADS_KEY, JSON.stringify(meta.map((m) => ({ ...m, url: null }))))
    } catch { /* 配额满放弃持久化（仅影响刷新恢复，不阻断流程）*/ }
  }
}

function defaultParams(moduleKey) {
  const m = getModule(moduleKey)
  const p = {}
  for (const field of m.params) {
    if (field.default !== undefined) p[field.key] = field.default
  }
  return p
}

export const store = reactive({
  // ---- 节点状态: inactive / ready / running / done / failed ----
  nodeStatus: {
    chat: 'done',
    upload: 'inactive',
    algorithm: 'inactive',
    detect: 'preview',
    refine: 'ready',
    result: 'inactive',
  },

  // ---- 数据准备节点 ----
  uploadFiles: [],
  uploadVersion: 0,

  // ---- 算法区域精修（VLM 参照矢量面精修，开关默认开启）----
  vectorRefineEnabled: loadBboxRefinePref(),  // 沿用 localStorage 键 bbox_refine_enabled
  // 最近一次 parse 的 vector_refinement（skipped 也存，便于节点展示）
  vectorRefinement: null,
  // 自动精修进行中（参数+图像就绪后自动启动，去重/防抖）
  refiningRefine: false,
  // bbox 轻量校验结果（parse 响应 bbox_check）
  bboxCheck: null,
  // 本次精修是否已确认/放弃（已确认则执行不再弹框）
  refineConfirmed: false,
  // 确认用精修面时暂存的 GeoJSON FeatureCollection 字符串，submit 时透传 params.refine_vector
  refineVector: null,
  // SSE 逐帧矢量勾画实时快照（ResultViewer 缩略图叠加动画；瞬时不持久化，断连可丢）
  vectorProgress: null,
  // 审核-重跑环状态（Lead 直属 review_loop SSE 事件消费）：
  // reviewActive=当前正在审核的任务 {round,taskId,verdict}；reviewRounds=每轮记录；
  // reviewDone=最终 {taskId,conclusion,verdict}。供执行卡「结果审核」步骤逐轮展示。
  reviewActive: null,
  reviewRounds: [],
  reviewDone: null,
  // 执行循环最终勾画/精修结果面（done 时从 vlm_vector trace.refined_polygons 落一份，
  // 轮询任务时据 params.refine_vector 刷新 → 结果接入缩略图叠加）
  resultRefineVector: null,
  // 执行前确认弹窗状态（RefineConfirmDialog.vue 消费；askRefineDecision 设置，settle 回传决策）
  refinePending: { visible: false, ref: null, module: null, tifFile: null, province: null, areaName: null, resolve: null },

  // ---- 算法执行节点 ----
  moduleKey: 'water_auto',
  // 模块是否已被用户/大模型明确锁定（锁定后 parse 才把当前模块作为提示传入）
  moduleLocked: false,
  params: defaultParams('water_auto'),
  extraFiles: {},

  // ---- 阶段一：AI 参数解析结果（头节点参数卡片）----
  parseResult: null,

  // ---- Lead 双循环编排（plan §8：计划循环 + 执行循环）----
  // 待确认委派计划（parse 响应 mode=plan 时填充；确认后进入 SSE 执行循环）
  plan: null,
  // WorkflowTool 通用流水线待确认计划（parse 响应 mode=plan_workflow 时填充；R1，无 run_id）：
  // 确认 → approveWorkflow（approved_workflow）真正启动；修改 → 下方对话输入修订
  pendingWorkflow: null,
  // WorkflowTool 流水线运行号（assistant 消息 mode=workflow 时填充，前端自动接续 /stream）
  workflowRunId: null,
  // 执行循环进行中（SSE /stream 长连接）
  executing: false,
  execAbort: null,
  // 执行进度（进度条）：{ current, total, agent, task }
  execProgress: { current: 0, total: 0, agent: '', task: '' },
  // 执行循环步骤列表（计划 steps 拷入，执行中逐项标记状态）：[{agent, task, state}]
  // state: 'pending' | 'active' | 'done' | 'failed'
  execStepStates: [],
  // 当前正在执行的步骤索引（agent_started 时置 active，agent_finished 时置 done 并 +1）
  execStepIndex: 0,
  // 委派轨迹（agent_trace，SSE agent_trace 事件累积）
  execTrace: [],
  // 执行循环确认点弹窗（SSE agent_confirm_request；LeadConfirmDialog.vue 消费）
  leadConfirmPending: { visible: false, confirmId: null, question: '', options: [], resolve: null },

  // ---- 任务 ----
  task: null,
  report: null,
  polling: false,
  // 大报告弹窗（ReportDialog.vue）：显隐 + 报告就绪内联自动展开信号（AiChatNode watch 消费）
  reportDialogVisible: false,
  reportReadyTick: 0,
  history: loadHistory(),

  // ---- AI 对话（头节点）----
  messages: [
    {
      role: 'ai',
      content: '你好，我是遥感影像智能检测工作流助手。可以帮你完成影像检测任务，例如：「帮我做叶绿素浓度反演」或「查询任务 3 的状态」。',
    },
  ],
  aiThinking: false,

  // ---- 跨节点追问（report_qa）：ResultNode「追问」写入，AiChatNode watch 消费跳转到对话 ----
  pendingQuestion: null,

  // ---- 对话记忆（长期记忆：MySQL 会话持久化）----
  conversationId: loadConvId(),
  conversations: [],
  contextPercent: 0,
  summary: '',
  summaryTriggered: false,

  // ---- computed 派生状态 ----
  currentModule: computed(() => getModule(store.moduleKey)),
  uploadReady: computed(() => store.uploadFiles.length > 0),
  algorithmReady: computed(() => store.uploadReady && !!store.moduleKey),
})

// ---------------- AI 动作执行 ----------------
export function runActions(actions) {
  if (!actions || !actions.length) return
  for (const act of actions) {
    if (act.type === 'setModule') {
      setModule(act.value)
      pushNode('algorithm')
      ElMessage.success(`已自动选择模块：${getModule(act.value)?.label || act.value}`)
    } else if (act.type === 'setParams') {
      Object.assign(store.params, act.value)
      ElMessage.success('已自动填充 AI 建议参数')
    } else if (act.type === 'hint') {
      ElMessage.info(act.value)
    }
  }
}

export function setModule(key) {
  if (!getModule(key)) return
  store.moduleKey = key
  store.moduleLocked = true
  store.params = defaultParams(key)
  store.extraFiles = {}
  syncVgtAlgoByFileCount()
}

// vgt_des 草地破坏：按影像张数自动切 algo——1 张 → indextask（单时相指标），≥2 张 → runtask（双时相变化检测）。
// 与 AlgorithmNode.requiredFiles 分支一致（1→{1,1}、2→{2,2}），保证上传/模块变化时门禁与执行参数同步。
export function syncVgtAlgoByFileCount() {
  if (store.moduleKey !== 'vgt_des') return
  store.params.algo = (store.uploadFiles || []).length >= 2 ? 'runtask' : 'indextask'
}

export function setParams(partial) {
  Object.assign(store.params, partial)
}

// 算法区域精修开关：写入偏好并同步 rail 状态（不主动清已有精修，避免误删）
export function setVectorRefineEnabled(val) {
  store.vectorRefineEnabled = val
  localStorage.setItem(REFINE_PREF_KEY, val ? '1' : '0')
  store.nodeStatus.refine = val ? 'ready' : 'inactive'
}

export function applyParseResult(result) {
  if (!result) return
  // kb / direct / search 等对话类结果不填充参数表单、不推算法/结果节点
  if (result.mode && result.mode !== 'parse') return
  if (result.module && getModule(result.module)) {
    setModule(result.module)
  }
  if (result.params) {
    Object.assign(store.params, result.params)
  }
  // 矢量面精修元数据 + bbox 轻量校验独立存，供新节点展示与执行前确认；每轮解析重置确认态
  store.vectorRefinement = result.vector_refinement || null
  store.bboxCheck = result.bbox_check || null
  store.refineVector = null
  store.refineConfirmed = false
  // 新一轮解析清掉可能残留的弹窗状态（避免 resolve 悬挂）
  if (store.refinePending?.visible) {
    store.refinePending.visible = false
    store.refinePending.resolve = null
  }
  pushNode('algorithm')
  pushNode('result')
  store.parseResult = result
  if (result.missing_fields?.length) {
    ElMessage.warning(`参数缺少：${result.missing_fields.join('、')}，可在表单中补充`)
  } else {
    ElMessage.success('已自动填充 AI 解析参数')
  }
}

export function clearParseResult() {
  store.parseResult = null
}

// ---------------- Lead 双循环编排（plan §8）----------------
// 恢复条目（刷新恢复，无 raw File，仅 __previewRef=preview 落盘 TIF 路径）经 tif_ref 复用
// TIF 免二次上传；新上传条目（有 raw File）走 tif_file。主影像=首张（前期/基线）供
// vlm/planner；全量时相（tifFiles/tifRefs）供后端建任务收 input_files（双时相/多时相）。
function resolveTifPayload() {
  const files = store.uploadFiles || []
  const first = files[0] || {}
  const primaryRaw = first.raw instanceof File ? first.raw : null
  const primaryRef = !primaryRaw ? (first.__previewRef || null) : null
  const tifFiles = files.filter((f) => f.raw instanceof File).map((f) => f.raw)
  const tifRefs = files.filter((f) => !(f.raw instanceof File) && f.__previewRef).map((f) => f.__previewRef)
  return { tifFile: primaryRaw, tifRef: primaryRef, tifFiles, tifRefs }
}
// applyPlan：parse 响应 mode=plan 时填充待确认计划（不填参数卡片、不推算法节点）
// 方案一：计划卡第一步即返回 llm_param 提取的 module/params，随计划存下供卡片与执行概览展示。
export function applyPlan(res) {
  if (!res || res.mode !== 'plan') return
  store.plan = {
    plan: res.plan,
    steps: res.steps || [],
    workflow: res.workflow || null,
    awaiting_approval: res.awaiting_approval,
    module: res.module,
    params: res.params || {},
    confidence: res.confidence,
    missing_fields: res.missing_fields || [],
  }
  store.parseResult = null
}

// applyWorkflowPlan：WorkflowTool 通用流水线计划提案（parse 响应 mode=plan_workflow，R1）。
// 无 run_id → 仅登记待确认计划（含 workflow_id/inputs/plan/steps），前端据此渲染确认卡片，
// 绝不静默启动；确认/修改走 approveWorkflow / 对话输入。
export function applyWorkflowPlan(res) {
  if (!res || res.mode !== 'plan_workflow') return
  store.pendingWorkflow = {
    workflow_id: res.workflow_id || '',
    inputs: res.inputs || {},
    plan: res.plan,
    steps: res.steps || [],
    workflow: res.workflow || null,
    awaiting_approval: res.awaiting_approval,
    revised: !!res.revised,
    module: res.module,
    params: res.params || {},
    confidence: res.confidence,
    missing_fields: res.missing_fields || [],
  }
  store.parseResult = null
  store.plan = null
}

// approveWorkflow：用户确认通用流水线计划（R1）→ 带 approved_workflow 重发 parse 真正启动。
// 返回 parse 响应（供调用方 buildParseReply 渲染 AI 回复）；workflow_id 为空（确认「按通用
// 编排执行」）后端回退通用 parse。启动成功返回 mode=workflow+run_id → 自动接续 /stream。
export async function approveWorkflow() {
  const wf = store.pendingWorkflow
  if (!wf || store.executing) {
    if (!wf) ElMessage.info('暂无待确认的 AI 工作流计划')
    return null
  }
  if (store.aiThinking) return null
  const confirmText = '确认执行该 AI 工作流计划'
  const cid = await ensureConversation()
  const { tifFile, tifRef, tifFiles, tifRefs } = resolveTifPayload()
  store.messages.push({ role: 'user', content: confirmText })
  store.aiThinking = true
  try {
    const res = await parseParams({
      module: store.moduleLocked ? store.moduleKey : '',
      message: confirmText,
      conversationId: cid,
      tifFile: store.vectorRefineEnabled ? tifFile : null,
      tifRef: store.vectorRefineEnabled ? tifRef : null,
      tifFiles: store.vectorRefineEnabled ? tifFiles : [],
      tifRefs: store.vectorRefineEnabled ? tifRefs : [],
      approvedWorkflow: { workflow_id: wf.workflow_id || '', inputs: wf.inputs || {} },
    })
    store.conversationId = res.conversation_id || cid
    store.contextPercent = res.context_percent ?? store.contextPercent
    if (res.summary_triggered) {
      store.summaryTriggered = true
      store.messages.push({ role: 'system', content: '系统已将较早对话压缩为摘要，以保持上下文高效。' })
    }
    ;(res.notices || []).forEach((n) => store.messages.push({ role: 'system', content: `⚠ ${n}` }))
    if (res.mode === 'workflow' && res.run_id) {
      // 流水线已启动：清掉计划卡片，自动接续 SSE 执行
      store.pendingWorkflow = null
      store.workflowRunId = res.run_id
      store.messages.push({ role: 'system', content: `⏳ 工作流「${res.workflow_id}」已启动，正在接续执行…` })
      startWorkflowExecution(res.run_id)
    } else if (res.mode === 'plan_workflow') {
      // 后端仍返回待确认（罕见）：覆盖展示
      applyWorkflowPlan(res)
    } else if (res.mode === 'plan') {
      applyPlan(res)
    } else if (res.mode === 'parse') {
      applyParseResult(res)
    } else {
      clearParseResult()
    }
    return res
  } catch (e) {
    store.messages.push({ role: 'system', content: `⚠ 确认操作失败：${e.message}` })
    return null
  } finally {
    store.aiThinking = false
  }
}

// handleStreamEvent：处理 SSE /stream 事件流（进度 / 轨迹 / 确认点 / 完成）
export function handleStreamEvent(ev) {
  switch (ev.event) {
    case 'workflow_started':
      // WorkflowTool 流水线启动（首事件）：以节点数为进度总量
      store.workflowRunId = ev.run_id || store.workflowRunId
      store.execProgress = { current: 0, total: (ev.steps || []).length, agent: '', task: '' }
      // 计划步骤拷入执行步骤状态表（按节点 label/agent 展示）
      store.execStepStates = (ev.steps || []).map((s) => ({
        agent: s.agent || s.label || s.node || (typeof s === 'string' ? s : ''),
        task: s.task || s.label || s.node || (typeof s === 'string' ? s : ''),
        state: 'pending',
        trace: null,
      }))
      store.execStepIndex = 0
      // 启动信息由执行循环卡片动态渲染，不再刷聊天消息
      break
    case 'agent_started': {
      // 并行委派 + 确认重跑会「回跳/乱序」，用事件携带的 index 定位该步骤（勿用自增指针，
      // 否则 agent_rerun 置 active 后真正 agent_finished 到达时会被错位指针指向别处，绿色框/完成标记不同步）。
      const step = Number.isInteger(ev.index) ? store.execStepStates[ev.index] : store.execStepStates[store.execStepIndex]
      if (step) step.state = 'active'
      store.execProgress = {
        current: store.execProgress.current + 1,
        total: store.execProgress.total,
        agent: ev.agent,
        task: ev.task,
      }
      // 进度与当前执行步已由执行循环卡片动态渲染，不再刷聊天消息
      break
    }
    case 'agent_finished': {
      const step = Number.isInteger(ev.index) ? store.execStepStates[ev.index] : store.execStepStates[store.execStepIndex]
      if (step) step.state = ev.ok ? 'done' : 'failed'
      // 仅当事件不带 index（旧/worfklow 无 index 路径）回退指针自增；带 index 时精准落位，无需推进
      if (!Number.isInteger(ev.index)) store.execStepIndex++
      // 完成态体现在卡片步骤徽标，不再刷聊天消息
      break
    }
    case 'agent_confirm_request':
      // 确认点：弹窗询问用户（LeadConfirmDialog.vue 消费）
      // content：可选扩展（R2 VLM 精修确认门）——orig/refined 预览图 base64 + 面数/置信度
      store.leadConfirmPending = {
        visible: true,
        confirmId: ev.confirm_id,
        question: ev.question,
        options: ev.options || [],
        content: ev.content || null,
        resolve: null,
      }
      break
    case 'agent_trace':
      store.execTrace.push(ev)
      // 把委派轨迹细节回填到对应该 index 的执行步骤（卡片原位渲染参数/规划/精修结果）
      {
        const st = store.execStepStates[ev.index]
        if (st) {
          st.trace = ev
          if (ev.agent) st.agent = ev.agent
          if (ev.task) st.task = ev.task
          if (ev.status) {
            st.state =
              ev.status === 'ok' ? 'done'
                : ev.status === 'skipped' ? 'skipped'
                  : (ev.status === 'degraded' || ev.status === 'cancelled' ? 'failed' : st.state)
          }
        }
        // 工作流/委派路径建任务（无 lead_exec 事件）：trace 带 task_id 时落 store.task——
        // 否则 done 后不启动轮询，审核/报告全在后台静默完成，前端报告/下载入口恒空（519 根因）
        if (ev.task_id) {
          const module = ev.module || store.task?.module || store.moduleKey
          if (!store.task?.task_id || store.task.task_id !== ev.task_id) {
            store.task = { ...(store.task || {}), task_id: ev.task_id, module, status: store.task?.status || 'pending' }
            saveLastTask(module, ev.task_id)
          }
        }
      }
      break
    case 'agent_rerun':
      // 用户对确认点提交修改建议 → 后端该步骤带反馈重跑；卡片回到「重跑中 · 第N轮」。
      // 不计入 execProgress.current（由 agent_started/agent_finished 驱动，避免进度超 100%）。
      {
        const st = store.execStepStates[ev.index]
        if (st) {
          st.state = 'active'
          st.reruns = (st.reruns || 0) + 1
          st.rerunRound = ev.round || st.reruns
        }
      }
      break
    case 'vector_progress':
      // VLM 工具循环逐帧快照（bbox 彩框 + 勾画面逐帧动画）→ 存 store 供 ResultViewer 叠加
      // n：当前面数（features 数，缺省由几何推断），LIVE 视图文本步进与兜底小地图用
      {
        const _gj = ev.geojson
        const _n = Array.isArray(_gj?.features) ? _gj.features.length
          : (typeof ev.n === 'number' ? ev.n : 0)
        store.vectorProgress = {
          index: ev.index, action: ev.action, args: ev.args || null,
          geojson: _gj || null, bbox: ev.bbox || null, n: _n,
        }
      }
      break
    case 'lead_exec':
      // Lead 直属执行产出算法任务：记录 task_id 供结果反馈与生成报告使用
      if (ev.task_id) {
        store.task = { task_id: ev.task_id, module: ev.module, status: ev.status || 'pending' }
        saveLastTask(ev.module, ev.task_id)
        // 执行循环步骤表追加「执行算法任务」一步并标记完成（计划必有结果）
        const leadStep = store.execStepStates.find((s) => s.agent === 'lead')
        if (!leadStep) {
          store.execStepStates.push({ agent: 'lead', task: ev.task || '执行算法任务', state: 'done', trace: { ...ev, task_id: ev.task_id, module: ev.module } })
          store.execStepIndex = store.execStepStates.length
        } else {
          leadStep.state = 'done'
          leadStep.trace = { ...(leadStep.trace || {}), ...ev, task_id: ev.task_id }
        }
        // 执行结果与任务号由卡片「生成报告」区承载，不再刷聊天消息
      }
      break
    case 'review_started':
      // 经营-审核环：每轮开始感知审核该算法任务
      store.reviewActive = { round: ev.round, taskId: ev.task_id, verdict: ev.verdict }
      break
    case 'review_round':
      // 未达标轮：记录「标准未达 + 建议 + 下轮参数修正」，前端执行卡「结果审核」步骤逐轮展开
      store.reviewRounds.push({
        round: ev.round, taskId: ev.task_id,
        auto: ev.auto, source: ev.source || (ev.auto ? 'auto' : 'user'),
        verdict: ev.verdict, triggers: ev.triggers || [],
        suggestions: ev.suggestions || [], params_delta: ev.params_delta || {},
      })
      store.reviewActive = { ...(store.reviewActive || {}), round: ev.round, verdict: ev.verdict, taskId: ev.task_id }
      break
    case 'review_done':
      // 审核通过 / 用户接受：记结论；task_id 为最终接受任务（生成报告用它）
      store.reviewDone = {
        taskId: ev.task_id, round: ev.round, verdict: ev.verdict,
        conclusion: ev.conclusion, source: ev.source || 'agent',
      }
      store.reviewActive = null
      if (ev.task_id) {
        store.task = { ...(store.task || {}), task_id: ev.task_id }
        saveLastTask(store.task.module, ev.task_id)
      }
      break
    case 'report_ready':
      // 进程内内联报告（Lead 编排自有任务）：report agent 已在执行循环内同步生成，
      // 后端将报告随 SSE 事件送达——直接落 store，供第 5 步结果节点与报告大弹窗展示。
      // 事件在 done 之前发出（_inline_report 阻塞于 accepted 后），故此后启动的轮询
      // settle 命中「已有 report」分支，不会重复触发 _autoGenerateReport。
      {
        if (ev.degraded) {
          ElMessage.error(ev.reason || '报告生成失败（降级）')
        } else if (ev.task_id && ev.report) {
          store.report = ev.report
          store.task = { ...(store.task || {}), task_id: ev.task_id,
            result_data: { ...(store.task?.result_data || {}), report: ev.report } }
          saveLastTask(store.task.module, ev.task_id)
          store.nodeStatus.result = 'done'
          store.nodeStatus.report = 'done'
          store.reportReadyTick += 1  // 通知内联报告面板自动展开（Q2=C：仅展开不抢弹窗）
        }
      }
      break
    case 'done':
      store.executing = false
      store.workflowRunId = null
      store.execProgress = { ...store.execProgress, current: store.execProgress.total }
      // 收尾：未完成的步骤统一标记为完成
      store.execStepStates.forEach((s) => { if (s.state !== 'failed') s.state = 'done' })
      if (ev.agent_trace) {
        store.execTrace = ev.agent_trace
        // 终态完整 trace 回填到步骤（断连重连 / 恢复后 execStepStates 可能缺细节）
        ev.agent_trace.forEach((t) => {
          const st = store.execStepStates[t.index]
          if (st) st.trace = { ...(st.trace || {}), ...t }
          // 恢复场景 live agent_trace 可能漏收：终态 trace 里捞任务号（同 agent_trace 分支）
          if (t.task_id && (!store.task?.task_id || store.task.task_id !== t.task_id)) {
            const module = t.module || store.task?.module || store.moduleKey
            store.task = { ...(store.task || {}), task_id: t.task_id, module, status: store.task?.status || 'pending' }
            saveLastTask(module, t.task_id)
          }
        })
        // 结果接入缩略图：取 vlm_vector 最终勾画面 refined_polygons（最后一次非空）落 store
        const refined = ev.agent_trace
          .filter((t) => t.agent === 'vlm_vector' && t.refined_polygons)
          .map((t) => t.refined_polygons)
        store.resultRefineVector = refined.length ? refined[refined.length - 1] : store.resultRefineVector
        // 终态回填 LIVE 勾画视图：即使执行中途没赶上逐帧事件（缓存命中/进入太晚），
        // done 后也用最终面集保留一帧，让「动态执行」视图恒有可看的勾画结果（不因结束清空）。
        if (refined.length) {
          const gj = refined[refined.length - 1]
          const n = Array.isArray(gj?.features) ? gj.features.length : 0
          store.vectorProgress = { action: 'finalize_polygon', geojson: gj, bbox: null, n }
        }
      }
      // 未回填到最终面对 vectorProgress 清空，避免残留上一任务的陈旧勾画
      if (!store.vectorProgress?.geojson) store.vectorProgress = null
      // 结果反馈：明确告知结果任务号，并提示可生成报告
      const _tid = store.task?.task_id
      store.messages.push({
        role: 'system',
        content: `🏁 执行循环完成${_tid ? `；结果任务号 ${_tid} 已就绪` : ''}`,
      })
      // SSE 执行循环结束后启动任务轮询，等待终态后自动生成报告
      if (_tid && store.task?.module) {
        startPolling()
      }
      break
    case 'cancelled':
      store.executing = false
      // 取消后保留已完成的步骤状态，未开始的保持 pending，便于用户查看执行到哪一步
      store.messages.push({ role: 'system', content: '⊘ 执行循环已停止' })
      break
    case 'error':
      store.executing = false
      store.messages.push({ role: 'system', content: `⚠ 执行循环异常：${ev.message || '未知错误'}` })
      break
    default:
      break
  }
}

// approveAndExecute：用户确认计划 → 启动 SSE 执行循环（带进度 + 确认点 + 可停止）
export async function approveAndExecute() {
  const p = store.plan
  if (!p?.steps?.length || store.executing) return
  const cid = await ensureConversation()
  const abort = new AbortController()
  store.execAbort = abort
  store.executing = true
  store.execTrace = []
  store.vectorProgress = null
  store.resultRefineVector = null
  store.execProgress = { current: 0, total: p.steps.length, agent: '', task: '' }
  // 计划步骤拷入执行步骤状态表，供执行循环逐项高亮展示
  store.execStepStates = (p.steps || []).map((s) => ({
    agent: s.agent || '',
    task: s.task || '',
    state: 'pending',
    trace: null,
  }))
  store.execStepIndex = 0
  store.plan = null // 清掉计划卡片，进入执行
  const { tifFile, tifRef, tifFiles, tifRefs } = resolveTifPayload()
  try {
    await streamExecution({
      conversationId: cid,
      plan: { steps: p.steps },
      tifFile: store.vectorRefineEnabled ? tifFile : null,
      tifRef: store.vectorRefineEnabled ? tifRef : null,
      tifFiles: store.vectorRefineEnabled ? tifFiles : [],
      tifRefs: store.vectorRefineEnabled ? tifRefs : [],
      signal: abort.signal,
      onEvent: handleStreamEvent,
    })
  } catch (e) {
    if (e.name === 'AbortError') {
      store.messages.push({ role: 'system', content: '⊘ 已停止执行循环' })
    } else {
      store.messages.push({ role: 'system', content: `⚠ 执行循环失败：${e.message}` })
    }
  } finally {
    store.executing = false
    store.execAbort = null
  }
}

// stopExecution：停止执行循环（中止 SSE + 后端 cancel scope=loop，已完成子 agent 结果保留）
export function stopExecution() {
  if (!store.executing) return
  if (store.execAbort) store.execAbort.abort()
  cancelParse({ conversationId: store.conversationId, scope: 'loop' }).catch(() => {})
}

// cancelPlan：取消待确认计划（清空计划卡片，不进入执行循环）
// 同时覆盖 Lead 委派计划（store.plan）与 WorkflowTool 固定流水线计划（store.pendingWorkflow）
export function cancelPlan() {
  if (store.plan) {
    store.plan = null
    store.messages.push({ role: 'system', content: '已取消委派计划' })
  }
  if (store.pendingWorkflow) {
    store.pendingWorkflow = null
    store.messages.push({ role: 'system', content: '已取消固定流水线计划' })
  }
}

// startWorkflowExecution：WorkflowTool 流水线执行（前端最小配合）。
// assistant 消息 data 含 run_id（mode=workflow）时自动调用——复用现有 SSE 消费
// （/stream 带 workflow_run_id，事件流复用 handleStreamEvent，进度条零改动）。
export async function startWorkflowExecution(runId) {
  if (!runId || store.executing) return
  const cid = store.conversationId
  if (!cid) return
  const abort = new AbortController()
  store.execAbort = abort
  store.executing = true
  store.execTrace = []
  store.vectorProgress = null
  store.resultRefineVector = null
  store.execProgress = { current: 0, total: 0, agent: '', task: '' }
  store.execStepStates = []
  store.execStepIndex = 0
  const { tifFile, tifRef, tifFiles, tifRefs } = resolveTifPayload()
  try {
    await streamExecution({
      conversationId: cid,
      workflowRunId: runId,
      tifFile: store.vectorRefineEnabled ? tifFile : null,
      tifRef: store.vectorRefineEnabled ? tifRef : null,
      tifFiles: store.vectorRefineEnabled ? tifFiles : [],
      tifRefs: store.vectorRefineEnabled ? tifRefs : [],
      signal: abort.signal,
      onEvent: handleStreamEvent,
    })
  } catch (e) {
    if (e.name === 'AbortError') {
      store.messages.push({ role: 'system', content: '⊘ 已停止工作流执行' })
    } else {
      store.messages.push({ role: 'system', content: `⚠ 工作流执行失败：${e.message}` })
    }
  } finally {
    store.executing = false
    store.execAbort = null
  }
}

// 确认点作答：POST /llm/confirm 写入应答信箱，SSE 侧 wait_answer 拿到后恢复子 agent
export async function answerLeadConfirm(approved, feedback) {
  const p = store.leadConfirmPending
  if (!p?.confirmId) return
  try {
    await confirmPoint({ confirmId: p.confirmId, approved, feedback: feedback || '' })
    p.visible = false
  } catch (e) {
    ElMessage.error(e.message || '提交确认失败')
    throw e
  }
}

// ---------------- 对话记忆（长期记忆：会话管理）----------------
export async function ensureConversation() {
  if (store.conversationId) return store.conversationId
  const c = await createConversation('')
  store.conversationId = c.id
  saveConvId(c.id)
  return c.id
}

export async function loadConversations() {
  try {
    const d = await listConversations()
    store.conversations = d.results || []
  } catch {
    store.conversations = []
  }
}

export async function loadConversation(id) {
  const d = await getConversation(id)
  store.conversationId = d.id
  saveConvId(d.id)
  store.contextPercent = d.context_percent || 0
  store.summary = d.summary || ''
  store.summaryTriggered = false
  const msgs = (d.messages || []).map((m) => {
    if (m.role === 'system') return { role: 'system', content: m.content }
    if (m.role === 'assistant') return { role: 'ai', content: m.content, _data: m.data }
    return { role: 'user', content: m.content }
  })
  if (msgs.length) store.messages = msgs
  // 重建参数卡片 / 委派计划卡片 / 通用流水线计划 / WorkflowTool 运行：取最后一条 assistant 消息
  store.parseResult = null
  store.plan = null
  store.pendingWorkflow = null
  store.workflowRunId = null
  for (let i = msgs.length - 1; i >= 0; i--) {
    const d = msgs[i]._data
    if (d?.mode === 'plan_workflow') {
      // R1 通用流水线计划（跨刷新恢复）：重建待确认卡片（无 run_id，需重新确认/修改）
      applyWorkflowPlan(d)
      break
    }
    if (d?.mode === 'plan' && d.steps) {
      store.plan = { plan: d.plan, steps: d.steps, workflow: d.workflow, awaiting_approval: d.awaiting_approval }
      break
    }
    if (d?.mode === 'workflow' && d.run_id) {
      // WorkflowTool（跨刷新恢复）：记录 run_id；执行可经对话继续（resume_workflow）或查询进度
      store.workflowRunId = d.run_id
      store.messages.push({
        role: 'system',
        content: `检测到工作流运行 ${d.run_id}（${d.workflow_id}）。如需继续执行或查询进度，请在对话中说明。`,
      })
      break
    }
    if (d?.module) {
      applyParseResult(d)
      break
    }
  }
}

// 新会话：立即创建新 Conversation（id 递增）并切换到新 id，消息窗口清空；
// 历史会话列表保留不移除（可随时从下拉切换查看/继续）
export async function startNewConversation() {
  const c = await createConversation('')
  store.conversationId = c.id
  saveConvId(c.id)
  store.contextPercent = 0
  store.summary = ''
  store.summaryTriggered = false
  store.parseResult = null
  store.report = null
  store.plan = null
  store.pendingWorkflow = null
  store.workflowRunId = null
  store.executing = false
  store.execAbort = null
  store.execProgress = { current: 0, total: 0, agent: '', task: '' }
  store.execTrace = []
  store.execStepStates = []
  store.execStepIndex = 0
  store.leadConfirmPending = { visible: false, confirmId: null, question: '', options: [], resolve: null }
  store.moduleLocked = false
  store.moduleKey = 'water_auto'
  store.params = defaultParams('water_auto')
  store.extraFiles = {}
  store.vectorRefinement = null
  store.bboxCheck = null
  store.refineVector = null
  store.vectorProgress = null
  store.resultRefineVector = null
  store.refineConfirmed = false
  store.refinePending = { visible: false, ref: null, module: null, tifFile: null, province: null, areaName: null, resolve: null }
  store.messages = [
    {
      role: 'ai',
      content: '你好，我是遥感影像智能检测工作流助手。可以帮你完成影像检测任务，例如：「帮我做叶绿素浓度反演」或「查询任务 3 的状态」。',
    },
  ]
  await loadConversations() // 刷新历史会话列表（包含刚创建的新会话，不移除历史）
}

// 页面载入时恢复上次会话（长期记忆跨刷新），失败则清理并只列历史
export async function restoreConversation() {
  const saved = loadConvId()
  try {
    if (saved) await loadConversation(saved)
  } catch {
    saveConvId(null)
    store.conversationId = null
  } finally {
    await loadConversations()
  }
}

export async function manualSummarize() {
  if (!store.conversationId) return
  const r = await summarizeConversation(store.conversationId)
  store.contextPercent = r.context_percent ?? store.contextPercent
  store.summary = r.summary ?? store.summary
  if (r.summary_triggered) {
    store.summaryTriggered = true
    store.messages.push({ role: 'system', content: '已将当前对话手动压缩为摘要，原始消息仍在历史会话中。' })
  }
}

export async function removeConversation(id) {
  try {
    await deleteConversationApi(id)
  } catch {
    // 删除失败静默（会话可能已被清理）
  }
  if (store.conversationId === id) startNewConversation()
  await loadConversations()
}

function pushNode(name) {
  if (store.nodeStatus[name] === 'inactive') store.nodeStatus[name] = 'ready'
}

export function onFilesChanged(files) {
  store.uploadFiles = files
  store.nodeStatus.upload = files.length ? 'done' : 'inactive'
  pushNode('algorithm')
  pushNode('result')
  saveUploads(files)
  ensureUploadRefs(files)
  syncVgtAlgoByFileCount()
}

// 为每个新上传文件自动生成服务端 preview ref（提交走 file_refs 免二次上传 + 刷新后可恢复）。
// 失败静默降级：无 ref 的文件照常随任务直接上传，仅刷新后无法恢复。
function ensureUploadRefs(files) {
  for (const item of files) {
    if (!item || item.__preview || item.__previewRef || item.__previewFailed || item.__previewLoading) continue
    const raw = item.raw
    if (!(raw instanceof File)) continue
    item.__previewLoading = true
    uploadPreview(store.moduleKey, raw)
      .then((res) => {
        item.__preview = res
        item.__previewRef = res.ref
        saveUploads(store.uploadFiles)
      })
      .catch(() => { item.__previewFailed = true })
      .finally(() => { item.__previewLoading = false })
  }
}

// 页面载入：从 localStorage 恢复上次会话的上传文件（预览 ref 免二次上传）。
// 恢复条目无 raw File（对话/精修 tif_file 链路自动跳过），提交时经 file_refs 由服务端消费；
// 预览缩略图 url 已持久化则直接展示，否则显示「大图未预览」（提交任务后自动生成缩略图）。
export function restoreUploads() {
  const meta = loadUploads()
  if (!meta.length) return
  const now = Date.now()
  store.uploadFiles = meta.map((m, i) => ({
    uid: `restored-${now}-${i}`,
    name: m.name,
    size: m.size || 0,
    status: 'ready',
    _restored: true,
    __previewRef: m.ref,
    __preview: m.url || m.bounds
      ? { url: m.url || null, bounds: m.bounds, width: m.width, height: m.height }
      : null,
  }))
  store.nodeStatus.upload = 'done'
  pushNode('algorithm')
  pushNode('result')
  syncVgtAlgoByFileCount()
  store.uploadVersion++
}

export function onParamsFilled(valid) {
  store.nodeStatus.algorithm = valid ? 'ready' : 'inactive'
}

// ---------------- 任务提交与轮询 ----------------
// ---- 算法区域精修：自动启动（skill）----
// 参数（module/province/area_name）与 TIF 图像就绪后自动调 /bbox_refine 启动精修，
// 结果写入 store.vectorRefinement 走既有弹窗确认链路。去重/防抖：
// - 仅当尚无 vectorRefinement（parse 未产出）时触发，避免与对话解析双跑；
// - 800ms 防抖吸收参数编辑连发；refiningRefine 防并发；
// - 失败静默（节点空态即可，不阻断流程）。
let _refineDebounce = null
let _refineSeq = 0

export function maybeAutoRefine() {
  if (!store.vectorRefineEnabled) return
  if (!store.uploadReady) return
  if (!store.moduleLocked) return
  const province = store.params.province || store.params.areaname || store.params.name
  const areaName = store.params.area_name || store.params.areaname
  if (!province || !areaName) return
  if (store.vectorRefinement || store.refiningRefine) return

  const seq = ++_refineSeq
  if (_refineDebounce) clearTimeout(_refineDebounce)
  _refineDebounce = setTimeout(async () => {
    if (seq !== _refineSeq) return
    const tifRaw = store.uploadFiles[0]?.raw
    const tifFile = tifRaw instanceof File ? tifRaw : null
    if (!tifFile) return
    store.refiningRefine = true
    try {
      const fresh = await refineVector({ module: store.moduleKey, tifFile, province, areaName })
      if (fresh && !fresh.error) {
        store.vectorRefinement = fresh
        if (fresh.bbox_check) store.bboxCheck = fresh.bbox_check
        store.nodeStatus.refine = 'ready'
      }
    } catch (e) {
      console.warn('自动精修失败（静默）:', e)
    } finally {
      store.refiningRefine = false
    }
  }, 800)
}

// ---- 算法区域精修：执行前一律弹窗（由 RefineConfirmDialog.vue 渲染）----
// askRefineDecision：设置待确认状态并返回 Promise；对话框 settleRefineDecision 回传决策。
// 只要启用精修且本轮有 vector_refinement（无论 skipped/degraded/无变化），都必须弹窗展示并由用户决定，绝不静默。
export function askRefineDecision(ref, opts = {}) {
  const params = store.params || {}
  store.refinePending = {
    visible: true,
    ref,
    module: store.moduleKey,
    tifFile: store.uploadFiles[0]?.raw instanceof File ? store.uploadFiles[0].raw : null,
    province: opts.province || params.province || params.areaname || params.name || null,
    areaName: opts.areaName || params.area_name || null,
    resolve: null,
  }
  return new Promise((resolve) => {
    store.refinePending.resolve = resolve
  })
}

export function settleRefineDecision(decision, finalRef) {
  const p = store.refinePending
  if (!p) return
  p.visible = false
  p.ref = finalRef || p.ref
  const resolve = p.resolve
  p.resolve = null
  if (resolve) resolve({ decision, finalRef: p.ref })
}

export async function submit() {
  if (!store.uploadReady) return
  if (!store.moduleKey) return

  // ---- 算法区域精修门控：开关开启 + 本轮有精修结果 → 一律弹窗确认（含无变化/降级/跳过）----
  if (store.vectorRefineEnabled && store.uploadReady && store.vectorRefinement && !store.refineConfirmed) {
    if (store.refinePending?.visible) {
      // 弹窗已打开：避免二次调用覆盖 resolve 导致首个 submit 悬挂
      ElMessage.info('请在精修确认弹窗中完成操作')
      return
    }
    const ref = store.vectorRefinement
    const { decision, finalRef } = await askRefineDecision(ref)
    if (decision === 'cancelled') {
      ElMessage.info('已取消本次执行')
      return
    }
    const chosen = finalRef || ref
    if (decision === 'confirmed' && chosen.refined_polygons) {
      store.refineVector = chosen.refined_polygons
    } else if (decision === 'coarse') {
      store.refineVector = null  // 用原参照面（PG 查询产物）
    }
    store.refineConfirmed = true
    store.nodeStatus.refine = 'done'
  } else if (store.plan) {
    // 有待确认的委派计划 → 提示先确认，不执行
    ElMessage.info('请先在「AI 对话解析」节点确认委派计划')
    return
  } else if (store.vectorRefineEnabled && store.uploadReady && !store.vectorRefinement && !store.parseResult) {
    // 开关开启 + 有 TIF + 本次会话未做过对话解析 → 提示先对话，不执行
    ElMessage.warning('请先在「AI 对话解析」节点描述需求，触发 VLM 矢量面精修后再执行')
    return
  }

  const items = store.uploadFiles
  const direct = []
  const refs = []
  for (const f of items) {
    const raw = f.raw || f
    const ref = f.__previewRef
    if (ref) refs.push(ref)
    else direct.push(raw)
  }
  const params = { ...store.params }
  // 任务级覆写：确认用精修面时透传 params.refine_vector（GeoJSON），算法 create_shp 后覆写
  if (store.refineVector) params.refine_vector = store.refineVector
  const module = store.moduleKey
  store.nodeStatus.algorithm = 'running'
  store.nodeStatus.result = 'running'
  store.task = { module, status: 'pending', task_id: null }
  try {
    const res = await submitTask(module, direct, params, store.extraFiles, refs)
    store.task = { module, ...res }
    saveLastTask(module, res.task_id)
    saveHistory([
      { module, task_id: res.task_id, created_at: new Date().toLocaleString() },
      ...store.history,
    ])
    store.history = loadHistory()
    startPolling()
  } catch (e) {
    store.nodeStatus.algorithm = 'failed'
    store.nodeStatus.result = 'failed'
    store.task = { module, status: 'failed', error_message: e.message }
    ElMessage.error(e.message.includes('file_refs') ? '上传文件引用已失效（预览文件可能已过期），请重新上传' : e.message)
  }
}

export function startPolling() {
  stopPolling()
  store.polling = true
  const tick = async () => {
    if (!store.task?.task_id) return
    try {
      const t = await fetchTask(store.task.module, store.task.task_id)
      // 轮询合并而非整体覆盖：后端 to_dict 对 pending_review 状态门控不返回 result_data 时，
      // 保留前端已写入的 result_data（report_ready 落过 store.task.result_data.report 不丢失）。
      store.task = {
        module: store.task.module,
        ...t,
        result_data: (t.result_data && Object.keys(t.result_data).length)
          ? t.result_data
          : (store.task?.result_data || {}),
      }
      const noReview = !t.review_data || Object.keys(t.review_data || {}).length === 0
      // 审核-重跑闭环（plan §10）：任务 SUCCESS 后由后台审核链推进状态
      // （reviewed/rejected/pending_review 终态；success 无审核数据 = 未启用审核）
      const done = ['failed', 'reviewed', 'rejected', 'pending_review'].includes(t.status)
        || (t.status === 'success' && noReview)
      // 自动重跑：父任务保持 SUCCESS，跟随 review_data.rerun_child_id 到链尾子任务
      const rerunChild = (t.review_data || {}).rerun_child_id
      if (rerunChild && !['pending_review', 'rejected'].includes(t.status)) {
        const child = await fetchTask(store.task.module, rerunChild)
        store.task = { module: store.task.module, ...child }
        const childNoReview = !child.review_data || Object.keys(child.review_data || {}).length === 0
        const childDone = ['failed', 'reviewed', 'rejected', 'pending_review'].includes(child.status)
          || (child.status === 'success' && childNoReview)
        if (childDone) settle(child)
        return
      }
      if (done) settle(t)
    } catch (e) {
      stopPolling()
      store.nodeStatus.result = 'failed'
      ElMessage.error(e.message)
    }
  }
  const settle = (t) => {
    stopPolling()
    // 刷新恢复落点：所有轮询到达的任务（含表单提交/重跑子任务）都记 {module, task_id}——
    // SSE 事件只在对话执行时 fires，表单提交路径此前无落点，刷新后报告/下载入口全丢
    saveLastTask(store.task?.module, t.task_id)
    // 本地任务历史统一在终态记账（按 task_id 去重）：此前只有表单提交路径 saveHistory，
    // 对话工作流产生的任务从不进历史，刷新后无从恢复（用户反馈）
    if (t.task_id && !store.history.some((h) => h.task_id === t.task_id)) {
      saveHistory([
        { module: t.module || store.task?.module, task_id: t.task_id, created_at: new Date().toLocaleString() },
        ...store.history,
      ])
      store.history = loadHistory()
    }
    // pending_review 为终态且结果已产出：结果卡按「完成（待人工复核）」展示，不显失败红态
    store.nodeStatus.result = ['success', 'reviewed', 'pending_review'].includes(t.status) ? 'done' : 'failed'
    store.nodeStatus.algorithm = 'done'
    if (t.status === 'reviewed') ElMessage.success('任务执行完成，审核通过')
    else if (t.status === 'pending_review') ElMessage.warning('算法执行完成，结果待人工复核')
    else if (t.status === 'rejected') ElMessage.error('人工复核驳回')
    else if (t.status === 'failed') ElMessage.error(t.error_message || '任务执行失败')
    else ElMessage.success('任务执行完成')
    // 任务终态：已有报告直接存入，没有则自动生成。
    // pending_review（转人工待定夺）同样进入报告分支 —— 人工复核需要报告作为可交付展示载体，
    // 不再「直接收尾」：后端 _reportable 已对 PENDING_REVIEW 触发报告信号链，此处兜底读/自动生成。
    // 报告就绪必须给显式反馈（聊天消息 + 自动展开内联面板），否则用户只看到
    // 「已创建任务 #N」步骤文本，感知不到报告已生成（518 反馈）。
    if (['success', 'reviewed', 'pending_review'].includes(t.status)) {
      const existing = t.result_data?.report
      if (existing) {
        store.report = existing
        _notifyReportReady()
      } else {
        _autoGenerateReport(t.task_id)
      }
    }
  }
  tick()
  store.pollTimer = setInterval(tick, config.POLL_INTERVAL)
}

// 报告就绪的统一反馈：直接在对话窗口推一条 AI 消息（内容含「已生成报告」）——
// AiChatNode 的 isReportMessage 会识别该气泡并就地挂「查看完整报告 / 下载报告」按钮，
// 用户在对话窗口内一步拿到下载入口，不必绕结果节点/执行卡；reportReadyTick 同时
// 触发执行卡内联面板展开（双通道可见）。
function _notifyReportReady() {
  if (!store.report) return
  const summary = store.report.summary || ''
  store.messages.push({
    role: 'ai',
    content: summary ? `📄 已生成报告：${summary}` : '📄 已生成报告，可点击下方按钮查看/下载',
  })
  store.reportReadyTick += 1
}

export function stopPolling() {
  store.polling = false
  if (store.pollTimer) {
    clearInterval(store.pollTimer)
    store.pollTimer = null
  }
}

// 打开大报告弹窗（ReportDialog.vue）：由内联报告的醒目「查看完整报告」按钮调用。
// 兜底回退：普通信号链任务（无 report_ready SSE，如 pending_review 终态）的 report 只落
// task.result_data.report，store.report 可能未被 settle/restoreTask 写入——此处先从任务数据
// 回填再打开，保证「已有报告必有查看途径」。
export function openReportDialog() {
  const r = store.report || store.task?.result_data?.report
  if (!r) {
    ElMessage.info('暂无报告可查看')
    return
  }
  if (!store.report) store.report = r
  store.reportDialogVisible = true
}

export function closeReportDialog() {
  store.reportDialogVisible = false
}

// 任务终态后自动生成报告（同步 API 调用；失败/降级不再静默，明确提示用户）
async function _autoGenerateReport(taskId) {
  try {
    const res = await generateReport(taskId)
    const report = res?.result_data?.report
    if (report && !report.degraded) {
      store.report = report
      // 合并响应里最新的 result_files（含后端刚落盘的 .docx 下载 URL）——
      // 轮询 tick 落后的 result_files 缺 docx 键时，「下载报告」会误走 Markdown 回退
      if (res?.result_files && Object.keys(res.result_files).length) {
        store.task = { ...(store.task || {}), task_id: taskId, result_files: res.result_files }
      }
      _notifyReportReady()
    } else {
      ElMessage.error(report?.reason || '报告生成失败（后端未返回报告）')
    }
  } catch (e) {
    ElMessage.error(e.message || '报告生成失败，请手动点击「生成报告」重试')
  }
}

// 页面载入：恢复最近一次对话执行的任务（刷新后 store.task/report 本会丢失，
// 报告/下载/人工复核入口随之消失）。拉任务终态回填：终态直接落 store.report；
// 未终态（pending/processing）继续轮询。失败静默（不影响正常流程）。
export async function restoreLastTask() {
  if (store.task?.task_id) return
  const last = loadLastTask()
  if (!last) return
  try {
    const t = await fetchTask(last.module, last.task_id)
    store.task = { module: last.module, ...t }
    store.report = t.result_data?.report || null
    const terminal = ['failed', 'reviewed', 'rejected', 'pending_review'].includes(t.status)
      || (t.status === 'success' && (!t.review_data || !Object.keys(t.review_data).length))
    store.nodeStatus.result = terminal
      ? (['failed'].includes(t.status) ? 'failed' : 'done')
      : 'running'
    store.nodeStatus.algorithm = 'done'
    if (!terminal && (t.status === 'pending' || t.status === 'processing')) startPolling()
  } catch {
    // 任务可能已被清理（TTL）：清掉落点防每次载入都白拉一次
    localStorage.removeItem(LAST_TASK_KEY)
  }
}

// 拉取当前任务最新状态（人工复核/重审后刷新展示用）
export async function refreshTask() {
  if (!store.task?.task_id) return null
  try {
    const t = await fetchTask(store.task.module, store.task.task_id)
    store.task = { module: store.task.module, ...t }
    return store.task
  } catch (e) {
    ElMessage.error(e.message)
    return null
  }
}

export async function restoreTask(item) {
  stopPolling()
  try {
    const t = await fetchTask(item.module, item.task_id)
    store.task = { module: item.module, ...t }
    saveLastTask(item.module, item.task_id)
    // 历史还原时同步回填报告落点：保证「查看完整报告」按钮/弹窗对已生成报告的历史任务可点
    store.report = t.result_data?.report || null
    store.nodeStatus.result = t.status === 'success' ? 'done' : t.status === 'failed' ? 'failed' : 'running'
    if (t.status === 'pending' || t.status === 'processing') startPolling()
    ElMessage.success(`已恢复任务 ${item.task_id}`)
  } catch (e) {
    ElMessage.error(e.message)
  }
}

export function resetWorkflow() {
  stopPolling()
  localStorage.removeItem(UPLOADS_KEY)
  localStorage.removeItem(LAST_TASK_KEY)
  store.extraFiles = {}
  store.params = defaultParams(store.moduleKey)
  store.parseResult = null
  store.plan = null
  store.pendingWorkflow = null
  store.executing = false
  store.execAbort = null
  store.execProgress = { current: 0, total: 0, agent: '', task: '' }
  store.execTrace = []
  store.execStepStates = []
  store.execStepIndex = 0
  store.leadConfirmPending = { visible: false, confirmId: null, question: '', options: [], resolve: null }
  store.moduleLocked = false
  store.task = null
  store.report = null
  store.reportDialogVisible = false
  store.reportReadyTick = 0
  store.vectorRefinement = null
  store.bboxCheck = null
  store.refineVector = null
  store.vectorProgress = null
  store.resultRefineVector = null
  store.refineConfirmed = false
  store.refinePending = { visible: false, ref: null, module: null, tifFile: null, province: null, areaName: null, resolve: null }
  store.nodeStatus = {
    chat: 'done', upload: 'inactive', algorithm: 'inactive', detect: 'preview', refine: 'ready', result: 'inactive',
  }
  store.uploadVersion++
}

export function clearHistory() {
  store.history = []
  localStorage.removeItem(HISTORY_KEY)
}

export { MODULES }
