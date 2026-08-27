// geo.js —— 影像帧地理坐标(EPSG:4326) → 像素坐标映射工具
// 复用自 ResultViewer bbox overlay 的仿射公式：帧 f 携带 4326 bounds + 像素宽高即可叠加任何
// 4326 几何（bbox 矩形、矢量勾画面、算法结果面）到静态缩略图上，仅标记随数据变化、图像不动。
//
// f 形如：{ bounds: [w, s, e, n], width, height }（uploadPreview / 任务 preview 返回）。

function axis(f) {
  if (!f || !Array.isArray(f.bounds) || f.bounds.length < 4) return null
  const [w, s, e, n] = f.bounds
  if (!(e - w > 0 && n - s > 0)) return null
  return { w, s, e, n, W: f.width || 1, H: f.height || 1 }
}

// 经纬度 [lon,lat] → 帧内像素 {x,y}；不做越界拦截（越界点映射到 viewBox 外，由 svg overflow 裁剪）
export function lonlatToPixel(f, lonlat) {
  const a = axis(f)
  if (!a || !Array.isArray(lonlat)) return null
  const [lon, lat] = lonlat
  return {
    x: ((lon - a.w) / (a.e - a.w)) * a.W,
    y: ((a.n - lat) / (a.n - a.s)) * a.H,
  }
}

// 某经纬度是否落在帧地理范围内（用于剔除明显选错区域的叠加）
export function lonInFrame(f, lonlat) {
  const a = axis(f)
  if (!a || !Array.isArray(lonlat)) return false
  const [lon, lat] = lonlat
  return lon >= a.w - 1e-9 && lon <= a.e + 1e-9 && lat >= a.s - 1e-9 && lat <= a.n + 1e-9
}

// bbox 字符串/数组 [w,s,e,n]（4326）→ 帧内像素矩形 {x,y,w,h}（与旧 overlay 公式一致）
export function bboxToRect(f, rawBbox) {
  if (rawBbox == null) return null
  const b = (Array.isArray(rawBbox) ? rawBbox : String(rawBbox).split(',')).map(Number)
  if (b.length !== 4 || b.some((x) => !Number.isFinite(x))) return null
  const a = axis(f)
  if (!a) return null
  if (!(b[0] >= a.w - 1e-9 && b[2] <= a.e + 1e-9 && b[1] >= a.s - 1e-9 && b[3] <= a.n + 1e-9)) return null
  return {
    x: ((b[0] - a.w) / (a.e - a.w)) * a.W,
    y: ((a.n - b[3]) / (a.n - a.s)) * a.H,
    w: ((b[2] - b[0]) / (a.e - a.w)) * a.W,
    h: ((b[3] - b[1]) / (a.n - a.s)) * a.H,
  }
}

// 线性环（[[lon,lat],...]）→ svg <path> d；环整体须至少一个顶点在帧内才返回（防画错区域）
export function ringToPath(f, ring) {
  if (!Array.isArray(ring) || ring.length < 3) return null
  let anchored = false
  const pts = []
  for (const p of ring) {
    if (!Array.isArray(p) || p.length < 2 || !Number.isFinite(p[0]) || !Number.isFinite(p[1])) return null
    if (lonInFrame(f, p)) anchored = true
    pts.push(lonlatToPixel(f, p))
  }
  if (!anchored) return null
  return pts
    .map((p, i) => `${i ? 'L' : 'M'}${p.x.toFixed(2)},${p.y.toFixed(2)}`)
    .join(' ') + ' Z'
}

// GeoJSON（字符串或对象）FeatureCollection → [{ d, ringCount }]，逐外环生成 path（多环取最大外环）
export function polygonPaths(f, geojson) {
  if (geojson == null) return []
  let data = geojson
  if (typeof geojson === 'string') {
    try {
      data = JSON.parse(geojson)
    } catch {
      return []
    }
  }
  if (!data || data.type !== 'FeatureCollection' || !Array.isArray(data.features)) return []
  const paths = []
  for (const feat of data.features || []) {
    const g = feat?.geometry
    if (!g) continue
    let rings = []
    if (g.type === 'Polygon' && Array.isArray(g.coordinates) && g.coordinates.length) {
      rings = g.coordinates
    } else if (g.type === 'MultiPolygon' && Array.isArray(g.coordinates)) {
      // 取每个子多边形的最大外环
      rings = g.coordinates
        .filter((poly) => Array.isArray(poly) && poly.length)
        .map((poly) => poly[0])
    }
    for (const ring of rings) {
      const d = ringToPath(f, ring)
      if (d) paths.push({ d, ringCount: rings.length })
    }
  }
  return paths
}