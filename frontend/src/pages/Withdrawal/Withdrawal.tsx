import { useState, useEffect } from 'react'
import {
  Row, Col, Card, Statistic, Select, Button, Form, InputNumber,
  DatePicker, Input, Table, Tag, Space, Typography, Alert, Spin,
  Popconfirm, message, Grid,
} from 'antd'
import {
  WalletOutlined, PlusOutlined, DeleteOutlined, ReloadOutlined,
  BankOutlined, WarningOutlined, CheckCircleOutlined,
} from '@ant-design/icons'
import dayjs from 'dayjs'
import { homeApi, withdrawalApi } from '@/services/api'
import type { WithdrawalSummary, WithdrawalItem, WithdrawalCreateResponse } from '@/types'

const { Title, Text } = Typography
const { Option } = Select
const { useBreakpoint } = Grid

function fmt(v: number) {
  return `₹${Math.abs(v).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

export default function WithdrawalPage() {
  const screens = useBreakpoint()
  const isMobile = !screens.md

  const [financialYears, setFinancialYears] = useState<string[]>([])
  const [fy, setFy] = useState('')
  const [summary, setSummary] = useState<WithdrawalSummary | null>(null)
  const [loading, setLoading] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [enteredAmount, setEnteredAmount] = useState<number | null>(null)
  const [form] = Form.useForm()

  useEffect(() => {
    homeApi.getFinancialYears().then(({ data }) => {
      setFinancialYears(data.years)
      setFy(data.years[0])
    })
  }, [])

  useEffect(() => {
    if (fy) fetchSummary()
  }, [fy])

  async function fetchSummary() {
    setLoading(true)
    try {
      const { data } = await withdrawalApi.getSummary(fy) as { data: WithdrawalSummary }
      setSummary(data)
    } catch {
      message.error('Failed to load withdrawals')
    } finally {
      setLoading(false)
    }
  }

  async function handleAdd(values: { amount: number; withdrawal_date: dayjs.Dayjs; description?: string }) {
    setSubmitting(true)
    try {
      const payload = {
        amount: Number(values.amount),
        withdrawal_date: values.withdrawal_date.format('YYYY-MM-DD'),
        description: values.description?.trim() || undefined,
        financial_year: fy,
      }
      const { data } = await withdrawalApi.create(payload) as { data: WithdrawalCreateResponse }
      if (data.exceeds_last_month_profit && data.warning_message) {
        message.warning(data.warning_message, 6)
      } else {
        message.success('Withdrawal entry added')
      }
      form.resetFields()
      setEnteredAmount(null)
      fetchSummary()
    } catch (err: any) {
      message.error(err?.response?.data?.detail || 'Failed to add withdrawal')
    } finally {
      setSubmitting(false)
    }
  }

  async function handleDelete(id: number) {
    try {
      await withdrawalApi.remove(id)
      message.success('Withdrawal entry deleted')
      fetchSummary()
    } catch (err: any) {
      message.error(err?.response?.data?.detail || 'Failed to delete withdrawal')
    }
  }

  const lastMonthProfit = summary?.last_month_fo_profit ?? 0
  const showLiveWarning = enteredAmount !== null && enteredAmount > lastMonthProfit

  const columns = [
    {
      title: 'Date',
      dataIndex: 'withdrawal_date',
      key: 'date',
      width: 130,
      sorter: (a: WithdrawalItem, b: WithdrawalItem) => a.withdrawal_date.localeCompare(b.withdrawal_date),
    },
    {
      title: 'Source',
      dataIndex: 'source',
      key: 'source',
      width: 150,
      render: (src: string) =>
        src === 'interest'
          ? <Tag icon={<BankOutlined />} color="blue">Auto (Interest)</Tag>
          : <Tag icon={<WalletOutlined />} color="purple">Manual</Tag>,
    },
    {
      title: 'Description',
      dataIndex: 'description',
      key: 'desc',
      render: (v: string | null) => v ? <Text>{v}</Text> : <Text type="secondary">—</Text>,
    },
    {
      title: 'Amount',
      dataIndex: 'amount',
      key: 'amount',
      align: 'right' as const,
      sorter: (a: WithdrawalItem, b: WithdrawalItem) => a.amount - b.amount,
      render: (v: number) => <Text strong style={{ color: '#0f172a' }}>{fmt(v)}</Text>,
    },
    {
      title: 'Action',
      key: 'action',
      width: 90,
      align: 'center' as const,
      render: (_: any, row: WithdrawalItem) =>
        row.source === 'interest' ? (
          <Tag color="default">Synced</Tag>
        ) : (
          <Popconfirm title="Delete this withdrawal?" onConfirm={() => handleDelete(row.id)}>
            <Button type="text" danger size="small" icon={<DeleteOutlined />} />
          </Popconfirm>
        ),
    },
  ]

  return (
    <Spin spinning={loading}>
      <Space style={{ width: '100%', justifyContent: 'space-between', marginBottom: 20 }} wrap>
        <Space>
          <WalletOutlined style={{ fontSize: 24, color: '#4f46e5' }} />
          <div>
            <Title level={3} style={{ margin: 0 }}>Withdrawals &amp; Interest Payouts</Title>
            <Text type="secondary" style={{ fontSize: 12 }}>
              Interest accumulated entries sync automatically; compare withdrawals against last month&apos;s F&amp;O profit
            </Text>
          </div>
        </Space>
        <Space>
          <Text type="secondary">Financial Year:</Text>
          <Select value={fy} onChange={setFy} style={{ width: 120 }}>
            {financialYears.map((y) => <Option key={y} value={y}>{y}</Option>)}
          </Select>
          <Button icon={<ReloadOutlined />} onClick={fetchSummary}>Refresh</Button>
        </Space>
      </Space>

      {/* Summary KPIs */}
      <Row gutter={[16, 16]} style={{ marginBottom: 20 }}>
        <Col xs={24} sm={12} lg={6}>
          <Card className="enterprise-card">
            <Statistic
              title="Total Withdrawals"
              value={summary?.total_withdrawals ?? 0}
              prefix="₹"
              precision={2}
              valueStyle={{ color: '#4f46e5', fontWeight: 700 }}
            />
          </Card>
        </Col>
        <Col xs={24} sm={12} lg={6}>
          <Card className="enterprise-card">
            <Statistic
              title="Interest Accumulated (Auto)"
              value={summary?.total_interest_withdrawals ?? 0}
              prefix="₹"
              precision={2}
              valueStyle={{ color: '#0284c7', fontWeight: 700 }}
            />
          </Card>
        </Col>
        <Col xs={24} sm={12} lg={6}>
          <Card className="enterprise-card">
            <Statistic
              title="Manual Withdrawals"
              value={summary?.total_manual_withdrawals ?? 0}
              prefix="₹"
              precision={2}
              valueStyle={{ color: '#7c3aed', fontWeight: 700 }}
            />
          </Card>
        </Col>
        <Col xs={24} sm={12} lg={6}>
          <Card className="enterprise-card">
            <Statistic
              title={`Last Month F&O Profit (${summary?.last_month_label ?? '—'})`}
              value={Math.abs(lastMonthProfit)}
              prefix={lastMonthProfit >= 0 ? '+₹' : '-₹'}
              precision={2}
              valueStyle={{ color: lastMonthProfit >= 0 ? '#10b981' : '#ef4444', fontWeight: 700 }}
            />
          </Card>
        </Col>
      </Row>

      {/* Add Withdrawal Form */}
      <Card className="enterprise-card" title="Add Withdrawal" style={{ marginBottom: 20 }}>
        {showLiveWarning && (
          <Alert
            type="warning"
            showIcon
            icon={<WarningOutlined />}
            style={{ marginBottom: 16 }}
            message="Withdrawal exceeds last month's F&O profit"
            description={`Entered amount (${fmt(enteredAmount!)}) is greater than last month's (${summary?.last_month_label}) F&O profit (${lastMonthProfit >= 0 ? '+' : '-'}${fmt(lastMonthProfit)}).`}
          />
        )}
        <Form
          form={form}
          layout="vertical"
          onFinish={handleAdd}
          initialValues={{ withdrawal_date: dayjs() }}
        >
          <Row gutter={[16, 12]}>
            <Col xs={24} sm={8} md={6}>
              <Form.Item
                label="Amount (₹)"
                name="amount"
                rules={[{ required: true, message: 'Enter withdrawal amount' }]}
              >
                <InputNumber
                  style={{ width: '100%' }}
                  min={1}
                  step={500}
                  prefix="₹"
                  placeholder="e.g. 25000"
                  onChange={(v) => setEnteredAmount(v !== null ? Number(v) : null)}
                />
              </Form.Item>
            </Col>
            <Col xs={24} sm={8} md={6}>
              <Form.Item
                label="Withdrawal Date"
                name="withdrawal_date"
                rules={[{ required: true, message: 'Select date' }]}
              >
                <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
              </Form.Item>
            </Col>
            <Col xs={24} sm={8} md={8}>
              <Form.Item label="Description (Optional)" name="description">
                <Input placeholder="e.g. Monthly profit payout" maxLength={250} />
              </Form.Item>
            </Col>
            <Col xs={24} md={4} style={{ display: 'flex', alignItems: 'flex-end' }}>
              <Form.Item style={{ width: '100%' }}>
                <Button
                  type="primary"
                  htmlType="submit"
                  icon={<PlusOutlined />}
                  loading={submitting}
                  block
                >
                  Add
                </Button>
              </Form.Item>
            </Col>
          </Row>
        </Form>
      </Card>

      {/* Entries List */}
      <Card
        className="enterprise-card"
        title={
          <Space wrap>
            <span>Withdrawal &amp; Interest Entries</span>
            <Tag color="blue">{summary?.entries.length ?? 0} entries</Tag>
            <Tag icon={<CheckCircleOutlined />} color="green">
              Total: {fmt(summary?.total_withdrawals ?? 0)}
            </Tag>
          </Space>
        }
      >
        {isMobile ? (
          <Space direction="vertical" style={{ width: '100%' }} size={10}>
            {(summary?.entries ?? []).map((item) => (
              <Card key={item.id} size="small" style={{ borderRadius: 10 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                  <Space size={6}>
                    <Text strong>{item.withdrawal_date}</Text>
                    {item.source === 'interest'
                      ? <Tag color="blue">Auto (Interest)</Tag>
                      : <Tag color="purple">Manual</Tag>}
                  </Space>
                  <Text strong style={{ fontSize: 15 }}>{fmt(item.amount)}</Text>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <Text type="secondary" style={{ fontSize: 12 }}>{item.description || '—'}</Text>
                  {item.source !== 'interest' && (
                    <Popconfirm title="Delete this withdrawal?" onConfirm={() => handleDelete(item.id)}>
                      <Button type="text" danger size="small" icon={<DeleteOutlined />} />
                    </Popconfirm>
                  )}
                </div>
              </Card>
            ))}
          </Space>
        ) : (
          <Table
            dataSource={summary?.entries ?? []}
            columns={columns}
            rowKey="id"
            size="small"
            pagination={{ pageSize: 15 }}
            scroll={{ x: 650 }}
          />
        )}
      </Card>
    </Spin>
  )
}
