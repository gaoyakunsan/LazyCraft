'use client'
/**
 * Tokens 统计(静态演示页)
 *
 * 需求: 平台支持统一 Tokens 统计与权限分级管理 —— 所有子账号的资源使用均通过
 * 关联的 API Key 进行, Tokens 由主账号统一消耗, 主账号可查看所有子账号的费用明细。
 *
 * 注意: 当前为静态演示页, 所有数据均为前端 mock, 未接任何后端接口。
 */
import React, { useMemo, useState } from 'react'
import { Alert, Button, Select, Table, Tooltip } from 'antd'
import { Area, AreaChart, ResponsiveContainer, Tooltip as ReTooltip, XAxis, YAxis } from 'recharts'
import CostTabs from '../cost-tabs'
import styles from './page.module.scss'

// ---------- mock 数据(静态演示用) ----------

type DetailRow = {
  account: string
  group: string
  apiKey: string
  calls: number
  inputTokens: number
  outputTokens: number
  cost: number
  lastCall: string
}

const DETAIL_ROWS: DetailRow[] = [
  { account: 'zhang_wei', group: '算法一组', apiKey: 'ak-****-7f2a', calls: 12483, inputTokens: 1824000, outputTokens: 956000, cost: 466.4, lastCall: '2026-12-14 10:23:51' },
  { account: 'li_na', group: '算法一组', apiKey: 'ak-****-c31d', calls: 9721, inputTokens: 1310000, outputTokens: 702400, cost: 337.2, lastCall: '2026-12-14 09:58:12' },
  { account: 'wang_fang', group: '算法二组', apiKey: 'ak-****-9e08', calls: 8642, inputTokens: 1188600, outputTokens: 641800, cost: 306.4, lastCall: '2026-12-13 22:41:07' },
  { account: 'chen_ming', group: '算法二组', apiKey: 'ak-****-4b6f', calls: 6530, inputTokens: 902300, outputTokens: 487600, cost: 232.6, lastCall: '2026-12-13 18:05:33' },
  { account: 'zhao_lei', group: '产品部', apiKey: 'ak-****-2ac9', calls: 4318, inputTokens: 614500, outputTokens: 328900, cost: 158.1, lastCall: '2026-12-12 16:32:44' },
  { account: 'sun_yu', group: '产品部', apiKey: 'ak-****-d577', calls: 2964, inputTokens: 402100, outputTokens: 215300, cost: 103.2, lastCall: '2026-12-12 11:20:18' },
]

/** 生成近 N 天的 tokens 趋势 mock 数据(确定性, 页面刷新不变) */
const buildTrendData = (days: number) => {
  const list: { date: string; input: number; output: number }[] = []
  for (let i = days - 1; i >= 0; i--) {
    const d = new Date(2026, 11, 14)
    d.setDate(d.getDate() - i)
    const day = i + 1
    // 确定性伪随机: 工作日高、周末低的稳定曲线
    const weekend = [0, 6].includes(d.getDay()) ? 0.45 : 1
    const wave = 1 + 0.25 * Math.sin(day * 1.7) + 0.08 * ((day * 7919) % 13 / 13)
    list.push({
      date: `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`,
      input: Math.round(62000 * weekend * wave),
      output: Math.round(34000 * weekend * wave),
    })
  }
  return list
}

const fmtTokens = (n: number) => {
  if (n >= 10000000)
    return `${(n / 10000000).toFixed(1)} 千万`
  if (n >= 10000)
    return `${(n / 10000).toFixed(1)} 万`
  return String(n)
}

const ACCOUNT_OPTIONS = [
  { value: 'all', label: '全部子账号' },
  ...DETAIL_ROWS.map(r => ({ value: r.account, label: r.account })),
]

// ---------- 页面 ----------

const TokensStatistics = () => {
  const [range, setRange] = useState<'7d' | '30d'>('30d')
  const [account, setAccount] = useState('all')

  const trendData = useMemo(() => buildTrendData(range === '7d' ? 7 : 30), [range])

  const filteredRows = useMemo(
    () => (account === 'all' ? DETAIL_ROWS : DETAIL_ROWS.filter(r => r.account === account)),
    [account],
  )

  const totalInput = useMemo(() => trendData.reduce((s, d) => s + d.input, 0), [trendData])
  const totalOutput = useMemo(() => trendData.reduce((s, d) => s + d.output, 0), [trendData])

  const columns = [
    { title: '子账号', dataIndex: 'account' },
    { title: '所属用户组', dataIndex: 'group' },
    {
      title: '关联 API Key',
      dataIndex: 'apiKey',
      render: (v: string) => <span style={{ fontFamily: 'monospace' }}>{v}</span>,
    },
    { title: '调用次数', dataIndex: 'calls', render: (v: number) => v.toLocaleString() },
    { title: '输入 Tokens', dataIndex: 'inputTokens', render: (v: number) => fmtTokens(v) },
    { title: '输出 Tokens', dataIndex: 'outputTokens', render: (v: number) => fmtTokens(v) },
    { title: '费用(元)', dataIndex: 'cost', render: (v: number) => v.toFixed(1) },
    { title: '最近调用时间', dataIndex: 'lastCall' },
  ]

  return (
    <div className={styles.outerWrap}>
      <div className={styles.costWrap}>
        <CostTabs active="tokens" />

        {/* 权限分级说明(占位, 静态展示) */}
        <Alert
          className="mb-4"
          type="info"
          showIcon
          message="权限分级: 所有子账号的资源使用均通过关联的 API Key 进行, Tokens 由主账号统一消耗"
          description="子账号仅可查看本人关联 Key 的用量明细; 主账号可查看名下所有子账号的汇总与明细, 并为子账号分配/回收 API Key。"
        />

        {/* 汇总卡片 */}
        <div className={styles.statGrid}>
          <div className={styles.statTile}>
            <div className={styles.statLabel}>本月 Tokens 总消耗</div>
            <div className={styles.statValue}>1,284.6<span className={styles.statUnit}>万</span></div>
            <div className={styles.statExtra}>输入 798.2 万 / 输出 486.4 万</div>
          </div>
          <div className={styles.statTile}>
            <div className={styles.statLabel}>主账号剩余额度</div>
            <div className={styles.statValue}>3,500<span className={styles.statUnit}>万 Tokens</span></div>
            <div className={styles.statExtra}>额度由主账号统一充值与分配</div>
          </div>
          <div className={styles.statTile}>
            <div className={styles.statLabel}>活跃子账号</div>
            <div className={styles.statValue}>{DETAIL_ROWS.length}<span className={styles.statUnit}>个</span></div>
            <div className={styles.statExtra}>本月有调用的子账号</div>
          </div>
          <div className={styles.statTile}>
            <div className={styles.statLabel}>活跃 API Key</div>
            <div className={styles.statValue}>{DETAIL_ROWS.length}<span className={styles.statUnit}>个</span></div>
            <div className={styles.statExtra}>每个子账号关联一个独立 Key</div>
          </div>
        </div>

        {/* 消耗趋势图 */}
        <div className={styles.chartCard}>
          <div className={styles.chartHeader}>
            <span className={styles.chartTitle}>Tokens 消耗趋势</span>
            <div className="flex items-center gap-2">
              <Select
                size="small"
                value={account}
                onChange={setAccount}
                options={ACCOUNT_OPTIONS}
                style={{ width: 150 }}
              />
              <Select
                size="small"
                value={range}
                onChange={v => setRange(v)}
                options={[
                  { value: '7d', label: '近 7 天' },
                  { value: '30d', label: '近 30 天' },
                ]}
                style={{ width: 100 }}
              />
            </div>
          </div>
          <div className={styles.chartHeight}>
            <ResponsiveContainer>
              <AreaChart data={trendData} margin={{ top: 16, right: 12, bottom: 0, left: 0 }}>
                <XAxis
                  dataKey="date"
                  tick={{ fontSize: 11, fill: '#999' }}
                  tickLine={false}
                  axisLine={{ stroke: '#eee' }}
                  interval={range === '7d' ? 0 : 4}
                />
                <YAxis
                  tick={{ fontSize: 11, fill: '#999' }}
                  tickLine={false}
                  axisLine={false}
                  tickFormatter={(v: number) => `${Math.round(v / 10000)}万`}
                  width={44}
                />
                <ReTooltip
                  cursor={{ stroke: '#ccc', strokeDasharray: '4 4' }}
                  formatter={(value: number | string, name: string) => [`${Number(value).toLocaleString()}`, name]}
                />
                <Area type="monotone" dataKey="input" name="输入 Tokens" stroke="#257de0" strokeWidth={2} fill="#257de0" fillOpacity={0.06} />
                <Area type="monotone" dataKey="output" name="输出 Tokens" stroke="#f47230" strokeWidth={2} fill="#f47230" fillOpacity={0.06} />
              </AreaChart>
            </ResponsiveContainer>
          </div>
          <div className="pb-2 text-center text-xs text-gray-400">
            当前区间合计: 输入 {fmtTokens(totalInput)} · 输出 {fmtTokens(totalOutput)}(图例: 蓝=输入, 橙=输出; 明细见下表)
          </div>
        </div>

        {/* 子账号费用明细 */}
        <div className={styles.tableCard}>
          <div className={styles.tableTitle}>子账号费用明细</div>
          <Table
            rowKey="account"
            columns={columns}
            dataSource={filteredRows}
            pagination={false}
            size="middle"
          />
        </div>

        {/* 权限配置入口(占位, 未实现) */}
        <div className="mt-4 flex justify-end">
          <Tooltip title="静态演示占位按钮, 后续实现子账号权限分级配置">
            <Button>子账号权限配置</Button>
          </Tooltip>
        </div>
      </div>
    </div>
  )
}

export default TokensStatistics
