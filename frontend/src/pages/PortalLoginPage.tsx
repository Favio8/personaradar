import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Form, Input, Typography } from 'antd'
import { LockOutlined, RadarChartOutlined, UserOutlined } from '@ant-design/icons'
import { useLocation, useNavigate } from 'react-router-dom'
import { api, ApiError } from '../api'
import { clearSessionCache } from '../sessionCache'

interface LoginValues { username: string; password: string }

export default function PortalLoginPage() {
  const navigate = useNavigate()
  const location = useLocation()
  const queryClient = useQueryClient()
  const mutation = useMutation({
    mutationFn: (values: LoginValues) =>
      api('/api/member/auth/login', { method: 'POST', body: JSON.stringify(values) }),
    onSuccess: async () => {
      await clearSessionCache(queryClient)
      const from: unknown = location.state?.from
      const supported = typeof from === 'string' && (
        /^\/portal\/(?:topics|papers|paper-discovery)(?:\?|$)/.test(from) ||
        /^\/portal\/support(?:\/(?:FB-\d+|[a-f0-9-]{36}))?(?:\?[^#]*)?$/i.test(from)
      )
      navigate(supported ? from : '/portal', { replace: true })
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
          <p>登录后可以查看历史推送论文、管理研究方向并反馈兴趣。</p>
          <div className="system-code">MEMBER PORTAL · ASIA/SHANGHAI</div>
        </div>
      </section>
      <section className="login-panel">
        <div className="login-form-wrap">
          <div className="login-emblem"><RadarChartOutlined /></div>
          <Typography.Title level={2}>组员登录</Typography.Title>
          <Typography.Paragraph type="secondary">使用学号和管理员分配的密码登录个人主页</Typography.Paragraph>
          {mutation.error && (
            <Alert
              type="error"
              showIcon
              message={mutation.error instanceof ApiError ? mutation.error.message : '登录失败'}
            />
          )}
          <Form<LoginValues>
            layout="vertical"
            onFinish={(values) => mutation.mutate(values)}
            requiredMark={false}
          >
            <Form.Item name="username" label="学号" rules={[{ required: true, message: '请输入学号' }]}>
              <Input prefix={<UserOutlined />} size="large" autoComplete="username" />
            </Form.Item>
            <Form.Item
              name="password"
              label="密码"
              rules={[
                { required: true, message: '请输入密码' },
                { min: 8, message: '密码至少 8 个字符' },
              ]}
            >
              <Input.Password prefix={<LockOutlined />} size="large" autoComplete="current-password" />
            </Form.Item>
            <Button type="primary" htmlType="submit" size="large" block loading={mutation.isPending}>
              进入个人主页
            </Button>
          </Form>
          <div className="login-footnote"><span className="pulse-dot" /> 账号由管理员统一分配，忘记密码请联系管理员重置</div>
        </div>
      </section>
    </main>
  )
}
