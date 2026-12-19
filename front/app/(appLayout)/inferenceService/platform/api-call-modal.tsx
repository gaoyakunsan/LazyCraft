'use client'
import React, { useEffect, useState } from 'react'
import { Button, Modal, Spin, Tabs, Tag, Tooltip } from 'antd'
import styles from './api-call.module.scss'
import { get } from '@/infrastructure/api/base'

type OpenApiInfo = {
  enabled: boolean
  status: string
  path: string
  model_name: string
  thinking?: { type?: string; kwarg?: string | null }
}

type ApiCallModalProps = {
  visible: boolean
  serviceId?: number | string
  serviceName?: string
  onClose: () => void
}

type Examples = {
  curl: string
  python: string
  node: string
}

// 思考参数是 vLLM 的顶层嵌套对象 chat_template_kwargs(键名随模型族不同), 不能写成顶层键。
// JSON 请求体里不能带注释, 所以说明放在 curl 命令上方的 shell 注释里。
const buildExamples = (endpoint: string, modelName: string, stream: boolean, thinkingKwarg?: string | null): Examples => {
  const baseUrl = endpoint.replace(/\/chat\/completions$/, '')
  const curlThinkingLine = thinkingKwarg
    ? `,\n        "chat_template_kwargs": {"${thinkingKwarg}": false}`
    : ''
  const sdkThinkingLine = thinkingKwarg
    ? `,\n    extra_body={"chat_template_kwargs": {"${thinkingKwarg}": False}}`
    : ''
  const nodeThinkingLine = thinkingKwarg
    ? `,\n  extra_body: { chat_template_kwargs: { ${thinkingKwarg}: false } }`
    : ''
  const curlComment = thinkingKwarg
    ? '# 最后一行 chat_template_kwargs 用于关闭思考过程(不支持关闭的模型会忽略该参数)\n'
    : ''

  const curlBody = [
    '{',
    `        "model": "${modelName}",`,
    '        "messages": [{"role": "user", "content": "你好"}],',
    `        "stream": ${stream}${curlThinkingLine}`,
    '      }',
  ].join('\n')

  const python = [
    'from openai import OpenAI',
    '',
    `client = OpenAI(base_url="${baseUrl}", api_key="$API_KEY")`,
    '',
    'resp = client.chat.completions.create(',
    `    model="${modelName}",`,
    '    messages=[{"role": "user", "content": "你好"}],',
    `    stream=${stream ? 'True' : 'False'}${sdkThinkingLine}`,
    ')',
    stream
      ? '\nfor chunk in resp:\n    print(chunk.choices[0].delta.content or "", end="")'
      : '\nprint(resp.choices[0].message.content)',
  ].join('\n')

  const node = [
    'import OpenAI from \'openai\'',
    '',
    `const client = new OpenAI({ base_url: '${baseUrl}', apiKey: process.env.API_KEY })`,
    '',
    'const resp = await client.chat.completions.create({',
    `  model: '${modelName}',`,
    '  messages: [{ role: \'user\', content: \'你好\' }],',
    `  stream: ${stream}${nodeThinkingLine}`,
    '})',
  ].join('\n')

  return {
    curl: `${curlComment}curl ${endpoint} \\\n  -H "Content-Type: application/json" \\\n  -H "Authorization: Bearer $API_KEY" \\\n  -d '${curlBody}'`,
    python,
    node,
  }
}

const CopyButton = ({ text }: { text: string }) => {
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    }
    catch {}
  }
  return (
    <Button type='link' size='small' onClick={copy}>
      {copied ? '已复制' : '复制'}
    </Button>
  )
}

type InfoRowProps = {
  label: string
  children: React.ReactNode
}

const InfoRow: React.FC<InfoRowProps> = ({ label, children }) => (
  <div className={styles.row}>
    <span className={styles.label}>{label}</span>
    {children}
  </div>
)

const ApiCallModal: React.FC<ApiCallModalProps> = ({ visible, serviceId, serviceName, onClose }) => {
  const [loading, setLoading] = useState(false)
  const [info, setInfo] = useState<OpenApiInfo | null>(null)
  const [loadError, setLoadError] = useState('')
  const [stream, setStream] = useState(false)

  useEffect(() => {
    if (visible && serviceId) {
      setLoading(true)
      setInfo(null)
      setLoadError('')
      get(`/infer-service/${serviceId}/openapi-info`)
        .then((res: any) => {
          setInfo(res?.result || null)
          if (!res?.result)
            setLoadError(res?.message || '调用信息加载失败')
        })
        .catch((e: any) => {
          setLoadError(e?.message || String(e) || '调用信息加载失败')
        })
        .finally(() => setLoading(false))
    }
  }, [visible, serviceId])

  const origin = typeof window !== 'undefined' ? window.location.origin : ''
  const endpoint = info?.path ? `${origin}${info.path}` : ''
  // 只有以 OpenAI server 部署的服务才能对外调用; legacy 存量服务提示重启
  const canCall = Boolean(info?.enabled) && Boolean(endpoint)
  const examples = (info && canCall)
    ? buildExamples(endpoint, info.model_name, stream, info.thinking?.kwarg)
    : null
  const statusText = info?.status === 'Ready' ? '该服务需重启以启用 OpenAI 格式' : '服务启动中,就绪后可对外调用'
  const statusTag = info?.enabled
    ? <Tag color='success'>服务运行中,对外调用已就绪</Tag>
    : <Tag color='warning'>{statusText}</Tag>

  return (
    <Modal
      title={`API 调用${serviceName ? ` - ${serviceName}` : ''}`}
      open={visible}
      onCancel={onClose}
      footer={null}
      width={720}
      destroyOnClose
    >
      <Spin spinning={loading}>
        {!info && (
          <div style={{ padding: '24px 0', textAlign: 'center', color: loadError ? '#E04958' : '#999' }}>
            {loadError || '加载中…'}
          </div>
        )}
        {info && (
          <div className={styles.wrap}>
            <div className={styles.statusLine}>{statusTag}</div>

            <InfoRow label='调用地址'>
              <code className={styles.code}>{endpoint || '-'}</code>
              {endpoint && <CopyButton text={endpoint} />}
            </InfoRow>
            <InfoRow label='模型名'>
              <code className={styles.code}>{info.model_name || '-'}</code>
              {info.model_name && <CopyButton text={info.model_name} />}
              <Tooltip title='model 参数取平台模型名,平台自动映射到当前推理服务'>
                <span className={styles.hint}>ⓘ</span>
              </Tooltip>
            </InfoRow>
            <InfoRow label='鉴权方式'>
              <code className={styles.code}>Authorization: Bearer &lt;API Key&gt;</code>
              <Button type='link' size='small' href='/Tags' target='_blank'>前往管理 API Key</Button>
            </InfoRow>

            {examples && (
              <div className={styles.exampleSection}>
                <div className={styles.exampleHeader}>
                  <span className={styles.label}>示例代码</span>
                  <label className={styles.streamSwitch}>
                    <input type='checkbox' checked={stream} onChange={e => setStream(e.target.checked)} />
                    流式
                  </label>
                </div>
                <Tabs
                  size='small'
                  items={[
                    { key: 'curl', label: 'curl', code: examples.curl },
                    { key: 'python', label: 'Python', code: examples.python },
                    { key: 'node', label: 'Node.js', code: examples.node },
                  ].map(tab => ({
                    key: tab.key,
                    label: tab.label,
                    children: (
                      <div className={styles.preWrap}>
                        <pre className={styles.pre}>{tab.code}</pre>
                        <CopyButton text={tab.code} />
                      </div>
                    ),
                  }))}
                />
                {info.thinking?.type === 'toggle' && (
                  <p className={styles.tip}>
                    思考型模型可通过请求体里的 <code>chat_template_kwargs.{info.thinking.kwarg}</code> 控制思考过程(示例中为关闭);不支持关闭思考的模型会忽略该参数。
                  </p>
                )}
                {info.thinking?.type === 'always' && (
                  <p className={styles.tip}>该模型为深度思考模型,思考过程不可通过参数关闭。</p>
                )}
                <p className={styles.tip}>平台内「测试」走内部通道;本页地址供外部系统直接调用。</p>
              </div>
            )}
          </div>
        )}
      </Spin>
    </Modal>
  )
}

export default ApiCallModal
