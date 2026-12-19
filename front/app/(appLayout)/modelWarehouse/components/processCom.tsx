import React, { useEffect, useState } from 'react'
import { useWebSocket } from 'ahooks'
import { Tooltip } from 'antd'
import Toast, { ToastTypeEnum } from '@/app/components/base/flash-notice'
import IconFont from '@/app/components/base/iconFont'
import { cancelDownload } from '@/infrastructure/api/modelWarehouse'

type IProps = {
  id: string
  getList?: any
}

export default (props: IProps) => {
  const { id, getList } = props
  const [num, setNum] = useState(0)
  const [cancelling, setCancelling] = useState(false)
  const WSURL = `${window.location.protocol === 'https:' ? 'wss' : 'ws'}://${window.location.host}/model_hub/ws/${id}`
  // const WSURL = `${window.location.protocol === 'https:' ? 'wss' : 'ws'}://192.168.2.197:50001/model_hub/ws/${id}`
  const { readyState, sendMessage, latestMessage, disconnect, connect } = useWebSocket(
    WSURL,
    {
      onMessage: (message: any) => {
        const { data } = message
        const res = JSON.parse(data)
        setNum(res?.percent)
        if (res?.is_end) {
          disconnect()
          getList()
        }
      },
      manual: true,
    },
  )
  useEffect(() => {
    connect()
  }, [id])
  const handleCancel = async (e: React.MouseEvent) => {
    e.stopPropagation()
    if (cancelling)
      return
    setCancelling(true)
    try {
      await cancelDownload({ url: `/mh/cancel_download/${id}` })
      Toast.notify({ type: ToastTypeEnum.Success, message: '取消请求已发送' })
      // 下载线程会在 ~1 秒内终止子进程并把状态置回「未下载」,websocket
      // 收到 is_end 或下次列表刷新都会同步卡片
      getList && getList()
    }
    catch {
      // 失败原因已由请求层统一 Toast
    }
    finally {
      setCancelling(false)
    }
  }
  return (
    <div>
      <IconFont type='icon-xiazai' style={{ color: '#0E9F8C' }} />
      <span className='text-[12px]'>
        下载中
      </span>
      <span className='text-[12px]'>
        &nbsp;{num}%
      </span>
      <Tooltip title="取消下载" placement="bottom">
        <span
          onClick={handleCancel}
          style={{ cursor: cancelling ? 'wait' : 'pointer', marginLeft: 4, color: '#999', fontSize: 12 }}
        >
          {cancelling ? '取消中…' : '✕'}
        </span>
      </Tooltip>
    </div>
  )
}
