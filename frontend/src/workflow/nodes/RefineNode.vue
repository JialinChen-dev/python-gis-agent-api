<script setup>
import { computed, watch } from 'vue'
import { store, setVectorRefineEnabled, maybeAutoRefine } from '../../store'

defineProps({ step: { type: Number, required: true } })

// 参数（module/province/area_name）与 TIF 就绪后自动启动精修 skill（去重/防抖在 store 内）
watch(
  () => [
    store.vectorRefineEnabled,
    store.uploadReady,
    store.moduleLocked,
    store.vectorRefinement,
    store.params.province,
    store.params.area_name,
    store.params.areaname,
    store.params.name,
  ],
  () => maybeAutoRefine(),
  { immediate: true },
)

const status = computed(() => {
  if (!store.vectorRefineEnabled) {
    return { type: 'info', text: '已关闭' }
  }
  if (store.refiningRefine) return { type: 'info', text: '自动精修中' }
  const ref = store.vectorRefinement
  if (!ref) return { type: 'info', text: '待参数/图像就绪' }
  if (ref.skipped) return { type: 'info', text: '精修不可用' }
  if (ref.degraded) return { type: 'warning', text: '精修降级' }
  return { type: 'success', text: '精修完成' }
})

const confText = computed(() => {
  const c = store.vectorRefinement?.confidence
  return { high: '置信度高', medium: '置信度中', low: '置信度低' }[c] || ''
})

// 降级也返回 ref：让「精修结果」区（面数 + 预览图 + 置信度）在降级时仍可展示对比，
// 仅 skipped（无面/未触发精修，无渲染图）隐藏；状态标签仍由 status 指示「精修降级」
const result = computed(() => {
  const ref = store.vectorRefinement
  if (!store.vectorRefineEnabled || !ref || ref.skipped) return null
  return ref
})

// 精修面计数（GeoJSON FeatureCollection features 数量）
function polyCount(geojson) {
  if (!geojson) return 0
  try {
    const d = JSON.parse(geojson)
    return (d?.features || []).length
  } catch {
    return 0
  }
}
</script>

<template>
  <div class="refine-node">
    <div class="node-bar">
      <span class="node-index" :class="{ active: store.vectorRefineEnabled }">{{ step < 10 ? '0' + step : step }}</span>
      <h3 class="node-title">算法区域精修</h3>
      <span class="node-flex"></span>
      <el-tag size="small" :type="status.type" effect="plain">{{ status.text }}</el-tag>
    </div>

    <div class="refine-toggle">
      <el-switch
        :model-value="store.vectorRefineEnabled"
        @change="setVectorRefineEnabled"
        aria-label="VLM 参照矢量面精修"
      />
      <div class="toggle-text">
        <div class="toggle-title">VLM 参照矢量面精修</div>
        <div class="toggle-desc">执行算法前，经 AI 对话解析触发 VLM 判断参照矢量面是否漏加/多余并增删，人工确认后以精修面执行</div>
      </div>
    </div>

    <template v-if="result">
      <el-divider content-position="left">精修结果</el-divider>
      <div class="refine-result">
        <div class="poly-line">
          <span class="poly-key">原面</span>
          <code class="poly-val">{{ polyCount(result.orig_polygons) }} 个面</code>
        </div>
        <div class="poly-line">
          <span class="poly-key">精修</span>
          <code class="poly-val refined">{{ polyCount(result.refined_polygons) }} 个面</code>
        </div>
        <div class="render-row" v-if="result.orig_render || result.refined_render">
          <div class="render-col" v-if="result.orig_render">
            <img :src="result.orig_render" class="render-img" alt="原面叠加图" />
            <div class="render-caption">原面 {{ polyCount(result.orig_polygons) }} 面</div>
          </div>
          <div class="render-col" v-if="result.refined_render">
            <img :src="result.refined_render" class="render-img" alt="精修面叠加图" />
            <div class="render-caption">精修 {{ polyCount(result.refined_polygons) }} 面</div>
          </div>
        </div>
        <div v-if="confText" class="refine-conf">{{ confText }}</div>
        <div v-if="!store.refineConfirmed" class="refine-pending">将在执行前弹窗确认精修结果</div>
        <div v-else class="refine-done">已确认精修结果，执行时将采用精修矢量面</div>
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
.poly-line { display: flex; align-items: center; gap: 8px; font-size: 12px; }
.poly-key { color: var(--ink-3); flex-shrink: 0; width: 32px; }
.poly-val {
  font-family: var(--mono);
  font-size: 12px;
  color: var(--ink);
  background: var(--surface-2);
  border: 1px solid var(--line-2);
  border-radius: 4px;
  padding: 2px 6px;
}
.poly-val.refined { color: var(--pine); border-color: var(--pine); }
.refine-conf { color: var(--ink-2); font-size: 12px; }
.render-row { display: flex; gap: 8px; margin-top: 8px; }
.render-col { flex: 1; min-width: 0; }
.render-img {
  width: 100%;
  max-height: 200px;
  object-fit: contain;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--surface);
}
.render-caption { font-size: 12px; color: var(--ink-2); text-align: center; margin-top: 4px; }
.refine-pending { color: var(--ochre); font-size: 12px; }
.refine-done { color: var(--pine); font-size: 12px; }
:deep(.el-divider__text) { font-size: 12px; color: var(--ink-3); }
:deep(.el-divider--horizontal) { border-color: var(--line-2); }
</style>
