<script setup>
import { ref, computed, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { store, settleRefineDecision } from '../../store'
import { refineBbox } from '../../api'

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

// 最近一次 measure_feature / view_region 的像素级特征外接框，作为参考
const featureBbox = computed(() => {
  const acts = localRef.value?.actions || []
  for (let i = acts.length - 1; i >= 0; i--) {
    const a = acts[i]
    if (['measure_feature', 'view_region'].includes(a.action) && a.result?.feature_bbox_4326) {
      return a.result.feature_bbox_4326.join(',')
    }
  }
  return ''
})

const statusText = computed(() => {
  const ref = localRef.value
  if (!ref) return { text: '', tone: '' }
  if (ref.skipped) return { text: `精修不可用（${ref.reason || '未知原因'}）`, tone: 'warn' }
  if (ref.degraded) return { text: `精修降级不可用（${ref.reason || '未知原因'}），已回退原框`, tone: 'warn' }
  if (ref.refined_bbox && ref.refined_bbox !== ref.orig_bbox) {
    return { text: 'VLM 已完成精修，请核对后决定', tone: 'ok' }
  }
  return { text: 'VLM 核对后判断原框已准确，无调整', tone: 'ok' }
})

async function onReRefine() {
  const p = store.refinePending
  if (!p || refining.value) return
  refining.value = true
  try {
    const fresh = await refineBbox({
      module: p.module,
      tifFile: p.tifFile,
      bbox: localRef.value?.orig_bbox || p.ref?.orig_bbox,
      instruction: instruction.value,
    })
    localRef.value = fresh
    ElMessage.success(fresh?.degraded ? '精修降级（已回退原框）' : '精修已更新，请核对')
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
    width="480px"
    :close-on-click-modal="false"
    @close="onClose"
    append-to-body
  >
    <div class="refine-dialog-body">
      <div class="status-line" :data-tone="statusText.tone">{{ statusText.text }}</div>

      <div class="bbox-box" v-if="localRef">
        <div class="bbox-row">
          <span class="bbox-key">原框</span>
          <code class="bbox-val">{{ localRef.orig_bbox || '—' }}</code>
        </div>
        <div class="bbox-row">
          <span class="bbox-key">精修</span>
          <code class="bbox-val" :class="{ changed: localRef.refined_bbox && localRef.refined_bbox !== localRef.orig_bbox }">
            {{ localRef.refined_bbox || '—' }}
          </code>
        </div>
        <div class="bbox-row" v-if="featureBbox">
          <span class="bbox-key">特征</span>
          <code class="bbox-val feature">{{ featureBbox }}</code>
          <span class="feature-note">像素级参考</span>
        </div>
        <div class="conf-line" v-if="confidenceText">{{ confidenceText }}</div>
      </div>

      <el-divider content-position="left">补充指令（可选）</el-divider>
      <div class="instruct-row">
        <el-input
          v-model="instruction"
          placeholder='如"向东扩大，包含整片水域"'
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
        <el-button size="default" @click="settle('coarse')">放弃精修，用原框</el-button>
        <el-button size="default" type="primary" @click="settle('confirmed')">
          确认使用精修框
        </el-button>
      </div>
    </div>
  </el-dialog>
</template>

<style scoped>
.refine-dialog-body { font-size: 13px; }
.status-line { margin-bottom: 10px; color: var(--ink-2); }
.status-line[data-tone='warn'] { color: var(--clay); }
.status-line[data-tone='ok'] { color: var(--pine); }
.bbox-box {
  background: var(--surface-2);
  border: 1px solid var(--line-2);
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 4px;
}
.bbox-row { display: flex; align-items: center; gap: 8px; padding: 3px 0; }
.bbox-key { color: var(--ink-3); width: 32px; flex-shrink: 0; }
.bbox-val {
  font-family: var(--mono);
  font-size: 12px;
  color: var(--ink);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 4px;
  padding: 2px 6px;
  word-break: break-all;
}
.bbox-val.changed { color: var(--pine); border-color: var(--pine); }
.bbox-val.feature { color: var(--ochre); border-color: var(--ochre); }
.feature-note { color: var(--ink-3); font-size: 11px; margin-left: 4px; }
.conf-line { margin-top: 8px; color: var(--ink-2); }
.instruct-row { display: flex; gap: 8px; margin-bottom: 16px; }
.dialog-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 4px; }
:deep(.el-divider__text) { font-size: 12px; color: var(--ink-3); }
</style>
