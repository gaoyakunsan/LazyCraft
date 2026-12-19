/**
 * 模型使用情况展示工具单测(设计文档 docs/model-delete-usage-design.md §7.2)
 * 规则须与后端 parts/models_hub/delete_service.py tenant_key 保持同步
 */
import { formatBytes, formatUsageBadge, formatUsageRows, shouldShowUsageBadge, tenantKey } from '@/infrastructure/utils/model-usage'

const makeUsage = (overrides: any = {}) => ({
  service_count: 2,
  spaces: [
    { tenant_id: 'efb0ed6b-31b4-4008-b14f-6bca03d8aa05', tenant_name: '民政', tenant_key: 'efb0ed6b' },
    { tenant_id: '00000000-0000-0000-0000-000000000001', tenant_name: '个人空间', tenant_key: '00000000-1' },
  ],
  services: [
    { id: 4, name: 'Qwen3-14B', tenant_id: 'efb0ed6b-31b4-4008-b14f-6bca03d8aa05', tenant_name: '民政', tenant_key: 'efb0ed6b', num_gpus: 2 },
    { id: 30001, name: 'Qwen3-14B', tenant_id: '00000000-0000-0000-0000-000000000001', tenant_name: '个人空间', tenant_key: '00000000-1', num_gpus: 1 },
  ],
  ...overrides,
})

describe('tenantKey 消歧规则', () => {
  test('系统内置空间取尾段', () => {
    expect(tenantKey('00000000-0000-0000-0000-000000000001')).toBe('00000000-1')
    expect(tenantKey('00000000-0000-0000-0000-000000000010')).toBe('00000000-10')
  })

  test('普通 uuid 取前 8 位', () => {
    expect(tenantKey('efb0ed6b-31b4-4008-b14f-6bca03d8aa05')).toBe('efb0ed6b')
  })

  test('空值返回空串', () => {
    expect(tenantKey('')).toBe('')
    expect(tenantKey(null)).toBe('')
    expect(tenantKey(undefined)).toBe('')
  })
})

describe('shouldShowUsageBadge 角标显隐', () => {
  test('已下载且有引用 → 显示', () => {
    expect(shouldShowUsageBadge({ model_type: 'local', model_status: 3, infer_usage: { service_count: 1 } })).toBe(true)
  })

  test('未下载 / 删除中 / 在线模型 / 无引用 → 不显示', () => {
    expect(shouldShowUsageBadge({ model_type: 'local', model_status: 1, infer_usage: { service_count: 1 } })).toBe(false)
    expect(shouldShowUsageBadge({ model_type: 'local', model_status: 5, infer_usage: { service_count: 1 } })).toBe(false)
    expect(shouldShowUsageBadge({ model_type: 'online', model_status: 3, infer_usage: { service_count: 1 } })).toBe(false)
    expect(shouldShowUsageBadge({ model_type: 'local', model_status: 3, infer_usage: { service_count: 0 } })).toBe(false)
    expect(shouldShowUsageBadge({ model_type: 'local', model_status: 3, infer_usage: null })).toBe(false)
    expect(shouldShowUsageBadge(null)).toBe(false)
  })

  test('status 为字符串数字也识别(接口历史形态)', () => {
    expect(shouldShowUsageBadge({ model_type: 'local', model_status: '3', infer_usage: { service_count: 2 } })).toBe(true)
  })
})

describe('formatUsageBadge / formatUsageRows', () => {
  test('角标文案含空间数与服务数', () => {
    expect(formatUsageBadge(makeUsage())).toBe('被 2 个空间 · 2 个推理服务使用')
  })

  test('无引用返回 null', () => {
    expect(formatUsageBadge(null)).toBeNull()
    expect(formatUsageBadge(makeUsage({ service_count: 0, services: [], spaces: [] }))).toBeNull()
  })

  test('明细行:不同名空间不附加消歧段,占多卡标注', () => {
    const rows = formatUsageRows(makeUsage())
    expect(rows).toEqual([
      '民政 · Qwen3-14B · 占2卡',
      '个人空间 · Qwen3-14B',
    ])
  })

  test('同名空间(如多个个人空间)附加 tenant_key 消歧段', () => {
    const usage = makeUsage({
      spaces: [
        { tenant_id: '00000000-0000-0000-0000-000000000001', tenant_name: '个人空间', tenant_key: '00000000-1' },
        { tenant_id: '4229e5d2-e8ba-4920-abe1-2d54aa4189fb', tenant_name: '个人空间', tenant_key: '4229e5d2' },
      ],
      services: [
        { id: 30001, name: 'bge-m3', tenant_id: '00000000-0000-0000-0000-000000000001', tenant_name: '个人空间', tenant_key: '00000000-1', num_gpus: 1 },
        { id: 60001, name: 'bge-m3', tenant_id: '4229e5d2-e8ba-4920-abe1-2d54aa4189fb', tenant_name: '个人空间', tenant_key: '4229e5d2', num_gpus: 1 },
      ],
    })
    expect(formatUsageRows(usage)).toEqual([
      '个人空间(00000000-1) · bge-m3',
      '个人空间(4229e5d2) · bge-m3',
    ])
  })
})

describe('formatBytes', () => {
  test('GB/MB/零值', () => {
    expect(formatBytes(28 * 1024 ** 3)).toBe('28.0GB')
    expect(formatBytes(300 * 1024 ** 2)).toBe('300.0MB')
    expect(formatBytes(0)).toBe('0GB')
    expect(formatBytes(null)).toBe('0GB')
  })
})
