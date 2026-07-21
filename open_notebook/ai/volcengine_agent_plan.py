"""Local Esperanto adapters for Volcengine Ark Agent Plan.

Agent Plan exposes OpenAI-compatible language/embedding APIs, but its speech
APIs use separate authentication, endpoints, resource IDs, and wire protocols.
Keeping those differences in one provider module lets the rest of Open
Notebook continue to use Esperanto's four standard model interfaces.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import io
import json
import os
import re
import shutil
import struct
import uuid
import wave
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, BinaryIO, Dict, Iterator, List, Optional, Union

import httpx
from esperanto import AIFactory
from esperanto.common_types import AudioResponse, TranscriptionResponse
from esperanto.providers.embedding.openai_compatible import (
    OpenAICompatibleEmbeddingModel,
    validate_and_decode_embedding,
)
from esperanto.providers.llm.openai_compatible import (
    OpenAICompatibleLanguageModel,
)
from esperanto.providers.stt.base import SpeechToTextModel
from esperanto.providers.tts.base import Model, TextToSpeechModel, Voice
from langchain_openai import ChatOpenAI

from open_notebook.exceptions import (
    AuthenticationError,
    ConfigurationError,
    ExternalServiceError,
    NetworkError,
    OpenNotebookError,
    RateLimitError,
)
from open_notebook.utils.url_validation import validate_url

PROVIDER = "volcengine_agent_plan"
FACTORY_PROVIDER = "volcengine-agent-plan"

DEFAULT_BASE_URL = "https://ark.cn-beijing.volces.com/api/plan/v3"
DEFAULT_TTS_ENDPOINT = (
    "https://openspeech.bytedance.com/api/v3/plan/tts/unidirectional"
)
DEFAULT_STT_ENDPOINT = (
    "wss://openspeech.bytedance.com/api/v3/plan/sauc/bigmodel_nostream"
)

TTS_MODEL = "doubao-seed-tts-2.0"
TTS_RESOURCE_ID = "seed-tts-2.0"
DEFAULT_TTS_VOICE = "zh_female_vv_uranus_bigtts"
STT_MODEL = "doubao-seed-asr-2.0"
STT_RESOURCE_ID = "volc.seedasr.sauc.duration"
EMBEDDING_MODEL = "doubao-embedding-vision"

_REQUEST_CONFIG: ContextVar[Optional[Dict[str, Any]]] = ContextVar(
    "volcengine_agent_plan_config", default=None
)

_LANGUAGE_CODES = {
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "en": "en-US",
    "en-us": "en-US",
    "ja": "ja-JP",
    "ja-jp": "ja-JP",
    "id": "id-ID",
    "id-id": "id-ID",
    "es": "es-MX",
    "es-mx": "es-MX",
    "pt": "pt-BR",
    "pt-br": "pt-BR",
    "de": "de-DE",
    "de-de": "de-DE",
    "fr": "fr-FR",
    "fr-fr": "fr-FR",
    "ko": "ko-KR",
    "ko-kr": "ko-KR",
    "fil": "fil-PH",
    "fil-ph": "fil-PH",
    "ms": "ms-MY",
    "ms-my": "ms-MY",
    "th": "th-TH",
    "th-th": "th-TH",
    "ar": "ar-SA",
    "ar-sa": "ar-SA",
    "it": "it-IT",
    "it-it": "it-IT",
    "bn": "bn-BD",
    "bn-bd": "bn-BD",
    "el": "el-GR",
    "el-gr": "el-GR",
    "nl": "nl-NL",
    "nl-nl": "nl-NL",
    "ru": "ru-RU",
    "ru-ru": "ru-RU",
    "tr": "tr-TR",
    "tr-tr": "tr-TR",
    "vi": "vi-VN",
    "vi-vn": "vi-VN",
    "pl": "pl-PL",
    "pl-pl": "pl-PL",
    "ro": "ro-RO",
    "ro-ro": "ro-RO",
    "ne": "ne-NP",
    "ne-np": "ne-NP",
    "uk": "uk-UA",
    "uk-ua": "uk-UA",
    "yue": "yue-CN",
    "yue-cn": "yue-CN",
}


def resolve_config(
    config: Optional[Dict[str, Any]] = None,
    *,
    allow_env: bool = True,
) -> Dict[str, Any]:
    """Resolve one isolated Agent Plan configuration.

    Explicit model-linked credentials call this with ``allow_env=False`` so a
    missing value can never inherit another credential or process mutation.
    Unlinked models may use deployment-level environment variables.
    """

    supplied = dict(config or {})
    api_key = supplied.get("api_key")
    if not api_key and allow_env:
        api_key = os.getenv("VOLCENGINE_AGENT_PLAN_API_KEY")
    if not api_key:
        raise ConfigurationError("Volcengine Agent Plan API key is not configured")

    def value(key: str, env_name: str, default: str) -> str:
        configured = supplied.get(key)
        if configured:
            return str(configured).strip()
        if allow_env:
            from_env = os.getenv(env_name)
            if from_env and from_env.strip():
                return from_env.strip()
        return default

    resolved = {
        **supplied,
        "api_key": str(api_key),
        "base_url": value(
            "base_url", "VOLCENGINE_AGENT_PLAN_BASE_URL", DEFAULT_BASE_URL
        ),
        "endpoint_tts": value(
            "endpoint_tts",
            "VOLCENGINE_AGENT_PLAN_TTS_ENDPOINT",
            DEFAULT_TTS_ENDPOINT,
        ),
        "endpoint_stt": value(
            "endpoint_stt",
            "VOLCENGINE_AGENT_PLAN_STT_ENDPOINT",
            DEFAULT_STT_ENDPOINT,
        ),
    }
    return resolved


def runtime_config(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Resolve adapter config from explicit values, request context, then env."""

    contextual = _REQUEST_CONFIG.get()
    if contextual is not None:
        overrides = {
            key: value
            for key, value in dict(config or {}).items()
            if value is not None
        }
        return resolve_config({**contextual, **overrides}, allow_env=False)
    if config:
        credential_keys = {
            "api_key",
            "base_url",
            "endpoint_tts",
            "endpoint_stt",
        }
        has_explicit_credential = any(key in config for key in credential_keys)
        return resolve_config(config, allow_env=not has_explicit_credential)
    return resolve_config(allow_env=True)


@contextmanager
def request_config(config: Dict[str, Any]) -> Iterator[None]:
    """Expose Source STT config only to the current async task."""

    token = _REQUEST_CONFIG.set(dict(config))
    try:
        yield
    finally:
        _REQUEST_CONFIG.reset(token)


def config_for_modality(config: Dict[str, Any], modality: str) -> Dict[str, Any]:
    """Keep speech-only endpoint keys out of OpenAI-compatible payload config."""

    common = {
        key: value
        for key, value in config.items()
        if key not in {"endpoint_tts", "endpoint_stt"}
    }
    if modality == "text_to_speech":
        return {
            "api_key": config["api_key"],
            "endpoint_tts": config["endpoint_tts"],
            **{
                key: value
                for key, value in common.items()
                if key in {"timeout"}
            },
        }
    if modality == "speech_to_text":
        return {
            "api_key": config["api_key"],
            "endpoint_stt": config["endpoint_stt"],
            **{
                key: value
                for key, value in common.items()
                if key in {"timeout"}
            },
        }
    return common


async def discover_models(
    config: Optional[Dict[str, Any]] = None, *, allow_env: bool = False
) -> List[Dict[str, Any]]:
    """Discover live Agent Plan models and merge stable non-listing candidates."""

    supplied = dict(config or {})
    api_key = supplied.get("api_key")
    if not api_key and allow_env:
        api_key = os.getenv("VOLCENGINE_AGENT_PLAN_API_KEY")
    stable = [
        {
            "name": EMBEDDING_MODEL,
            "provider": PROVIDER,
            "model_type": "embedding",
        },
        {
            "name": TTS_MODEL,
            "provider": PROVIDER,
            "model_type": "text_to_speech",
        },
        {
            "name": STT_MODEL,
            "provider": PROVIDER,
            "model_type": "speech_to_text",
        },
    ]
    if not api_key:
        return stable

    base_url = supplied.get("base_url")
    if not base_url and allow_env:
        base_url = os.getenv("VOLCENGINE_AGENT_PLAN_BASE_URL")
    endpoint = f"{str(base_url or DEFAULT_BASE_URL).rstrip('/')}/models"
    try:
        await validate_url(endpoint, PROVIDER)
    except ValueError as exc:
        raise ConfigurationError(str(exc)) from None

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(
                endpoint,
                headers={"Authorization": f"Bearer {api_key}"},
            )
        if response.status_code >= 400:
            raise _safe_error(
                "model discovery",
                status_code=response.status_code,
                category=(
                    "model listing unavailable"
                    if response.status_code == 404
                    else None
                ),
            )
        data = response.json()
    except OpenNotebookError:
        raise
    except httpx.TimeoutException as exc:
        raise _safe_error("model discovery", cause=exc) from None
    except httpx.NetworkError as exc:
        raise _safe_error("model discovery", cause=exc) from None
    except (json.JSONDecodeError, TypeError):
        raise ExternalServiceError(
            "Volcengine Agent Plan model discovery returned an invalid protocol response"
        ) from None

    if not isinstance(data, dict) or not isinstance(data.get("data", []), list):
        raise ExternalServiceError(
            "Volcengine Agent Plan model discovery returned an invalid protocol response"
        )

    remote = []
    for item in data.get("data", []):
        if not isinstance(item, dict):
            raise ExternalServiceError(
                "Volcengine Agent Plan model discovery returned an invalid protocol response"
            )
        model_name = item.get("id")
        if model_name:
            remote.append(
                {
                    "name": model_name,
                    "provider": PROVIDER,
                    "model_type": (
                        "embedding"
                        if model_name == EMBEDDING_MODEL
                        else "language"
                    ),
                    "description": item.get("name"),
                }
            )
    merged = {item["name"]: item for item in [*remote, *stable]}
    return list(merged.values())


def _safe_error(
    operation: str,
    *,
    status_code: Optional[int] = None,
    error_code: Optional[Union[str, int]] = None,
    log_id: Optional[str] = None,
    cause: Optional[BaseException] = None,
    category: Optional[str] = None,
    kind: Optional[str] = None,
) -> OpenNotebookError:
    """Build a diagnostic error without response bodies, secrets, or user data."""

    detail: List[str] = []
    if status_code is not None:
        detail.append(f"status={status_code}")
    if error_code is not None:
        detail.append(f"code={error_code}")
    if log_id:
        detail.append(f"logid={log_id}")

    cause_name = type(cause).__name__.lower() if cause else ""
    if kind is None:
        if status_code == 401:
            kind = "authentication"
        elif status_code == 403:
            kind = "permission"
        elif status_code == 429:
            kind = "rate_limit"
        elif status_code in {408, 504}:
            kind = "timeout"
        elif (
            isinstance(cause, (TimeoutError, httpx.TimeoutException))
            or "timeout" in cause_name
        ):
            kind = "timeout"
        elif (
            isinstance(cause, (ConnectionError, httpx.NetworkError))
            or "connection" in cause_name
        ):
            kind = "network"
        else:
            kind = "external"

    if category is None:
        category = "request failed"
        if status_code == 401:
            category = "authentication failed"
        elif status_code == 403:
            category = "permission denied"
        elif status_code == 404:
            category = "model unavailable"
        elif status_code == 429:
            category = "rate limit or quota exceeded"
        elif kind == "timeout":
            category = "request timed out"
        elif kind == "network":
            category = "network connection failed"

    suffix = f" ({', '.join(detail)})" if detail else ""
    message = f"Volcengine Agent Plan {operation} {category}{suffix}"
    if kind in {"authentication", "permission"}:
        return AuthenticationError(message)
    if kind == "rate_limit":
        return RateLimitError(message)
    if kind in {"timeout", "network"}:
        return NetworkError(message)
    return ExternalServiceError(message)


def _tts_service_error(
    code: Optional[Union[str, int]],
    message: Any,
    log_id: Optional[str],
) -> OpenNotebookError:
    """Classify documented TTS business failures without exposing the body."""

    normalized = str(message or "").lower()
    if "quota" in normalized or "concurrency" in normalized:
        return _safe_error(
            "TTS",
            error_code=code,
            log_id=log_id,
            category="rate limit or quota exceeded",
            kind="rate_limit",
        )
    if "authenticate" in normalized or "invalid api key" in normalized:
        return _safe_error(
            "TTS",
            error_code=code,
            log_id=log_id,
            category="authentication failed",
            kind="authentication",
        )
    if (
        "permission" in normalized
        or "access denied" in normalized
        or "grant" in normalized
    ):
        return _safe_error(
            "TTS",
            error_code=code,
            log_id=log_id,
            category="voice permission denied",
            kind="permission",
        )
    if code in {3050, "3050"}:
        category = "voice unavailable"
    elif code in {40402003, "40402003"}:
        category = "input text rejected"
    elif str(code).startswith("55"):
        category = "service processing failed"
    else:
        category = "voice rejected"
    return _safe_error(
        "TTS",
        error_code=code,
        log_id=log_id,
        category=category,
    )


def _stt_service_error(
    code: Optional[Union[str, int]], message: Any
) -> OpenNotebookError:
    """Classify documented STT error frames without exposing their payload."""

    normalized = str(message or "").lower()
    if "quota" in normalized or "concurrency" in normalized:
        return _safe_error(
            "STT",
            error_code=code,
            category="rate limit or quota exceeded",
            kind="rate_limit",
        )
    if "authenticate" in normalized or "invalid api key" in normalized:
        return _safe_error(
            "STT",
            error_code=code,
            category="authentication failed",
            kind="authentication",
        )
    if (
        "permission" in normalized
        or "access denied" in normalized
        or "grant" in normalized
    ):
        return _safe_error(
            "STT",
            error_code=code,
            category="permission denied",
            kind="permission",
        )
    if code in {20000003, 45000002, "20000003", "45000002"}:
        category = "empty audio response"
    elif code in {45000081, "45000081"}:
        return _safe_error(
            "STT",
            error_code=code,
            category="audio packet timeout",
            kind="timeout",
        )
    elif code in {45000001, 45000151, "45000001", "45000151"}:
        category = "invalid audio or protocol request"
    elif code in {55000031, "55000031"}:
        return _safe_error(
            "STT",
            error_code=code,
            category="service busy",
            kind="rate_limit",
        )
    elif str(code).startswith("55"):
        category = "service processing failed"
    else:
        category = "protocol request rejected"
    return _safe_error("STT", error_code=code, category=category)


class VolcengineAgentPlanLanguageModel(OpenAICompatibleLanguageModel):
    """OpenAI-compatible language adapter pinned to the Agent Plan base URL."""

    def __post_init__(self) -> None:
        self.config = config_for_modality(runtime_config(self.config), "language")
        super().__post_init__()

    @property
    def provider(self) -> str:
        return FACTORY_PROVIDER

    def _handle_error(self, response: httpx.Response) -> None:
        if response.status_code >= 400:
            raise _safe_error(
                "language",
                status_code=response.status_code,
                log_id=response.headers.get("X-Tt-Logid"),
            )

    def to_langchain(self) -> ChatOpenAI:
        """Return the normal ChatOpenAI integration with sanitized failures."""

        model_kwargs: Dict[str, Any] = {}
        if (
            self.structured
            and isinstance(self.structured, dict)
            and not self._is_likely_lmstudio()
            and not self._response_format_unsupported
            and self.structured.get("type") in {"json", "json_object"}
        ):
            model_kwargs["response_format"] = {"type": "json_object"}

        langchain_kwargs: Dict[str, Any] = {
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "top_p": self.top_p,
            "streaming": self.streaming,
            "api_key": self.api_key,
            "base_url": self.base_url,
            "model": self.get_model_name(),
            "model_kwargs": model_kwargs,
        }
        try:
            sync_client, async_client = self._create_langchain_http_clients()
            langchain_kwargs["http_client"] = sync_client
            langchain_kwargs["http_async_client"] = async_client
        except (TypeError, AttributeError):
            pass

        if self._is_reasoning_model():
            langchain_kwargs["max_completion_tokens"] = langchain_kwargs.pop(
                "max_tokens"
            )
            langchain_kwargs["temperature"] = 1
            langchain_kwargs["top_p"] = None
        return _SafeAgentPlanChatOpenAI(
            **self._clean_config(langchain_kwargs)
        )


class _SafeAgentPlanChatOpenAI(ChatOpenAI):
    """ChatOpenAI whose raised messages never contain provider response bodies."""

    def _generate(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return super()._generate(*args, **kwargs)
        except Exception as exc:
            raise _safe_langchain_error(exc) from None

    async def _agenerate(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return await super()._agenerate(*args, **kwargs)
        except Exception as exc:
            raise _safe_langchain_error(exc) from None

    def _stream(self, *args: Any, **kwargs: Any) -> Any:
        try:
            yield from super()._stream(*args, **kwargs)
        except Exception as exc:
            raise _safe_langchain_error(exc) from None

    async def _astream(self, *args: Any, **kwargs: Any) -> Any:
        try:
            async for chunk in super()._astream(*args, **kwargs):
                yield chunk
        except Exception as exc:
            raise _safe_langchain_error(exc) from None


def _safe_langchain_error(exc: BaseException) -> OpenNotebookError:
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status is None:
        match = re.search(r"\b(401|403|408|429|5\d\d)\b", str(exc))
        status = int(match.group(1)) if match else None
    return _safe_error("language", status_code=status, cause=exc)


class VolcengineAgentPlanEmbeddingModel(OpenAICompatibleEmbeddingModel):
    """OpenAI-compatible embedding adapter pinned to the Agent Plan base URL."""

    def __init__(
        self,
        model_name: Optional[str] = None,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> None:
        supplied = dict(config or {})
        supplied.update(kwargs)
        if api_key is not None:
            supplied["api_key"] = api_key
        if base_url is not None:
            supplied["base_url"] = base_url
        resolved = config_for_modality(runtime_config(supplied), "embedding")
        super().__init__(model_name=model_name, config=resolved)

    @property
    def provider(self) -> str:
        return FACTORY_PROVIDER

    def _handle_error(self, response: httpx.Response) -> None:
        if response.status_code >= 400:
            raise _safe_error(
                "embedding",
                status_code=response.status_code,
                log_id=response.headers.get("X-Tt-Logid"),
            )

    @staticmethod
    def _ordered_embeddings(
        response_data: Dict[str, Any], expected_count: int
    ) -> List[List[float]]:
        data = response_data.get("data")
        if not isinstance(data, list) or len(data) != expected_count:
            raise _safe_error(
                "embedding",
                category="protocol response count mismatch",
            )
        ordered: List[Optional[List[float]]] = [None] * expected_count
        for item in data:
            if not isinstance(item, dict):
                raise _safe_error(
                    "embedding", category="invalid protocol response"
                )
            index = item.get("index")
            if (
                not isinstance(index, int)
                or index < 0
                or index >= expected_count
                or ordered[index] is not None
            ):
                raise _safe_error(
                    "embedding", category="invalid protocol index"
                )
            try:
                ordered[index] = validate_and_decode_embedding(
                    index, item.get("embedding")
                )
            except (RuntimeError, TypeError, ValueError):
                raise _safe_error(
                    "embedding", category="invalid protocol embedding"
                ) from None
        if any(item is None for item in ordered):
            raise _safe_error(
                "embedding", category="incomplete protocol response"
            )
        return [item for item in ordered if item is not None]

    def embed(self, texts: List[str], **kwargs: Any) -> List[List[float]]:
        cleaned = [self._clean_text(text) for text in texts]
        payload = {
            "input": cleaned,
            "model": self.get_model_name(),
            "encoding_format": "float",
            **{**self._get_api_kwargs(), **kwargs},
        }
        try:
            response = self.client.post(
                f"{self.base_url}/embeddings",
                headers=self._get_headers(),
                json=payload,
            )
            self._handle_error(response)
            return self._ordered_embeddings(response.json(), len(cleaned))
        except OpenNotebookError:
            raise
        except (httpx.HTTPError, json.JSONDecodeError, TypeError) as exc:
            raise _safe_error("embedding", cause=exc) from None

    async def aembed(
        self, texts: List[str], **kwargs: Any
    ) -> List[List[float]]:
        cleaned = [self._clean_text(text) for text in texts]
        payload = {
            "input": cleaned,
            "model": self.get_model_name(),
            "encoding_format": "float",
            **{**self._get_api_kwargs(), **kwargs},
        }
        try:
            response = await self.async_client.post(
                f"{self.base_url}/embeddings",
                headers=self._get_headers(),
                json=payload,
            )
            self._handle_error(response)
            return self._ordered_embeddings(response.json(), len(cleaned))
        except OpenNotebookError:
            raise
        except (httpx.HTTPError, json.JSONDecodeError, TypeError) as exc:
            raise _safe_error("embedding", cause=exc) from None


class VolcengineAgentPlanTextToSpeechModel(TextToSpeechModel):
    """Agent Plan HTTP chunked TTS adapter."""

    def __init__(
        self,
        model_name: Optional[str] = None,
        api_key: Optional[str] = None,
        endpoint_tts: Optional[str] = None,
        timeout: Optional[float] = None,
        **kwargs: Any,
    ) -> None:
        supplied = dict(kwargs)
        if api_key is not None:
            supplied["api_key"] = api_key
        if endpoint_tts is not None:
            supplied["endpoint_tts"] = endpoint_tts
        if timeout is not None:
            supplied["timeout"] = timeout
        resolved = runtime_config(supplied)
        selected_model = model_name or TTS_MODEL
        if selected_model != TTS_MODEL:
            raise ConfigurationError(
                f"Unsupported Agent Plan TTS model: {selected_model}"
            )
        super().__init__(
            model_name=selected_model,
            api_key=resolved["api_key"],
            timeout=float(resolved.get("timeout", 120.0)),
        )
        self.endpoint_tts = resolved["endpoint_tts"]

    @property
    def provider(self) -> str:
        return FACTORY_PROVIDER

    @property
    def available_voices(self) -> Dict[str, Voice]:
        # Agent Plan voice IDs are user-selected in Speaker Profile and change
        # independently of this provider adapter.
        return {}

    def _get_models(self) -> List[Model]:
        return [
            Model(
                id=TTS_MODEL,
                owned_by="volcengine",
                type="text_to_speech",
            )
        ]

    @staticmethod
    def _request(
        text: str, voice: str, response_format: str, sample_rate: int
    ) -> Dict[str, Any]:
        return {
            "user": {"uid": str(uuid.uuid4())},
            "req_params": {
                "text": text,
                "speaker": voice,
                "audio_params": {
                    "format": response_format,
                    "sample_rate": sample_rate,
                },
            },
        }

    @staticmethod
    def _content_type(response_format: str) -> str:
        return {
            "mp3": "audio/mpeg",
            "pcm": "audio/pcm",
            "wav": "audio/wav",
            "ogg_opus": "audio/ogg",
        }.get(response_format, "application/octet-stream")

    @staticmethod
    def _consume_tts_object(
        item: Dict[str, Any], chunks: List[bytes], log_id: Optional[str]
    ) -> None:
        code = item.get("code")
        if code == 0:
            encoded = item.get("data")
            if encoded:
                try:
                    chunks.append(base64.b64decode(encoded, validate=True))
                except (ValueError, TypeError) as exc:
                    raise _safe_error(
                        "TTS protocol",
                        log_id=log_id,
                        cause=exc,
                        category="invalid protocol response",
                    )
            return
        if code == 20000000:
            return
        raise _tts_service_error(code, item.get("message"), log_id)

    def generate_speech(
        self,
        text: str,
        voice: str,
        output_file: Optional[Union[str, Path]] = None,
        **kwargs: Any,
    ) -> AudioResponse:
        self.validate_parameters(text, voice, self.model_name)
        response_format = str(
            kwargs.get("response_format") or kwargs.get("format") or "mp3"
        )
        wire_format = "pcm" if response_format == "wav" else response_format
        sample_rate = int(kwargs.get("sample_rate", 24000))
        headers = {
            "X-Api-Key": str(self.api_key),
            "X-Api-Resource-Id": TTS_RESOURCE_ID,
            "X-Api-Request-Id": str(uuid.uuid4()),
            "Content-Type": "application/json",
        }
        chunks: List[bytes] = []
        try:
            with httpx.Client(timeout=self.timeout) as client:
                with client.stream(
                    "POST",
                    self.endpoint_tts,
                    headers=headers,
                    json=self._request(text, voice, wire_format, sample_rate),
                ) as response:
                    log_id = response.headers.get("X-Tt-Logid")
                    if response.status_code >= 400:
                        raise _safe_error(
                            "TTS", status_code=response.status_code, log_id=log_id
                        )
                    for line in response.iter_lines():
                        if line:
                            self._consume_tts_object(json.loads(line), chunks, log_id)
        except OpenNotebookError:
            raise
        except httpx.HTTPError as exc:
            raise _safe_error("TTS", cause=exc) from None
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise _safe_error(
                "TTS protocol",
                cause=exc,
                category="invalid protocol response",
            ) from None
        return self._audio_response(
            chunks, text, voice, response_format, sample_rate, output_file
        )

    async def agenerate_speech(
        self,
        text: str,
        voice: str,
        output_file: Optional[Union[str, Path]] = None,
        **kwargs: Any,
    ) -> AudioResponse:
        self.validate_parameters(text, voice, self.model_name)
        response_format = str(
            kwargs.get("response_format") or kwargs.get("format") or "mp3"
        )
        wire_format = "pcm" if response_format == "wav" else response_format
        sample_rate = int(kwargs.get("sample_rate", 24000))
        headers = {
            "X-Api-Key": str(self.api_key),
            "X-Api-Resource-Id": TTS_RESOURCE_ID,
            "X-Api-Request-Id": str(uuid.uuid4()),
            "Content-Type": "application/json",
        }
        chunks: List[bytes] = []
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                async with client.stream(
                    "POST",
                    self.endpoint_tts,
                    headers=headers,
                    json=self._request(text, voice, wire_format, sample_rate),
                ) as response:
                    log_id = response.headers.get("X-Tt-Logid")
                    if response.status_code >= 400:
                        raise _safe_error(
                            "TTS", status_code=response.status_code, log_id=log_id
                        )
                    async for line in response.aiter_lines():
                        if line:
                            self._consume_tts_object(json.loads(line), chunks, log_id)
        except OpenNotebookError:
            raise
        except httpx.HTTPError as exc:
            raise _safe_error("TTS", cause=exc) from None
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise _safe_error(
                "TTS protocol",
                cause=exc,
                category="invalid protocol response",
            ) from None
        return self._audio_response(
            chunks, text, voice, response_format, sample_rate, output_file
        )

    def _audio_response(
        self,
        chunks: List[bytes],
        text: str,
        voice: str,
        response_format: str,
        sample_rate: int,
        output_file: Optional[Union[str, Path]],
    ) -> AudioResponse:
        audio = b"".join(chunks)
        if not audio:
            raise _safe_error(
                "TTS", error_code="empty_audio", category="empty response"
            )
        pcm_size = len(audio)
        if response_format == "wav":
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as wav_file:
                wav_file.setnchannels(1)
                wav_file.setsampwidth(2)
                wav_file.setframerate(sample_rate)
                wav_file.writeframes(audio)
            audio = buffer.getvalue()
        if output_file:
            self.save_audio(audio, output_file)
        duration = (
            pcm_size / (sample_rate * 2)
            if response_format in {"pcm", "wav"}
            else None
        )
        return AudioResponse(
            audio_data=audio,
            content_type=self._content_type(response_format),
            duration=duration,
            model=self.model_name,
            voice=voice,
            provider=self.provider,
            metadata={"characters": len(text)},
        )


class VolcengineAgentPlanSpeechToTextModel(SpeechToTextModel):
    """Agent Plan WebSocket single-stream STT adapter."""

    def __init__(
        self,
        model_name: Optional[str] = None,
        api_key: Optional[str] = None,
        endpoint_stt: Optional[str] = None,
        timeout: Optional[float] = None,
        **kwargs: Any,
    ) -> None:
        supplied = dict(kwargs)
        if api_key is not None:
            supplied["api_key"] = api_key
        if endpoint_stt is not None:
            supplied["endpoint_stt"] = endpoint_stt
        if timeout is not None:
            supplied["timeout"] = timeout
        resolved = runtime_config(supplied)
        selected_model = model_name or STT_MODEL
        if selected_model != STT_MODEL:
            raise ConfigurationError(
                f"Unsupported Agent Plan STT model: {selected_model}"
            )
        super().__init__(
            model_name=selected_model,
            api_key=resolved["api_key"],
            timeout=float(resolved.get("timeout", 120.0)),
        )
        self.endpoint_stt = resolved["endpoint_stt"]

    @property
    def provider(self) -> str:
        return FACTORY_PROVIDER

    def _get_default_model(self) -> str:
        return STT_MODEL

    def _get_models(self) -> List[Model]:
        return [
            Model(
                id=STT_MODEL,
                owned_by="volcengine",
                type="speech_to_text",
            )
        ]

    def transcribe(
        self,
        audio_file: Union[str, BinaryIO],
        language: Optional[str] = None,
        prompt: Optional[str] = None,
    ) -> TranscriptionResponse:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.atranscribe(audio_file, language, prompt))
        raise RuntimeError("Use atranscribe() from asynchronous code")

    async def atranscribe(
        self,
        audio_file: Union[str, BinaryIO],
        language: Optional[str] = None,
        prompt: Optional[str] = None,
    ) -> TranscriptionResponse:
        del prompt  # The official single-stream protocol has no prompt field.
        pcm = await self._convert_to_pcm(audio_file)
        if not pcm:
            raise _safe_error(
                "STT", error_code="empty_audio", category="empty audio input"
            )

        request_id = str(uuid.uuid4())
        headers = {
            "X-Api-Key": str(self.api_key),
            "X-Api-Resource-Id": STT_RESOURCE_ID,
            "X-Api-Request-Id": request_id,
            "X-Api-Connect-Id": request_id,
            "X-Api-Sequence": "-1",
        }
        mapped_language = self._map_language(language)
        latest: Dict[str, Any] = {}

        try:
            from websockets.asyncio.client import connect

            async with connect(
                self.endpoint_stt,
                additional_headers=headers,
                open_timeout=self.timeout,
                close_timeout=10,
                max_size=8 * 1024 * 1024,
            ) as websocket:
                sequence = 1
                await websocket.send(
                    self._full_request(sequence, mapped_language, language is None)
                )
                initial = await asyncio.wait_for(websocket.recv(), timeout=self.timeout)
                latest = self._parse_response(initial)

                chunks = [pcm[i : i + 6400] for i in range(0, len(pcm), 6400)]

                async def send_audio() -> None:
                    nonlocal sequence
                    for index, chunk in enumerate(chunks):
                        sequence += 1
                        is_last = index == len(chunks) - 1
                        await websocket.send(
                            self._audio_request(sequence, chunk, is_last)
                        )
                        if not is_last:
                            await asyncio.sleep(0.2)

                sender = asyncio.create_task(send_audio())
                try:
                    while True:
                        message = await asyncio.wait_for(
                            websocket.recv(), timeout=self.timeout
                        )
                        parsed = self._parse_response(message)
                        is_last = bool(parsed.pop("_is_last", False))
                        if parsed:
                            latest = parsed
                        if is_last:
                            break
                finally:
                    if not sender.done():
                        sender.cancel()
                    try:
                        await sender
                    except asyncio.CancelledError:
                        pass
        except OpenNotebookError:
            raise
        except (TimeoutError, asyncio.TimeoutError) as exc:
            raise _safe_error("STT", cause=exc) from None
        except Exception as exc:
            response = getattr(exc, "response", None)
            status_code = getattr(response, "status_code", None)
            headers = getattr(response, "headers", {})
            log_id = (
                headers.get("X-Tt-Logid")
                if hasattr(headers, "get")
                else None
            )
            raise _safe_error(
                "STT",
                status_code=status_code,
                log_id=log_id,
                cause=exc,
            ) from None

        result = latest.get("result") or {}
        text = result.get("text") or ""
        if not text:
            raise _safe_error(
                "STT",
                error_code="empty_transcript",
                category="empty response",
            )
        audio_info = latest.get("audio_info") or {}
        detected_language = (
            result.get("language")
            or latest.get("language")
            or mapped_language
        )
        return TranscriptionResponse(
            text=text,
            language=detected_language,
            duration=(
                float(audio_info["duration"]) / 1000
                if audio_info.get("duration") is not None
                else len(pcm) / 32000
            ),
            model=self.model_name,
            provider=self.provider,
            metadata={"utterances": result.get("utterances")},
        )

    async def _convert_to_pcm(self, audio_file: Union[str, BinaryIO]) -> bytes:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            try:
                from imageio_ffmpeg import get_ffmpeg_exe

                ffmpeg = get_ffmpeg_exe()
            except (ImportError, RuntimeError, OSError):
                raise ConfigurationError(
                    "ffmpeg is required for speech transcription"
                ) from None
        command = [
            ffmpeg,
            "-v",
            "error",
            "-nostdin",
            "-i",
            "pipe:0" if not isinstance(audio_file, (str, Path)) else str(audio_file),
            "-acodec",
            "pcm_s16le",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "pipe:1",
        ]
        input_data: Optional[bytes] = None
        if not isinstance(audio_file, (str, Path)):
            input_data = await asyncio.to_thread(audio_file.read)
            try:
                audio_file.seek(0)
            except (AttributeError, OSError):
                pass
        process: Optional[asyncio.subprocess.Process] = None
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.PIPE if input_data is not None else None,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await asyncio.wait_for(
                process.communicate(input_data), timeout=self.timeout
            )
        except FileNotFoundError:
            raise ConfigurationError("ffmpeg is required for speech transcription")
        except asyncio.CancelledError:
            if process is not None:
                await self._terminate_process(process)
            raise
        except (TimeoutError, asyncio.TimeoutError) as exc:
            if process is not None:
                await self._terminate_process(process)
            raise _safe_error("audio conversion", cause=exc) from None
        if process is None:
            raise ExternalServiceError(
                "Volcengine Agent Plan audio conversion failed to start"
            )
        if process.returncode != 0:
            raise _safe_error(
                "audio conversion",
                error_code=process.returncode,
                category="conversion failed",
            )
        return stdout

    @staticmethod
    async def _terminate_process(
        process: asyncio.subprocess.Process,
    ) -> None:
        if process.returncode is None:
            process.kill()
        try:
            await process.communicate()
        except (BrokenPipeError, ProcessLookupError):
            pass

    @staticmethod
    def _map_language(language: Optional[str]) -> Optional[str]:
        if language is None:
            return None
        normalized = language.strip().lower().replace("_", "-")
        mapped = _LANGUAGE_CODES.get(normalized)
        if not mapped:
            raise ValueError(f"Unsupported STT language code: {language}")
        return mapped

    @staticmethod
    def _header(message_type: int, flags: int, serialization: int) -> bytes:
        return bytes([0x11, (message_type << 4) | flags, (serialization << 4) | 1, 0])

    @classmethod
    def _full_request(
        cls, sequence: int, language: Optional[str], auto_language: bool
    ) -> bytes:
        audio: Dict[str, Any] = {
            "format": "pcm",
            "codec": "raw",
            "rate": 16000,
            "bits": 16,
            "channel": 1,
        }
        if language:
            audio["language"] = language
        request: Dict[str, Any] = {
            "model_name": "bigmodel",
            "enable_itn": True,
            "enable_punc": True,
            "enable_ddc": True,
            "show_utterances": True,
            "enable_nonstream": False,
        }
        if auto_language:
            request["enable_auto_lang"] = True
        payload = gzip.compress(
            json.dumps(
                {
                    "user": {"uid": str(uuid.uuid4())},
                    "audio": audio,
                    "request": request,
                }
            ).encode()
        )
        return (
            cls._header(1, 1, 1)
            + struct.pack(">iI", sequence, len(payload))
            + payload
        )

    @classmethod
    def _audio_request(cls, sequence: int, chunk: bytes, is_last: bool) -> bytes:
        payload = gzip.compress(chunk)
        wire_sequence = -sequence if is_last else sequence
        flags = 3 if is_last else 1
        return (
            cls._header(2, flags, 0)
            + struct.pack(">iI", wire_sequence, len(payload))
            + payload
        )

    @staticmethod
    def _parse_response(message: Union[str, bytes]) -> Dict[str, Any]:
        if not isinstance(message, bytes) or len(message) < 4:
            raise _safe_error(
                "STT protocol",
                error_code="invalid_frame",
                category="invalid protocol response",
            )
        header_size = (message[0] & 0x0F) * 4
        message_type = message[1] >> 4
        flags = message[1] & 0x0F
        serialization = message[2] >> 4
        compression = message[2] & 0x0F
        offset = header_size
        if flags & 0x01:
            offset += 4
        if flags & 0x04:
            offset += 4
        if message_type == 15:
            if len(message) < offset + 8:
                raise _safe_error(
                    "STT protocol",
                    error_code="invalid_error_frame",
                    category="invalid protocol response",
                )
            code = struct.unpack(">i", message[offset : offset + 4])[0]
            payload_size = struct.unpack(
                ">I", message[offset + 4 : offset + 8]
            )[0]
            error_payload = message[offset + 8 : offset + 8 + payload_size]
            if compression == 1:
                try:
                    error_payload = gzip.decompress(error_payload)
                except gzip.BadGzipFile:
                    error_payload = b""
            raise _stt_service_error(
                code, error_payload.decode("utf-8", errors="ignore")
            )
        if message_type != 9:
            return {}
        if len(message) < offset + 4:
            raise _safe_error(
                "STT protocol",
                error_code="invalid_response_frame",
                category="invalid protocol response",
            )
        payload_size = struct.unpack(">I", message[offset : offset + 4])[0]
        payload = message[offset + 4 : offset + 4 + payload_size]
        if compression == 1:
            try:
                payload = gzip.decompress(payload)
            except gzip.BadGzipFile as exc:
                raise _safe_error(
                    "STT protocol",
                    cause=exc,
                    category="invalid protocol response",
                )
        if serialization != 1 or not payload:
            return {}
        try:
            parsed = json.loads(payload)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise _safe_error(
                "STT protocol",
                cause=exc,
                category="invalid protocol response",
            )
        if isinstance(parsed, dict):
            parsed["_is_last"] = bool(flags & 0x02)
            return parsed
        return {}


def register() -> None:
    """Idempotently register all four adapters in Esperanto's local factory."""

    module = "open_notebook.ai.volcengine_agent_plan"
    classes = {
        "language": "VolcengineAgentPlanLanguageModel",
        "embedding": "VolcengineAgentPlanEmbeddingModel",
        "speech_to_text": "VolcengineAgentPlanSpeechToTextModel",
        "text_to_speech": "VolcengineAgentPlanTextToSpeechModel",
    }
    for modality, class_name in classes.items():
        AIFactory._provider_modules[modality][FACTORY_PROVIDER] = (  # type: ignore[attr-defined]
            f"{module}:{class_name}"
        )


register()
