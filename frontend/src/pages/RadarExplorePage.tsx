import { lazy, Suspense } from 'react'
import { Spin, Tabs } from 'antd'
import { useOutletContext } from 'react-router-dom'
import { PageTitle } from '../components/Common'
import PortalPaperSearchPage from './PortalPaperSearchPage'

const TopicsPage = lazy(() => import('./TopicsPage'))

export default function RadarExplorePage() {
  const embeddingAvailable = useOutletContext<boolean>()
  return (
    <div className="radar-panel radar-explore">
      <PageTitle title="主题检索与探索" description="结合科研画像或按关键词查找论文。检索行为会更新你的科研画像。" />
      {embeddingAvailable ? <Tabs items={[
        { key: 'papers', label: '文献搜索', children: <PortalPaperSearchPage embedded /> },
        { key: 'topics', label: '主题调研', children: <Suspense fallback={<Spin />}><TopicsPage member personalWorkspace /></Suspense> },
      ]} /> : <PortalPaperSearchPage embedded />}
    </div>
  )
}
