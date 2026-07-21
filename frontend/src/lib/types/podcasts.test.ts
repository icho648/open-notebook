import { describe, expect, it } from 'vitest'

import {
  EpisodeProfile,
  getEpisodeProfileSetupIssues,
  SpeakerProfile,
} from './podcasts'

const episodeProfile: EpisodeProfile = {
  id: 'episode_profile:tech',
  name: 'tech_discussion',
  description: '',
  speaker_config: 'speaker_profile:experts',
  speaker_config_name: 'tech_experts',
  outline_llm: 'model:outline',
  transcript_llm: 'model:transcript',
  default_briefing: '',
  num_segments: 5,
}

const speakerProfile: SpeakerProfile = {
  id: 'speaker_profile:experts',
  name: 'tech_experts',
  description: '',
  voice_model: 'model:voice',
  speakers: [],
}

describe('getEpisodeProfileSetupIssues', () => {
  it('returns every model missing from an episode and its speaker profile', () => {
    expect(getEpisodeProfileSetupIssues(
      { ...episodeProfile, outline_llm: null, transcript_llm: null },
      [{ ...speakerProfile, voice_model: null }]
    )).toEqual(['outline_model', 'transcript_model', 'voice_model'])
  })

  it('reports a missing speaker profile before checking its voice model', () => {
    expect(getEpisodeProfileSetupIssues(episodeProfile, [])).toEqual(['speaker_profile'])
  })

  it('accepts a fully configured episode profile', () => {
    expect(getEpisodeProfileSetupIssues(episodeProfile, [speakerProfile])).toEqual([])
  })
})
