import { useEffect, useRef, useState } from 'react'
import { App } from 'antd'
import { uploadFile } from '../api'
import type { SupportFile, SupportMeta } from '../supportTypes'
import { supportRequestKey } from '../supportTypes'

interface QueuedFile {
  key: string
  file: File
  status: 'uploading' | 'done' | 'error'
  percent: number
  result?: SupportFile
  error?: string
}

export function useSupportUpload(
  base: string,
  sessionId: string | undefined,
  meta: SupportMeta | undefined,
) {
  const { message } = App.useApp()
  const [items, setItems] = useState<QueuedFile[]>([])
  const current = useRef(items)
  const controllers = useRef(new Map<string, AbortController>())

  function update(callback: (values: QueuedFile[]) => QueuedFile[]) {
    current.current = callback(current.current)
    setItems(current.current)
  }

  useEffect(() => {
    const active = controllers.current
    return () => {
      for (const controller of active.values()) controller.abort()
    }
  }, [])

  async function send(item: QueuedFile) {
    if (!sessionId) return
    const controller = new AbortController()
    controllers.current.set(item.key, controller)
    update((values) =>
      values.map((value) =>
        value.key === item.key
          ? { ...value, status: 'uploading', error: undefined }
          : value,
      ),
    )
    try {
      const result = await uploadFile<SupportFile>(
        `${base}/upload-sessions/${sessionId}/files`,
        item.file,
        (percent) =>
          update((values) =>
            values.map((value) =>
              value.key === item.key ? { ...value, percent } : value,
            ),
          ),
        item.file.type || 'application/octet-stream',
        controller.signal,
      )
      update((values) => {
        if (
          values.some(
            (value) => value.key !== item.key && value.result?.id === result.id,
          )
        )
          return values.filter((value) => value.key !== item.key)
        return values.map((value) =>
          value.key === item.key
            ? { ...value, status: 'done', percent: 100, result }
            : value,
        )
      })
    } catch (error) {
      if (!controller.signal.aborted)
        update((values) =>
          values.map((value) =>
            value.key === item.key
              ? { ...value, status: 'error', error: (error as Error).message }
              : value,
          ),
        )
    } finally {
      controllers.current.delete(item.key)
    }
  }

  function add(files: File[]) {
    if (!sessionId || !meta) {
      message.info('上传会话正在准备，请稍后添加附件')
      return
    }
    for (const file of files) {
      if (current.current.length >= meta.max_files) {
        message.warning(`每次最多 ${meta.max_files} 个附件`)
        break
      }
      if (file.size > meta.max_file_mb * 1024 * 1024) {
        message.error(`${file.name} 超过 ${meta.max_file_mb} MiB`)
        continue
      }
      const item: QueuedFile = {
        key: supportRequestKey(),
        file,
        status: 'uploading',
        percent: 0,
      }
      update((values) => [...values, item])
      void send(item)
    }
  }

  async function remove(item: QueuedFile) {
    controllers.current.get(item.key)?.abort()
    if (item.result) {
      const { api } = await import('../api')
      try {
        await api(`${base}/files/${item.result.id}`, { method: 'DELETE' })
      } catch (error) {
        message.error((error as Error).message)
        return
      }
    }
    update((values) => values.filter((value) => value.key !== item.key))
  }

  function paste(event: React.ClipboardEvent) {
    const images = Array.from(event.clipboardData.items)
      .filter((value) => value.type.startsWith('image/'))
      .map((value) => value.getAsFile())
      .filter((value): value is File => !!value)
    if (images.length) {
      event.preventDefault()
      event.stopPropagation()
      add(images)
    }
  }

  return {
    items,
    add,
    remove,
    retry: send,
    paste,
    reset: () => {
      for (const controller of controllers.current.values()) controller.abort()
      update(() => [])
    },
    ids: items.flatMap((item) => (item.result ? [item.result.id] : [])),
    blocking: items.some((item) => item.status !== 'done'),
  }
}

export type SupportUploadControl = ReturnType<typeof useSupportUpload>
