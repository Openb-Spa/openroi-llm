"""The recorded corpus of the repository, under ``tests/fixtures/recorded/``."""

from collections.abc import Mapping
from pathlib import Path

import pytest

from openroi_llm_conformance.recordings import check
from openroi_llm_conformance.recordings.format import load_recording, newest_recording

CORPUS = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "recorded"

PROVIDER = "openrouter"
CHAT_MODEL = "openai/gpt-4o-mini-2024-07-18"
EMBEDDINGS_MODEL = "openai/text-embedding-3-small"

RECORDED = [
    (CHAT_MODEL, "chat-basic", 200),
    (CHAT_MODEL, "chat-stream-usage", 200),
    (CHAT_MODEL, "chat-stream", 200),
    (CHAT_MODEL, "chat-stream-tool-call", 200),
    (CHAT_MODEL, "chat-cached-prompt", 200),
    (EMBEDDINGS_MODEL, "embeddings-basic", 200),
    (CHAT_MODEL, "error-401", 401),
    (CHAT_MODEL, "error-400", 400),
]
HAND_WRITTEN = [
    (CHAT_MODEL, "error-429", 429),
    (CHAT_MODEL, "error-503", 503),
]


def test_the_corpus_passes_the_checker() -> None:
    checked, findings = check.check_directory(CORPUS)

    assert findings == []
    assert checked == len(RECORDED) + len(HAND_WRITTEN)


@pytest.mark.parametrize(("model", "case", "status"), RECORDED)
def test_each_recorded_case_is_in_the_corpus(model: str, case: str, status: int) -> None:
    path = newest_recording(CORPUS, PROVIDER, model, case)

    assert path is not None
    recording = load_recording(path)
    assert recording.response.status == status
    assert recording.meta.synthetic_fault is False


@pytest.mark.parametrize(("model", "case", "status"), HAND_WRITTEN)
def test_each_synthetic_fault_is_in_the_corpus(model: str, case: str, status: int) -> None:
    path = newest_recording(CORPUS, PROVIDER, model, case)

    assert path is not None
    recording = load_recording(path)
    assert recording.response.status == status
    assert recording.meta.synthetic_fault is True
    assert recording.meta.prompt_id == "chat-basic"


def test_the_rate_limit_fault_says_when_to_retry() -> None:
    path = newest_recording(CORPUS, PROVIDER, CHAT_MODEL, "error-429")
    assert path is not None

    assert load_recording(path).response.headers["retry-after"] == "2"


def test_the_cached_prompt_recording_reports_cache_reads() -> None:
    path = newest_recording(CORPUS, PROVIDER, CHAT_MODEL, "chat-cached-prompt")
    assert path is not None
    body = load_recording(path).response.body
    assert isinstance(body, Mapping)
    usage = body["usage"]
    assert isinstance(usage, Mapping)
    details = usage["prompt_tokens_details"]
    assert isinstance(details, Mapping)

    cached = details["cached_tokens"]

    assert isinstance(cached, int)
    assert cached > 0


def test_the_model_list_is_not_part_of_the_corpus() -> None:
    assert newest_recording(CORPUS, PROVIDER, CHAT_MODEL, "models-list") is None
    assert not list(CORPUS.rglob("models-list.*"))
