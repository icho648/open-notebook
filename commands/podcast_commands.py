import json
import time
import uuid
from pathlib import Path
from typing import Awaitable, Callable, Optional

from langchain_core.exceptions import OutputParserException
from loguru import logger
from surreal_commands import CommandInput, CommandOutput, command

from open_notebook.ai.volcengine_agent_plan import (
    FACTORY_PROVIDER as VOLCENGINE_AGENT_PLAN_FACTORY_PROVIDER,
)
from open_notebook.ai.volcengine_agent_plan import (
    PROVIDER as VOLCENGINE_AGENT_PLAN_PROVIDER,
)
from open_notebook.config import PODCASTS_FOLDER
from open_notebook.database.repository import ensure_record_id, repo_update
from open_notebook.exceptions import NotFoundError
from open_notebook.podcasts.audio_paths import to_relative_audio_path
from open_notebook.podcasts.models import (
    EpisodeProfile,
    PodcastEpisode,
    SpeakerProfile,
    _resolve_model_config,
)
from open_notebook.utils.model_utils import full_model_dump

try:
    from podcast_creator import configure
    from podcast_creator.graph import graph as podcast_graph
    from podcast_creator.language import resolve_language_name
    from podcast_creator.speakers import load_speaker_config
    from podcast_creator.state import PodcastState
except ImportError as e:
    logger.error(f"Failed to import podcast_creator: {e}")
    raise ValueError("podcast_creator library not available")


AGENT_PLAN_PODCAST_MAX_TOKENS = 12_000
PODCAST_STRUCTURED_OUTPUT_MAX_ATTEMPTS = 3
PodcastProgressCallback = Callable[[str, int], Awaitable[None]]

# The bundled speaker profiles predate provider-linked models and use OpenAI
# voice names. Keep those existing profiles usable when their TTS model is
# switched to Agent Plan by translating only the known legacy aliases. Custom
# voice IDs are left untouched.
AGENT_PLAN_LEGACY_VOICE_ALIASES = {
    "nova": "zh_female_vv_uranus_bigtts",
    "alloy": "zh_male_dayi_saturn_bigtts",
    "echo": "zh_male_ruyayichen_saturn_bigtts",
    "shimmer": "zh_female_santongyongns_saturn_bigtts",
    "ash": "zh_female_mizai_saturn_bigtts",
}


def _normalize_podcast_voice_id(provider: str, voice_id: str) -> str:
    """Translate bundled OpenAI voice aliases for Agent Plan TTS only."""

    if provider not in {
        VOLCENGINE_AGENT_PLAN_PROVIDER,
        VOLCENGINE_AGENT_PLAN_FACTORY_PROVIDER,
    }:
        return voice_id
    return AGENT_PLAN_LEGACY_VOICE_ALIASES.get(voice_id, voice_id)


def _normalize_provider_for_esperanto(provider: str) -> str:
    """Map DB provider ids to the Esperanto adapter registration key.

    Esperanto registers the Agent Plan adapters under the hyphenated
    ``volcengine-agent-plan`` key, while model records store the
    underscored ``volcengine_agent_plan`` form. ``ModelManager``
    performs the same normalization before invoking Esperanto; the
    podcast pipeline must do it explicitly because we pass providers
    straight through to ``podcast_creator`` config and its graph
    nodes.
    """

    return provider.replace("_", "-")


async def _run_podcast_graph_with_progress(
    *,
    content: str,
    briefing: str,
    episode_name: str,
    output_dir: Path,
    speaker_config: str,
    outline_provider: str,
    outline_model: str,
    transcript_provider: str,
    transcript_model: str,
    num_segments: int,
    language: Optional[str],
    outline_config: dict,
    transcript_config: dict,
    on_progress: PodcastProgressCallback,
) -> dict:
    """Run podcast-creator's graph while exposing completed workflow stages.

    podcast-creator's high-level ``create_podcast`` call waits for the whole
    graph and offers no progress callback. Streaming the same compiled graph
    preserves its behavior while letting us persist stage boundaries.
    """

    output_dir.mkdir(exist_ok=True, parents=True)
    state: dict = PodcastState(
        content=content,
        briefing=briefing,
        num_segments=num_segments,
        language=resolve_language_name(language) if language else None,
        outline=None,
        transcript=[],
        audio_clips=[],
        final_output_file_path=None,
        output_dir=output_dir,
        episode_name=episode_name,
        speaker_profile=load_speaker_config(speaker_config),
    )
    config = {
        "configurable": {
            "outline_provider": outline_provider,
            "outline_model": outline_model,
            "transcript_provider": transcript_provider,
            "transcript_model": transcript_model,
            "outline_config": outline_config,
            "transcript_config": transcript_config,
        }
    }
    next_stage = {
        "generate_outline": ("transcript", 25),
        "generate_transcript": ("audio", 55),
        "generate_all_audio": ("combining", 90),
        "combine_audio": ("finalizing", 98),
    }

    current_stage = ("outline", 10)
    await on_progress(*current_stage)
    for attempt in range(1, PODCAST_STRUCTURED_OUTPUT_MAX_ATTEMPTS + 1):
        try:
            async for event in podcast_graph.astream(
                state, config=config, stream_mode="updates"
            ):
                for node_name, update in event.items():
                    if isinstance(update, dict):
                        state.update(update)
                    stage = next_stage.get(node_name)
                    if stage:
                        current_stage = stage
                        await on_progress(*stage)
            break
        except OutputParserException as error:
            if attempt == PODCAST_STRUCTURED_OUTPUT_MAX_ATTEMPTS:
                raise RuntimeError(
                    "Podcast language model returned invalid structured output "
                    f"after {PODCAST_STRUCTURED_OUTPUT_MAX_ATTEMPTS} attempts"
                ) from error

            # podcast-creator classifies OutputParserException as a non-retryable
            # ValueError, although malformed LLM JSON is transient. Retry only
            # this provider-output failure at the graph boundary; programming
            # and configuration ValueErrors still fail immediately.
            logger.warning(
                "Podcast language model returned invalid structured output; "
                f"retrying graph ({attempt + 1}/"
                f"{PODCAST_STRUCTURED_OUTPUT_MAX_ATTEMPTS})"
            )
            state["transcript"] = []
            state["audio_clips"] = []
            state["final_output_file_path"] = None
            await on_progress(*current_stage)

    outline = state.get("outline")
    transcript = state.get("transcript") or []
    if outline:
        (output_dir / "outline.json").write_text(outline.model_dump_json())
    if transcript:
        (output_dir / "transcript.json").write_text(
            json.dumps([dialogue.model_dump() for dialogue in transcript], indent=2)
        )

    return {
        "outline": outline,
        "transcript": transcript,
        "final_output_file_path": state.get("final_output_file_path"),
        "audio_clips_count": len(state.get("audio_clips") or []),
        "output_dir": output_dir,
    }


async def _update_podcast_progress(
    input_data: "PodcastGenerationInput", stage: str, percentage: int
) -> None:
    """Best-effort progress reporting that never fails podcast generation."""

    context = input_data.execution_context
    if not context:
        return
    try:
        await repo_update(
            "command",
            context.command_id,
            {"progress": {"stage": stage, "percentage": percentage}},
        )
    except Exception as error:
        logger.warning(f"Could not update podcast progress: {error}")


def _with_podcast_language_budget(provider: str, config: dict) -> dict:
    """Give reasoning-heavy Agent Plan models room to return podcast JSON.

    podcast-creator defaults to 3,000 outline tokens and 5,000 transcript
    tokens. ``ark-code-latest`` can spend that entire budget on reasoning and
    return ``finish_reason=length`` before emitting the structured result.
    Keep explicit profile limits authoritative and leave other providers alone.
    """

    resolved = dict(config)
    if (
        provider
        in {
            VOLCENGINE_AGENT_PLAN_PROVIDER,
            VOLCENGINE_AGENT_PLAN_FACTORY_PROVIDER,
        }
        and resolved.get("max_tokens") is None
    ):
        resolved["max_tokens"] = AGENT_PLAN_PODCAST_MAX_TOKENS
    return resolved


def build_episode_output_dir(podcasts_folder: str = PODCASTS_FOLDER) -> tuple[str, Path]:
    """Build a filesystem-safe output directory path for a podcast episode.

    Uses a UUID as the directory name so the path is safe regardless of
    what the user typed as episode name (spaces, special chars, etc.).

    Builds under PODCASTS_FOLDER — the same root to_relative_audio_path()
    validates against at write time (#1030) — so the two can't drift apart.

    Returns:
        A tuple of (episode_dir_name, output_dir_path).
    """
    episode_dir_name = str(uuid.uuid4())
    output_dir = Path(podcasts_folder) / "episodes" / episode_dir_name
    return episode_dir_name, output_dir


class PodcastGenerationInput(CommandInput):
    episode_profile: str
    # Speaker profile record ID or name (the API boundary resolves the
    # user-facing name to a record ID before submitting; both are accepted
    # here for robustness).
    speaker_profile: Optional[str] = None
    episode_name: str
    content: str
    briefing_suffix: Optional[str] = None
    # API submissions create the episode before queuing so it is immediately
    # visible as pending. Kept optional for backwards-compatible direct jobs.
    episode_id: Optional[str] = None


class PodcastGenerationOutput(CommandOutput):
    success: bool
    episode_id: Optional[str] = None
    audio_file_path: Optional[str] = None
    transcript: Optional[dict] = None
    outline: Optional[dict] = None
    processing_time: float
    error_message: Optional[str] = None


@command("generate_podcast", app="open_notebook", retry={"max_attempts": 1})
async def generate_podcast_command(
    input_data: PodcastGenerationInput,
) -> PodcastGenerationOutput:
    """
    Real podcast generation using podcast-creator library with Episode Profiles
    """
    start_time = time.time()

    try:
        await _update_podcast_progress(input_data, "preparing", 5)
        logger.info(
            f"Starting podcast generation for episode: {input_data.episode_name}"
        )
        logger.info(f"Using episode profile: {input_data.episode_profile}")

        # 1. Load Episode and Speaker profiles from SurrealDB
        episode_profile = await EpisodeProfile.get_by_name(input_data.episode_profile)
        if not episode_profile:
            raise ValueError(
                f"Episode profile '{input_data.episode_profile}' not found"
            )

        # Honor the explicitly requested speaker profile when provided,
        # falling back to the episode profile's configured speaker
        # (a speaker_profile record ID since migration 20, None when the
        # referenced profile no longer exists).
        speaker_ref = input_data.speaker_profile or episode_profile.speaker_config
        if not speaker_ref:
            raise ValueError(
                f"Episode profile '{episode_profile.name}' has no speaker "
                "profile configured. Please update the profile to select a "
                "speaker profile."
            )
        speaker_profile = await SpeakerProfile.resolve(speaker_ref)
        if not speaker_profile:
            if input_data.speaker_profile:
                raise ValueError(f"Speaker profile '{speaker_ref}' not found")
            raise ValueError(
                f"Episode profile '{episode_profile.name}' references a "
                "speaker profile that no longer exists. Please update the "
                "profile to select a speaker profile."
            )

        logger.info(f"Loaded episode profile: {episode_profile.name}")
        logger.info(f"Loaded speaker profile: {speaker_profile.name}")

        # 2. Validate that model registry fields are populated
        if not episode_profile.outline_llm:
            raise ValueError(
                f"Episode profile '{episode_profile.name}' has no outline model configured. "
                "Please update the profile to select an outline model."
            )
        if not episode_profile.transcript_llm:
            raise ValueError(
                f"Episode profile '{episode_profile.name}' has no transcript model configured. "
                "Please update the profile to select a transcript model."
            )
        if not speaker_profile.voice_model:
            raise ValueError(
                f"Speaker profile '{speaker_profile.name}' has no voice model configured. "
                "Please update the profile to select a voice model."
            )

        # 3. Resolve model configs with credentials
        outline_provider, outline_model_name, outline_config = (
            await episode_profile.resolve_outline_config()
        )
        transcript_provider, transcript_model_name, transcript_config = (
            await episode_profile.resolve_transcript_config()
        )
        tts_provider, tts_model_name, tts_config = (
            await speaker_profile.resolve_tts_config()
        )

        # Esperanto registers Agent Plan under the hyphenated key
        # (``volcengine-agent-plan``) while DB model rows store the
        # underscored form. ``ModelManager`` normalizes before lookup;
        # mirror that here so the graph can resolve the adapter.
        outline_provider = _normalize_provider_for_esperanto(outline_provider)
        transcript_provider = _normalize_provider_for_esperanto(transcript_provider)
        tts_provider = _normalize_provider_for_esperanto(tts_provider)

        outline_config = _with_podcast_language_budget(
            outline_provider, outline_config
        )
        transcript_config = _with_podcast_language_budget(
            transcript_provider, transcript_config
        )

        logger.info(
            f"Resolved models - outline: {outline_provider}/{outline_model_name}, "
            f"transcript: {transcript_provider}/{transcript_model_name}, "
            f"tts: {tts_provider}/{tts_model_name}"
        )

        # 4. Configure only the selected speaker profile. podcast-creator still
        # requires speakers to be registered by name, but its episode settings
        # can be passed directly to create_podcast() and should remain job-local.
        speaker_profile_dict = full_model_dump(speaker_profile.model_dump())
        speaker_profile_dict.update(
            {
                "tts_provider": tts_provider,
                "tts_model": tts_model_name,
                "tts_config": tts_config,
            }
        )

        # Resolve optional per-speaker TTS overrides within the selected profile.
        for speaker in speaker_profile_dict.get("speakers", []):
            speaker_provider = tts_provider
            if speaker.get("voice_model"):
                try:
                    prov, model, conf = await _resolve_model_config(
                        str(speaker["voice_model"])
                    )
                    prov = _normalize_provider_for_esperanto(prov)
                    speaker_provider = prov
                    speaker["tts_provider"] = prov
                    speaker["tts_model"] = model
                    speaker["tts_config"] = conf
                except Exception as e:
                    logger.warning(
                        f"Failed to resolve per-speaker TTS for '{speaker.get('name')}': {e}"
                    )

            voice_id = str(speaker.get("voice_id") or "")
            normalized_voice_id = _normalize_podcast_voice_id(
                speaker_provider, voice_id
            )
            if normalized_voice_id != voice_id:
                logger.info(
                    f"Mapped legacy voice '{voice_id}' to Agent Plan voice "
                    f"'{normalized_voice_id}' for speaker '{speaker.get('name')}'"
                )
                speaker["voice_id"] = normalized_voice_id

        speaker_profiles_dict = {
            speaker_profile.name: speaker_profile_dict,
        }

        # 5. Generate briefing
        briefing = episode_profile.default_briefing
        if input_data.briefing_suffix:
            briefing += f"\n\nAdditional instructions: {input_data.briefing_suffix}"

        # Reuse the placeholder created by the API so the queued card becomes
        # the completed/failed episode instead of creating a duplicate. Direct
        # command submissions without an episode_id retain the legacy fallback.
        # If the caller passed an explicit episode_id, the placeholder MUST
        # resolve: silently creating a replacement either resurrects an
        # episode the user already deleted (the queued command would keep
        # it alive) or hides a transient DB lookup failure behind a
        # duplicate card. Fail loudly so the job is marked failed and the
        # user can retry against the correct id.
        # Note: ObjectModel.get maps every failure (not-found, transient DB
        # error, deserialization issue) onto NotFoundError, so we cannot
        # distinguish them here. Either way failing the command is safer
        # than resurrecting a deleted placeholder; a transient retry is
        # easy via POST /podcasts/episodes/{id}/retry.
        episode = None
        if input_data.episode_id:
            try:
                episode = await PodcastEpisode.get(input_data.episode_id)
            except NotFoundError as exc:
                raise ValueError(
                    f"Queued podcast episode {input_data.episode_id} could "
                    f"not be loaded; aborting instead of creating a "
                    f"duplicate placeholder. Reason: {exc}"
                ) from None

        # Refresh the snapshot fields even when reusing a placeholder: while
        # the job waits, the user may have edited the episode or speaker
        # profile (or re-typed the briefing suffix). We just resolved the
        # freshest versions above, so write them back before saving so the
        # completed episode - and any later retry - reflects what actually
        # generated the audio.
        episode_episode_profile = full_model_dump(episode_profile.model_dump())
        episode_speaker_profile = full_model_dump(speaker_profile.model_dump())
        episode_briefing = briefing
        episode_content = input_data.content

        if episode is None:
            episode = PodcastEpisode(
                name=input_data.episode_name,
                episode_profile=episode_episode_profile,
                speaker_profile=episode_speaker_profile,
                briefing=episode_briefing,
                content=episode_content,
                audio_file=None,
                transcript=None,
                outline=None,
            )
        else:
            episode.episode_profile = episode_episode_profile
            episode.speaker_profile = episode_speaker_profile
            episode.briefing = episode_briefing
            episode.content = episode_content

        if input_data.execution_context:
            episode.command = ensure_record_id(input_data.execution_context.command_id)
        await episode.save()

        # SECURITY NOTE for future work: podcast_creator also supports
        # configure("templates", {...}), which compiles the given string
        # directly as Jinja2 template *source* (Prompter(template_text=...)
        # in podcast_creator/config.py) - the exact SSTI shape already fixed
        # in open_notebook/graphs/transformation.py (GHSA-f35w-wx37-26q7).
        # We don't call it today (confirmed: no code path here sets the
        # "templates" key, so podcast generation always uses the file-based
        # prompts/podcast/*.jinja templates in this repo). If a "custom
        # podcast template" feature is ever added, do NOT wire user/profile
        # text into configure("templates", ...) - render it through a
        # fixed, developer-authored template with the user text passed in
        # as a plain variable instead, matching transformation.py's fix.
        configure("speakers_config", {"profiles": speaker_profiles_dict})

        logger.info("Configured podcast-creator with the selected speaker profile")

        logger.info(f"Generated briefing (length: {len(briefing)} chars)")

        # 6. Create output directory using UUID for filesystem-safe paths
        episode_dir_name, output_dir = build_episode_output_dir()
        output_dir.mkdir(parents=True, exist_ok=True)

        logger.info(f"Created output directory: {output_dir}")

        # 7. Generate podcast using podcast-creator
        logger.info("Starting podcast generation with podcast-creator...")

        result = await _run_podcast_graph_with_progress(
            content=input_data.content,
            briefing=briefing,
            episode_name=episode_dir_name,
            output_dir=output_dir,
            speaker_config=speaker_profile.name,
            outline_provider=outline_provider,
            outline_model=outline_model_name,
            transcript_provider=transcript_provider,
            transcript_model=transcript_model_name,
            num_segments=episode_profile.num_segments,
            language=episode_profile.language,
            outline_config=outline_config,
            transcript_config=transcript_config,
            on_progress=lambda stage, percentage: _update_podcast_progress(
                input_data, stage, percentage
            ),
        )

        # podcast-creator reports audio-combination failures IN-BAND: on
        # ffmpeg/clip errors combine_audio_files() returns an "ERROR: ..."
        # string in final_output_file_path instead of a path. Detect it
        # before path conversion so the real error surfaces (below, after
        # the transcript/outline are persisted) instead of a misleading
        # "outside the podcasts folder" ValueError.
        raw_audio_path = result.get("final_output_file_path") if result else None
        audio_error: Optional[str] = None
        if raw_audio_path is not None and str(raw_audio_path).startswith("ERROR:"):
            audio_error = str(raw_audio_path)
            raw_audio_path = None

        # Store the audio path RELATIVE to PODCASTS_FOLDER (#1030). The
        # validation inside to_relative_audio_path guarantees the DB never
        # holds an absolute or root-escaping value; a violation raises
        # ValueError, which marks the job permanently failed (no retry).
        audio_file_rel = (
            to_relative_audio_path(raw_audio_path) if raw_audio_path else None
        )
        episode.audio_file = audio_file_rel
        episode.transcript = {
            "transcript": full_model_dump(result["transcript"]) if result else None
        }
        episode.outline = full_model_dump(result["outline"]) if result else None
        await episode.save()

        if audio_error:
            # Transcript/outline are saved above; fail the job with the real
            # audio-combination error instead of reporting a silent success
            # for an episode with no playable audio.
            raise RuntimeError(f"Podcast audio generation failed: {audio_error}")

        await _update_podcast_progress(input_data, "completed", 100)

        processing_time = time.time() - start_time
        logger.info(
            f"Successfully generated podcast episode: {episode.id} in {processing_time:.2f}s"
        )

        return PodcastGenerationOutput(
            success=True,
            episode_id=str(episode.id),
            audio_file_path=audio_file_rel,
            transcript={"transcript": full_model_dump(result["transcript"])}
            if result.get("transcript")
            else None,
            outline=full_model_dump(result["outline"])
            if result.get("outline")
            else None,
            processing_time=processing_time,
        )

    except ValueError:
        raise

    except Exception as e:
        logger.error(f"Podcast generation failed: {e}")
        logger.exception(e)

        error_msg = str(e)
        if "Invalid json output" in error_msg or "Expecting value" in error_msg:
            error_msg += (
                "\n\nNOTE: This error commonly occurs with GPT-5 models that use extended thinking. "
                "The model may be putting all output inside <think> tags, leaving nothing to parse. "
                "Try using gpt-4o, gpt-4o-mini, or gpt-4-turbo instead in your episode profile."
            )

        raise RuntimeError(error_msg) from e
