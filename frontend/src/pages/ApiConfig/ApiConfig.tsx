import { useState, useEffect } from 'react'
import {
  Card, Form, Input, Button, Switch, Space, Typography, Tag, Alert,
  Row, Col, Divider, Spin, message, Select,
} from 'antd'
import {
  ApiOutlined, SaveOutlined, ThunderboltOutlined, LoginOutlined,
  CheckCircleOutlined, LinkOutlined,
} from '@ant-design/icons'
import { useSearchParams } from 'react-router-dom'
import { apiConfigApi } from '@/services/api'
import type { ApiConfig, ApiTestResult } from '@/types'

const { Title, Text } = Typography
const { Option } = Select

export default function ApiConfigPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const [form] = Form.useForm()
  const [config, setConfig] = useState<ApiConfig | null>(null)
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState<ApiTestResult | null>(null)
  const [authCode, setAuthCode] = useState('')
  const [exchanging, setExchanging] = useState(false)

  useEffect(() => {
    loadConfig()
  }, [])

  useEffect(() => {
    const codeFromUrl = searchParams.get('auth_code')
    if (codeFromUrl) {
      setAuthCode(codeFromUrl)
      handleExchangeCode(codeFromUrl)
      setSearchParams({})
    }
  }, [searchParams])

  async function loadConfig() {
    setLoading(true)
    try {
      const { data } = await apiConfigApi.getConfig() as { data: ApiConfig }
      setConfig(data)
      form.setFieldsValue({
        provider: data.provider || 'fyers',
        api_domain: data.api_domain || 'https://api-t1.fyers.in',
        app_id: data.app_id || '',
        redirect_uri: data.redirect_uri || `${window.location.origin}/api-config`,
        is_active: data.is_active ?? true,
        secret_key: '',
        access_token: '',
      })
    } catch {
      message.error('Failed to load API configuration')
    } finally {
      setLoading(false)
    }
  }

  async function handleSave(values: any) {
    setSaving(true)
    try {
      const { data } = await apiConfigApi.saveConfig({
        provider: values.provider || 'fyers',
        api_domain: values.api_domain,
        app_id: values.app_id || undefined,
        secret_key: values.secret_key || undefined,
        redirect_uri: values.redirect_uri || undefined,
        access_token: values.access_token || undefined,
        is_active: values.is_active,
      }) as { data: ApiConfig }
      setConfig(data)
      form.setFieldsValue({ secret_key: '', access_token: '' })
      message.success('API configuration saved')
    } catch (err: any) {
      message.error(err?.response?.data?.detail || 'Failed to save configuration')
    } finally {
      setSaving(false)
    }
  }

  async function openFyersLogin() {
    try {
      const { data } = await apiConfigApi.getFyersAuthUrl()
      window.open(data.auth_url, '_blank', 'noopener,noreferrer')
    } catch (err: any) {
      message.error(err?.response?.data?.detail || 'Save App ID and Redirect URI first')
    }
  }

  async function handleExchangeCode(codeToUse?: string) {
    const code = (codeToUse ?? authCode).trim()
    if (!code) {
      message.warning('Enter the FYERS auth_code first')
      return
    }
    setExchanging(true)
    try {
      const { data } = await apiConfigApi.exchangeFyersCode(code) as { data: ApiConfig }
      setConfig(data)
      setAuthCode('')
      message.success('FYERS Access Token generated and saved!')
    } catch (err: any) {
      message.error(err?.response?.data?.detail || 'Failed to exchange auth_code')
    } finally {
      setExchanging(false)
    }
  }

  async function handleTest() {
    setTesting(true)
    setTestResult(null)
    try {
      const { data } = await apiConfigApi.testConnection() as { data: ApiTestResult }
      setTestResult(data)
      if (data.ok) message.success('Live connection successful!')
      else message.warning(data.message)
    } catch {
      message.error('Connection test failed')
    } finally {
      setTesting(false)
    }
  }

  return (
    <Spin spinning={loading}>
      <Space style={{ width: '100%', justifyContent: 'space-between', marginBottom: 20 }} wrap>
        <Space>
          <ApiOutlined style={{ fontSize: 24, color: '#4f46e5' }} />
          <div>
            <Title level={3} style={{ margin: 0 }}>Broker &amp; Market Data API Config</Title>
            <Text type="secondary" style={{ fontSize: 12 }}>
              Configure your own API domain and FYERS API v3 credentials to stream live open-position LTPs
            </Text>
          </div>
        </Space>
        <Space>
          {config?.has_access_token
            ? <Tag icon={<CheckCircleOutlined />} color="success">Token Configured</Tag>
            : <Tag color="warning">No Access Token</Tag>}
        </Space>
      </Space>

      <Row gutter={[20, 20]}>
        <Col xs={24} lg={14}>
          <Card className="enterprise-card" title="API Domain &amp; Credentials">
            <Form form={form} layout="vertical" onFinish={handleSave}>
              <Row gutter={[16, 0]}>
                <Col xs={24} sm={10}>
                  <Form.Item label="Provider" name="provider">
                    <Select>
                      <Option value="fyers">FYERS API v3</Option>
                      <Option value="custom">Custom Market API</Option>
                    </Select>
                  </Form.Item>
                </Col>
                <Col xs={24} sm={14}>
                  <Form.Item
                    label="API Domain"
                    name="api_domain"
                    rules={[{ required: true, message: 'Enter API domain URL' }]}
                  >
                    <Input placeholder="https://api-t1.fyers.in" />
                  </Form.Item>
                </Col>
                <Col xs={24} sm={12}>
                  <Form.Item label="App ID / Client ID" name="app_id">
                    <Input placeholder="e.g. XY12345-100" />
                  </Form.Item>
                </Col>
                <Col xs={24} sm={12}>
                  <Form.Item
                    label={`Secret Key ${config?.secret_key_masked ? `(Saved: ${config.secret_key_masked})` : ''}`}
                    name="secret_key"
                  >
                    <Input.Password placeholder="Leave blank to keep existing" />
                  </Form.Item>
                </Col>
                <Col xs={24}>
                  <Form.Item label="Redirect URI" name="redirect_uri">
                    <Input placeholder={`${window.location.origin}/api-config`} />
                  </Form.Item>
                </Col>
                <Col xs={24}>
                  <Form.Item
                    label={`Access Token ${config?.has_access_token ? '(Saved)' : ''}`}
                    name="access_token"
                  >
                    <Input.Password placeholder="Paste access_token directly, or generate below via FYERS login" />
                  </Form.Item>
                </Col>
                <Col xs={24}>
                  <Form.Item label="Enable Live Data Fetch" name="is_active" valuePropName="checked">
                    <Switch checkedChildren="Active" unCheckedChildren="Paused" />
                  </Form.Item>
                </Col>
              </Row>
              <Space wrap>
                <Button type="primary" htmlType="submit" icon={<SaveOutlined />} loading={saving}>
                  Save Configuration
                </Button>
                <Button icon={<ThunderboltOutlined />} loading={testing} onClick={handleTest}>
                  Test Live Connection
                </Button>
              </Space>
            </Form>

            {testResult && (
              <Alert
                style={{ marginTop: 16 }}
                type={testResult.ok ? 'success' : 'warning'}
                showIcon
                message={testResult.message}
                description={testResult.quotes ? (
                  <Space wrap>
                    {Object.entries(testResult.quotes).map(([k, v]) => (
                      <Tag key={k} color="blue">{k}: ₹{Number(v).toLocaleString('en-IN')}</Tag>
                    ))}
                  </Space>
                ) : null}
              />
            )}
          </Card>
        </Col>

        <Col xs={24} lg={10}>
          <Card className="enterprise-card" title="FYERS OAuth Quick Connect">
            <Space direction="vertical" style={{ width: '100%' }} size={12}>
              <Text type="secondary" style={{ fontSize: 13 }}>
                1. Save your <strong>API Domain</strong>, <strong>App ID</strong>, <strong>Secret Key</strong>, and <strong>Redirect URI</strong> on the left.
              </Text>
              <Button icon={<LoginOutlined />} onClick={openFyersLogin} block>
                2. Sign in to FYERS &amp; Authorize
              </Button>
              <Divider style={{ margin: '8px 0' }} />
              <Text type="secondary" style={{ fontSize: 13 }}>
                3. If redirected back here with <code>?auth_code=...</code>, it exchanges automatically; otherwise paste the <code>auth_code</code> below:
              </Text>
              <Space.Compact style={{ width: '100%' }}>
                <Input
                  prefix={<LinkOutlined />}
                  placeholder="Paste FYERS auth_code"
                  value={authCode}
                  onChange={(e) => setAuthCode(e.target.value)}
                />
                <Button type="primary" loading={exchanging} onClick={() => handleExchangeCode()}>
                  Get Token
                </Button>
              </Space.Compact>
            </Space>
          </Card>
        </Col>
      </Row>
    </Spin>
  )
}
