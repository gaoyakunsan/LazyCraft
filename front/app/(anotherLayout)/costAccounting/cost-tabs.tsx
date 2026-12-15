'use client'
import React from 'react'
import { Tabs } from 'antd'
import { useRouter } from 'next/navigation'

/** 费用统计页内 Tab 头: 成本总览 / Tokens 统计 */
const CostTabs: React.FC<{ active: 'overview' | 'tokens' }> = ({ active }) => {
  const router = useRouter()
  return (
    <Tabs
      activeKey={active}
      onChange={key => router.push(key === 'tokens' ? '/costAccounting/tokens' : '/costAccounting')}
      items={[
        { key: 'overview', label: '成本总览' },
        { key: 'tokens', label: 'Tokens 统计' },
      ]}
    />
  )
}

export default CostTabs
