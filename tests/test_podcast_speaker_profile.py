"""
Regression tests for issues #1044 and #630.

#1044: generate_podcast_command must honor the speaker_profile parameter
instead of always re-deriving the speaker from episode_profile.speaker_config.

#630: episode_profile.speaker_config references the speaker profile by
record ID (migration 20) instead of by name, so renaming a speaker profile
no longer breaks episode profiles. The command resolves either form via
SpeakerProfile.resolve, and the API boundary (PodcastService) resolves the
user-facing name to a record ID before submitting the job.

No database is available in tests: profile lookups are mocked. Command tests
let the command fail at a deterministic early exit (speaker not found) so the
assertion is purely about WHICH speaker profile reference was resolved.
"""

from unittest.mock import AsyncMock, Mock, patch

import pytest
from langchain_core.exceptions import OutputParserException

from commands import podcast_commands
from commands.podcast_commands import (
    PodcastGenerationInput,
    _run_podcast_graph_with_progress,
    generate_podcast_command,
)
from open_notebook.podcasts.models import EpisodeProfile, PodcastEpisode, SpeakerProfile


def make_episode_profile(speaker_config="speaker_profile:from_episode"):
    profile = Mock()
    profile.name = "Test Episode Profile"
    profile.speaker_config = speaker_config
    return profile


def make_input(speaker_profile=None, episode_id=None):
    return PodcastGenerationInput(
        episode_profile="Test Episode Profile",
        speaker_profile=speaker_profile,
        episode_name="Test Episode",
        content="test content",
        episode_id=episode_id,
    )


def test_agent_plan_podcast_gets_a_safe_default_output_budget():
    original = {"api_key": "secret"}

    assert podcast_commands._with_podcast_language_budget(
        "volcengine_agent_plan", original
    ) == {"api_key": "secret", "max_tokens": 12000}
    assert original == {"api_key": "secret"}


def test_podcast_language_budget_respects_explicit_and_other_providers():
    explicit = {"max_tokens": 4000}
    assert podcast_commands._with_podcast_language_budget(
        "volcengine_agent_plan", explicit
    ) == explicit
    assert podcast_commands._with_podcast_language_budget(
        "openai", {}
    ) == {}


def test_agent_plan_maps_only_known_legacy_openai_voice_aliases():
    assert podcast_commands._normalize_podcast_voice_id(
        "volcengine_agent_plan", "nova"
    ) == "zh_female_vv_uranus_bigtts"
    assert podcast_commands._normalize_podcast_voice_id(
        "volcengine-agent-plan", "alloy"
    ) == "zh_male_dayi_saturn_bigtts"
    assert podcast_commands._normalize_podcast_voice_id(
        "volcengine_agent_plan", "custom-volcengine-voice"
    ) == "custom-volcengine-voice"
    assert podcast_commands._normalize_podcast_voice_id("openai", "nova") == "nova"


@pytest.mark.asyncio
async def test_streamed_podcast_graph_reports_real_stage_boundaries(tmp_path):
    outline = Mock()
    outline.model_dump_json.return_value = '{"segments": []}'
    dialogue = Mock()
    dialogue.model_dump.return_value = {"speaker": "Alex", "dialogue": "Hi"}
    final_audio = tmp_path / "final.mp3"

    async def fake_astream(*args, **kwargs):
        yield {"generate_outline": {"outline": outline}}
        yield {"generate_transcript": {"transcript": [dialogue]}}
        yield {"generate_all_audio": {"audio_clips": [tmp_path / "clip.mp3"]}}
        yield {"combine_audio": {"final_output_file_path": final_audio}}

    progress = []

    async def capture_progress(stage, percentage):
        progress.append((stage, percentage))

    with (
        patch.object(podcast_commands.podcast_graph, "astream", new=fake_astream),
        patch(
            "commands.podcast_commands.load_speaker_config",
            return_value=Mock(),
        ),
        patch(
            "commands.podcast_commands.resolve_language_name",
            return_value="English",
        ),
    ):
        result = await _run_podcast_graph_with_progress(
            content="content",
            briefing="briefing",
            episode_name="episode",
            output_dir=tmp_path,
            speaker_config="speakers",
            outline_provider="openai",
            outline_model="outline",
            transcript_provider="openai",
            transcript_model="transcript",
            num_segments=3,
            language="en-US",
            outline_config={},
            transcript_config={},
            on_progress=capture_progress,
        )

    assert progress == [
        ("outline", 10),
        ("transcript", 25),
        ("audio", 55),
        ("combining", 90),
        ("finalizing", 98),
    ]
    assert result["final_output_file_path"] == final_audio
    assert result["audio_clips_count"] == 1
    assert (tmp_path / "outline.json").exists()
    assert (tmp_path / "transcript.json").exists()


@pytest.mark.asyncio
async def test_streamed_podcast_graph_retries_invalid_structured_output(tmp_path):
    outline = Mock()
    outline.model_dump_json.return_value = '{"segments": []}'
    dialogue = Mock()
    dialogue.model_dump.return_value = {"speaker": "Alex", "dialogue": "Hi"}
    final_audio = tmp_path / "final.mp3"
    attempts = 0

    async def fake_astream(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OutputParserException("Invalid json output: private model content")
        yield {"generate_outline": {"outline": outline}}
        yield {"generate_transcript": {"transcript": [dialogue]}}
        yield {"generate_all_audio": {"audio_clips": [tmp_path / "clip.mp3"]}}
        yield {"combine_audio": {"final_output_file_path": final_audio}}

    progress = []

    async def capture_progress(stage, percentage):
        progress.append((stage, percentage))

    with (
        patch.object(podcast_commands.podcast_graph, "astream", new=fake_astream),
        patch(
            "commands.podcast_commands.load_speaker_config",
            return_value=Mock(),
        ),
        patch(
            "commands.podcast_commands.resolve_language_name",
            return_value="English",
        ),
    ):
        result = await _run_podcast_graph_with_progress(
            content="content",
            briefing="briefing",
            episode_name="episode",
            output_dir=tmp_path,
            speaker_config="speakers",
            outline_provider="volcengine_agent_plan",
            outline_model="ark-code-latest",
            transcript_provider="volcengine_agent_plan",
            transcript_model="ark-code-latest",
            num_segments=3,
            language="zh-CN",
            outline_config={},
            transcript_config={},
            on_progress=capture_progress,
        )

    assert attempts == 2
    assert result["final_output_file_path"] == final_audio
    assert progress == [
        ("outline", 10),
        ("outline", 10),
        ("transcript", 25),
        ("audio", 55),
        ("combining", 90),
        ("finalizing", 98),
    ]


@pytest.mark.asyncio
async def test_streamed_podcast_graph_hides_invalid_model_output_after_retries(
    tmp_path,
):
    async def always_invalid(*args, **kwargs):
        raise OutputParserException("Invalid json output: private model content")
        yield  # pragma: no cover - make this an async generator

    async def capture_progress(stage, percentage):
        return None

    with (
        patch.object(podcast_commands.podcast_graph, "astream", new=always_invalid),
        patch(
            "commands.podcast_commands.load_speaker_config",
            return_value=Mock(),
        ),
        patch(
            "commands.podcast_commands.resolve_language_name",
            return_value="English",
        ),
    ):
        with pytest.raises(RuntimeError) as exc_info:
            await _run_podcast_graph_with_progress(
                content="content",
                briefing="briefing",
                episode_name="episode",
                output_dir=tmp_path,
                speaker_config="speakers",
                outline_provider="volcengine_agent_plan",
                outline_model="ark-code-latest",
                transcript_provider="volcengine_agent_plan",
                transcript_model="ark-code-latest",
                num_segments=3,
                language="zh-CN",
                outline_config={},
                transcript_config={},
                on_progress=capture_progress,
            )

    assert "after 3 attempts" in str(exc_info.value)
    assert "private model content" not in str(exc_info.value)


class TestSpeakerProfileResolution:
    @pytest.mark.asyncio
    async def test_provided_speaker_profile_wins_over_episode_config(self):
        """An explicitly provided speaker_profile is resolved, not the
        episode profile's speaker_config."""
        episode_profile = make_episode_profile(
            speaker_config="speaker_profile:old_speaker"
        )
        speaker_resolve = AsyncMock(return_value=None)

        with (
            patch.object(
                EpisodeProfile,
                "get_by_name",
                new=AsyncMock(return_value=episode_profile),
            ),
            patch.object(SpeakerProfile, "resolve", new=speaker_resolve),
        ):
            with pytest.raises(
                ValueError, match="Speaker profile 'new-name' not found"
            ):
                await generate_podcast_command(make_input(speaker_profile="new-name"))

        speaker_resolve.assert_awaited_once_with("new-name")

    @pytest.mark.asyncio
    async def test_falls_back_to_episode_speaker_config_when_omitted(self):
        """Without an explicit speaker_profile, the episode profile's
        speaker_config (a record ID) is used."""
        episode_profile = make_episode_profile(
            speaker_config="speaker_profile:old_speaker"
        )
        speaker_resolve = AsyncMock(return_value=None)

        with (
            patch.object(
                EpisodeProfile,
                "get_by_name",
                new=AsyncMock(return_value=episode_profile),
            ),
            patch.object(SpeakerProfile, "resolve", new=speaker_resolve),
        ):
            with pytest.raises(
                ValueError,
                match="references a speaker profile that no longer exists",
            ):
                await generate_podcast_command(make_input(speaker_profile=None))

        speaker_resolve.assert_awaited_once_with("speaker_profile:old_speaker")

    @pytest.mark.asyncio
    async def test_orphaned_speaker_config_fails_with_clear_error(self):
        """An episode profile whose speaker reference was orphaned by
        migration 20 (speaker_config is None) fails with a clear message
        instead of trying to resolve None."""
        episode_profile = make_episode_profile(speaker_config=None)
        speaker_resolve = AsyncMock(return_value=None)

        with (
            patch.object(
                EpisodeProfile,
                "get_by_name",
                new=AsyncMock(return_value=episode_profile),
            ),
            patch.object(SpeakerProfile, "resolve", new=speaker_resolve),
        ):
            with pytest.raises(
                ValueError, match="has no speaker profile configured"
            ):
                await generate_podcast_command(make_input(speaker_profile=None))

        speaker_resolve.assert_not_awaited()

    def test_speaker_profile_is_optional_on_input_model(self):
        """The command contract allows omitting speaker_profile entirely."""
        input_data = PodcastGenerationInput(
            episode_profile="Test Episode Profile",
            episode_name="Test Episode",
            content="test content",
        )
        assert input_data.speaker_profile is None


class TestSpeakerProfileResolve:
    """SpeakerProfile.resolve dispatches record IDs to a direct lookup and
    anything else to the name lookup."""

    @pytest.mark.asyncio
    async def test_resolve_by_record_id_queries_by_id(self):
        with patch(
            "open_notebook.podcasts.models.repo_query", new_callable=AsyncMock
        ) as mock_query:
            mock_query.return_value = [
                {
                    "id": "speaker_profile:abc",
                    "name": "Tech Experts",
                    "speakers": [
                        {
                            "name": "Alex",
                            "voice_id": "v1",
                            "backstory": "b",
                            "personality": "p",
                        }
                    ],
                }
            ]
            profile = await SpeakerProfile.resolve("speaker_profile:abc")

        assert profile is not None
        assert profile.name == "Tech Experts"
        assert mock_query.await_args is not None
        query, params = mock_query.await_args.args
        assert "FROM $id" in query
        assert str(params["id"]) == "speaker_profile:abc"

    @pytest.mark.asyncio
    async def test_resolve_by_record_id_returns_none_when_missing(self):
        with patch(
            "open_notebook.podcasts.models.repo_query", new_callable=AsyncMock
        ) as mock_query:
            mock_query.return_value = []
            profile = await SpeakerProfile.resolve("speaker_profile:gone")

        assert profile is None

    @pytest.mark.asyncio
    async def test_resolve_by_name_delegates_to_get_by_name(self):
        with patch.object(
            SpeakerProfile, "get_by_name", new_callable=AsyncMock
        ) as mock_get_by_name:
            mock_get_by_name.return_value = None
            profile = await SpeakerProfile.resolve("Tech Experts")

        assert profile is None
        mock_get_by_name.assert_awaited_once_with("Tech Experts")


class TestApiBoundaryResolvesNameToRecordId:
    """PodcastService.submit_generation_job accepts the speaker profile by
    NAME (the public API contract) and submits the command with the resolved
    record ID."""

    @pytest.mark.asyncio
    async def test_submit_passes_record_id_to_command(self):
        from api.podcast_service import PodcastService

        episode_profile = Mock()
        episode_profile.name = "Deep Dive"
        speaker_profile = Mock()
        speaker_profile.id = "speaker_profile:abc"
        speaker_profile.name = "Tech Experts"

        saved_commands = []

        async def fake_episode_save(episode):
            if episode.id is None:
                episode.id = "episode:queued"
            saved_commands.append(episode.command)

        with (
            patch(
                "api.podcast_service.EpisodeProfile.get_by_name",
                new=AsyncMock(return_value=episode_profile),
            ),
            patch(
                "api.podcast_service.SpeakerProfile.resolve",
                new=AsyncMock(return_value=speaker_profile),
            ) as mock_resolve,
            patch("api.podcast_service.submit_command") as mock_submit,
            patch(
                "api.podcast_service.repo_update", new=AsyncMock()
            ) as mock_progress,
            patch.object(PodcastEpisode, "save", new=fake_episode_save),
        ):
            mock_submit.return_value = "command:job1"
            job_id = await PodcastService.submit_generation_job(
                episode_profile_name="Deep Dive",
                speaker_profile_name="Tech Experts",
                episode_name="Episode 1",
                content="some content",
            )

        assert job_id == "command:job1"
        mock_resolve.assert_awaited_once_with("Tech Experts")
        command_args = mock_submit.call_args.args[2]
        assert command_args["speaker_profile"] == "speaker_profile:abc"
        assert command_args["episode_id"] == "episode:queued"
        assert saved_commands == [None, "command:job1"]
        mock_progress.assert_awaited_once_with(
            "command",
            "command:job1",
            {"progress": {"stage": "queued", "percentage": 0}},
        )


class TestMigration20:
    """Migration 20 converts speaker_config from name string to record link.

    Migrations are hard-coded in AsyncMigrationManager, not discovered, so
    these tests guard both the SQL content and the registration."""

    def test_migration_converts_names_and_tightens_type(self):
        from pathlib import Path

        sql = (
            Path(__file__).parent.parent
            / "open_notebook"
            / "database"
            / "migrations"
            / "20.surrealql"
        ).read_text()
        assert (
            "UPDATE episode_profile SET speaker_config = "
            "(SELECT VALUE id FROM ONLY speaker_profile "
            "WHERE name = $parent.speaker_config LIMIT 1) "
            "WHERE type::is::string(speaker_config)" in sql
        )
        assert (
            "DEFINE FIELD OVERWRITE speaker_config ON TABLE episode_profile "
            "TYPE option<record<speaker_profile>>" in sql
        )

    def test_migration_down_restores_names(self):
        from pathlib import Path

        sql = (
            Path(__file__).parent.parent
            / "open_notebook"
            / "database"
            / "migrations"
            / "20_down.surrealql"
        ).read_text()
        assert (
            "UPDATE episode_profile SET speaker_config = speaker_config.name "
            "WHERE type::is::record(speaker_config)" in sql
        )
        assert (
            "DEFINE FIELD OVERWRITE speaker_config ON TABLE episode_profile "
            "TYPE option<string>" in sql
        )

    def test_migration_is_registered_in_manager(self):
        from open_notebook.database.async_migrate import AsyncMigrationManager

        manager = AsyncMigrationManager()
        assert len(manager.up_migrations) >= 20
        assert len(manager.up_migrations) == len(manager.down_migrations)
        assert "speaker_config" in manager.up_migrations[19].sql
        assert "option<record<speaker_profile>>" in manager.up_migrations[19].sql
        assert "speaker_config.name" in manager.down_migrations[19].sql


class TestSelectedProfileIsolation:
    """Only profiles selected for this job are handed to podcast-creator.

    Its configuration models validate every supplied profile, so unrelated
    orphaned or model-less database profiles must not poison a valid job.
    Episode settings are passed directly per call; only the selected speaker
    profile uses podcast-creator's name-based configuration interface.
    """

    @pytest.mark.asyncio
    async def test_only_selected_profiles_are_configured(self, tmp_path):
        episode_profile = EpisodeProfile(
            id="episode_profile:ep1",
            name="Test Episode Profile",
            speaker_config="speaker_profile:sp1",
            outline_llm="model:llm",
            transcript_llm="model:llm",
            default_briefing="brief",
            num_segments=3,
        )
        speaker_profile = SpeakerProfile(
            id="speaker_profile:sp1",
            name="Tech Experts",
            voice_model="model:tts",
            speakers=[
                {
                    "name": "Alex",
                    "voice_id": "v1",
                    "backstory": "b",
                    "personality": "p",
                }
            ],
        )

        episode_rows = [
            {
                "id": "episode_profile:ep1",
                "name": "Test Episode Profile",
                "speaker_config": "speaker_profile:sp1",
                "default_briefing": "brief",
                "num_segments": 3,
            },
            {
                # Orphaned by migration 20: referenced speaker no longer exists
                "id": "episode_profile:ep2",
                "name": "Orphaned Profile",
                "speaker_config": None,
                "default_briefing": "brief",
                "num_segments": 3,
            },
        ]
        speaker_rows = [
            {
                "id": "speaker_profile:sp1",
                "name": "Tech Experts",
                "voice_model": "model:tts",
                "speakers": [],
            },
            {
                "id": "speaker_profile:unused",
                "name": "Unused Unconfigured Profile",
                "voice_model": None,
                "speakers": [],
            },
        ]

        repo_query_mock = AsyncMock(side_effect=[episode_rows, speaker_rows])

        configure_calls = {}

        def fake_configure(key, value):
            configure_calls[key] = value

        resolved: tuple = ("openai", "model-name", {})
        create_podcast_mock = AsyncMock(
            return_value={
                "final_output_file_path": str(
                    tmp_path / "episodes" / "ep-dir" / "out.mp3"
                ),
                "transcript": {},
                "outline": {},
            }
        )
        queued_episode = PodcastEpisode(
            id="episode:queued",
            name="Test Episode",
            episode_profile=episode_profile.model_dump(),
            speaker_profile=speaker_profile.model_dump(),
            command="command:queued",
            briefing="brief",
            content="test content",
        )
        queued_episode_get = AsyncMock(return_value=queued_episode)

        with (
            patch.object(
                EpisodeProfile,
                "get_by_name",
                new=AsyncMock(return_value=episode_profile),
            ),
            patch.object(
                SpeakerProfile,
                "resolve",
                new=AsyncMock(return_value=speaker_profile),
            ),
            patch(
                "open_notebook.podcasts.models._resolve_model_config",
                new=AsyncMock(return_value=resolved),
            ),
            patch(
                "commands.podcast_commands._resolve_model_config",
                new=AsyncMock(return_value=resolved),
            ),
            patch(
                "commands.podcast_commands.repo_query",
                new=repo_query_mock,
                create=True,
            ),
            patch("commands.podcast_commands.configure", new=fake_configure),
            patch(
                "commands.podcast_commands._run_podcast_graph_with_progress",
                new=create_podcast_mock,
            ),
            # audio_file is stored relative to PODCASTS_FOLDER and validated
            # at write time (#1030), so the fake output path must live under
            # the (patched) podcasts root.
            patch(
                "open_notebook.podcasts.audio_paths.PODCASTS_FOLDER",
                str(tmp_path),
            ),
            patch(
                "commands.podcast_commands.build_episode_output_dir",
                new=lambda *args: ("ep-dir", tmp_path / "ep-dir"),
            ),
            patch(
                "open_notebook.podcasts.models.PodcastEpisode.save",
                new=AsyncMock(),
            ),
            patch.object(
                PodcastEpisode,
                "get",
                new=queued_episode_get,
            ),
        ):
            result = await generate_podcast_command(
                make_input(episode_id="episode:queued")
            )

        assert result.success is True
        # The command must not load every profile: podcast-creator validates
        # every supplied entry, so unrelated incomplete profiles poison an
        # otherwise valid generation.
        repo_query_mock.assert_not_awaited()
        # The stored/reported audio path is relative to PODCASTS_FOLDER (#1030)
        assert result.audio_file_path == "episodes/ep-dir/out.mp3"
        assert result.episode_id == "episode:queued"
        queued_episode_get.assert_awaited_once_with("episode:queued")
        assert "episode_config" not in configure_calls
        speaker_config = configure_calls["speakers_config"]["profiles"]
        assert set(speaker_config) == {"Tech Experts"}
        assert speaker_config["Tech Experts"]["speakers"][0]["voice_id"] == "v1"
        assert create_podcast_mock.await_args is not None
        call_kwargs = create_podcast_mock.await_args.kwargs
        assert "episode_profile" not in call_kwargs
        assert call_kwargs["speaker_config"] == "Tech Experts"
        assert call_kwargs["outline_provider"] == "openai"
        assert call_kwargs["outline_model"] == "model-name"
        assert call_kwargs["transcript_provider"] == "openai"
        assert call_kwargs["transcript_model"] == "model-name"
        assert call_kwargs["num_segments"] == 3
