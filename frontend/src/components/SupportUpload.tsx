import { Button, List, Progress, Space, Typography, Upload } from 'antd'
import {
  DeleteOutlined,
  InboxOutlined,
  ReloadOutlined,
} from '@ant-design/icons'
import type { SupportMeta } from '../supportTypes'
import type { SupportUploadControl } from '../hooks/useSupportUpload'

export default function SupportUpload({
  control,
  sessionId,
  meta,
}: {
  control: SupportUploadControl
  sessionId?: string
  meta?: SupportMeta
}) {
  return (
    <div className="support-upload" onPaste={control.paste}>
      <Upload.Dragger
        multiple
        accept={meta?.extensions.join(',')}
        disabled={!sessionId}
        showUploadList={false}
        beforeUpload={(file) => {
          control.add([file])
          return Upload.LIST_IGNORE
        }}
      >
        <p className="ant-upload-drag-icon">
          <InboxOutlined />
        </p>
        <p>点击或拖拽文件，也可直接粘贴截图</p>
        <Typography.Text type="secondary">
          单文件 {meta?.max_file_mb ?? 20} MiB，每次最多 {meta?.max_files ?? 9}{' '}
          个
        </Typography.Text>
      </Upload.Dragger>
      {!!control.items.length && (
        <List
          size="small"
          dataSource={control.items}
          renderItem={(item) => (
            <List.Item
              actions={[
                ...(item.status === 'error'
                  ? [
                      <Button
                        key="retry"
                        type="text"
                        icon={<ReloadOutlined />}
                        onClick={() => void control.retry(item)}
                      >
                        重试
                      </Button>,
                    ]
                  : []),
                <Button
                  key="remove"
                  type="text"
                  aria-label={`移除 ${item.file.name}`}
                  icon={<DeleteOutlined />}
                  onClick={() => void control.remove(item)}
                />,
              ]}
            >
              <Space orientation="vertical" size={0} style={{ width: '100%' }}>
                <Typography.Text ellipsis>{item.file.name}</Typography.Text>
                {item.status === 'uploading' && (
                  <Progress size="small" percent={item.percent} />
                )}
                {item.status === 'done' && (
                  <Typography.Text type="success">上传完成</Typography.Text>
                )}
                {item.error && (
                  <Typography.Text type="danger">{item.error}</Typography.Text>
                )}
              </Space>
            </List.Item>
          )}
        />
      )}
    </div>
  )
}
