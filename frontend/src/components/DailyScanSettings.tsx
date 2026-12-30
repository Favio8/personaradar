import { useState } from 'react'
import { Alert, App, Button, Card, Checkbox, Form, Input } from 'antd'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api'

const endpoint = '/api/member/radar/scan-schedule'
const queryKey = ['daily-scan-settings']
type Preferences = { enabled: boolean; time_of_day: string; include_news: boolean }
type Schedule = Preferences & { timezone: string; next_run_at: string | null; due: boolean; last_error?: string | null; prepared?: boolean }

export default function DailyScanSettings({ independent = false }: { independent?: boolean }) {
  const client = useQueryClient()
  const { message } = App.useApp()
  const [draft, setDraft] = useState<Preferences | null>(null)
  const query = useQuery({
    queryKey, queryFn: ({ signal }) => api<Schedule>(endpoint, { signal }), retry: false, refetchInterval: 30_000,
  })
  const write = useMutation({
    mutationFn: (values: Preferences) => api<Schedule>(endpoint, {
      method: 'PUT', body: JSON.stringify(values),
    }),
    onMutate: async () => {
      await client.cancelQueries({ queryKey })
    },
    onSuccess: data => {
      client.setQueryData(queryKey, data)
      setDraft(null)
      void message.success('已保存定时扫描')
    },
  })
  const data = query.data
  const values = draft ?? data
  const timePattern = /^(?:[01]\d|2[0-3]):[0-5]\d$/
  const updateDraft = (next: Preferences) => {
    write.reset()
    if (
      data &&
      next.enabled === data.enabled &&
      next.time_of_day === data.time_of_day &&
      next.include_news === data.include_news
    ) {
      setDraft(null)
    } else {
      setDraft(next)
    }
  }
  const timeValid = !values?.enabled || timePattern.test(values.time_of_day)
  return <Card className="ink-card" title={independent ? '论文定时推送' : '定时扫描'} loading={query.isPending}>
    {(query.error || write.error) && <Alert type="error" showIcon title={(query.error || write.error)?.message} />}
    {data && values && <Form layout="vertical" onFinish={() => write.mutate({
      enabled: values.enabled,
      time_of_day: values.enabled || timePattern.test(values.time_of_day) ? values.time_of_day : data.time_of_day,
      include_news: values.include_news,
    })}>
      <Form.Item>
        <Checkbox checked={values.enabled} onChange={e => updateDraft({ ...values, enabled: e.target.checked })}>
          每天自动扫描论文
        </Checkbox>
      </Form.Item>
      <Form.Item label={independent ? '论文推送时间' : '执行时间'} extra={'时区 · ' + data.timezone}>
        <Input type="time" aria-label={independent ? '论文推送时间' : '执行时间'} value={values.time_of_day}
          disabled={!values.enabled || write.isPending}
          style={{ width: 154 }} onChange={e => updateDraft({ ...values, time_of_day: e.target.value })} />
      </Form.Item>
      {!independent && <Form.Item>
        <Checkbox checked={values.include_news} disabled={!values.enabled || write.isPending}
          onChange={e => updateDraft({ ...values, include_news: e.target.checked })}>同时扫描资讯</Checkbox>
      </Form.Item>}
      <p role="status">{data.due ? '今天的计划等待执行，工作台就绪后将补跑。'
        : data.next_run_at ? '下次执行 · ' + new Date(data.next_run_at).toLocaleString('zh-CN', {
          timeZone: data.timezone, hour12: false,
        }) : '定时扫描已关闭'}</p>
      {data.last_error && <Alert type="warning" showIcon title={data.last_error} />}
      {data.prepared && <p>论文已准备，等待设定时间推送。</p>}
      <p className="ink-step-muted">窗口关闭后，工作台留在托盘时可以执行定时扫描。</p>
      <Button type="primary" htmlType="submit" loading={write.isPending}
        disabled={!draft || !timeValid}>保存定时扫描</Button>
    </Form>}
  </Card>
}
