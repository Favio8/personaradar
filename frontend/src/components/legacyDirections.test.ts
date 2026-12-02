import { expect, it } from 'vitest'
import { legacyDirectionDrafts, splitLegacyDirections } from './legacyDirections'

it('splits legacy free text into unique directions', () => {
  expect(splitLegacyDirections('LLM Agents\nMultimodal Reasoning；llm agents, Efficient Model Inference、 '))
    .toEqual(['LLM Agents', 'Multimodal Reasoning', 'Efficient Model Inference'])
  expect(splitLegacyDirections(null)).toEqual([])
  const sentence = '研究事件相机在边缘设备上的低功耗目标检测，关注低时延推理与模型压缩，并评估在真实无人机平台上的部署效果和长期稳定性表现'
  expect(splitLegacyDirections(sentence)).toEqual([sentence])
})

it('creates drafts within the remaining direction limit and keeps long text', () => {
  const long = '研究事件相机在边缘设备上的低功耗目标检测，关注低时延推理与模型压缩，并评估在真实无人机平台上的部署效果'
  const drafts = legacyDirectionDrafts(['LLM Agents', long, 'Extra'], 2)
  expect(drafts).toHaveLength(2)
  expect(drafts[0]).toEqual({ name: 'LLM Agents', description: '' })
  expect(drafts[1].name.length).toBeLessThanOrEqual(40)
  expect(drafts[1].name.endsWith('…')).toBe(true)
  expect(drafts[1].description).toBe(long)
  expect(legacyDirectionDrafts(['A'], 0)).toEqual([])
})
