<script setup>
import { computed } from 'vue'
import { store, setBboxRefineEnabled } from '../../store'

defineProps({ step: { type: Number, required: true } })

const status = computed(() => {
  if (!store.bboxRefineEnabled) {
    return { type: 'info', text: '已关闭' }
  }
  const ref = store.bboxRefinement
  if (!ref) return { type: 'info', text: '待 AI 解析触发' }
  if (ref.skipped) return { type: 'info', text: '精修不可用' }
  if (ref.degraded) return { type: 'warning', text: '精修降级' }
  if (ref.refined_bbox && ref.refined_bbox !== ref.orig_bbox) {
    return { type: 'success', text: '精修完成' }
  }
  return { type: 'info', text: '精修无变化' }
})

const confText = computed(() => {
  const c = store.bboxRefinement?.confidence
  return { high: '置信度高', medium: '置信度中', low: '置信度低' }[c] || ''
})

const result = computed(() => {
  const ref = store.bboxRefinement
  if (!store.bboxRefineEnabled || !ref || ref.skipped || ref.degraded) return null
  return ref
})
</script>

<template>
  <div class="refine-node">
    <div class="node-bar">
      <span class="node-index" :class="{ active: store.bboxRefineEnabled }">{{ step < 10 ? '0' + step : step }}</span>
      <h3 class="node-title">算法区域精修</h3>
      <span class="node-flex"></span>
      <el-tag size="small" :type="status.type" effect="plain">{{ status.text }}</el-tag>
    </div>

    <div class="refine-toggle">
      <el-switch
        :model-value="store.bboxRefineEnabled"
        @change="setBboxRefineEnabled"
        aria-label="VLM bbox 精修"
      />
      <div class="toggle-text">
        <div class="toggle-title">VLM bbox 精修</div>
        <div class="toggle-desc">执行算法前，经 AI 对话解析触发 VLM 精修 bbox，确认后以精修框执行</div>
      </div>
    </div>

    <template v-if="result">
      <el-divider content-position="left">精修结果</el-divider>
      <div class="refine-result">
        <div class="bbox-line">
          <span class="bbox-key">原框</span>
          <code class="bbox-val">{{ result.orig_bbox }}</code>
        </div>
        <div class="bbox-line">
          <span class="bbox-key">精修</span>
          <code class="bbox-val refined">{{ result.refined_bbox }}</code>
        </div>
        <div v-if="confText" class="refine-conf">{{ confText }}</div>
        <div v-if="!store.refineConfirmed" class="refine-pending">将在执行前弹窗确认精修结果</div>
        <div v-else class="refine-done">已确认精修结果，执行时将直接采用</div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.refine-toggle { display: flex; align-items: flex-start; gap: 10px; margin-top: 4px; }
.toggle-text { display: flex; flex-direction: column; gap: 2px; }
.toggle-title { font-size: 13px; font-weight: 600; color: var(--ink); }
.toggle-desc { font-size: 12px; color: var(--ink-3); line-height: 1.5; }
.refine-result { display: flex; flex-direction: column; gap: 6px; }
.bbox-line { display: flex; align-items: center; gap: 8px; font-size: 12px; }
.bbox-key { color: var(--ink-3); flex-shrink: 0; width: 32px; }
.bbox-val {
  font-family: var(--mono);
  font-size: 12px;
  color: var(--ink);
  background: var(--surface-2);
  border: 1px solid var(--line-2);
  border-radius: 4px;
  padding: 2px 6px;
  word-break: break-all;
}
.bbox-val.refined { color: var(--pine); border-color: var(--pine); }
.refine-conf { color: var(--ink-2); font-size: 12px; }
.refine-pending { color: var(--ochre); font-size: 12px; }
.refine-done { color: var(--pine); font-size: 12px; }
:deep(.el-divider__text) { font-size: 12px; color: var(--ink-3); }
:deep(.el-divider--horizontal) { border-color: var(--line-2); }
</style>
