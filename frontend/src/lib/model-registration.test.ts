import { describe, expect, it } from 'vitest'
import { buildDiscoveredModelRegistrations } from './model-registration'

describe('buildDiscoveredModelRegistrations', () => {
  it('preserves types classified by discovery and only falls back for unknown models', () => {
    const result = buildDiscoveredModelRegistrations(
      [
        {
          name: 'doubao-embedding-vision',
          provider: 'volcengine_agent_plan',
          model_type: 'embedding',
        },
        {
          name: 'doubao-seed-tts-2.0',
          provider: 'volcengine_agent_plan',
          model_type: 'text_to_speech',
        },
        {
          name: 'custom-unclassified',
          provider: 'volcengine_agent_plan',
        },
      ],
      new Set([
        'doubao-embedding-vision',
        'doubao-seed-tts-2.0',
        'custom-unclassified',
      ]),
      'language',
    )

    expect(result.map(model => [model.name, model.model_type])).toEqual([
      ['doubao-embedding-vision', 'embedding'],
      ['doubao-seed-tts-2.0', 'text_to_speech'],
      ['custom-unclassified', 'language'],
    ])
  })
})
