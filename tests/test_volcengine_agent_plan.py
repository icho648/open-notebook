import asyncio
import base64
import gzip
import json
import struct
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import httpx
import pytest
from esperanto import AIFactory

from api.credentials_service import (
    discover_with_config,
)
from api.credentials_service import (
    test_credential as run_credential_test,
)
from open_notebook.ai.volcengine_agent_plan import (
    DEFAULT_BASE_URL,
    DEFAULT_STT_ENDPOINT,
    DEFAULT_TTS_ENDPOINT,
    EMBEDDING_MODEL,
    FACTORY_PROVIDER,
    PROVIDER,
    STT_MODEL,
    STT_RESOURCE_ID,
    TTS_MODEL,
    TTS_RESOURCE_ID,
    VolcengineAgentPlanEmbeddingModel,
    VolcengineAgentPlanLanguageModel,
    VolcengineAgentPlanSpeechToTextModel,
    VolcengineAgentPlanTextToSpeechModel,
    request_config,
    resolve_config,
    runtime_config,
)
from open_notebook.exceptions import (
    AuthenticationError,
    ConfigurationError,
    ExternalServiceError,
    NetworkError,
    RateLimitError,
)


@pytest.fixture
def explicit_config():
    return {
        "api_key": "ark-explicit",
        "base_url": "https://models.example.com/api/plan/v3",
        "endpoint_tts": "https://speech.example.com/tts",
        "endpoint_stt": "wss://speech.example.com/stt",
    }


def test_factory_registers_all_four_modalities():
    for modality in (
        "language",
        "embedding",
        "speech_to_text",
        "text_to_speech",
    ):
        assert FACTORY_PROVIDER in AIFactory._provider_modules[modality]


def test_empty_overrides_use_official_defaults(monkeypatch):
    monkeypatch.delenv("VOLCENGINE_AGENT_PLAN_BASE_URL", raising=False)
    monkeypatch.delenv("VOLCENGINE_AGENT_PLAN_TTS_ENDPOINT", raising=False)
    monkeypatch.delenv("VOLCENGINE_AGENT_PLAN_STT_ENDPOINT", raising=False)

    resolved = resolve_config({"api_key": "ark-test"}, allow_env=False)

    assert resolved["base_url"] == DEFAULT_BASE_URL
    assert resolved["endpoint_tts"] == DEFAULT_TTS_ENDPOINT
    assert resolved["endpoint_stt"] == DEFAULT_STT_ENDPOINT


def test_linked_config_never_inherits_deployment_key(monkeypatch):
    monkeypatch.setenv("VOLCENGINE_AGENT_PLAN_API_KEY", "ark-env")

    with pytest.raises(ConfigurationError, match="API key"):
        resolve_config({}, allow_env=False)


@pytest.mark.asyncio
async def test_request_context_is_task_local_and_resets(monkeypatch):
    monkeypatch.setenv("VOLCENGINE_AGENT_PLAN_API_KEY", "ark-env")

    async def read_in_scope(key: str) -> str:
        with request_config({"api_key": key}):
            await asyncio.sleep(0)
            return runtime_config()["api_key"]

    assert await asyncio.gather(
        read_in_scope("ark-one"), read_in_scope("ark-two")
    ) == ["ark-one", "ark-two"]
    assert runtime_config()["api_key"] == "ark-env"


@pytest.mark.asyncio
async def test_linked_model_credential_wins_over_environment(monkeypatch):
    from open_notebook.ai import models as model_module

    monkeypatch.setenv("VOLCENGINE_AGENT_PLAN_API_KEY", "ark-env")
    monkeypatch.setattr(
        model_module, "_revalidate_config_urls", AsyncMock()
    )
    credential = SimpleNamespace(
        name="linked",
        to_esperanto_config=lambda: {
            "api_key": "ark-linked",
            "base_url": "",
            "endpoint_tts": "",
            "endpoint_stt": "",
        },
    )
    model = SimpleNamespace(
        id="model:1",
        provider=PROVIDER,
        credential="credential:1",
        name="test",
        get_credential_obj=AsyncMock(return_value=credential),
    )

    resolved = await model_module.resolve_model_config(cast(Any, model))

    assert resolved["api_key"] == "ark-linked"
    assert resolved["base_url"] == DEFAULT_BASE_URL


@pytest.mark.asyncio
async def test_missing_linked_credential_does_not_fall_back_to_env(monkeypatch):
    from open_notebook.ai.models import resolve_model_config

    monkeypatch.setenv("VOLCENGINE_AGENT_PLAN_API_KEY", "ark-env")
    model = SimpleNamespace(
        id="model:1",
        provider=PROVIDER,
        credential="credential:missing",
        name="test",
        get_credential_obj=AsyncMock(return_value=None),
    )

    with pytest.raises(ConfigurationError, match="was not found"):
        await resolve_model_config(cast(Any, model))


@pytest.mark.asyncio
async def test_runtime_url_validation_keeps_other_stt_providers_http_compatible():
    from open_notebook.ai.models import _revalidate_config_urls

    await _revalidate_config_urls(
        {"endpoint_stt": "https://localhost:8000/stt"}, "azure"
    )
    with pytest.raises(ConfigurationError, match="Invalid URL scheme"):
        await _revalidate_config_urls(
            {"endpoint_stt": "https://localhost:8000/stt"}, PROVIDER
        )


def test_factory_instances_use_explicit_credential(explicit_config):
    language = AIFactory.create_language(
        FACTORY_PROVIDER, "doubao-chat", explicit_config
    )
    embedding = AIFactory.create_embedding(
        FACTORY_PROVIDER, EMBEDDING_MODEL, explicit_config
    )
    tts = cast(
        VolcengineAgentPlanTextToSpeechModel,
        AIFactory.create_text_to_speech(
            FACTORY_PROVIDER, TTS_MODEL, explicit_config
        ),
    )
    stt = cast(
        VolcengineAgentPlanSpeechToTextModel,
        AIFactory.create_speech_to_text(
            FACTORY_PROVIDER, STT_MODEL, explicit_config
        ),
    )

    assert language.base_url == explicit_config["base_url"]
    assert embedding.base_url == explicit_config["base_url"]
    assert tts.endpoint_tts == explicit_config["endpoint_tts"]
    assert stt.endpoint_stt == explicit_config["endpoint_stt"]


def test_stt_constructor_merges_content_core_timeout_with_request_credential(
    explicit_config,
):
    with request_config(explicit_config):
        stt = VolcengineAgentPlanSpeechToTextModel(
            model_name=STT_MODEL,
            timeout=7,
        )

    assert str(stt.api_key) == "ark-explicit"
    assert stt.endpoint_stt == explicit_config["endpoint_stt"]
    assert stt.timeout == 7


@pytest.mark.asyncio
async def test_missing_non_agent_linked_credential_keeps_environment_fallback(
    monkeypatch,
):
    from open_notebook.ai import key_provider
    from open_notebook.ai import models as model_module

    provision = AsyncMock()
    monkeypatch.setattr(key_provider, "provision_provider_keys", provision)
    model = SimpleNamespace(
        id="model:openai",
        provider="openai",
        credential="credential:missing",
        name="test",
        get_credential_obj=AsyncMock(return_value=None),
    )

    assert (
        await model_module.resolve_model_config(cast(Any, model))
        == {}
    )
    provision.assert_awaited_once_with("openai")


@pytest.mark.asyncio
async def test_language_uses_agent_plan_chat_completions_and_bearer(
    explicit_config,
):
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "created": 1,
                "model": "doubao-chat",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "hello"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                },
            },
        )

    model = VolcengineAgentPlanLanguageModel(
        model_name="doubao-chat", config=explicit_config
    )
    await model.async_client.aclose()
    model.async_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    response = await model.achat_complete(
        [{"role": "user", "content": "hi"}]
    )

    assert cast(Any, response).content == "hello"
    assert requests[0].url == (
        "https://models.example.com/api/plan/v3/chat/completions"
    )
    assert requests[0].headers["Authorization"] == "Bearer ark-explicit"
    await model.async_client.aclose()


@pytest.mark.asyncio
async def test_embedding_uses_bearer_and_sanitizes_error(explicit_config):
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            403,
            json={"error": {"message": "secret provider response body"}},
        )

    model = VolcengineAgentPlanEmbeddingModel(
        model_name=EMBEDDING_MODEL, config=explicit_config
    )
    await model.async_client.aclose()
    model.async_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    )

    with pytest.raises(AuthenticationError) as raised:
        await model.aembed(["private user text"])

    assert requests[0].url == (
        "https://models.example.com/api/plan/v3/embeddings"
    )
    assert requests[0].headers["Authorization"] == "Bearer ark-explicit"
    message = str(raised.value)
    assert "403" in message
    assert "secret provider response body" not in message
    assert "private user text" not in message
    await model.async_client.aclose()


@pytest.mark.asyncio
async def test_embedding_restores_input_order_from_response_indices(
    explicit_config,
):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [2.0, 2.5]},
                    {"index": 0, "embedding": [1.0, 1.5]},
                ]
            },
        )

    model = VolcengineAgentPlanEmbeddingModel(
        model_name=EMBEDDING_MODEL, config=explicit_config
    )
    await model.async_client.aclose()
    model.async_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    )

    assert await model.aembed(["first", "second"]) == [
        [1.0, 1.5],
        [2.0, 2.5],
    ]
    await model.async_client.aclose()


@pytest.mark.asyncio
async def test_embedding_malformed_vector_is_typed_protocol_error(
    explicit_config,
):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"data": [{"index": 0, "embedding": []}]},
        )

    model = VolcengineAgentPlanEmbeddingModel(
        model_name=EMBEDDING_MODEL, config=explicit_config
    )
    await model.async_client.aclose()
    model.async_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    )

    with pytest.raises(ExternalServiceError, match="protocol"):
        await model.aembed(["first"])
    await model.async_client.aclose()


def test_tts_request_uses_model_name_only_as_candidate(explicit_config):
    model = VolcengineAgentPlanTextToSpeechModel(
        model_name=TTS_MODEL, **explicit_config
    )

    assert model.model_name == TTS_MODEL
    assert TTS_RESOURCE_ID == "seed-tts-2.0"
    assert TTS_RESOURCE_ID != model.model_name
    payload = model._request("hello", "speaker-id", "mp3", 24000)
    assert payload["req_params"]["speaker"] == "speaker-id"
    assert "resource" not in payload["req_params"]

    wav = model._audio_response(
        [b"\x00" * 32000],
        "hello",
        "speaker-id",
        "wav",
        16000,
        None,
    )
    assert wav.audio_data.startswith(b"RIFF")
    assert wav.content_type == "audio/wav"
    assert wav.duration == 1


@pytest.mark.asyncio
async def test_tts_uses_x_api_headers_and_returns_audio(
    explicit_config, monkeypatch
):
    captured = {}
    audio = b"generated-audio"

    class FakeResponse:
        status_code = 200
        headers = {"X-Tt-Logid": "safe-log-id"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def aiter_lines(self):
            yield json.dumps(
                {"code": 0, "data": base64.b64encode(audio).decode()}
            )
            yield json.dumps({"code": 20000000, "data": None})

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def stream(self, method, url, **kwargs):
            captured.update({"method": method, "url": url, **kwargs})
            return FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    model = VolcengineAgentPlanTextToSpeechModel(
        model_name=TTS_MODEL, **explicit_config
    )
    response = await model.agenerate_speech(
        "hello", "speaker-id", response_format="mp3"
    )

    assert response.audio_data == audio
    assert captured["url"] == explicit_config["endpoint_tts"]
    assert captured["headers"]["X-Api-Key"] == "ark-explicit"
    assert captured["headers"]["X-Api-Resource-Id"] == TTS_RESOURCE_ID
    assert "Authorization" not in captured["headers"]


def test_tts_business_errors_distinguish_quota_and_voice_permission():
    with pytest.raises(RateLimitError, match="quota"):
        VolcengineAgentPlanTextToSpeechModel._consume_tts_object(
            {
                "code": 45000000,
                "message": "quota exceeded for types: concurrency",
            },
            [],
            "safe-log",
        )
    with pytest.raises(AuthenticationError, match="voice permission"):
        VolcengineAgentPlanTextToSpeechModel._consume_tts_object(
            {
                "code": 45000000,
                "message": "speaker permission denied: access denied",
            },
            [],
            "safe-log",
        )


def test_stt_builds_gzip_binary_frames_and_language_mapping(explicit_config):
    model = VolcengineAgentPlanSpeechToTextModel(
        model_name=STT_MODEL, **explicit_config
    )
    frame = model._full_request(1, model._map_language("en"), False)

    assert frame[:4] == bytes([0x11, 0x11, 0x11, 0])
    sequence, payload_size = struct.unpack(">iI", frame[4:12])
    payload = json.loads(gzip.decompress(frame[12 : 12 + payload_size]))
    assert sequence == 1
    assert payload["audio"] == {
        "format": "pcm",
        "codec": "raw",
        "rate": 16000,
        "bits": 16,
        "channel": 1,
        "language": "en-US",
    }
    assert "enable_auto_lang" not in payload["request"]
    assert STT_RESOURCE_ID == "volc.seedasr.sauc.duration"
    assert STT_RESOURCE_ID != model.model_name

    auto_frame = model._full_request(1, None, True)
    auto_size = struct.unpack(">I", auto_frame[8:12])[0]
    auto_payload = json.loads(gzip.decompress(auto_frame[12 : 12 + auto_size]))
    assert "language" not in auto_payload["audio"]
    assert auto_payload["request"]["enable_auto_lang"] is True


@pytest.mark.asyncio
async def test_stt_uses_single_stream_websocket_and_x_api_headers(
    explicit_config, monkeypatch
):
    def response_frame(payload, *, last):
        compressed = gzip.compress(json.dumps(payload).encode())
        flags = 2 if last else 0
        return (
            bytes([0x11, (9 << 4) | flags, 0x11, 0])
            + struct.pack(">I", len(compressed))
            + compressed
        )

    class FakeWebSocket:
        def __init__(self):
            self.sent = []
            self.responses = [
                response_frame({}, last=False),
                response_frame(
                    {
                        "result": {"text": "hello", "language": "en-US"},
                        "audio_info": {"duration": 200},
                    },
                    last=True,
                ),
            ]

        async def send(self, data):
            self.sent.append(data)

        async def recv(self):
            await asyncio.sleep(0)
            return self.responses.pop(0)

    websocket = FakeWebSocket()
    captured = {}

    class FakeConnection:
        async def __aenter__(self):
            return websocket

        async def __aexit__(self, *args):
            pass

    def fake_connect(url, **kwargs):
        captured.update({"url": url, **kwargs})
        return FakeConnection()

    async def fake_pcm(*args, **kwargs):
        return b"\x00" * 6400

    monkeypatch.setattr("websockets.asyncio.client.connect", fake_connect)
    monkeypatch.setattr(
        VolcengineAgentPlanSpeechToTextModel, "_convert_to_pcm", fake_pcm
    )
    model = VolcengineAgentPlanSpeechToTextModel(
        model_name=STT_MODEL, **explicit_config
    )
    result = await model.atranscribe("unused.wav", language="en")

    assert result.text == "hello"
    assert captured["url"] == explicit_config["endpoint_stt"]
    assert captured["additional_headers"]["X-Api-Key"] == "ark-explicit"
    assert (
        captured["additional_headers"]["X-Api-Resource-Id"]
        == STT_RESOURCE_ID
    )
    assert "Authorization" not in captured["additional_headers"]
    assert websocket.sent[0][1] >> 4 == 1
    assert websocket.sent[1][1] >> 4 == 2
    assert websocket.sent[1][1] & 0x0F == 3


def test_stt_parses_gzip_response_without_exposing_error_body():
    payload = gzip.compress(
        json.dumps({"result": {"text": "hello"}}).encode()
    )
    frame = (
        bytes([0x11, 0x92, 0x11, 0])
        + struct.pack(">I", len(payload))
        + payload
    )
    parsed = VolcengineAgentPlanSpeechToTextModel._parse_response(frame)
    assert parsed["result"]["text"] == "hello"
    assert parsed["_is_last"] is True

    error_body = gzip.compress(b'{"message":"sensitive body"}')
    error_frame = (
        bytes([0x11, 0xF0, 0x11, 0])
        + struct.pack(">iI", 45000000, len(error_body))
        + error_body
    )
    with pytest.raises(ExternalServiceError) as raised:
        VolcengineAgentPlanSpeechToTextModel._parse_response(error_frame)
    assert "45000000" in str(raised.value)
    assert "sensitive body" not in str(raised.value)

    timeout_body = gzip.compress(b'{"message":"packet timeout"}')
    timeout_frame = (
        bytes([0x11, 0xF0, 0x11, 0])
        + struct.pack(">iI", 45000081, len(timeout_body))
        + timeout_body
    )
    with pytest.raises(NetworkError, match="packet timeout"):
        VolcengineAgentPlanSpeechToTextModel._parse_response(timeout_frame)


@pytest.mark.asyncio
async def test_ffmpeg_timeout_kills_and_reaps_process(
    explicit_config, monkeypatch
):
    class FakeProcess:
        returncode = None

        def __init__(self):
            self.killed = False
            self.communicate_calls = 0

        async def communicate(self, input_data=None):
            del input_data
            self.communicate_calls += 1
            if not self.killed:
                await asyncio.Future()
            self.returncode = -9
            return b"", b""

        def kill(self):
            self.killed = True

    process = FakeProcess()
    monkeypatch.setattr(
        "open_notebook.ai.volcengine_agent_plan.shutil.which",
        lambda _: "/usr/bin/ffmpeg",
    )
    monkeypatch.setattr(
        "open_notebook.ai.volcengine_agent_plan.asyncio.create_subprocess_exec",
        AsyncMock(return_value=process),
    )
    model = VolcengineAgentPlanSpeechToTextModel(
        model_name=STT_MODEL,
        timeout=0.001,
        **explicit_config,
    )

    with pytest.raises(NetworkError, match="timed out"):
        await model._convert_to_pcm("test.mp3")

    assert process.killed is True
    assert process.communicate_calls == 2


@pytest.mark.asyncio
async def test_discovery_without_key_returns_only_stable_candidates():
    discovered = await discover_with_config(PROVIDER, {})

    assert {(item["name"], item["model_type"]) for item in discovered} == {
        (EMBEDDING_MODEL, "embedding"),
        (TTS_MODEL, "text_to_speech"),
        (STT_MODEL, "speech_to_text"),
    }


@pytest.mark.asyncio
async def test_provider_connection_test_uses_embedding_model_path(
    explicit_config, monkeypatch
):
    credential = SimpleNamespace(
        provider=PROVIDER,
        to_esperanto_config=lambda: explicit_config,
    )
    embed = AsyncMock(return_value=[[0.1, 0.2, 0.3]])
    monkeypatch.setattr(
        "open_notebook.domain.credential.Credential.get",
        AsyncMock(return_value=credential),
    )
    monkeypatch.setattr(
        VolcengineAgentPlanEmbeddingModel,
        "aembed",
        embed,
    )
    monkeypatch.setattr(
        "api.credentials_service.validate_url",
        lambda *args, **kwargs: _completed(),
    )

    result = await run_credential_test("credential:agent-plan")

    assert result == {
        "provider": PROVIDER,
        "success": True,
        "message": "Embedding dimensions: 3",
    }
    embed.assert_awaited_once_with(["Open Notebook connection test"])


@pytest.mark.asyncio
async def test_discovery_merges_remote_models_and_classifies_embedding(
    monkeypatch,
):
    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {
                "data": [
                    {"id": "doubao-seed-2.0-pro"},
                    {"id": EMBEDDING_MODEL},
                    {"id": TTS_MODEL},
                ]
            }

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(
        "open_notebook.ai.volcengine_agent_plan.validate_url",
        lambda *args, **kwargs: _completed(),
    )

    discovered = await discover_with_config(
        PROVIDER, {"api_key": "ark-test"}
    )
    by_name = {item["name"]: item for item in discovered}

    assert by_name[EMBEDDING_MODEL]["model_type"] == "embedding"
    assert by_name["doubao-seed-2.0-pro"]["model_type"] == "language"
    assert set(by_name) == {
        "doubao-seed-2.0-pro",
        EMBEDDING_MODEL,
        TTS_MODEL,
        STT_MODEL,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", ["invalid-json", []])
async def test_discovery_malformed_success_response_is_typed_protocol_error(
    payload, monkeypatch
):
    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            if payload == "invalid-json":
                raise json.JSONDecodeError("invalid", "x", 0)
            return payload

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(
        "open_notebook.ai.volcengine_agent_plan.validate_url",
        lambda *args, **kwargs: _completed(),
    )

    with pytest.raises(ExternalServiceError, match="protocol"):
        await discover_with_config(PROVIDER, {"api_key": "ark-test"})


async def _completed():
    return None
