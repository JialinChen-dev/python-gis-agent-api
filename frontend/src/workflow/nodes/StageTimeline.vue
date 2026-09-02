<script setup>
import { computed } from 'vue'

const props = defineProps({ task: { type: Object, default: null } })

// 策划方案四阶段（校验/报告为后续占位，无后端 stage 事件时显示 pending）
const STEPS = [
  { key: 'parse', label: '参数解析' },
  { key: 'algorithm', label: '算法执行' },
  { key: 'validate', label: '结果校验' },
  { key: 'report', label: '报告生成' },
]

const EVENT_LABEL = {
  queued: '任务提交',
  algorithm: '算法执行',
  review: 'AI 审核',
  report: '报告生成',
  done: '完成',
  failed: '失败',
}

const steps = computed(() => {
  const t = props.task
  const status = t?.status
  const stage = t?.stage
  return STEPS.map((s) => {
    let state = 'pending'
    if (s.key === 'parse') {
      state = t ? 'done' : 'pending'
    } else if (s.key === 'algorithm') {
      if (!t || status === 'pending') state = 'pending'
      else if (status === 'failed') state = 'failed'
      else if (stage === 'done' || status === 'success') state = 'done'
      else state = 'running'
    }
    // validate：当前无后端实现，恒为占位
    // report：任务 result_data.report 存在即完成（plan §13）
    if (s.key === 'report') {
      state = t?.result_data?.report ? 'done' : 'pending'
    }
    return { ...s, state }
  })
})

const events = computed(() =>
  (props.task?.stage_log || []).map((e) => ({
    ...e,
    label: EVENT_LABEL[e.stage] || e.stage || '—',
  }))
)

const progress = computed(() => props.task?.progress ?? 0)
</script>

<template>
  <div class="stage-timeline">
    <div class="stage-track">
      <div
        v-for="(s, i) in steps" :key="s.key"
        class="stage-node" :class="s.state"
      >
        <span class="stage-dot"></span>
        <span class="stage-label">{{ s.label }}</span>
        <i v-if="i < steps.length - 1" class="stage-link" aria-hidden="true"></i>
      </div>
    </div>

    <el-progress
      v-if="task && (task.status === 'pending' || task.status === 'processing')"
      :percentage="progress"
      :stroke-width="6" style="margin: 6px 0 10px"
    />

    <div v-if="events.length" class="stage-events">
      <div v-for="(e, i) in events" :key="i" class="stage-event" :class="e.stage">
        <span class="ev-dot"></span>
        <span class="ev-label">{{ e.label }}</span>
        <span class="ev-progress" v-if="e.progress">· {{ e.progress }}%</span>
        <span class="ev-ts mono">{{ (e.ts || '').replace('T', ' ').slice(5, 19) }}</span>
      </div>
    </div>
    <div v-else-if="!task" class="stage-events">
      <div class="stage-event pending"><span class="ev-dot"></span><span class="ev-label">尚未提交任务</span></div>
    </div>
  </div>
</template>

<style scoped>
.stage-track { display: flex; align-items: flex-start; margin: 4px 0 8px; }
.stage-node { position: relative; display: flex; flex-direction: column; align-items: center; flex: 1; min-width: 0; }
.stage-dot {
  width: 10px; height: 10px; border-radius: 50%;
  border: 1px solid var(--ink-3); background: var(--surface);
  z-index: 1;
}
.stage-label { font-size: 11px; color: var(--ink-3); margin-top: 5px; white-space: nowrap; }
.stage-node.done .stage-dot { background: var(--pine); border-color: var(--pine); }
.stage-node.running .stage-dot { background: var(--ochre); border-color: var(--ochre); animation: pulse 1.4s ease-in-out infinite; }
.stage-node.failed .stage-dot { background: var(--clay); border-color: var(--clay); }
.stage-node.done .stage-label, .stage-node.running .stage-label { color: var(--ink-2); }
.stage-link { position: absolute; top: 4.5px; left: 50%; width: 100%; height: 1px; background: var(--line-2); }
.stage-node.done .stage-link { background: var(--pine); }
.stage-node.running .stage-link { background: var(--ochre); }

.stage-events { border-top: 1px dashed var(--line-2); padding-top: 8px; margin-top: 4px; }
.stage-event { display: flex; align-items: center; gap: 7px; font-size: 12px; padding: 3px 0; color: var(--ink-2); }
.ev-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--ink-3); flex-shrink: 0; }
.stage-event.algorithm .ev-dot { background: var(--ochre); }
.stage-event.done .ev-dot { background: var(--pine); }
.stage-event.failed .ev-dot { background: var(--clay); }
.ev-label { font-weight: 500; }
.ev-progress { color: var(--ink-3); font-size: 11px; }
.ev-ts { margin-left: auto; color: var(--ink-3); font-size: 11px; }

@keyframes pulse { 50% { opacity: .4; } }
</style>
