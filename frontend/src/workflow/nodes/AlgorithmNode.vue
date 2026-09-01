<script setup>
import { computed, reactive, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { MODULES, getModule, requiredFilesFor } from '../../modules'
import { store, setModule, onParamsFilled } from '../../store'
import { fetchRefCandidates } from '../../api'

defineProps({ step: { type: Number, required: true } })

const current = computed(() => store.currentModule)

// 参照候选字典：moduleKey -> { provinces, names, pairs }；拉取失败缓存为空（静默回退输入框）
const refCandidates = reactive({})

async function loadCandidates(moduleKey) {
  if (!moduleKey || refCandidates[moduleKey]) return
  try {
    const data = await fetchRefCandidates(moduleKey)
    refCandidates[moduleKey] = {
      provinces: data.provinces || [],
      names: data.names || [],
      pairs: data.pairs || [],
    }
  } catch (e) {
    refCandidates[moduleKey] = { provinces: [], names: [], pairs: [] }
  }
}

watch(() => store.moduleKey, (k) => { loadCandidates(k) }, { immediate: true })

// 参照字段下拉选项：province → 省份候选；name → 按已选省份级联过滤区域候选
function refOptions(p) {
  if (!p.ref) return (p.options || []).map((o) => ({ value: o.value, label: o.label }))
  const cands = refCandidates[store.moduleKey]
  if (!cands) return []
  if (p.ref === 'province') return cands.provinces.map((v) => ({ value: v, label: v }))
  if (p.ref === 'name') {
    const prov = store.params.province
    if (prov) {
      const names = cands.pairs.filter(([p2]) => p2 === prov).map(([, n]) => n)
      if (names.length) return names.map((v) => ({ value: v, label: v }))
    }
    return cands.names.map((v) => ({ value: v, label: v }))
  }
  return []
}

function canSelect(p) {
  if (p.type !== 'select') return false
  if (p.ref) return refOptions(p).length > 0
  return true
}

const filled = computed(() => {
  const m = store.currentModule
  for (const p of m.params) {
    if (!p.required) continue
    const v = store.params[p.key]
    if (v === undefined || v === null || v === '') return false
  }
  return true
})

const fileCountOk = computed(() => {
  const m = store.currentModule
  const r = requiredFiles.value
  if (!r) return true
  const n = store.uploadFiles.length
  return n >= r.min && (r.max == null || n <= r.max)
})

const requiredFiles = computed(() => requiredFilesFor(store.currentModule?.key, store.params?.algo))

// 已传张数 / 还差多少（规范化提示，双时相模块明确告诉缺几张开）
const fileCountText = computed(() => {
  const r = requiredFiles.value
  if (!r) return null
  const n = store.uploadFiles.length
  const need = r.min === r.max ? `恰好 ${r.min}` : `至少 ${r.min}`
  if (n < r.min) return { ok: false, text: `${need} 张时相 TIF，当前 ${n} 张，还差 ${r.min - n} 张` }
  if (r.max != null && n > r.max) return { ok: false, text: `最多 ${r.max} 张，当前 ${n} 张` }
  return { ok: true, text: `${need} 张时相 TIF（已传 ${n} 张）` }
})

const ready = computed(() => store.uploadReady && filled.value && fileCountOk.value)

watch(ready, (v) => onParamsFilled(v), { immediate: true })

function onModuleChange(key) {
  setModule(key)
  onParamsFilled(filled.value)
}

function onFileParam(param, file) {
  if (!file) return
  store.extraFiles[param.key] = file.raw
  ElMessage.success(`已上传辅助文件：${file.name}`)
}

function onFileRemove(param) {
  delete store.extraFiles[param.key]
}

const running = computed(() => store.nodeStatus.algorithm === 'running' || store.nodeStatus.result === 'running')

const statusTone = computed(() => {
  if (running.value) return { type: 'warning', text: '执行中' }
  if (ready.value) return { type: 'success', text: '就绪' }
  return { type: 'info', text: '待配置' }
})
</script>

<template>
  <div class="algo-node">
    <div class="node-bar">
      <span class="node-index" :class="{ active: ready || running }">{{ step < 10 ? '0' + step : step }}</span>
      <h3 class="node-title">算法执行</h3>
      <span class="node-flex"></span>
      <el-tag size="small" :type="statusTone.type" effect="plain">{{ statusTone.text }}</el-tag>
    </div>

    <el-form label-position="top" size="small" :disabled="running">
      <el-form-item label="算法模块">
        <el-select v-model="store.moduleKey" @change="onModuleChange" style="width: 100%">
          <el-option
            v-for="m in MODULES" :key="m.key" :value="m.key"
            :label="`${m.label}（${m.key}）`"
          />
        </el-select>
        <div class="module-desc" v-if="current">{{ current.desc }}</div>
        <div class="module-desc file-hint" v-if="fileCountText" :class="{ 'file-short': !fileCountText.ok }">{{ fileCountText.text }}</div>
      </el-form-item>

      <el-form-item
        v-for="p in current.params" :key="p.key"
        :label="`${p.label}${p.required ? ' *' : ''}`"
      >
        <el-select
          v-if="canSelect(p)"
          v-model="store.params[p.key]"
          :placeholder="`选择${p.label}`"
          :filterable="!!p.ref"
          :allow-create="!!p.ref"
          style="width: 100%"
        >
          <el-option v-for="o in refOptions(p)" :key="o.value" :value="o.value" :label="o.label" />
        </el-select>

        <el-input v-else-if="p.type === 'string'" v-model="store.params[p.key]" :placeholder="p.placeholder || p.label" />

        <el-switch v-else-if="p.type === 'boolean'" v-model="store.params[p.key]" />

        <el-input-number
          v-else-if="p.type === 'number'"
          v-model="store.params[p.key]"
          :min="p.min" :max="p.max" style="width: 100%"
        />

        <el-upload
          v-else-if="p.type === 'file'"
          :auto-upload="false" :limit="1" :accept="p.accept"
          :on-change="(f, fl) => onFileParam(p, f)" :on-remove="() => onFileRemove(p)"
        >
          <el-button>选择文件</el-button>
        </el-upload>

        <el-input v-else v-model="store.params[p.key]" :placeholder="p.placeholder || p.label" />
        <div class="field-help" v-if="p.help">{{ p.help }}</div>
      </el-form-item>
    </el-form>
  </div>
</template>

<style scoped>
.module-desc { color: var(--ink-2); font-size: 12px; line-height: 1.5; margin-top: 6px; }
.module-desc.file-short { color: #b45309; font-weight: 500; }
.field-help { color: var(--ink-3); font-size: 12px; line-height: 1.4; margin-top: 2px; }
:deep(.el-form-item) { margin-bottom: 16px; }
:deep(.el-form-item__label) { font-size: 12px; color: var(--ink-2); }
</style>
