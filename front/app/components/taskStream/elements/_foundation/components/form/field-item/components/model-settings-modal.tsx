'use client'
import type { FC, ReactNode } from 'react'
import React, { useEffect, useState, useMemo } from 'react'
import { Checkbox, InputNumber, Modal, Slider, Tooltip } from 'antd'
import type { ThinkingMeta } from '@/infrastructure/utils/thinking-meta'

// enable_think 为三态数据结构: default=跟随模型默认(不传参数) / on=开启思考 / off=关闭思考
// UI 首版以复选框呈现: 不勾选=default, 勾选=off; on 档二期换 Segmented 时启用
type ModelSettings = {
  temperature: number
  top_p: number
  max_tokens: number
  enable_think?: 'default' | 'on' | 'off'
}

type ModelSettingsModalProps = {
  visible: boolean
  onOk: (settings: any) => void
  onCancel: () => void
  initialSettings?: any
  readOnly?: boolean
  title?: string
  width?: number
  children?: ReactNode // 完全自定义的内容
  type?: 'default' | 'custom' // 类型：默认模式或完全自定义模式
  thinkingMeta?: ThinkingMeta // 当前模型的思考能力元数据
  // 当前推理服务是否仍是旧版 legacy 部署(没有思考参数通道, 开关勾了也不生效)
  legacyService?: boolean
}

const ModelSettingsModal: FC<ModelSettingsModalProps> = ({
  visible,
  onOk,
  onCancel,
  initialSettings = {},
  readOnly = false,
  title = '模型设置',
  width = 600,
  children,
  type = 'default',
  thinkingMeta,
  legacyService = false,
}) => {
  const [modelSettings, setModelSettings] = useState<ModelSettings>({
    temperature: 0.8,
    top_p: 0.7,
    max_tokens: 4096,
    enable_think: 'default',
  })

  // 使用 useMemo 缓存 initialSettings 对象，避免无限循环
  const memoizedInitialSettings = useMemo(() => ({
    temperature: initialSettings?.temperature || 0.8,
    top_p: initialSettings?.top_p || 0.7,
    max_tokens: initialSettings?.max_tokens || 4096,
    enable_think: initialSettings?.enable_think || 'default',
  }), [
    initialSettings?.temperature,
    initialSettings?.top_p,
    initialSettings?.max_tokens,
    initialSettings?.enable_think,
  ])

  // 每次打开弹窗时, 用节点里已保存的值初始化表单(切换模型后重开也能反映最新设置)。
  // 只依赖 visible: initialSettings 每次渲染都是新对象, 依赖它会无限循环。
  useEffect(() => {
    if (visible && type === 'default' && initialSettings) {
      setModelSettings({
        temperature: initialSettings.temperature || 0.8,
        top_p: initialSettings.top_p || 0.7,
        max_tokens: initialSettings.max_tokens || 4096,
        enable_think: initialSettings.enable_think || 'default',
      })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible])

  const thinkingType = thinkingMeta?.type || 'none'
  const isAlwaysThinking = thinkingType === 'always'
  const hideThinkingControl = thinkingType === 'none' && !!thinkingMeta

  const handleOk = () => {
    if (type === 'custom') {
      // 自定义模式下，由子组件处理数据
      onOk(initialSettings)
    }
    else {
      // 默认模式返回标准设置
      onOk(modelSettings)
    }
  }

  const handleCancel = () => {
    onCancel()
  }

  return (
    <Modal
      title={title}
      open={visible}
      onOk={handleOk}
      onCancel={handleCancel}
      okText="确定"
      cancelText="取消"
      width={width}
      className="model-settings-modal"
    >
      <div className="space-y-6 py-4">
        {type === 'custom'
          ? (
            // 完全自定义模式
            children
          )
          : (
            // 默认模式 - 标准的Temperature、Top P、Max Tokens
            <>
              {/* Temperature 设置 */}
              <div className="space-y-3">
                <div className="flex items-center justify-between">
                  <label className="text-sm font-medium text-gray-900">生成创造性</label>
                  <InputNumber
                    min={0}
                    max={1}
                    step={0.1}
                    value={modelSettings.temperature}
                    onChange={value => setModelSettings({ ...modelSettings, temperature: value as number })}
                    className="w-20"
                    size="small"
                    disabled={readOnly}
                  />
                </div>
                <Slider
                  min={0}
                  max={1}
                  step={0.1}
                  value={modelSettings.temperature}
                  onChange={value => setModelSettings({ ...modelSettings, temperature: value })}
                  className="w-full"
                  disabled={readOnly}
                />
                <p className="text-xs text-gray-500">temperature：控制输出的随机性，值越高输出越随机</p>
              </div>

              {/* Top P 设置 */}
              <div className="space-y-3">
                <div className="flex items-center justify-between">
                  <label className="text-sm font-medium text-gray-900">采样范围</label>
                  <InputNumber
                    min={0}
                    max={1}
                    step={0.1}
                    value={modelSettings.top_p}
                    onChange={value => setModelSettings({ ...modelSettings, top_p: value as number })}
                    className="w-20"
                    size="small"
                    disabled={readOnly}
                  />
                </div>
                <Slider
                  min={0}
                  max={1}
                  step={0.1}
                  value={modelSettings.top_p}
                  onChange={value => setModelSettings({ ...modelSettings, top_p: value })}
                  className="w-full"
                  disabled={readOnly}
                />
                <p className="text-xs text-gray-500">TopP：控制词汇选择的多样性，值越高选择越多样</p>
              </div>

              {/* Max Output Token 设置 */}
              <div className="space-y-3">
                <div className="flex items-center justify-between">
                  <label className="text-sm font-medium text-gray-900">最大输出长度</label>
                  <InputNumber
                    min={1}
                    max={10000}
                    step={1}
                    value={modelSettings.max_tokens}
                    onChange={value => setModelSettings({ ...modelSettings, max_tokens: value as number })}
                    className="w-24"
                    size="small"
                    disabled={readOnly}
                  />
                </div>
                <Slider
                  min={1}
                  max={10000}
                  step={1}
                  value={modelSettings.max_tokens}
                  onChange={value => setModelSettings({ ...modelSettings, max_tokens: value })}
                  className="w-full"
                  disabled={readOnly}
                />
                <p className="text-xs text-gray-500">Max Output Token：控制输出文本的最大长度</p>
              </div>

              {/* 思考过程控制 */}
              {!hideThinkingControl && (
                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <label className="text-sm font-medium text-gray-900">思考过程</label>
                    <Tooltip
                      title={isAlwaysThinking
                        ? '该模型思考过程不可关闭，仅支持在运行结果中折叠展示'
                        : '勾选后调用该模型时不输出思考过程；不勾选则跟随模型默认行为'}
                    >
                      <Checkbox
                        checked={modelSettings.enable_think === 'off'}
                        disabled={readOnly || isAlwaysThinking}
                        onChange={e => setModelSettings({
                          ...modelSettings,
                          enable_think: e.target.checked ? 'off' : 'default',
                        })}
                      >
                        关闭思考过程输出
                      </Checkbox>
                    </Tooltip>
                  </div>
                  <p className="text-xs text-gray-500">
                    {isAlwaysThinking
                      ? '该模型为深度思考模型，思考过程无法通过参数关闭'
                      : '适用于 Qwen3 等混合思考模型，控制是否输出 &lt;think&gt; 思考内容'}
                  </p>
                  {legacyService && !isAlwaysThinking && (
                    <p className="text-xs text-amber-600">
                      当前推理服务仍是旧版接口部署，此开关暂不生效；重启该推理服务后生效
                    </p>
                  )}
                </div>
              )}
            </>
          )
        }
      </div>
    </Modal>
  )
}

export default ModelSettingsModal
export type { ModelSettings }
