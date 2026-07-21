import { render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { Credential } from '@/lib/api/credentials'
import { DiscoverModelsDialog } from './DiscoverModelsDialog'

const mockDiscoverMutate = vi.fn()

vi.mock('@/lib/hooks/use-credentials', () => ({
  useDiscoverModels: () => ({
    mutate: mockDiscoverMutate,
    isPending: false,
  }),
  useRegisterModels: () => ({
    mutate: vi.fn(),
    isPending: false,
  }),
}))

vi.mock('@/lib/hooks/use-providers', () => ({
  useProviders: () => ({
    data: [{
      name: 'volcengine_agent_plan',
      display_name: 'Volcengine Agent Plan',
      modalities: ['language', 'embedding', 'speech_to_text', 'text_to_speech'],
      docs_url: null,
      env_configured: false,
    }],
  }),
}))

const credential = {
  id: 'credential:agent-plan',
  name: 'Development',
  provider: 'volcengine_agent_plan',
  modalities: ['language', 'embedding', 'speech_to_text', 'text_to_speech'],
  has_api_key: true,
  created: '2026-07-21T00:00:00Z',
  updated: '2026-07-21T00:00:00Z',
  model_count: 0,
} as Credential

describe('DiscoverModelsDialog', () => {
  beforeEach(() => {
    mockDiscoverMutate.mockReset()
  })

  it('shows the backend detail when discovery fails', async () => {
    const error = Object.assign(
      new Error('Request failed with status code 502'),
      {
        response: {
          data: {
            detail: 'Volcengine Agent Plan model discovery failed',
          },
        },
      },
    )
    mockDiscoverMutate.mockImplementation(
      (_credentialId, options) => options.onError(error),
    )

    render(
      <DiscoverModelsDialog
        open
        onOpenChange={vi.fn()}
        credential={credential}
      />,
    )

    expect(
      await screen.findByText('Volcengine Agent Plan model discovery failed'),
    ).toBeInTheDocument()
  })
})
