'use client'
import type { FC } from 'react'
import React, { useEffect, useState } from 'react'
import { Button } from 'antd'
import classNames from 'classnames'
import type { FieldItemProps } from '../types'
import { ValueType, flattenTree, formatValueByType, traveTree } from './utils'
import ModelSettingsModal, { type ModelSettings } from './components/model-settings-modal'
import { Cascader } from '@/app/components/taskStream/elements/_foundation/components/form/base'
import { get } from '@/infrastructure/api/base'
import { getThinkingMeta } from '@/infrastructure/utils/thinking-meta'
import Icon from '@/app/components/base/iconFont'

// 只有以 OpenAI server 部署(/v1/ 结尾)的服务才有思考参数通道; 旧版 legacy 部署
// (/generate 等结尾)收不到 chat_template_kwargs, 设置弹窗据此给出提示
const isLegacyService = (url?: string | null) => {
  const value = String(url || '')
  return !!value && value !== '暂无数据' && !value.endsWith('/v1/')
}

const FieldItem: FC<Partial<FieldItemProps>> = ({
  disabled,
  readOnly,
  onChange,
  nodeData,
  resourceData,
  itemProps,
}) => {
  // 兼容旧节点：支持 model_type 和 model_kind 两种字段名
  const model_kind = (itemProps as Record<string, string>)?.model_kind || (itemProps as Record<string, string>)?.model_type
  const model_show_type = (itemProps as Record<string, string>)?.model_show_type || (itemProps as Record<string, string>)?.model_type
  const inputs = nodeData.llm || nodeData || resourceData || {}
  const [originTreeData, setOriginTreeData] = useState<any[]>([])
  const [flattenedTreeData, setFlattenedTreeData] = useState<any[]>([])
  const [isModalVisible, setIsModalVisible] = useState<boolean>(false)
  const [isFetching, setIsFetching] = useState<boolean>(false)
  const lastFetchedModelKind = React.useRef<string | undefined>(undefined)

  useEffect(() => {
    // 只有当 model_kind 存在且模型来源是 inference_service 时才发起请求
    if (!model_kind) {
      setOriginTreeData([])
      setFlattenedTreeData([])
      lastFetchedModelKind.current = undefined
      return
    }

    // 检查是否是平台推理服务
    const isInferenceService = inputs.payload__model_source === 'inference_service'
    if (!isInferenceService) {
      setOriginTreeData([])
      setFlattenedTreeData([])
      lastFetchedModelKind.current = undefined
      return
    }

    // 防止重复请求：如果正在请求中，或已经请求过相同的 model_kind，则跳过
    if (isFetching || lastFetchedModelKind.current === model_kind)
      return
    setIsFetching(true)
    lastFetchedModelKind.current = model_kind

    get(`/infer-service/list/draw?qtype=already&model_kind=${model_kind}&available=1`).then((res: any) => {
      setIsFetching(false)
      // post('/infer-service/list', { body: { page: 1, per_page: 9999 } }).then((res: any) => {
      const data = Array.isArray(res?.result?.result)
        // ? res?.result?.result?.filter((child: any) => !model_type || child?.model_type === model_type) // 过滤模型类别localLLM/Embedding
        ? res?.result?.result
        : []
      // data[0].online_count = 1
      // data[0].services = [{
      //   id: 21,
      //   name: '111',
      //   status: 'Ready',
      //   job_id: 'inf-250228025825250951-321e9',
      //   token: '00000000-0000-0000-0000-000000000000',
      //   logs: 'Pending',
      //   created_by: 'administrator',
      //   created_at: '2025-02-25 09:11:26',
      //   updated_at: '2025-02-25 09:11:26',
      // }]

      const currentActiveInferenceServices = [
        // ...data?.filter((item: any) => item?.online_count > 0 && item?.services?.length),
        ...data?.filter((item: any) => item?.services?.length),
      ]
      const currentTreeData = traveTree(currentActiveInferenceServices || [], (item: any, parent) => {
        // services后端已经过滤为status=Ready的服务列表
        item.children = item?.services?.length ? item.services : undefined
        item.value = item.services?.length
          ? `parent__${item?.id}`
          : `${item?.job_id}`
        item.keys = (parent?.keys || []).concat(item?.value)
        return {
          label: item?.name,
          value: item?.value,
          children: item.children,
          keys: item.keys,
          jobId: item.job_id,
          token: item.token,
          id: item.id,
          base_model: item.base_model || '暂无数据',
          deploy_method: item.deploy_method || '暂无数据',
          url: item.url || '暂无数据',
        }
      })
      setOriginTreeData([...currentTreeData])

      const currentFlattenedTreeData = flattenTree(currentTreeData)
      setFlattenedTreeData([...currentFlattenedTreeData])
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [model_kind, inputs.payload__model_source])

  // 把节点里选中的服务与就绪列表对齐。
  // 服务重启后 vLLM 随机端口会变, 叶子值(AMS endpoint)跟着变: 依次按 服务 id -> 叶子值 -> 服务名 匹配,
  // 匹配到就刷新节点里的快照字段, 并回填服务 id / 服务名(后端运行时按它们重新解析地址)。
  const syncSelectedService = (treeData: any[]) => {
    if (!treeData.length)
      return
    const currentValue = formatValueByType(inputs.payload__inference_service, ValueType.String)
    // 只在叶子节点(具体服务)里找: 父节点是服务组, 它的 id 与服务 id 可能相同, 字段却是空的,
    // 匹配到父节点会把节点里的模型名 / 地址刷成空值
    const findLeaf = (predicate: (child: any) => boolean) =>
      treeData.find(child => !Array.isArray(child.children) && predicate(child))
    const matchedService = (inputs?.payload__service_id
      ? findLeaf(child => String(child.id) === String(inputs.payload__service_id))
      : undefined)
      || (currentValue
        ? findLeaf(child => child.value === currentValue)
        : undefined)
      || (inputs?.payload__service_name
        ? findLeaf(child => child.label === inputs.payload__service_name)
        : undefined)
    if (matchedService) {
      const matchedKeys = matchedService?.keys || []
      if (!inputs?.payload__inference_service_selected_keys?.length
        || !inputs?.payload__jobid
        || !inputs?.payload__token
        || !inputs?.payload__service_id
        || inputs?.payload__inference_service !== matchedService?.value
        || JSON.stringify(inputs?.payload__inference_service_selected_keys) !== JSON.stringify(matchedKeys)
      ) {
        onChange && onChange({
          payload__inference_service: matchedService?.value,
          payload__inference_service_selected_keys: matchedKeys,
          payload__service_id: matchedService?.id,
          payload__service_name: matchedService?.label,
          payload__jobid: matchedService?.jobId,
          payload__token: matchedService?.token,
          payload__base_model: matchedService?.base_model,
          payload__deploy_method: matchedService?.deploy_method,
          payload__url: matchedService?.url,
        })
      }
      return
    }
    if (!currentValue)
      return
    // 就绪列表里没有, 但节点记着是哪个服务: 服务可能只是被停了(列表只含 Ready), 保留绑定不清空
    if (inputs?.payload__service_id || inputs?.payload__service_name)
      return
    onChange && onChange({
      payload__inference_service: undefined,
      payload__inference_service_selected_keys: [],
      payload__service_id: undefined,
      payload__service_name: undefined,
      payload__jobid: undefined,
      payload__token: undefined,
      payload__base_model: undefined,
      payload__deploy_method: undefined,
      payload__url: undefined,
    })
  }

  useEffect(() => {
    // 调试中画布只读, 字段修改会被忽略: 列表就绪时、以及关闭调试(只读变为可编辑)后各对齐一次
    if (readOnly)
      return
    syncSelectedService(flattenedTreeData)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [flattenedTreeData, readOnly])

  // 处理设置保存
  const handleSettingsSave = (settings: ModelSettings) => {
    onChange && onChange({
      payload__model_generate_control: {
        payload__temperature: settings.temperature,
        payload__top_p: settings.top_p,
        payload__max_tokens: settings.max_tokens,
        payload__enable_think: settings.enable_think || 'default',
      },
    })
    setIsModalVisible(false)
  }

  // 处理设置取消
  const handleSettingsCancel = () => {
    setIsModalVisible(false)
  }

  return (
    <>
      <div className="flex items-center">
        <Cascader
          className={classNames('w-full flex-1')}
          placeholder="请选择推理服务"
          allowClear
          showSearch
          disabled={disabled}
          readOnly={readOnly}
          options={originTreeData || []}
          placement='bottomLeft'
          expandTrigger="click"
          value={inputs?.payload__inference_service_selected_keys}
          onChange={(val) => {
            const currentValue = val?.[val?.length - 1]
            const matchedService = flattenedTreeData?.find(child => child.value === currentValue)
            onChange && onChange({
              ...inputs,
              payload__inference_service: currentValue,
              payload__inference_service_selected_keys: val || [],
              payload__service_id: matchedService?.id,
              payload__service_name: matchedService?.label,
              payload__jobid: matchedService?.jobId,
              payload__token: matchedService?.token,
              payload__base_model: matchedService?.base_model,
              payload__deploy_method: matchedService?.deploy_method,
              payload__url: matchedService?.url,
            })
          }}
        />
        {model_show_type === 'localLLM'
          && <Button
            type='link'
            size='small'
            onClick={() => setIsModalVisible(true)}
            className="ml-2"
          >
            <Icon type="icon-shezhi" style={{ fontSize: '22px', color: '#262626', cursor: 'pointer' }} />
          </Button>
        }
      </div>

      {/* 模型设置弹层 */}
      {model_show_type === 'localLLM' && <ModelSettingsModal
        visible={isModalVisible}
        onOk={handleSettingsSave}
        onCancel={handleSettingsCancel}
        initialSettings={{
          temperature: inputs?.payload__model_generate_control?.payload__temperature,
          top_p: inputs?.payload__model_generate_control?.payload__top_p,
          max_tokens: inputs?.payload__model_generate_control?.payload__max_tokens,
          enable_think: inputs?.payload__model_generate_control?.payload__enable_think,
        }}
        readOnly={readOnly}
        title="推理服务设置"
        thinkingMeta={getThinkingMeta(inputs?.payload__base_model)}
        // 旧版 /generate 部署的服务没有思考参数通道, 勾了也不生效, 需要重启服务
        legacyService={isLegacyService(inputs?.payload__url)}
      />}
    </>
  )
}
export default React.memo(FieldItem)
