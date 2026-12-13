import { describe, expect, it } from 'vitest'
import { deriveModelReadiness, failureText, modelTestQueryKey, needsCustomCheck, type LocalModelStatus } from './modelReadiness'

const models = [{ name: 'openbmb/minicpm5-2b:2b', installed: false }, { name: 'openbmb/minicpm-v4.7:1b', installed: false }]
const base: LocalModelStatus = {
  phase: 'idle', available: true, models, engine: 'bundled',
  configured_text_ready: false, configured_vision_ready: false, model_count: 2,
}
const ollama = { llm_provider: 'ollama', ollama_base_url: 'http://127.0.0.1:11500' }

describe('deriveModelReadiness', () => {
  it('never gates web deployments', () => {
    expect(deriveModelReadiness({ managed: false })).toMatchObject({ state: 'not_managed', canRunModel: true })
  })

  it('blocks model actions while status is unknown', () => {
    expect(deriveModelReadiness({ managed: true })).toMatchObject({ state: 'checking', canRunModel: false })
  })

  it('asks for the first download and keeps it blocked', () => {
    expect(deriveModelReadiness({ managed: true, status: base, settings: ollama }))
      .toMatchObject({ state: 'needs_download', canRunModel: false })
  })

  it('reports per-model download progress', () => {
    const result = deriveModelReadiness({ managed: true, settings: ollama, status: {
      ...base, phase: 'downloading', model: 'openbmb/minicpm-v4.7:1b', model_index: 2, total: 400, completed: 300,
    } })
    expect(result).toMatchObject({ state: 'downloading', canRunModel: false, percent: 75 })
    expect(result.progressLabel).toBe('第 2/2 个模型 · openbmb/minicpm-v4.7:1b')
  })

  it('explains failures by error code and engine', () => {
    const result = deriveModelReadiness({ managed: true, settings: ollama, status: { ...base, phase: 'failed', error_code: 'disk' } })
    expect(result.state).toBe('failed')
    expect(result.detail).toContain('磁盘空间不足')
    expect(failureText('version', 'system')).toContain('系统 Ollama')
    expect(failureText('version', 'bundled')).toContain('更新 PersonaRadar')
    expect(failureText(undefined, 'system', '原始说明')).toBe('原始说明')
  })

  it('distinguishes an offline bundled engine from missing system Ollama', () => {
    const offline = { ...base, available: false, models: [] }
    expect(deriveModelReadiness({ managed: true, settings: ollama, status: offline }).title).toContain('内置模型引擎')
    expect(deriveModelReadiness({ managed: true, settings: ollama, status: { ...offline, engine: 'system' } }).title).toContain('Ollama')
  })

  it('allows text work when only the vision model is missing', () => {
    const result = deriveModelReadiness({ managed: true, settings: ollama, status: { ...base, configured_text_ready: true } })
    expect(result).toMatchObject({ state: 'ready', canRunModel: true })
    expect(result.visionNote).toBeTruthy()
  })

  it('checks a custom local address through the configured model test', () => {
    const status = { ...base, configured_text_ready: null, configured_vision_ready: null }
    expect(needsCustomCheck(status, ollama)).toBe(true)
    expect(deriveModelReadiness({ managed: true, status, settings: ollama, custom: { pending: true } }).state).toBe('checking')
    expect(deriveModelReadiness({ managed: true, status, settings: ollama, custom: { pending: false, ok: true } }))
      .toMatchObject({ state: 'ready', canRunModel: true, usesCustomService: true })
    expect(deriveModelReadiness({ managed: true, status, settings: ollama, custom: { pending: false, ok: false, detail: '连接被拒绝' } }))
      .toMatchObject({ state: 'custom_failed', canRunModel: false, detail: '连接被拒绝' })
  })

  it('accepts a configured compatible service even if the local engine is down', () => {
    const settings = { llm_provider: 'openai', ollama_base_url: '' }
    expect(needsCustomCheck(undefined, settings)).toBe(true)
    expect(deriveModelReadiness({ managed: true, statusError: new Error('down'), settings, custom: { pending: false, ok: true } }))
      .toMatchObject({ state: 'ready', canRunModel: true })
  })

  it('falls back to installed models for older status payloads', () => {
    const legacy: LocalModelStatus = { phase: 'complete', available: true, models: models.map(m => ({ ...m, installed: true })) }
    expect(deriveModelReadiness({ managed: true, status: legacy, settings: ollama }).canRunModel).toBe(true)
  })

  it('includes openai_base_url and openai_model in the model test query key', () => {
    const a = modelTestQueryKey({
      llm_provider: 'openai', ollama_base_url: '', openai_base_url: 'https://api.example.com/v1', openai_model: 'gpt-4o-mini',
    })
    const b = modelTestQueryKey({
      llm_provider: 'openai', ollama_base_url: '', openai_base_url: 'https://api.other.com/v1', openai_model: 'gpt-4o-mini',
    })
    const c = modelTestQueryKey({
      llm_provider: 'openai', ollama_base_url: '', openai_base_url: 'https://api.example.com/v1', openai_model: 'gpt-4.1',
    })
    expect(a).toContain('https://api.example.com/v1')
    expect(a).toContain('gpt-4o-mini')
    expect(a).not.toEqual(b)
    expect(a).not.toEqual(c)
  })
})
