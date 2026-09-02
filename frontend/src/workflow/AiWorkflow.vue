<script setup>
import { computed, onMounted } from 'vue'
import config from '../config'
import AiChatNode from './nodes/AiChatNode.vue'
import UploadNode from './nodes/UploadNode.vue'
import AlgorithmNode from './nodes/AlgorithmNode.vue'
import AiDetectNode from './nodes/AiDetectNode.vue'
import RefineNode from './nodes/RefineNode.vue'
import RefineConfirmDialog from './nodes/RefineConfirmDialog.vue'
import LeadConfirmDialog from './nodes/LeadConfirmDialog.vue'
import ReportDialog from './nodes/ReportDialog.vue'
import ResultNode from './nodes/ResultNode.vue'
import ResultViewer from './ResultViewer.vue'
import { store, restoreUploads, restoreLastTask } from '../store'

// 页面载入：恢复上次会话的上传文件（预览 ref 免二次上传，与对话记忆恢复互补）
// + 恢复最近一次对话执行的任务（终态任务含报告，刷新后报告/下载入口不丢）
onMounted(() => {
  restoreUploads()
  restoreLastTask()
})

const workflowStatus = computed(() => {
  const s = store.nodeStatus.result
  if (s === 'done') return { text: '已完成', tone: 'ok' }
  if (s === 'running' || store.nodeStatus.algorithm === 'running') return { text: '运行中', tone: 'run' }
  if (s === 'failed') return { text: '失败', tone: 'err' }
  return { text: '待命', tone: 'idle' }
})

const modeLabel = computed(() => (config.LLM_PARSE_ENABLED ? 'AI PARSE' : 'LOCAL MOCK'))
</script>

<template>
  <div class="workflow-page">
    <header class="wf-header">
      <div class="wf-brand">
        <svg class="brand-mark" viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <rect x="4.5" y="4.5" width="15" height="15" stroke="currentColor" stroke-width="1.6" />
          <path d="M12 8v8M8 12h8" stroke="currentColor" stroke-width="1.1" />
          <circle cx="12" cy="12" r="1.7" fill="currentColor" />
        </svg>
        <div class="brand-text">
          <h1>遥感影像智能检测工作流</h1>
          <div class="brand-eyebrow">REMOTE SENSING · AGENTIC WORKFLOW</div>
        </div>
      </div>

      <div class="wf-readout" role="status">
        <span class="readout-key">STATUS</span>
        <span class="readout-val mono" :data-tone="workflowStatus.tone">{{ workflowStatus.text }}</span>
        <span class="readout-sep" aria-hidden="true"></span>
        <span class="readout-key">ENGINE</span>
        <span class="readout-val mono">{{ modeLabel }}</span>
      </div>
    </header>

    <main class="wf-body">
      <aside class="wf-chat">
        <div class="panel-head">
          <span class="panel-kicker">HEAD NODE · 头节点</span>
        </div>
        <AiChatNode />
      </aside>

      <div class="wf-connector" aria-hidden="true"></div>

      <section class="wf-pipeline" aria-label="工作流流水线">
        <div class="pipe-stack">
          <div class="pipe-row">
            <div class="pipe-rail"><span class="rail-mark" :class="store.nodeStatus.upload"></span></div>
            <div class="pipe-card"><UploadNode :step="1" /></div>
          </div>
          <div class="pipe-row">
            <div class="pipe-rail"><span class="rail-mark" :class="store.nodeStatus.algorithm"></span></div>
            <div class="pipe-card"><AlgorithmNode :step="2" /></div>
          </div>
          <div class="pipe-row">
            <div class="pipe-rail"><span class="rail-mark" :class="store.nodeStatus.detect"></span></div>
            <div class="pipe-card"><AiDetectNode :step="3" /></div>
          </div>
          <div class="pipe-row">
            <div class="pipe-rail"><span class="rail-mark" :class="store.nodeStatus.refine"></span></div>
            <div class="pipe-card"><RefineNode :step="4" /></div>
          </div>
          <div class="pipe-row">
            <div class="pipe-rail"><span class="rail-mark" :class="store.nodeStatus.result"></span></div>
            <div class="pipe-card"><ResultNode :step="5" /></div>
          </div>
        </div>
      </section>

      <div class="wf-connector" aria-hidden="true"></div>

      <section class="wf-viewer" aria-label="输出检视图">
        <ResultViewer />
      </section>
    </main>

    <!-- 执行前 VLM 精修确认弹窗（补充指令重精修 + 三按钮决定）-->
    <RefineConfirmDialog />
    <!-- Lead 执行循环确认点弹窗（SSE agent_confirm_request 事件）-->
    <LeadConfirmDialog />
    <!-- 大报告弹窗（report_ready 内联自动展开；此弹窗由「查看完整报告」按钮打开）-->
    <ReportDialog />
  </div>
</template>

<style scoped>
.workflow-page {
  position: relative;
  height: 100vh;
  display: flex;
  flex-direction: column;
  background: var(--canvas);
  z-index: 0;
}
/* 经纬网背景 —— 页面签名之一 */
.workflow-page::before {
  content: '';
  position: fixed;
  inset: 0;
  z-index: 0;
  pointer-events: none;
  background-image:
    linear-gradient(to right, rgba(38, 43, 48, .05) 1px, transparent 1px),
    linear-gradient(to bottom, rgba(38, 43, 48, .05) 1px, transparent 1px);
  background-size: 88px 88px;
}
.workflow-page > * { position: relative; z-index: 1; }

/* ---------- 页头 ---------- */
.wf-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: 62px;
  padding: 0 28px;
  background: var(--surface);
  border-bottom: 1px solid var(--line);
  animation: rise .45s ease both;
}
.wf-brand { display: flex; align-items: center; gap: 14px; }
.brand-mark { width: 26px; height: 26px; color: var(--pine); }
.brand-text h1 { font-size: 17px; font-weight: 600; margin: 0; letter-spacing: .02em; }
.brand-eyebrow {
  font-family: var(--mono);
  font-size: 10px;
  letter-spacing: .22em;
  color: var(--ink-3);
  margin-top: 3px;
}
.wf-readout {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 12px;
}
.readout-key { font-family: var(--mono); font-size: 10px; letter-spacing: .18em; color: var(--ink-3); }
.readout-val { color: var(--ink-2); display: inline-flex; align-items: center; }
.readout-val::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  margin-right: 7px;
  flex-shrink: 0;
}
.readout-val[data-tone='ok'] { color: var(--pine); }
.readout-val[data-tone='run'] { color: var(--ochre); }
.readout-val[data-tone='run']::before { animation: pulse 1.4s ease-in-out infinite; }
.readout-val[data-tone='err'] { color: var(--clay); }
.readout-sep { width: 1px; height: 14px; background: var(--line); }

/* ---------- 主体 ---------- */
.wf-body { flex: 1; min-height: 0; display: flex; padding: 22px 28px 26px; }
.wf-chat {
  width: 396px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px;
  animation: rise .45s ease .06s both;
}
.panel-head { padding: 16px 18px 0; }
.panel-kicker { font-family: var(--mono); font-size: 11px; letter-spacing: .2em; color: var(--ink-2); }

/* ---------- 连接线 ---------- */
.wf-connector {
  width: 56px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  animation: rise .45s ease .1s both;
}
.wf-connector::before { content: ''; flex: 1; height: 1px; background: var(--line); }
.wf-connector::after {
  content: '';
  width: 6px;
  height: 6px;
  border-top: 1px solid var(--ink-3);
  border-right: 1px solid var(--ink-3);
  transform: rotate(45deg);
  margin-left: -3px;
}

/* ---------- 流水线 ---------- */
.wf-pipeline { flex: 1; min-width: 520px; overflow-y: auto; }
.pipe-stack { position: relative; max-width: 720px; }
.pipe-stack::before {
  content: '';
  position: absolute;
  top: 0;
  bottom: 0;
  left: 23.5px;
  width: 1px;
  background: var(--line);
}
.pipe-row { display: flex; animation: rise .45s ease both; }
.pipe-row:nth-child(1) { animation-delay: .14s; }
.pipe-row:nth-child(2) { animation-delay: .2s; }
.pipe-row:nth-child(3) { animation-delay: .26s; }
.pipe-row:nth-child(4) { animation-delay: .32s; }
.pipe-rail { width: 48px; flex-shrink: 0; position: relative; }
.rail-mark {
  position: absolute;
  top: 21px;
  left: 19.5px;
  width: 9px;
  height: 9px;
  border-radius: 50%;
  border: 1px solid var(--ink-3);
  background: var(--canvas);
}
.rail-mark.done { background: var(--pine); border-color: var(--pine); }
.rail-mark.running { background: var(--ochre); border-color: var(--ochre); animation: pulse 1.4s ease-in-out infinite; }
.rail-mark.failed { background: var(--clay); border-color: var(--clay); }
.rail-mark.ready { border-color: var(--pine); }
.rail-mark.preview { border: 1px dashed var(--ink-3); background: transparent; }

.pipe-card {
  position: relative;
  flex: 1;
  min-width: 0;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 18px 20px;
  margin-bottom: 16px;
  transition: border-color .25s ease, box-shadow .25s ease;
}
.pipe-card:hover { border-color: var(--line); box-shadow: var(--el-box-shadow-light); }
/* 像控点标记 —— 页面签名之二 */
.pipe-card::before, .pipe-card::after {
  content: '';
  position: absolute;
  width: 12px;
  height: 12px;
  pointer-events: none;
  background:
    linear-gradient(var(--ink-3), var(--ink-3)) 0 0 / 12px 1px no-repeat,
    linear-gradient(var(--ink-3), var(--ink-3)) 0 0 / 1px 12px no-repeat;
}
.pipe-card::before { top: -6px; left: -6px; }
.pipe-card::after { bottom: -6px; right: -6px; }

/* ---------- 检视图 ---------- */
.wf-viewer {
  flex: 1.2;
  min-width: 360px;
  min-height: 0;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px;
  overflow: hidden;
  animation: rise .45s ease .4s both;
}

@keyframes pulse { 50% { opacity: .4; } }
@keyframes rise { from { opacity: 0; transform: translateY(6px); } }

/* ---------- 中宽屏：收紧三列 ---------- */
@media (max-width: 1499px) {
  .wf-chat { width: 340px; }
  .wf-connector { width: 28px; }
  .wf-pipeline { min-width: 470px; }
  .wf-viewer { min-width: 320px; }
}

/* ---------- 窄屏：纵向堆叠 ---------- */
@media (max-width: 1280px) {
  .wf-body { flex-direction: column; overflow-y: auto; }
  .wf-chat { width: 100%; height: 440px; }
  .wf-connector { width: 100%; height: 32px; flex-shrink: 0; flex-direction: column; }
  .wf-connector::before { flex: 1; width: 1px; height: auto; }
  .wf-connector::after { transform: rotate(135deg); margin: -3px 0 0; }
  .wf-pipeline { min-width: 0; }
  .wf-viewer { min-width: 0; height: 560px; min-height: 0; }
  .wf-readout { display: none; }
}
</style>
