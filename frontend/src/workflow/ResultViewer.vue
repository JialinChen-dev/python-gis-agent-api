<script setup>
import { computed, ref, watch } from 'vue'
import UTIF from 'utif2'
import { uploadPreview } from '../api'
import { store } from '../store'

const active = ref(0)

const MAX_PREVIEWS = 8
const MAX_PREVIEW_BYTES = 40 * 1024 * 1024
const MAX_PREVIEW_PX = 2048
const MAX_CLIENT_PIXELS = 30 * 1024 * 1024

// ---------------- 输入影像预览：小图客户端 UTIF 解码，大图走服务端缩略图 ----------------
const inputFrames = ref([])
let rebuildSeq = 0
const frameCache = new Map()

function serverThumbUrl(name) {
  const task = store.task
  if (!task?.id || !task.input_files?.some((p) => (p || '').split(/[\\/]/).pop() === name)) return null
  return `/api/v1/${store.moduleKey}/tasks/${task.id}/preview?file=${encodeURIComponent(name)}`
}

// 大图（提交前）即时缩略：上传单个 TIF → 服务端降采样 JPEG
function bigEntryFromCache(item) {
  const p = item?.__preview
  if (!p || !p.url) return null
  return {
    key: `in:${item.uid || item.name}`,
    name: item.name,
    kind: 'big',
    group: 'input',
    src: p.url,
    bounds: p.bounds || null,
    width: p.width,
    height: p.height,
    ref: p.ref,
  }
}

async function requestServerThumb(item, raw) {
  if (item.__previewLoading || item.__preview || item.__previewFailed) return
  item.__previewLoading = true
  try {
    const res = await uploadPreview(store.moduleKey, raw)
    item.__preview = res
    item.__previewRef = res.ref
  } catch {
    item.__previewFailed = true
  } finally {
    item.__previewLoading = false
  }
}

// 大图帧：优先用已生成的即时缩略；已提交任务则走任务缩略图；否则自动上传触发即时缩略
function buildBigEntry(i, item, raw) {
  const fromCache = bigEntryFromCache(item)
  if (fromCache) return fromCache
  if (store.task?.id) {
    return { key: `in:${i}`, name: raw.name, kind: 'big', group: 'input', src: serverThumbUrl(raw.name) }
  }
  if (item.__previewFailed) {
    return { key: `in:${i}`, name: raw.name, kind: 'big', group: 'input', failed: true, reason: 'preview' }
  }
  requestServerThumb(item, raw)
  return { key: `in:${i}`, name: raw.name, kind: 'big', group: 'input', loading: true }
}

function probePixels(file) {
  return file.slice(0, 1024 * 1024).arrayBuffer().then((head) => {
    const tiff = UTIF.decode(head)
    if (!tiff.length) throw new Error('empty tiff')
    const w = Number(tiff[0].t256?.[0] || 0)
    const h = Number(tiff[0].t257?.[0] || 0)
    if (!w || !h) throw new Error('no size tags')
    return w * h
  })
}

async function decodeTiff(file) {
  const buf = await file.arrayBuffer()
  const tiff = UTIF.decode(buf)
  if (!tiff.length) throw new Error('empty tiff')
  UTIF.decodeImage(buf, tiff[0])
  const ifd = tiff[0]
  const smpls = ifd.t277?.[0] || (ifd.t258 ? ifd.t258.length : 3)
  const photo = ifd.t262?.[0]
  // 多波段（≥3）且未标注 RGB 存储顺序的影像（S2/L8/GF 等多光谱产品），
  // UTIF 无法可靠还原真彩色（GF 按 B,G,R 存储），统一走服务端渲染避免偏蓝
  if (smpls >= 3 && photo !== 2) throw new Error('multispectral band order')
  const rgba = UTIF.toRGBA8(ifd)
  const { width: w, height: h } = ifd
  if (!w || !h) throw new Error('bad size')
  const scale = Math.min(1, MAX_PREVIEW_PX / w, MAX_PREVIEW_PX / h)
  const canvas = document.createElement('canvas')
  canvas.width = Math.max(1, Math.round(w * scale))
  canvas.height = Math.max(1, Math.round(h * scale))
  const ctx = canvas.getContext('2d')
  const temp = document.createElement('canvas')
  temp.width = w
  temp.height = h
  temp.getContext('2d').putImageData(new ImageData(new Uint8ClampedArray(rgba), w, h), 0, 0)
  ctx.drawImage(temp, 0, 0, canvas.width, canvas.height)
  return canvas.toDataURL('image/jpeg', 0.82)
}

async function rebuildInputFrames() {
  const seq = ++rebuildSeq
  const files = store.uploadFiles.slice(0, MAX_PREVIEWS)
  const out = []
  for (let i = 0; i < files.length; i++) {
    const raw = files[i].raw || files[i]
    if (!raw) continue
    const cached = frameCache.get(raw.name)
    if (cached?.size === raw.size) {
      out.push(cached.entry)
      continue
    }
    let entry
    if (raw.size > MAX_PREVIEW_BYTES) {
      entry = buildBigEntry(i, files[i], raw)
    } else {
      let px = 0
      try {
        px = await probePixels(raw)
      } catch {
        px = 0
      }
      if (px && px <= MAX_CLIENT_PIXELS) {
        let src = null
        try {
          src = await decodeTiff(raw)
        } catch {
          src = null
        }
        if (src) {
          entry = { key: `in:${i}`, name: raw.name, src, kind: 'image', group: 'input' }
          frameCache.set(raw.name, { size: raw.size, entry })
          if (frameCache.size > 40) frameCache.delete(frameCache.keys().next().value)
        } else {
          // 客户端解码失败（多光谱/格式不支持）→ 回退服务端缩略图
          entry = buildBigEntry(i, files[i], raw)
        }
        out.push(entry)
        if (seq === rebuildSeq) inputFrames.value = [...out]
        continue
      } else {
        entry = buildBigEntry(i, files[i], raw)
      }
    }
    out.push(entry)
    if (seq === rebuildSeq) inputFrames.value = [...out]
  }
  if (seq === rebuildSeq) inputFrames.value = out
}

watch(() => store.uploadFiles, rebuildInputFrames, { deep: true })
watch(() => store.uploadVersion, rebuildInputFrames)
watch(() => store.task?.id, rebuildInputFrames)

const frames = computed(() => {
  const list = [...inputFrames.value]
  const data = store.task?.render_data || {}
  for (const [key, val] of Object.entries(data)) {
    if (typeof val === 'string' && val.startsWith('data:image')) {
      list.push({ key, kind: 'image', src: val, group: 'output' })
    } else if (val && typeof val === 'object' && val.type === 'FeatureCollection') {
      list.push({ key, kind: 'geojson', data: val, group: 'output' })
    } else {
      list.push({ key, kind: 'raw', src: JSON.stringify(val), group: 'output' })
    }
  }
  return list
})

const inputCount = computed(() => inputFrames.value.length)

watch(
  () => store.task?.render_data,
  () => { active.value = 0 },
)
watch(frames, (f) => {
  if (active.value >= f.length) active.value = Math.max(0, f.length - 1)
})

const cur = computed(() => frames.value[active.value] || null)

// 大图即时缩略帧上的 bbox 标记区域叠加（与影像地理范围同坐标系映射为像素矩形）
const overlay = computed(() => {
  const f = cur.value
  if (!f || f.kind !== 'big' || !f.src || !f.bounds) return null
  const raw = store.params?.bbox
  if (!raw) return null
  const b = String(raw).split(',').map(Number)
  if (b.length !== 4 || b.some((n) => !Number.isFinite(n))) return null
  const [w, s, e, n] = f.bounds
  if (!(b[0] >= w - 1e-9 && b[2] <= e + 1e-9 && b[1] >= s - 1e-9 && b[3] <= n + 1e-9)) return null
  const W = f.width || 1
  const H = f.height || 1
  const x = ((b[0] - w) / (e - w)) * W
  const y = ((n - b[3]) / (n - s)) * H
  const rw = ((b[2] - b[0]) / (e - w)) * W
  const rh = ((b[3] - b[1]) / (n - s)) * H
  return { x, y, w: rw, h: rh }
})

// 影像与叠加层同比例容器（aspect-ratio 撑开，避免 contain 错位）
const stageStyle = computed(() => {
  const f = cur.value
  if (!f || !f.width || !f.height) return null
  return { aspectRatio: `${f.width} / ${f.height}` }
})

const taskState = computed(() => {
  const t = store.task
  if (!t) {
    return frames.value.length ? null : { tone: 'idle', title: '上传影像后，输入帧将在此检视', mono: 'IDLE · AWAITING INPUT' }
  }
  if (t.status === 'pending' || t.status === 'processing') {
    return { tone: 'run', title: '渲染输出写入中 · 自动轮询…', mono: 'RENDER PENDING' }
  }
  if (t.status === 'failed') return { tone: 'err', title: '任务失败，无渲染数据可检视', mono: 'NO OUTPUT' }
  if (!frames.value.length) return { tone: 'idle', title: '任务已完成，接口未返回渲染数据', mono: 'NO RENDER DATA' }
  return null
})

// ---------------- GeoJSON 矢量绘制 ----------------
const MAX_FEATURES = 300
const MAX_CHIPS = 24

function collect(geom, out) {
  if (!geom) return
  switch (geom.type) {
    case 'Point': out.pts.push(geom.coordinates); break
    case 'MultiPoint': geom.coordinates.forEach((c) => out.pts.push(c)); break
    case 'LineString': out.lines.push(geom.coordinates); break
    case 'MultiLineString': geom.coordinates.forEach((c) => out.lines.push(c)); break
    case 'Polygon': out.polys.push(geom.coordinates); break
    case 'MultiPolygon': geom.coordinates.forEach((p) => out.polys.push(p)); break
    case 'GeometryCollection': geom.geometries.forEach((g) => collect(g, out)); break
  }
}

const vec = computed(() => {
  const gj = cur.value?.data
  if (!gj) return null
  const out = { pts: [], lines: [], polys: [] }
  const features = gj.features || []
  features.slice(0, MAX_FEATURES).forEach((f) => collect(f.geometry, out))
  const coords = [
    ...out.pts,
    ...out.lines.flat(),
    ...out.polys.flat().flat(),
  ]
  if (!coords.length) return { ...out, empty: true, count: features.length }
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity
  for (const [x, y] of coords) {
    if (x < minX) minX = x
    if (x > maxX) maxX = x
    if (y < minY) minY = y
    if (y > maxY) maxY = y
  }
  const w = maxX - minX || 1
  const h = maxY - minY || 1
  const s = 84 / Math.max(w, h)
  const padX = (100 - w * s) / 2
  const padY = (100 - h * s) / 2
  const X = (x) => (x - minX) * s + padX
  const Y = (y) => (maxY - y) * s + padY
  const t = (v) => v.toFixed(3)
  return {
    count: features.length,
    empty: false,
    pts: out.pts.map(([x, y]) => ({ cx: X(x), cy: Y(y) })),
    lines: out.lines.map((c) => ({
      d: c.map(([x, y], i) => `${i ? 'L' : 'M'}${t(X(x))} ${t(Y(y))}`).join(' '),
    })),
    polys: out.polys.map((rings) => ({
      d: rings.map((r) => r.map(([x, y], i) => `${i ? 'L' : 'M'}${t(X(x))} ${t(Y(y))}`).join(' ') + ' Z').join(' '),
    })),
  }
})

const selFeat = ref(0)
watch(
  () => store.task?.render_data,
  () => selFeat.value = 0,
)
watch(vec, () => selFeat.value = 0)

const props = computed(() => {
  const gj = cur.value?.data
  const feat = gj?.features?.[selFeat.value]
  return feat?.properties ? Object.entries(feat.properties) : []
})

const feats = computed(() => cur.value?.data?.features || [])
</script>

<template>
  <div class="viewer">
    <div class="viewer-head">
      <span class="panel-kicker">OUTPUT VIEWER · 输出检视</span>
      <span v-if="cur" class="frame-readout mono">
        FRAME {{ String(active + 1).padStart(2, '0') }}/{{ String(frames.length).padStart(2, '0') }}
        <span class="fr-sep" aria-hidden="true"></span>{{ cur.kind.toUpperCase() }}
      </span>
    </div>

    <div class="viewer-body">
      <div class="plate" :class="taskState?.tone">
        <i class="reg tl" aria-hidden="true"></i>
        <i class="reg tr" aria-hidden="true"></i>
        <i class="reg bl" aria-hidden="true"></i>
        <i class="reg br" aria-hidden="true"></i>

        <template v-if="cur">
          <div class="plate-tag mono" v-if="cur.kind === 'image'">{{ cur.group === 'input' ? 'INPUT · TIF → PNG' : 'TIF → PNG' }}</div>
          <div class="plate-tag mono" v-else-if="cur.kind === 'big' && cur.src">INPUT · 服务端缩略图</div>
          <div class="plate-tag mono" v-else-if="cur.kind === 'big' && cur.loading">INPUT · 生成缩略图中</div>
          <div class="plate-tag mono" v-else-if="cur.kind === 'big'">INPUT · 大图未预览</div>
          <div class="plate-tag mono" v-else-if="cur.kind === 'geojson'">VECTOR · {{ vec?.count || 0 }} FEATURES</div>
          <div class="plate-tag mono" v-else-if="cur.kind === 'raw'">RAW JSON</div>
          <div class="plate-tag mono" v-else>INPUT · 无法预览</div>

          <div
            v-if="cur.kind === 'image' || (cur.kind === 'big' && cur.src)"
            class="stage" :class="{ 'with-mark': overlay }" :style="stageStyle" :key="cur.key"
          >
            <img :src="cur.src" :alt="cur.key" class="frame-img" />
            <svg v-if="overlay" class="bbox-overlay" :viewBox="`0 0 ${cur.width} ${cur.height}`"
              preserveAspectRatio="none" aria-hidden="true"
            >
              <rect :x="overlay.x" :y="overlay.y" :width="overlay.w" :height="overlay.h" />
            </svg>
            <span v-if="overlay" class="bbox-tag mono">标记区域 · BBOX</span>
          </div>

          <template v-else-if="cur.kind === 'big'">
            <template v-if="cur.loading">
              <span class="reticle run" aria-hidden="true"></span>
              <p class="plate-msg">正在生成缩略图…</p>
              <p class="plate-msg mono plate-mono">大图即时降采样 · 不依赖任务</p>
            </template>
            <template v-else-if="cur.failed">
              <span class="reticle err" aria-hidden="true"></span>
              <p class="plate-msg">无法生成预览（服务端缩略失败），文件仍会随任务上传执行</p>
              <p class="plate-msg mono plate-mono">INPUT · PREVIEW FAILED</p>
            </template>
            <template v-else>
              <span class="reticle" aria-hidden="true"></span>
              <p class="plate-msg">影像较大，尚未生成预览</p>
              <p class="plate-msg mono plate-mono">提交任务后自动生成服务端缩略图</p>
            </template>
          </template>

          <template v-else-if="cur.kind === 'err'">
            <span class="reticle err" aria-hidden="true"></span>
            <p class="plate-msg">{{ cur.reason === 'size' ? '该影像超过 ' + Math.round(MAX_PREVIEW_BYTES / 1048576) + ' MB，未生成预览' : '无法解码该影像（格式不支持），已入队用于算法执行' }}</p>
            <p class="plate-msg mono plate-mono">INPUT · NOT PREVIEWABLE</p>
          </template>

          <svg
            v-else-if="cur.kind === 'geojson'" class="frame-vec" viewBox="0 0 100 100"
            preserveAspectRatio="xMidYMid meet" :key="cur.key"
            role="img" :aria-label="`${cur.key} 矢量预览`"
          >
            <g v-for="(p, i) in vec.polys" :key="'p' + i">
              <path :d="p.d" fill-rule="evenodd" class="vec-poly" />
            </g>
            <g v-for="(l, i) in vec.lines" :key="'l' + i">
              <path :d="l.d" class="vec-line" />
            </g>
            <circle v-for="(pt, i) in vec.pts" :key="'pt' + i" :cx="pt.cx" :cy="pt.cy" r="1.2" class="vec-pt" />
          </svg>

          <pre v-else class="frame-raw">{{ cur.src }}</pre>

          <div v-if="cur.kind === 'geojson'" class="feat-panel">
            <span class="feat-label mono">FEATURE</span>
            <button
              v-for="(f, i) in feats.slice(0, MAX_CHIPS)" :key="i"
              class="feat-chip mono" :class="{ on: i === selFeat }"
              :aria-pressed="i === selFeat" :aria-label="`要素 ${i + 1}`"
              @click="selFeat = i"
            >{{ String(i + 1).padStart(2, '0') }}</button>
            <span v-if="feats.length > MAX_CHIPS" class="feat-more mono">+{{ feats.length - MAX_CHIPS }}</span>
          </div>
        </template>

        <template v-else>
          <span class="reticle" :class="taskState?.tone" aria-hidden="true"></span>
          <p class="plate-msg">{{ taskState?.title }}</p>
          <p class="plate-msg mono plate-mono">{{ taskState?.mono }}</p>
        </template>
      </div>

      <div v-if="cur?.kind === 'geojson' && props.length" class="feat-table">
        <div class="table-head mono">
          <span>要素 {{ String(selFeat + 1).padStart(2, '0') }} · 属性</span>
          <span v-if="feats.length > MAX_FEATURES" class="trunc-note">仅渲染前 {{ MAX_FEATURES }} 个要素</span>
        </div>
        <dl class="prop-list">
          <template v-for="[k, v] in props" :key="k">
            <dt class="mono">{{ k }}</dt>
            <dd class="mono">{{ v }}</dd>
          </template>
        </dl>
      </div>
      <p v-else-if="cur?.kind === 'geojson'" class="feat-empty mono">该要素无属性字段</p>

      <div v-if="frames.length" class="film-strip" role="tablist" aria-label="渲染帧列表">
        <template v-for="(g, gi) in ['input', 'output']" :key="g">
          <span v-if="frames.some((f) => f.group === g)" class="strip-label mono">
            {{ g === 'input' ? 'INPUT' : 'OUTPUT' }}
            <template v-if="g === 'input' && store.uploadFiles.length > MAX_PREVIEWS">· {{ store.uploadFiles.length }}</template>
          </span>
          <button
            v-for="(f, i) in frames.filter((f) => f.group === g)" :key="f.key"
            class="frame-cell" :class="{ on: frames.indexOf(f) === active }" role="tab"
            :aria-selected="frames.indexOf(f) === active"
            :aria-label="`帧 ${frames.indexOf(f) + 1} · ${f.kind} · ${f.name || f.key}`"
            @click="active = frames.indexOf(f)"
          >
            <img v-if="f.kind === 'image' || (f.kind === 'big' && f.src)" :src="f.src" alt="" />
            <svg v-else-if="f.kind === 'geojson'" class="cell-glyph" viewBox="0 0 24 24" fill="none" aria-hidden="true">
              <path d="M4 6l6-2 6 4 4-1v11l-4 1-6-4-6 2z" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round" />
            </svg>
            <svg v-else-if="f.kind === 'big'" class="cell-glyph big-glyph" viewBox="0 0 24 24" fill="none" aria-hidden="true">
              <rect x="4" y="5" width="16" height="14" stroke="currentColor" stroke-width="1.2" />
              <path d="M4 16l4.5-4.5 3.5 3.5 3-3L20 16M9.5 10a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3z" stroke="currentColor" stroke-width="1.2" />
            </svg>
            <svg v-else-if="f.kind === 'err'" class="cell-glyph err-glyph" viewBox="0 0 24 24" fill="none" aria-hidden="true">
              <path d="M4 6l6-2 6 4 4-1v11l-4 1-6-4-6 2z" stroke="currentColor" stroke-width="1" stroke-linejoin="round" />
              <path d="M9 9.5l6 6M15 9.5l-6 6" stroke="currentColor" stroke-width="1" />
            </svg>
            <span v-else class="cell-raw mono">RAW</span>
            <span class="cell-idx mono">{{ String(frames.indexOf(f) + 1).padStart(2, '0') }}</span>
          </button>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.viewer {
  display: flex;
  flex-direction: column;
  min-height: 0;
  height: 100%;
}
.viewer-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 18px 0;
}
.frame-readout { color: var(--ink-3); font-size: 11px; letter-spacing: .04em; display: inline-flex; align-items: center; gap: 8px; }
.fr-sep { width: 1px; height: 10px; background: var(--line); }

.viewer-body { flex: 1; min-height: 0; display: flex; flex-direction: column; padding: 14px 18px 18px; }

/* ---------- 检视台（灯台） ---------- */
.plate {
  position: relative;
  flex: 1;
  min-height: 240px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  background: var(--plate);
  border: 1px solid var(--plate-line);
  border-radius: 8px;
  overflow: hidden;
}
.plate::before {
  content: '';
  position: absolute;
  inset: 0;
  pointer-events: none;
  background-image:
    linear-gradient(rgba(255, 255, 255, .035) 1px, transparent 1px),
    linear-gradient(90deg, rgba(255, 255, 255, .035) 1px, transparent 1px);
  background-size: 26px 26px;
}
.reg {
  position: absolute;
  width: 13px;
  height: 13px;
  pointer-events: none;
  background:
    linear-gradient(var(--plate-bright), var(--plate-bright)) 0 0 / 13px 1px no-repeat,
    linear-gradient(var(--plate-bright), var(--plate-bright)) 0 0 / 1px 13px no-repeat;
  opacity: .55;
}
.reg.tl { top: -5px; left: -5px; }
.reg.tr { top: -5px; right: -5px; }
.reg.bl { bottom: -5px; left: -5px; }
.reg.br { bottom: -5px; right: -5px; }

.plate-tag {
  position: absolute;
  top: 10px;
  left: 12px;
  font-size: 10px;
  letter-spacing: .16em;
  color: var(--plate-ink);
  z-index: 1;
}
/* 影像 + 标记叠加层：同一容器等比撑开，避免 object-fit 下 SVG 错位 */
.stage {
  position: relative;
  max-width: calc(100% - 24px);
  max-height: calc(100% - 24px);
  z-index: 1;
  animation: swell .3s ease both;
}
.stage .frame-img {
  display: block;
  max-width: 100%;
  max-height: 100%;
  width: 100%;
  height: 100%;
  object-fit: contain;
  border-radius: 2px;
}
.bbox-overlay {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
  overflow: visible;
}
.bbox-overlay rect {
  fill: rgba(176, 88, 62, .10);
  stroke: var(--clay);
  stroke-width: 2;
  stroke-dasharray: 7 4;
  vector-effect: non-scaling-stroke;
}
.bbox-tag {
  position: absolute;
  top: 8px;
  left: 8px;
  font-size: 10px;
  letter-spacing: .14em;
  color: #f4f2ea;
  background: rgba(23, 27, 31, .78);
  border: 1px solid rgba(255, 255, 255, .22);
  border-radius: 3px;
  padding: 2px 7px;
  pointer-events: none;
}
.stage.with-mark { outline: 1px dashed var(--clay); outline-offset: 2px; }
.frame-vec { width: 100%; height: 100%; position: absolute; inset: 0; z-index: 1; }
.vec-poly { fill: rgba(143, 170, 162, .16); stroke: rgba(184, 202, 194, .8); stroke-width: .25; }
.vec-line { fill: none; stroke: var(--ochre); stroke-width: .3; }
.vec-pt { fill: var(--clay); }
.frame-raw {
  font-family: var(--mono);
  font-size: 11px;
  line-height: 1.6;
  color: var(--plate-bright);
  max-width: calc(100% - 48px);
  max-height: calc(100% - 40px);
  overflow: auto;
  margin: 0;
  z-index: 1;
  white-space: pre-wrap;
  word-break: break-all;
}

/* 要素选择 */
.feat-panel {
  position: absolute;
  bottom: 10px;
  left: 12px;
  right: 12px;
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
  z-index: 1;
}
.feat-label { font-size: 10px; letter-spacing: .14em; color: var(--plate-ink); margin-right: 4px; }
.feat-chip {
  font-family: var(--mono);
  font-size: 10px;
  color: var(--plate-ink);
  background: transparent;
  border: 1px solid var(--plate-line);
  border-radius: 3px;
  padding: 2px 7px;
  cursor: pointer;
  transition: border-color .2s ease, color .2s ease;
}
.feat-chip:hover { color: var(--plate-bright); border-color: var(--plate-ink); }
.feat-chip.on { color: #1f262b; background: var(--ochre); border-color: var(--ochre); }
.feat-more { font-size: 10px; color: var(--plate-ink); letter-spacing: .1em; }

/* 空闲/运行/失败 */
.reticle {
  position: relative;
  width: 44px;
  height: 44px;
  border: 1px solid var(--plate-line);
  border-radius: 50%;
}
.reticle::before, .reticle::after {
  content: '';
  position: absolute;
  background: var(--plate-line);
}
.reticle::before { left: -9px; top: 50%; width: 62px; height: 1px; }
.reticle::after { top: -9px; left: 50%; width: 1px; height: 62px; }
.reticle.run { border-color: var(--ochre); }
.reticle.run::before, .reticle.run::after { background: var(--ochre); animation: pulse 1.4s ease-in-out infinite; }
.reticle.err { border-color: var(--clay); }
.reticle.err::before, .reticle.err::after { background: var(--clay); }
.plate-msg { margin: 16px 24px 0; font-size: 13px; color: var(--plate-bright); text-align: center; }
.plate-mono { margin-top: 6px; font-size: 10px; letter-spacing: .18em; color: var(--plate-ink); }
.plate.idle .plate-msg { opacity: .85; }

/* 属性表 */
.feat-table { margin-top: 14px; border: 1px solid var(--line); border-radius: 6px; overflow: hidden; }
.table-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 7px 12px;
  font-size: 10px;
  letter-spacing: .14em;
  color: var(--ink-3);
  background: var(--surface-2);
  border-bottom: 1px solid var(--line);
}
.trunc-note { letter-spacing: .06em; }
.prop-list {
  display: grid;
  grid-template-columns: minmax(90px, 40%) 1fr;
  margin: 0;
  max-height: 140px;
  overflow: auto;
}
.prop-list dt {
  font-size: 11px;
  color: var(--ink-3);
  padding: 6px 12px;
  border-bottom: 1px solid var(--line-2);
  border-right: 1px solid var(--line-2);
  background: var(--surface-2);
  word-break: break-all;
}
.prop-list dd {
  font-size: 12px;
  color: var(--ink-2);
  margin: 0;
  padding: 6px 12px;
  border-bottom: 1px solid var(--line-2);
  word-break: break-all;
}
.feat-empty { margin: 14px 0 0; font-size: 11px; letter-spacing: .12em; color: var(--ink-3); }

/* ---------- 胶片条 ---------- */
.film-strip {
  display: flex;
  gap: 8px;
  margin-top: 14px;
  overflow-x: auto;
  padding-bottom: 4px;
  align-items: center;
}
.strip-label {
  flex-shrink: 0;
  font-size: 10px;
  letter-spacing: .18em;
  color: var(--ink-3);
  margin-right: 2px;
}
.strip-label + .strip-label { margin-left: 10px; }
.frame-cell {
  position: relative;
  width: 72px;
  flex-shrink: 0;
  height: 52px;
  padding: 0;
  border: 1px solid var(--line);
  background: var(--surface-2);
  border-radius: 4px;
  overflow: hidden;
  cursor: pointer;
  transition: border-color .2s ease, box-shadow .2s ease;
}
.frame-cell img { width: 100%; height: 100%; object-fit: cover; }
.cell-glyph { width: 100%; height: 100%; padding: 12px; color: var(--ink-3); }
.err-glyph { color: var(--clay); }
.big-glyph { color: var(--ink-3); }
.cell-raw {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
  font-size: 10px;
  letter-spacing: .1em;
  color: var(--ink-3);
}
.cell-idx {
  position: absolute;
  bottom: 2px;
  right: 3px;
  font-size: 9px;
  color: var(--plate-bright);
  background: rgba(23, 27, 31, .72);
  border-radius: 2px;
  padding: 0 3px;
  line-height: 1.6;
}
.frame-cell.on { border-color: var(--pine); box-shadow: 0 0 0 1px var(--pine); }
.frame-cell:focus-visible { outline: 2px solid var(--pine); outline-offset: 1px; }

@keyframes pulse { 50% { opacity: .35; } }
@keyframes swell { from { opacity: 0; transform: scale(.985); } }
</style>