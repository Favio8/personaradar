import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Form, Input, Typography } from 'antd'
import { LockOutlined, RadarChartOutlined, UserOutlined } from '@ant-design/icons'
import { useLocation, useNavigate } from 'react-router-dom'
import { api, ApiError } from '../api'
import { clearSessionCache } from '../sessionCache'

interface LoginValues { username: string; password: string }

export default function LoginPage() {
  const navigate = useNavigate()
  const location = useLocation()
  const queryClient = useQueryClient()
  const mutation = useMutation({
    mutationFn: (values: LoginValues) =>
      api('/api/admin/auth/login', { method: 'POST', body: JSON.stringify(values) }),
    onSuccess: async () => {
      await clearSessionCache(queryClient)
      const from: unknown = location.state?.from
      const supported = typeof from === 'string' && /^\/support(?:\/(?:FB-\d+|[a-f0-9-]{36}))?(?:\?[^#]*)?$/i.test(from)
      navigate(supported ? from : '/dashboard', { replace: true })
    },
  })

  return (
    <main className="login-screen">
      <section className="login-atmosphere" aria-hidden="true">
        <div className="radar-grid">
          <div className="radar-ring ring-one" />
          <div className="radar-ring ring-two" />
          <div className="radar-ring ring-three" />
          <div className="radar-sweep" />
          <span className="signal signal-a" />
          <span className="signal signal-b" />
          <span className="signal signal-c" />
        </div>
        <div className="login-copy">
          <span className="eyebrow">RESEARCH INTELLIGENCE SYSTEM</span>
          <h1>PersonaRadar</h1>
          <p>把群组、成员画像、论文匹配与推送任务集中在同一块仪表盘上。</p>
          <div className="system-code">NODE 01 · INTRANET · ASIA/SHANGHAI</div>
        </div>
      </section>
      <section className="login-panel">
        <div className="login-form-wrap">
          <div className="login-emblem"><RadarChartOutlined /></div>
          <Typography.Title level={2}>管理员登录</Typography.Title>
          <Typography.Paragraph type="secondary">使用内网管理员账号进入控制台</Typography.Paragraph>
          {mutation.error && (
            <Alert
              type="error"
              showIcon
              message={mutation.error instanceof ApiError ? mutation.error.message : '登录失败'}
            />
          )}
          <Form<LoginValues>
            layout="vertical"
            initialValues={{ username: 'admin' }}
            onFinish={(values) => mutation.mutate(values)}
            requiredMark={false}
          >
            <Form.Item name="username" label="管理员账号" rules={[{ required: true, message: '请输入账号' }]}>
              <Input prefix={<UserOutlined />} size="large" autoComplete="username" />
            </Form.Item>
            <Form.Item name="password" label="密码" rules={[{ required: true, message: '请输入密码' }]}>
              <Input.Password prefix={<LockOutlined />} size="large" autoComplete="current-password" />
            </Form.Item>
            <Button type="primary" htmlType="submit" size="large" block loading={mutation.isPending}>
              进入控制台
            </Button>
          </Form>
          <div className="login-footnote"><span className="pulse-dot" /> 仅限授权内网访问</div>
        </div>
      </section>
    </main>
  )
}
