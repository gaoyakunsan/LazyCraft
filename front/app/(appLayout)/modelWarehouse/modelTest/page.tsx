'use client'

import React, { useEffect, useRef, useState } from 'react'
import { Button, Descriptions, Form, Input, Modal, Popconfirm, Radio, Spin, Table } from 'antd'
import type { TableProps } from 'antd'
import { useAntdTable } from 'ahooks'
import { useRouter } from 'next/navigation'
import styles from './index.module.scss'
import useRadioAuth from '@/shared/hooks/use-radio-auth'
import Toast from '@/app/components/base/flash-notice'
import { deleteTest, getAdjustInfo, getTestList } from '@/infrastructure/api/modelTest'
import { apiPrefix } from '@/app-specs'

type DataType = {
  key: string
  name: string
  age: number
  address: string
  tags: string[]
}
type Result = {
  total: number
  list: DataType[]
}
const authOptions = [
  { label: '我的任务', value: 'mine' },
  { label: '组内任务', value: 'group' },
]
const mineAuthOptions = [
  { label: '我的任务', value: 'mine' },
]
const { Search } = Input
const ModelAdjust = () => {
  const router = useRouter()
  const [form] = Form.useForm()
  const authRadio = useRadioAuth()
  const [authValue, setAuthValue] = useState('mine')
  const canEdit = authValue == 'mine' || authRadio.isAdministrator || (authRadio.editPermit && authValue === 'group')
  const canAddDelete = authValue == 'mine' || authRadio.isAdministrator || (authRadio.addDeletePermit && authValue === 'group')

  // 添加轮询相关状态
  const pollTimerRef = useRef<NodeJS.Timeout | null>(null)
  const [detailOpen, setDetailOpen] = useState(false)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailInfo, setDetailInfo] = useState<any>(null)
  const [detailDims, setDetailDims] = useState<any[]>([])

  const getTableData = ({ current, pageSize }, formData): Promise<Result> => {
    return getTestList({
      url: '/model_evalution/list',
      options: {
        params: {
          page: current,
          per_page: pageSize,
          keyword: formData.name || '',
          qtype: authValue,
        } as any,
      },
    })
      .then((res: any) => {
        return {
          total: res?.result?.total,
          list: res?.result?.tasks,
        }
      })
  }

  const { tableProps, search } = useAntdTable(getTableData, {
    defaultPageSize: 10,
    form,
  })

  // 轮询逻辑
  useEffect(() => {
    // 先清理之前的轮询（如果存在）
    if (pollTimerRef.current) {
      clearInterval(pollTimerRef.current)
      pollTimerRef.current = null
    }

    // 直接检查当前页面数据是否需要轮询
    const needPollingStatuses = ['dataset_processing', 'ai_evaluating', 'manual_evaluating']
    const currentPageNeedsPoll = tableProps.dataSource?.some((task: any) =>
      needPollingStatuses.includes(task.status),
    )

    if (currentPageNeedsPoll) {
      pollTimerRef.current = setInterval(() => {
        search.submit()
      }, 20000) // 20秒轮询一次
    }

    // 清理函数
    return () => {
      if (pollTimerRef.current) {
        clearInterval(pollTimerRef.current)
        pollTimerRef.current = null
      }
    }
  }, [tableProps.dataSource, tableProps.current, search, form])
  // 组件卸载时清理定时器
  useEffect(() => {
    return () => {
      if (pollTimerRef.current)
        clearInterval(pollTimerRef.current)
    }
  }, [])

  const handleCreate = () => {
    router.push('/modelWarehouse/modelTest/create')
  }

  const handleDetail = async (record) => {
    setDetailOpen(true)
    setDetailLoading(true)
    setDetailInfo(null)
    setDetailDims([])
    try {
      const [infoRes, dimRes]: any[] = await Promise.all([
        getAdjustInfo({ url: `/model_evalution/task_info/${record.id}` }),
        getAdjustInfo({ url: `/model_evalution/get_evaluation_dimensions/${record.id}` }),
      ])
      setDetailInfo(infoRes?.result?.task_info || null)
      setDetailDims(dimRes?.result || [])
    }
    catch {
      Toast.notify({ type: 'error', message: '获取任务详情失败' })
    }
    finally {
      setDetailLoading(false)
    }
  }

  const handleJump = (record, name) => {
    router.push(`/modelWarehouse/modelTest/${record.id}/${name}`)
  }
  const handleJumpView = (record, name) => {
    router.push(`/modelWarehouse/modelTest/${record.id}/${name}?option_id=view`)
  }
  const handleDownload = async (record) => {
    const token = window.localStorage.getItem('console_token')
    try {
      const response = await fetch(`${apiPrefix}/model_evalution/evaluation_summary_download/${record?.id}?token=${token}`, {
        headers: {
          Authorization: `Bearer ${token}`,
        },
      })

      if (!response.ok)
        throw new Error(`下载失败: ${response.status}`)

      const blob = await response.blob()
      const url = window.URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `测评报告_${record?.name || record?.id}.xlsx`
      document.body.appendChild(a)
      a.click()
      window.URL.revokeObjectURL(url)
      document.body.removeChild(a)
    }
    catch (error) {
      console.error('下载出错:', error)
      Toast.notify({ type: 'error', message: '下载失败，请稍后重试' })
    }
  }

  const handleDelete = async (record) => {
    const res = await deleteTest({ url: `/model_evalution/delete_task/${record?.id}` })
    if (res) {
      Toast.notify({ type: 'success', message: '删除成功' })
      search.submit()
    }
  }
  const altChange = ({ target: { value } }: any) => {
    setAuthValue(value)
    search.submit()
  }
  const columns: TableProps<DataType>['columns'] = [
    {
      title: '序号',
      render: (text, record, index) => <div>{(tableProps?.pagination?.current - 1) * tableProps?.pagination?.pageSize + index + 1}</div>,
    },
    {
      title: '任务名称',
      dataIndex: 'name',
    },
    {
      title: '测评模型',
      dataIndex: 'model_name',
      render: (text) => {
        const temp = text?.split(':')
        return temp[0]
      },
    },
    {
      title: '测评方式',
      dataIndex: 'evaluation_method',
      render: text => <span>{text === 'manual' ? '人工测评' : 'AI测评'}</span>,
    },
    {
      title: '测评进度',
      dataIndex: 'process',
    },
    {
      title: '状态',
      dataIndex: 'status_zh',
    },
    {
      title: '创建时间',
      dataIndex: 'created_time',
    },
    {
      title: '创建人',
      dataIndex: 'creator',
    },
    {
      title: '操作',
      align: 'right',
      width: 240,
      render: (_, record: any) => {
        const { status } = record
        const btnDisabled = status === 'dataset_processing' || record?.status === 'ai_evaluating'
        return (
          <>
            <Button type='link' size="small" onClick={() => handleDetail(record)}>详情</Button>
            {canEdit
              ? <Button disabled={btnDisabled} size="small" type='link' onClick={() => handleJump(record, record?.evaluation_method === 'manual' ? 'dimension' : 'aiDimension')}>标注</Button>
              : <Button disabled={btnDisabled} size="small" type='link' onClick={() => handleJumpView(record, record?.evaluation_method === 'manual' ? 'dimension' : 'aiDimension')}>查看</Button>
            }
            <Button type='link' disabled={btnDisabled} size="small" onClick={() => handleJump(record, 'testReport')}>测评报告</Button>
            <Button type='link' disabled={btnDisabled} size="small" onClick={() => handleDownload(record)}>下载</Button>
            {canAddDelete && <Popconfirm
              title="提示"
              disabled={btnDisabled}
              description="是否确认删除"
              onConfirm={() => handleDelete(record)}
              okText="是"
              cancelText="否"
            >
              <Button disabled={btnDisabled} type='link' size="small" danger>删除</Button>
            </Popconfirm>}
          </>
        )
      },
    },
  ]
  return <div className={styles.modelAdjustWrap}>
    <div className={styles.content}>
      <div className={styles.craBtn}>
        <Radio.Group options={authRadio.is_self_space ? mineAuthOptions : authOptions} onChange={altChange} value={authValue} optionType="button" />
        {authValue === 'mine' && <Button type='primary' onClick={handleCreate}>创建测评任务</Button>}
      </div>
      <div className={styles.tableHeader}>
        <Form form={form} >
          <Form.Item name="name">
            <Search placeholder="请输入任务名称" onSearch={search.submit} style={{ width: 270 }} allowClear />
          </Form.Item>
        </Form>
      </div>
    </div>
    <div className={styles.listWrap}>
      <Table rowKey="id" columns={columns} {...tableProps} />
    </div>
    <Modal
      title={detailInfo ? `任务详情：${detailInfo.name}` : '任务详情'}
      open={detailOpen}
      footer={null}
      onCancel={() => setDetailOpen(false)}
      width={720}
      destroyOnClose
    >
      {detailLoading ? <div style={{ textAlign: 'center', padding: 40 }}><Spin /></div> : detailInfo && (
        <>
          <Descriptions title="基本信息" size="small" column={2} bordered>
            <Descriptions.Item label="任务名称">{detailInfo.name}</Descriptions.Item>
            <Descriptions.Item label="状态">{detailInfo.status_zh}</Descriptions.Item>
            <Descriptions.Item label="创建人">{detailInfo.username}</Descriptions.Item>
            <Descriptions.Item label="创建时间">{detailInfo.created_time}</Descriptions.Item>
            <Descriptions.Item label="评测进度" span={2}>{detailInfo.process}</Descriptions.Item>
          </Descriptions>
          <Descriptions title="评测配置" size="small" column={1} bordered style={{ marginTop: 16 }}>
            <Descriptions.Item label="被测模型">
              {`${detailInfo.model_type === 'online' ? '云模型' : '本地部署'} / ${detailInfo.model_name}`}
            </Descriptions.Item>
            <Descriptions.Item label="评测方式">{detailInfo.evaluation_method === 'manual' ? '人工测评' : 'AI测评'}</Descriptions.Item>
            <Descriptions.Item label="数据来源">
              {`${detailInfo.evaluation_type === 'online' ? '在线数据集' : '离线上传'}（数据集ID ${detailInfo.dataset_id}，共 ${detailInfo.dataset_total} 条）`}
            </Descriptions.Item>
            {detailInfo.evaluation_method === 'ai' && (
              <Descriptions.Item label="AI测评器">
                {`${detailInfo.ai_evaluator_type === 'online' ? '云服务模型' : '本地推理'} / ${detailInfo.ai_evaluator_name}`}
              </Descriptions.Item>
            )}
            {detailInfo.evaluation_method === 'ai' && detailInfo.scene && (
              <Descriptions.Item label="评测场景">{detailInfo.scene}</Descriptions.Item>
            )}
            {detailInfo.evaluation_method === 'ai' && detailInfo.scene_descrp && (
              <Descriptions.Item label="场景说明">{detailInfo.scene_descrp}</Descriptions.Item>
            )}
            {detailInfo.evaluation_method === 'ai' && detailInfo.prompt && (
              <Descriptions.Item label="评分Prompt">
                <pre style={{ maxHeight: 160, overflow: 'auto', whiteSpace: 'pre-wrap', margin: 0, fontSize: 12 }}>{detailInfo.prompt}</pre>
              </Descriptions.Item>
            )}
          </Descriptions>
          <div style={{ marginTop: 16, fontWeight: 600 }}>评估维度</div>
          <Table
            size="small"
            rowKey="id"
            style={{ marginTop: 8 }}
            pagination={false}
            columns={[
              { title: '维度名称', dataIndex: 'dimension_name', width: 110 },
              { title: '维度说明', dataIndex: 'dimension_description' },
              { title: '满分', dataIndex: 'ai_base_score', width: 70 },
              {
                title: '评分选项',
                dataIndex: 'options',
                render: (opts: any[]) => (opts || []).map(o => `${o.option_description}（${o.value}分）`).join('；') || '-',
              },
            ]}
            dataSource={detailDims}
          />
        </>
      )}
    </Modal>
  </div>
}

export default ModelAdjust
