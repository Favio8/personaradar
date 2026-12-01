import { useQuery } from '@tanstack/react-query'
import { Alert, Card, Col, Empty, Row, Space, Spin, Statistic, Tag, Typography } from 'antd'
import { api } from '../api'
import { PageTitle, RefreshButton } from '../components/Common'
import type { PortalOverview } from '../types'

const channelLabels: Record<string, string> = {
  digest: '每日精选',
  realtime: '实时推送',
  explore: '探索推荐',
}

const statusLabels: Record<string, string> = {
  selected: '待推送',
  pushed: '已推送',
  skipped: '已跳过',
  failed: '推送失败',
}

const actionLabels: Record<string, { text: string; color: string }> = {
  interested: { text: '感兴趣', color: 'green' },
  not_relevant: { text: '不相关', color: 'red' },
  read_later: { text: '稍后阅读', color: 'blue' },
  deep_dive: { text: '深度解读', color: 'purple' },
}

export default function PortalOverviewPage() {
  const query = useQuery({
    queryKey: ['portal-overview'],
    queryFn: () => api<PortalOverview>('/api/member/overview'),
  })

  if (query.isPending) return <div className="boot-screen"><Spin size="large" /></div>
  if (query.isError) return <Alert type="error" showIcon message="加载概览失败" description={(query.error as Error).message} />

  const data = query.data
  const stats = data.stats

  return (
    <div>
      <PageTitle
        title="个人概览"
        description="汇总你在所有群的历史推荐、反馈与兴趣画像"
        extra={<RefreshButton onClick={() => query.refetch()} loading={query.isFetching} />}
      />
      {data.chats.length === 0 && (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
          message="尚未匹配到任何群成员画像"
          description="你的账号还未关联任何飞书群，加入群聊后系统会自动聚合推荐历史。"
        />
      )}
      <Row gutter={[16, 16]}>
        <Col xs={12} md={6}><Card><Statistic title="推荐总数" value={stats.total_recommendations} /></Card></Col>
        <Col xs={12} md={6}><Card><Statistic title="已推送" value={stats.pushed} /></Card></Col>
        <Col xs={12} md={6}><Card><Statistic title="资讯已推送" value={stats.news_pushed ?? 0} /></Card></Col>
        <Col xs={12} md={6}>
          <Card>
            <Statistic
              title="反馈次数"
              value={Object.values(stats.feedback_counts).reduce((sum, count) => sum + count, 0)}
            />
          </Card>
        </Col>
        <Col xs={12} md={6}>
          <Card><Statistic title="反馈率" value={(stats.feedback_rate * 100).toFixed(1)} suffix="%" /></Card>
        </Col>
      </Row>
      <Row gutter={[16, 16]} style={{ marginTop: 16 }}>
        <Col xs={24} md={8}>
          <Card title="按群分布">
            {stats.by_chat.length === 0 ? (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} />
            ) : (
              <Space direction="vertical" style={{ width: '100%' }}>
                {stats.by_chat.map((item) => (
                  <div key={item.chat_id} style={{ display: 'flex', justifyContent: 'space-between' }}>
                    <Typography.Text>{item.chat_name ?? item.chat_id}</Typography.Text>
                    <Typography.Text strong>{item.total}</Typography.Text>
                  </div>
                ))}
              </Space>
            )}
          </Card>
        </Col>
        <Col xs={24} md={8}>
          <Card title="渠道 / 状态分布">
            <Space direction="vertical" style={{ width: '100%' }}>
              {Object.entries(stats.by_channel).map(([channel, count]) => (
                <div key={channel} style={{ display: 'flex', justifyContent: 'space-between' }}>
                  <Tag color="blue">{channelLabels[channel] ?? channel}</Tag>
                  <Typography.Text strong>{count}</Typography.Text>
                </div>
              ))}
              {Object.entries(stats.by_status).map(([status, count]) => (
                <div key={status} style={{ display: 'flex', justifyContent: 'space-between' }}>
                  <Tag>{statusLabels[status] ?? status}</Tag>
                  <Typography.Text strong>{count}</Typography.Text>
                </div>
              ))}
              {Object.keys(stats.by_channel).length === 0 && Object.keys(stats.by_status).length === 0 && (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} />
              )}
            </Space>
          </Card>
        </Col>
        <Col xs={24} md={8}>
          <Card title="我的反馈">
            {Object.keys(stats.feedback_counts).length === 0 ? (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有反馈记录" />
            ) : (
              <Space direction="vertical" style={{ width: '100%' }}>
                {Object.entries(stats.feedback_counts).map(([action, count]) => {
                  const label = actionLabels[action] ?? { text: action, color: 'default' }
                  return (
                    <div key={action} style={{ display: 'flex', justifyContent: 'space-between' }}>
                      <Tag color={label.color}>{label.text}</Tag>
                      <Typography.Text strong>{count}</Typography.Text>
                    </div>
                  )
                })}
              </Space>
            )}
          </Card>
        </Col>
      </Row>
      <Card title="兴趣画像摘要" style={{ marginTop: 16 }}>
        {data.interests.length === 0 ? (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无画像数据" />
        ) : (
          <Row gutter={[16, 16]}>
            {data.interests.map((interest) => (
              <Col xs={24} md={12} key={interest.member_profile_id}>
                <Card size="small" type="inner" title={interest.chat_name ?? interest.chat_id}>
                  <Typography.Paragraph style={{ marginBottom: 8 }}>
                    <Typography.Text type="secondary">研究方向：</Typography.Text>
                    {interest.research_direction || '未填写'}
                  </Typography.Paragraph>
                  <div style={{ marginBottom: 8 }}>
                    <Typography.Text type="secondary">关键词：</Typography.Text>
                    {interest.keywords.length === 0
                      ? <Typography.Text type="secondary">无</Typography.Text>
                      : interest.keywords.map((keyword) => <Tag key={keyword}>{keyword}</Tag>)}
                  </div>
                  {interest.inferred_topics.length > 0 && (
                    <div style={{ marginBottom: 8 }}>
                      <Typography.Text type="secondary">系统学习到的兴趣：</Typography.Text>
                      {interest.inferred_topics.map((topic) => <Tag color="geekblue" key={topic}>{topic}</Tag>)}
                    </div>
                  )}
                  {interest.temporary_topics.length > 0 && (
                    <div>
                      <Typography.Text type="secondary">近期临时兴趣：</Typography.Text>
                      {interest.temporary_topics.map((topic) => <Tag color="orange" key={topic}>{topic}</Tag>)}
                    </div>
                  )}
                </Card>
              </Col>
            ))}
          </Row>
        )}
      </Card>
    </div>
  )
}
