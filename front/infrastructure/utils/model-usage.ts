// 模型卡片「使用情况」展示工具: 与后端 parts/models_hub/delete_service.py 保持一致
// (tenant_key 消歧规则、usage 结构两处必须同步修改)
export type ModelUsageSpace = {
  tenant_id: string
  tenant_name: string
  tenant_key: string
}

export type ModelUsageService = {
  id: number
  name: string
  tenant_id: string
  tenant_name: string
  tenant_key: string
  num_gpus: number
}

export type ModelUsage = {
  service_count: number
  spaces: ModelUsageSpace[]
  services: ModelUsageService[]
}

// 空间消歧短标识: 系统内置空间 id(00000000-...-N)展示为 "00000000-N"; 普通 uuid 取前 8 位
export const tenantKey = (tenantId?: string | null): string => {
  if (!tenantId)
    return ''
  const tid = String(tenantId)
  if (tid.startsWith('00000000-')) {
    const last = (tid.split('-').pop() || '0').replace(/^0+/, '') || '0'
    return `00000000-${last}`
  }
  return tid.slice(0, 8)
}

// 是否展示角标: 已下载的本地模型且有推理服务引用
export const shouldShowUsageBadge = (item: any): boolean => {
  if (!item || item.model_type !== 'local' || Number(item.model_status) !== 3)
    return false
  const usage = item.infer_usage
  return !!usage && Number(usage.service_count) > 0
}

// 角标文案:「被 2 个空间 · 2 个推理服务使用」; 无引用返回 null
export const formatUsageBadge = (usage?: ModelUsage | null): string | null => {
  if (!usage || !Number(usage.service_count))
    return null
  return `被 ${usage.spaces.length} 个空间 · ${usage.service_count} 个推理服务使用`
}

// Popover/删除弹窗明细行:「民政(efb0ed6b) · Qwen3-14B · 占2卡」; 同名空间才带消歧段
export const formatUsageRows = (usage?: ModelUsage | null): string[] => {
  if (!usage || !usage.services?.length)
    return []
  const duplicatedNames = new Set<string>()
  const allNames = usage.spaces.map(s => s.tenant_name || '')
  for (const name of allNames) {
    if (allNames.filter(n => n === name).length > 1)
      duplicatedNames.add(name)
  }
  return usage.services.map((s) => {
    const space = s.tenant_name || '未知空间'
    const key = s.tenant_key || tenantKey(s.tenant_id)
    const disambig = duplicatedNames.has(space) && key ? `(${key})` : ''
    const gpus = Number(s.num_gpus) > 1 ? ` · 占${s.num_gpus}卡` : ''
    return `${space}${disambig} · ${s.name}${gpus}`
  })
}

// 字节转可读大小(删除弹窗展示释放空间)
export const formatBytes = (bytes?: number | null): string => {
  const n = Number(bytes) || 0
  if (n <= 0)
    return '0GB'
  const gb = n / (1024 ** 3)
  if (gb >= 1)
    return `${gb.toFixed(1)}GB`
  return `${(n / (1024 ** 2)).toFixed(1)}MB`
}
