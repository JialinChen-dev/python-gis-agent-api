<script setup>
import { ref, computed, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { store, settleRefineDecision } from '../../store'
import { refineVector } from '../../api'

// 当前展示的精修结果（初始来自 store.refinePending.ref，重精修后更新）
const localRef = ref(null)
const instruction = ref('')
const refining = ref(false)

watch(
  () => store.refinePending?.visible,
  (v) => {
    if (v) {
      localRef.value = store.refinePending?.ref || null
      instruction.value = ''
    }
  },
)

const confidenceText = computed(() => {
  const c = localRef.value?.confidence
  return { high: '置信度高', medium: '置信度中', low: '置信度低' }[c] || (c ? `置信度：${c}` : '')
})

// 面集数量（GeoJSON FeatureCollection features）
function polyCount(geojson) {
  if (!geojson) return 0
  try {
    const d = JSON.parse(geojson)
    return (d?.features || []).length
  } catch {
    return 0
  }
}

const statusText = computed(() => {
  const ref = localRef.value
  if (!ref) return { text: '', tone: '' }
  if (ref.skipped) return { text: `矢量面精修不可用（${ref.reason || '未知原因'}）`, tone: 'warn' }
  if (ref.degraded) return { text: `矢量面精修降级（${ref.reason || '未知原因'}），请核对后决定`, tone: 'warn' }
  const o = polyCount(ref.orig_polygons)
  const r = polyCount(ref.refined_polygons)
  return { text: `VLM 已核对参照矢量面：${o} 面 → ${r} 面（请核对是否漏加/多余）`, tone: 'ok' }
})

const bboxCheckText = computed(() => {
  const c = store.bboxCheck
  if (!c) return ''
  return c.valid ? `✓ bbox 已核对：${c.bbox}` : `⚠ bbox：${c.reason}`
})

async function onReRefine() {
  const p = store.refinePending
  if (!p || refining.value) return
  refining.value = true
  try {
    const fresh = await refineVector({
      module: p.module,
      tifFile: p.tifFile,
      province: p.province,
      areaName: p.areaName,
      refPolygons: localRef.value?.orig_polygons || p.ref?.orig_polygons,
      instruction: instruction.value,
    })
    localRef.value = fresh
    ElMessage.success(fresh?.degraded ? '精修降级（请核对）' : '精修已更新，请核对')
  } catch (e) {
    ElMessage.error(e.message || '重新精修失败')
  } finally {
    refining.value = false
  }
}

function settle(decision) {
  settleRefineDecision(decision, localRef.value)
}

function onClose() {
  // 点击遮罩/右上角关闭视为取消执行（幂等：resolve 已取走则无效果）
  settleRefineDecision('cancelled', localRef.value)
}
</script>

<template>
  <el-dialog
    :model-value="!!store.refinePending?.visible"
    title="算法区域精修"
    width="520px"
    :close-on-click-modal="false"
    @close="onClose"
    append-to-body
  >
    <div class="refine-dialog-body">
      <div class="status-line" :data-tone="statusText.tone">{{ statusText.text }}</div>
      <div class="bbox-check" v-if="bboxCheckText">{{ bboxCheckText }}</div>

      <div class="poly-box" v-if="localRef">
        <div class="poly-row">
          <span class="poly-key">原面</span>
          <code class="poly-val">{{ polyCount(localRef.orig_polygons) }} 个面</code>
        </div>
        <div class="poly-row">
          <span class="poly-key">精修</span>
          <code class="poly-val" :class="{ changed: polyCount(localRef.refined_polygons) !== polyCount(localRef.orig_polygons) }">
            {{ polyCount(localRef.refined_polygons) }} 个面
          </code>
        </div>
        <div class="render-row" v-if="localRef.orig_render || localRef.refined_render">
          <div class="render-col" v-if="localRef.orig_render">
            <img :src="localRef.orig_render" class="render-img" alt="原面叠加图" />
            <div class="render-caption">原面 {{ polyCount(localRef.orig_polygons) }} 面</div>
          </div>
          <div class="render-col" v-if="localRef.refined_render">
            <img :src="localRef.refined_render" class="render-img" alt="精修面叠加图" />
            <div class="render-caption">精修 {{ polyCount(localRef.refined_polygons) }} 面</div>
          </div>
        </div>
        <div class="conf-line" v-if="confidenceText">{{ confidenceText }}</div>
        <div class="tip-line">上方为影像+红面叠加图（红面为参照面）；可在下方补充指令微调</div>
      </div>

      <el-divider content-position="left">补充指令（可选）</el-divider>
      <div class="instruct-row">
        <el-input
          v-model="instruction"
          placeholder='如"西北角那片水体漏标了，加上；东侧陆地面删除"'
          size="small"
          :disabled="refining"
          @keyup.enter="onReRefine"
        />
        <el-button size="small" type="primary" plain :loading="refining" @click="onReRefine">
          重新精修
        </el-button>
      </div>

      <div class="dialog-actions">
        <el-button size="default" @click="settle('cancelled')">取消执行</el-button>
        <el-button size="default" @click="settle('coarse')">放弃精修，用原面</el-button>
        <el-button size="default" type="primary" @click="settle('confirmed')">
          确认使用精修面
        </el-button>
      </div>
    </div>
  </el-dialog>
</template>

<style scoped>
.refine-dialog-body { font-size: 13px; }
.status-line { margin-bottom: 8px; color: var(--ink-2); }
.status-line[data-tone='warn'] { color: var(--clay); }
.status-line[data-tone='ok'] { color: var(--pine); }
.bbox-check { font-size: 12px; color: var(--ink-3); margin-bottom: 10px; }
.poly-box {
  background: var(--surface-2);
  border: 1px solid var(--line-2);
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 4px;
}
.poly-row { display: flex; align-items: center; gap: 8px; padding: 3px 0; }
.poly-key { color: var(--ink-3); width: 32px; flex-shrink: 0; }
.poly-val {
  font-family: var(--mono);
  font-size: 12px;
  color: var(--ink);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 4px;
  padding: 2px 6px;
}
.poly-val.changed { color: var(--pine); border-color: var(--pine); }
.conf-line { margin-top: 8px; color: var(--ink-2); }
.tip-line { color: var(--ink-3); font-size: 12px; margin-top: 6px; }
.render-row { display: flex; gap: 8px; margin-top: 8px; }
.render-col { flex: 1; min-width: 0; }
.render-img {
  width: 100%;
  max-height: 220px;
  object-fit: contain;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--surface);
}
.render-caption { font-size: 12px; color: var(--ink-2); text-align: center; margin-top: 4px; }
.instruct-row { display: flex; gap: 8px; margin-bottom: 16px; }
.dialog-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 4px; }
:deep(.el-divider__text) { font-size: 12px; color: var(--ink-3); }
</style>
