import React from 'react'
import { Cascader, Form, Tooltip } from 'antd'
import { QuestionCircleOutlined } from '@ant-design/icons'

type IProps = {
  treeData: any
  labelProp: string
  labelName: string
  message: string
  compare: string
  bForm: any
  tooltip?: string
  raw?: boolean
}

export default (props: IProps) => {
  const {
    treeData = [],
    labelProp,
    labelName,
    message,
    bForm,
    compare,
    tooltip,
    raw,
  } = props

  const transformTreeData = (data: any) => {
    return data?.map((item: any) => {
      return {
        value: item.value || item.model_name,
        label: item.label || item.model_name,
        model_type: item.model_type,
        children: item.services?.length ? item.services.map(service => ({
          value: `${item.model_name}:${service.id}`,
          label: service.name,
          model_type: item.model_type,
        })) : (item.children || []),
      }
    })
  }

  const options = raw ? treeData : transformTreeData(treeData)

  const onSelect = (value, selectedOptions) => {
    if (selectedOptions?.length > 0) {
      const node = selectedOptions[selectedOptions.length - 1]
      if (labelProp === 'model_name')
        bForm.setFieldValue('model_type', node?.model_type)
      else
        bForm.setFieldValue('ai_evaluator_type', node?.model_type)
    }
  }

  return (
    <Form.Item
      name={labelProp}
      label={tooltip ? (
        <span>
          {labelName}&nbsp;
          <Tooltip title={tooltip}>
            <QuestionCircleOutlined style={{ color: '#8A9995' }} />
          </Tooltip>
        </span>
      ) : labelName}
      rules={[
        { required: true, message },
        {
          validator: (rule, value, callback) => {
            const tem = bForm.getFieldValue(compare)
            if (tem?.[1] === value?.[1])
              callback('评测模型与AI测评器不可重复')
            else
              callback()
          },
        },
      ]}
    >
      <Cascader
        style={{ width: '100%' }}
        options={options}
        placeholder={message}
        onChange={onSelect}
        changeOnSelect={false}
      />
    </Form.Item>
  )
}
