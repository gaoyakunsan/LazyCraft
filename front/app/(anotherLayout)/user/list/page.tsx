'use client'

import React, { useState } from 'react'
import { Button, Form, Input, InputNumber, Modal, Popconfirm, Space, Table, Upload, message } from 'antd'
import { DownloadOutlined } from '@ant-design/icons'
import { useAntdTable } from 'ahooks'
import { useRouter } from 'next/navigation'
import styles from './index.module.scss'
import PageModel from './pageModel'
import PasswordReset from './passwordReset'
import PermitCheck from '@/app/components/app/permit-check'
import { deleteUser, downloadUserImportTemplate, getUserList, importUsers, updateUserSpace } from '@/infrastructure/api/user'
import { addUser, resetPassword } from '@/infrastructure/api/common'

type Result = {
  total: number
  list: any[]
}
const { Search } = Input

type User = {
  id: string | number
  name: string
  email: string
  phone: string
}

type AddUserFormValues = {
  name: string
  password: string
  confirm_password: string
  email?: string
  phone?: string
}

type AddUserResponse = {
  result: 'success' | string
  message?: string
}

const UserList = () => {
  const router = useRouter()
  const [form] = Form.useForm()
  const [visible, setVisible] = useState(false)
  const [name, setName] = useState('')
  const [dataInfo, setDataInfo] = useState<any>({})
  const [addUserForm] = Form.useForm()
  const [showAddUser, setShowAddUser] = useState(false)
  // 批量导入用户(Excel,仅创建账号不绑团队)
  const [importOpen, setImportOpen] = useState(false)
  const [importing, setImporting] = useState(false)
  const [importResult, setImportResult] = useState<any>(null)
  const [showPasswordReset, setShowPasswordReset] = useState(false)
  const [resetPasswordForm] = Form.useForm()
  const [selectedUser, setSelectedUser] = useState<User | null>(null)

  const getTableData = ({ current, pageSize }, formData): Promise<Result> => {
    const { search_name } = formData || {}
    const reqData: any = { page: current, limit: pageSize }
    if (search_name)
      reqData.search_name = search_name

    return getUserList({ url: '/workspaces/all/members', options: { params: reqData } }).then((res) => {
      const resList = res?.data || []
      return {
        total: res.total || 0,
        list: resList.map((item, index) => ({ ...item, __indexCode: (current - 1) * pageSize + index + 1 })),
      }
    })
  }
  const { tableProps, refresh, search } = useAntdTable(getTableData, {
    defaultPageSize: 10,
    form,
  })

  const handleUserDel = (record) => {
    deleteUser({ account_id: record.id }).then((res) => {
      message.success('操作成功')
      refresh()
    }, (errData) => {
      errData?.json().then((resData) => {
        if (resData?.code === 'left_asset') {
          Modal.confirm({
            className: 'controller-modal-confirm',
            title: '用户删除',
            okText: '去转移',
            content: <div>{resData?.message || ''}</div>,
            onOk() {
              router.push(`/user/list/${record.id}?accountName=${record.name}`)
            },
            onCancel() {
            },
          })
        }
        else {
          message.warning(resData?.message || '操作错误')
        }
      })
    })
  }
  const handleResource = (data) => {
    setName(data?.name)
    getUserList({ url: '/workspaces/personal-space/resources', options: { params: { account_id: data?.id } } }).then((res) => {
      setDataInfo(res)
      form.setFieldsValue({ storage_quota: res?.storage_quota, gpu_quota: res?.gpu_quota })
      setVisible(true)
    })
  }
  const handleOk = () => {
    form.validateFields().then((data) => {
      updateUserSpace({ ...data }).then((res) => {
        message.success('操作成功')
        refresh()
        setVisible(false)
      })
    })
  }
  const handleAddUser = async (values: AddUserFormValues) => {
    // 处理选填项的空值
    const submitData = {
      ...values,
      email: values.email || '',
      phone: values.phone || '',
    }
    const res = await addUser({ url: '/account/add_user', body: submitData }) as AddUserResponse
    if (res.result === 'success') {
      message.success('添加用户成功')
      addUserForm.resetFields()
      setShowAddUser(false)
      refresh()
    }
    else {
      console.error(res.message)
    }
  }
  const handleCloseAddUser = () => {
    addUserForm.resetFields()
    setShowAddUser(false)
  }
  const handleResetPassword = (record) => {
    setSelectedUser(record)
    setShowPasswordReset(true)
  }

  // 批量导入用户(Excel):仅批量创建平台账号,不绑团队
  const handleDownloadTemplate = async () => {
    try {
      const blob = await downloadUserImportTemplate()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = '用户批量导入模板.xlsx'
      a.click()
      URL.revokeObjectURL(url)
    }
    catch {
      message.warning('模板下载失败,请重试')
    }
  }
  const beforeImportUpload = (file: any) => {
    if (!file.name.toLowerCase().endsWith('.xlsx')) {
      message.warning('仅支持 .xlsx 文件')
      return false
    }
    if (file.size > 5 * 1024 * 1024) {
      message.warning('文件超过 5MB 上限')
      return false
    }
    const formData = new FormData()
    formData.append('file', file)
    setImporting(true)
    importUsers({ url: '/workspaces/user_import', body: formData }).then((res) => {
      setImportResult(res)
      message.success(`导入完成:新建 ${res.created || 0},跳过 ${res.skipped || 0},失败 ${res.failed || 0}`)
      refresh()
    })
      .catch(() => {
        // 失败原因已由请求层统一 Toast
      })
      .finally(() => setImporting(false))
    return false
  }

  const handlePasswordResetSubmit = async (values) => {
    try {
      await resetPassword({
        url: '/forgot-password/admin-resets',
        body: {
          name: values.name,
          new_password: values.new_password,
          password_confirm: values.password_confirm,
        },
      })
      message.success('密码重置成功')
      setShowPasswordReset(false)
      resetPasswordForm.resetFields()
    }
    catch (error) {
      console.error(error)
    }
  }

  const columns: any = [
    {
      title: '序号',
      dataIndex: '__indexCode',
      key: '__indexCode',
    },
    {
      title: '用户名',
      dataIndex: 'name',
    },
    {
      title: '邮箱地址',
      dataIndex: 'email',
      render: text => <span>{text.replace(/^(\w)([\w.]*?)(\w{0,3}@.*)/, '$1****$3')}</span>,
    },
    {
      title: '手机号',
      dataIndex: 'phone',
      render: text => <span>{text.replace(/(\d{3})\d{4}(\d{4})/, '$1****$2')}</span>,
    },
    {
      title: '操作',
      key: 'action',
      width: 220,
      align: 'right',
      render: (_, record) => (
        <Space size="middle">
          <PermitCheck value={'AUTH_ADMINISTRATOR'} >
            <Button type='link' onClick={() => handleResource(record)}>资源配置</Button>
          </PermitCheck>
          <PermitCheck value={'AUTH_2005'} >
            <Button type='link' size='small' onClick={() => handleResetPassword(record)}>重置密码</Button>
          </PermitCheck>
          <PermitCheck value={'AUTH_2005'} >
            <Popconfirm
              title="提示"
              description="确认是否删除？"
              onConfirm={() => handleUserDel(record)}
              okText="是"
              cancelText="否"
            >
              <Button type='link' size='small' danger>删除</Button>
            </Popconfirm>
          </PermitCheck>
          {record.name !== 'admin' && <PermitCheck value={'AUTH_ADMINISTRATOR'} >
            <Popconfirm
              title="提示"
              description="确认是否删除？"
              onConfirm={() => handleUserDel(record)}
              okText="是"
              cancelText="否"
            >
              <Button type='link' size='small' danger>删除</Button>
            </Popconfirm>
          </PermitCheck>}
        </Space>
      ),
    },
  ]

  return <div className={`page ${styles.wrap}`}>
    <div className={styles.content}>
      <div className={styles.tableHeader} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <Form form={form} layout='inline'>
          <Form.Item name="search_name">
            <Search placeholder="请输入用户名称" onSearch={search.submit} style={{ width: 240 }} allowClear />
          </Form.Item>
        </Form>
        <PermitCheck value={'AUTH_2005'}>
          <Space size={10}>
            <Button type='primary' onClick={() => setShowAddUser(true)}>添加用户</Button>
            <Button icon={<DownloadOutlined />} onClick={() => { setImportResult(null); setImportOpen(true) }}>批量导入</Button>
          </Space>
        </PermitCheck>
      </div>
      <Table rowKey="id" columns={columns} {...tableProps} />
    </div>
    <Modal destroyOnClose width={520} title="资源配置" open={visible} onOk={handleOk} onCancel={() => setVisible(false)}>
      <Form
        form={form}
        autoComplete="off"
      >
        <div className='text-[#8A9995] text-[12px]'>此处可对该账号的个人空间资源进行配置</div>
        <Form.Item initialValue={dataInfo?.tenant_id} name='tenant_id' hidden >
          <Input />
        </Form.Item>
        <Form.Item
          label="账号名"
        >
          <span>{name}</span>
        </Form.Item>
        <Form.Item label="存储配额" required>
          <Form.Item
            name="storage_quota"
            noStyle
            initialValue={dataInfo?.storage_quota}
            validateTrigger='onBlur'
            extra="注意：存储配额计算范围包括：知识库、自建模型、数据集以及模型微调产生的相关数据。"
            rules={[{ required: true, message: '请输入存储配额' }]}
          >
            <InputNumber placeholder='请输入配额，最大值不超过102400' max={102400} min={1} style={{ width: 260 }} precision={0} suffix="G" />
          </Form.Item>
          <span className='ml-2 ant-form-text'>当前消耗 {dataInfo?.storage_used} G</span>
        </Form.Item>
        <Form.Item label="显卡配额" required>
          <Form.Item
            name="gpu_quota"
            noStyle
            initialValue={dataInfo?.gpu_quota}
            validateTrigger='onBlur'
            extra="注意：存储配额计算范围包括：知识库、自建模型、数据集以及模型微调产生的相关数据。"
            rules={[{ required: true, message: '请输入显卡配额' }]}
          >
            <InputNumber placeholder='请输入显卡配额' max={999999} min={0} style={{ width: 260 }} precision={0} suffix="张GPU" />
          </Form.Item>
          <span className='ml-2 ant-form-text'>当前消耗 {dataInfo?.gpu_used} 张GPU</span>
        </Form.Item>
      </Form>
    </Modal>
    <Modal
      destroyOnClose
      width={520}
      title="添加用户"
      open={showAddUser}
      onOk={() => addUserForm.submit()}
      onCancel={handleCloseAddUser}
    >
      <PageModel form={addUserForm} onOk={handleAddUser} />
    </Modal>
    <Modal
      destroyOnClose
      width={560}
      title="批量导入用户"
      open={importOpen}
      onCancel={() => { if (!importing) { setImportOpen(false); setImportResult(null) } }}
      footer={null}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 16 }}>
        <Button icon={<DownloadOutlined />} onClick={handleDownloadTemplate}>下载导入模板</Button>
        <Upload
          accept=".xlsx"
          showUploadList={false}
          beforeUpload={beforeImportUpload}
          disabled={importing}
        >
          <Button type="primary" loading={importing}>{importing ? '导入中…' : '上传并导入'}</Button>
        </Upload>
        <span style={{ color: '#999', fontSize: 12 }}>仅支持 .xlsx,单文件 ≤1000 行</span>
      </div>
      {importResult
        ? (
          <div>
            <div style={{ marginBottom: 8 }}>
              共 {importResult.total} 行:新建 <b>{importResult.created || 0}</b>,跳过 <b>{importResult.skipped || 0}</b>,失败 <b style={{ color: '#e05a5a' }}>{importResult.failed || 0}</b>
            </div>
            {(importResult.errors?.length || 0) > 0
              && (
                <div style={{ maxHeight: 220, overflowY: 'auto', border: '1px solid #EBEFEE', padding: '8px 12px' }}>
                  {importResult.errors.map((e: any, i: number) => (
                    <div key={i} style={{ lineHeight: '22px' }}>
                      第 {e.row} 行 {e.username ? `「${e.username}」` : ''}:{e.reason}
                    </div>
                  ))}
                </div>
              )}
            <div style={{ textAlign: 'right', marginTop: 12 }}>
              <Button type="primary" onClick={() => { setImportOpen(false); setImportResult(null) }}>完成</Button>
            </div>
          </div>
        )
        : (
          <div style={{ color: '#999', fontSize: 12 }}>
            下载模板并按列填写用户信息后上传,批量创建平台账号;密码为敏感信息,导入完成后请删除该 Excel 文件。
          </div>
        )}
    </Modal>
    <Modal
      destroyOnClose
      width={520}
      title="重置密码"
      open={showPasswordReset}
      onOk={() => resetPasswordForm.submit()}
      onCancel={() => {
        setShowPasswordReset(false)
        resetPasswordForm.resetFields()
      }}
    >
      <PasswordReset
        form={resetPasswordForm}
        onOk={handlePasswordResetSubmit}
        name={selectedUser?.name || ''}
      />
    </Modal>
  </div>
}

export default UserList
