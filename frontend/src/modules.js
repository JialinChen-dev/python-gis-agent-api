// 11 个算法模块元数据 —— 驱动工作流节点动态表单
// param.type: string | number | boolean | select | file
const commonParams = [
  {
    key: 'bbox', label: '经纬度范围 bbox', type: 'string',
    placeholder: 'minlon,minlat,maxlon,maxlat（留空按全幅处理）',
    help: '裁剪范围，格式：minlon,minlat,maxlon,maxlat',
  },
  {
    key: 'output_name', label: '输出文件名', type: 'string', default: 'result',
    placeholder: '结果文件前缀',
    help: '输出文件名前缀，默认 result',
  },
]

export const MODULES = [
  {
    key: 'water_auto', label: '水质自动反演', icon: '🌊',
    desc: '叶绿素 / 悬浮固体 / 透明度 / 水华 / 浊度 / 黄藻识别',
    params: [
      { key: 'algo', label: '算法类型', type: 'select', required: true, options: [
        { value: 'CHI', label: '叶绿素浓度反演' },
        { value: 'TSS', label: '悬浮固体浓度' },
        { value: 'SD', label: '水体透明度' },
        { value: 'WBI', label: '水华识别' },
        { value: 'ZD', label: '浊度' },
        { value: 'HUANG', label: '黄藻识别' },
      ] },
      { key: 'province', label: '省份', type: 'select', ref: 'province', placeholder: '与导入参照矢量逐字符一致（可选）' },
      { key: 'name', label: '区域名称', type: 'select', ref: 'name' },
      { key: 'red_band', label: '红波段编号', type: 'number', default: 1, help: 'GF-PMS 默认 B1（CHI/WBI/HUANG 用）' },
      { key: 'nir_band', label: '近红外波段编号', type: 'number', default: 4, help: 'GF-PMS 默认 B4（CHI/WBI/HUANG 用）' },
      { key: 'min_polygon', label: '最小图斑面积(m²)', type: 'number', default: 500 },
      { key: 'generate_png', label: '生成 PNG 预览', type: 'boolean', default: true },
      { key: 'generate_vector', label: '生成矢量文件', type: 'boolean', default: false },
      { key: 'huang_water_tif', label: '黄藻水体掩膜 TIF 路径', type: 'string', help: 'HUANG 算法必填' },
      { key: 'huang_vegetation_tif', label: '黄藻植被掩膜 TIF 路径', type: 'string', help: 'HUANG 算法必填' },
    ],
  },
  {
    key: 'black_water', label: '黑臭水体识别', icon: '🕳️',
    desc: 'NDWI 水体检测 + 黑臭程度判定',
    params: [
      { key: 'water_shp', label: '水域矢量文件', type: 'file', required: false, accept: '.shp,.geojson,.json,.zip', help: '未提供时默认全幅 NDWI 检测' },
    ],
  },
  {
    key: 'leg_ena', label: '水面侵占分析', icon: '🏞️',
    desc: '结合水面参照矢量检测侵占图斑',
    params: [
      { key: 'province', label: '省份', type: 'select', ref: 'province', required: true, placeholder: '必传，用于查询水面侵占参照矢量' },
      { key: 'area_name', label: '区域名称', type: 'select', ref: 'name', required: true, placeholder: '必传，配合 province 精确查询参照矢量' },
      { key: 'min_polygon_area', label: '最小图斑面积(m²)', type: 'number', default: 500 },
    ],
  },
  {
    key: 'leg_occupy_land', label: '耕地侵占分析', icon: '🚜',
    desc: '结合耕地红线检测违法侵占',
    params: [
      { key: 'min_polygon', label: '最小图斑面积(m²)', type: 'number', default: 500 },
      { key: 'province', label: '省份标识', type: 'select', ref: 'province', required: true, placeholder: '必填，用于查询耕地红线参照（无参照将任务失败）' },
      { key: 'area_name', label: '区域名称', type: 'select', ref: 'name' },
    ],
  },
  {
    key: 'leg_tsm', label: '悬浮泥沙反演', icon: '🏔️',
    desc: '悬浮泥沙浓度 + 非法排污监测',
    params: [
      { key: 'province', label: '省份名', type: 'select', ref: 'province', placeholder: '可选；提供则查询非法排污参照掩膜' },
    ],
  },
  {
    key: 'atmos_trace', label: '大气污染痕迹分析', icon: '☁️',
    desc: '污染轮廓贴合度分析',
    params: [
      { key: 'concavity', label: '轮廓贴合度', type: 'number', placeholder: '0~20，越小越贴合实际污染形状', min: 0, max: 20, help: '像素边长阈值，缺省=凸包' },
    ],
  },
  {
    key: 'forest_land_optics', label: '林地光学变化检测', icon: '🌲',
    desc: '双时相 CVA / 单时相 RL 变化检测（需要 2 个时相 TIF）',
    minFiles: 2, maxFiles: 2,
    params: [
      { key: 'judgefunction', label: '算法类型', type: 'select', default: 'twice', options: [
        { value: 'twice', label: '双影像 CVA' },
        { value: 'once', label: '单影像 RL' },
      ] },
      { key: 'province', label: '省份', type: 'select', ref: 'province', required: true },
      { key: 'area_name', label: '区域名称', type: 'select', ref: 'name', required: true },
      { key: 'meter', label: '最小面积阈值', type: 'number', default: 200 },
    ],
  },
  {
    key: 'vgt_des', label: '植被退化/沙漠化分析', icon: '🏜️',
    desc: '双时相变化检测 / 单时相指标分析',
    params: [
      { key: 'algo', label: '算法类型', type: 'select', required: true, default: 'runtask', options: [
        { value: 'runtask', label: '双时相变化检测（需2个TIF）' },
        { value: 'indextask', label: '单时相指标（需1个TIF）' },
      ] },
      { key: 'province', label: '省份标识', type: 'select', ref: 'province', required: true, placeholder: '必传，用于查询草地掩膜参照' },
      { key: 'grass_path', label: '草地掩膜路径', type: 'string' },
      { key: 'areaname', label: '区域名称', type: 'select', ref: 'name', required: true, placeholder: '必传，配合 province 精确查询参照矢量' },
    ],
  },
  {
    key: 'clip_connectfunc', label: '河流连通域分析', icon: '🔗',
    desc: '河流参照矢量裁剪 + 连通域计算',
    params: [
      { key: 'province', label: '省份名称', type: 'select', ref: 'province', required: true, placeholder: '必传，用于查询河流参照矢量' },
      { key: 'name', label: '区域名称', type: 'select', ref: 'name', required: true, placeholder: '必传，用于精确查询参照矢量' },
      { key: 'callback_url', label: '回调 URL', type: 'string', placeholder: '任务完成后的回调地址（可选）' },
    ],
  },
  {
    key: 'est_ph', label: '土壤 pH 估算', icon: '🧪',
    desc: '基于多时相 Sentinel-2 反演土壤 pH',
    minFiles: 2,
    params: [],
  },
  {
    key: 'sea_ea', label: '海域要素分析', icon: '🌊',
    desc: '海域遥感要素分析',
    params: [],
  },
]

for (const m of MODULES) {
  m.params = [...m.params, ...commonParams]
}

export function getModule(key) {
  return MODULES.find((m) => m.key === key)
}

// 模块「所需 TIF 张数」{min,max}：vgt_des 按 algo（indextask=1、runtask=2）动态；
// 其余按模块元数据 minFiles/maxFiles；无约束返回 null。
// 供前端早期门禁（计划确认卡）、算法执行节点文件数提示统一消费。
export function requiredFilesFor(moduleKey, algo) {
  const m = getModule(moduleKey)
  if (!m) return null
  if (m.key === 'vgt_des') return (algo === 'indextask') ? { min: 1, max: 1 } : { min: 2, max: 2 }
  if (m.minFiles || m.maxFiles) return { min: m.minFiles || 1, max: m.maxFiles || null }
  return null
}
