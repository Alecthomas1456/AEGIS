"""AudioListener persistence, name linking and retention — the async plumbing.

Transcription itself needs faster-whisper (optional); everything here is the
surrounding logic and runs regardless.
"""
from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pytest

from backend.intel.audio import (
    NAME_LINK_THRESHOLD,
    AudioListener,
    Utterance,
    capability,
    extract_names,
)
from backend.intel.store import IntelStore
from backend.persons.repository import PersonRepository

NOW = time.time()


@pytest.fixture
async def repo(tmp_path):
    r = await PersonRepository.create(tmp_path / "audio.db")
    yield r
    await r.close()


@pytest.fixture
async def store(repo):
    return IntelStore.from_repository(repo)


@pytest.fixture
async def listener(store, repo, tmp_path):
    return AudioListener(store, repo=repo, audio_dir=tmp_path / "audio")


# =================== capability ===================


def test_capability_is_shaped_correctly():
    cap = capability()
    assert set(cap) == {"available", "reason", "hint"}
    if not cap["available"]:
        assert cap["reason"] and cap["hint"]
        # It must name the actual missing package, not a vague message.
        assert "faster-whisper" in cap["hint"] or "sounddevice" in cap["hint"]


def test_start_refuses_without_a_backend(listener, monkeypatch):
    monkeypatch.setattr(
        "backend.intel.audio.capability",
        lambda: {"available": False, "reason": "no whisper", "hint": "pip install x"},
    )
    status = listener.start()
    assert status["running"] is False
    assert status["available"] is False
    assert status["hint"] == "pip install x"


def test_transcribe_returns_nothing_without_a_model(listener):
    """The critical honesty property: no model means no text, never a guess."""
    text, conf = listener._transcribe(np.zeros(16000, np.float32))
    if listener._get_model() is None:
        assert text == ""
        assert conf is None


# =================== persistence ===================


async def test_persist_writes_transcript_and_name_evidence(listener, store):
    await listener._persist(
        text="Hello, my name is Alec.", confidence=0.8, ts=NOW,
        duration_s=1.5, audio_path=None,
    )
    rows = await store.recent_transcripts()
    assert len(rows) == 1
    assert rows[0]["text"] == "Hello, my name is Alec."
    assert rows[0]["source"] == "mic"
    evidence = await store.recent_name_evidence()
    assert len(evidence) == 1
    assert evidence[0]["name"] == "Alec"
    assert evidence[0]["source"] == "speech"
    assert evidence[0]["transcript_id"] == rows[0]["id"]


async def test_persist_without_a_name_writes_no_evidence(listener, store):
    await listener._persist(
        text="the dog is barking", confidence=0.8, ts=NOW,
        duration_s=1.0, audio_path=None,
    )
    assert len(await store.recent_transcripts()) == 1
    assert await store.recent_name_evidence() == []


async def test_on_transcript_hook_receives_the_payload(store, repo, tmp_path):
    seen: list[dict] = []

    async def hook(payload):
        seen.append(payload)

    listener = AudioListener(
        store, repo=repo, on_transcript=hook, audio_dir=tmp_path / "a"
    )
    await listener._persist(
        text="My name is Sarah.", confidence=0.9, ts=NOW,
        duration_s=2.0, audio_path=None,
    )
    assert len(seen) == 1
    assert seen[0]["text"] == "My name is Sarah."
    assert seen[0]["names"][0]["name"] == "Sarah"
    assert seen[0]["id"] > 0


async def test_a_broken_hook_does_not_lose_the_transcript(store, repo, tmp_path):
    async def hook(_payload):
        raise RuntimeError("websocket gone")

    listener = AudioListener(
        store, repo=repo, on_transcript=hook, audio_dir=tmp_path / "a"
    )
    await listener._persist(
        text="hello", confidence=0.9, ts=NOW, duration_s=1.0, audio_path=None
    )
    assert len(await store.recent_transcripts()) == 1, "the row must still be written"
    assert any("hook" in e for e in listener.status.errors), "and the failure surfaced"


# =================== name linking ===================


async def test_single_unknown_person_yields_a_suggestion(listener, repo, store):
    pid = await repo.create_unknown(np.zeros(512, np.float32))
    names = extract_names("Hi, my name is Marcus.")
    got = await listener.link_names_to_people(NOW, names, [pid])
    assert len(got) == 1
    assert got[0]["person_id"] == pid
    assert got[0]["name"] == "Marcus"
    assert got[0]["applied"] is False, "suggestions are never auto-applied"
    assert "unknown person was on camera" in got[0]["reason"]
    # The person themselves must be untouched.
    assert (await repo.get(pid)).name.startswith("UNKNOWN_")


async def test_evidence_is_recorded_even_without_a_suggestion(listener, repo, store):
    a = await repo.create_unknown(np.zeros(512, np.float32))
    b = await repo.create_unknown(np.zeros(512, np.float32))
    names = extract_names("My name is Marcus.")
    got = await listener.link_names_to_people(NOW, names, [a, b])
    assert got == [], "two unknowns present — we cannot say which one spoke"
    assert len(await store.recent_name_evidence()) == 1, "evidence is still kept"


async def test_no_suggestion_below_the_confidence_threshold(listener, repo):
    pid = await repo.create_unknown(np.zeros(512, np.float32))
    weak = extract_names("Hey, it's Tom.")
    assert weak[0]["confidence"] < NAME_LINK_THRESHOLD
    assert await listener.link_names_to_people(NOW, weak, [pid]) == []


async def test_known_people_are_not_renamed(listener, repo):
    pid = await repo.upsert_known("Alec", np.zeros(512, np.float32))
    names = extract_names("My name is Marcus.")
    assert await listener.link_names_to_people(NOW, names, [pid]) == []


async def test_no_present_people_means_no_suggestion(listener):
    names = extract_names("My name is Marcus.")
    assert await listener.link_names_to_people(NOW, names, []) == []


async def test_without_a_repository_we_decline_to_classify(store, tmp_path):
    """No repo means we cannot tell known from unknown — so we suggest nothing."""
    listener = AudioListener(store, repo=None, audio_dir=tmp_path / "a")
    names = extract_names("My name is Marcus.")
    assert await listener.link_names_to_people(NOW, names, ["p1"]) == []


# =================== retention ===================


async def test_prune_is_off_by_default(listener):
    got = await listener.prune_audio(retention_days=0)
    assert got["enabled"] is False
    assert got["deleted_files"] == 0


async def test_prune_removes_old_rows_and_files(listener, store, tmp_path):
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    old_file = audio_dir / "utt_1_1000.wav"
    old_file.write_bytes(b"RIFF")
    await store.add_transcript(
        text="old", ts=NOW - 10 * 86400, audio_path=str(old_file)
    )
    await store.add_transcript(text="new", ts=NOW)

    got = await listener.prune_audio(retention_days=5)
    assert got["enabled"] is True
    assert got["pruned_rows"] == 1
    assert got["deleted_files"] == 1
    assert not old_file.exists()
    remaining = await store.recent_transcripts()
    assert [r["text"] for r in remaining] == ["new"]


async def test_prune_tolerates_an_already_deleted_file(listener, store):
    await store.add_transcript(
        text="old", ts=NOW - 10 * 86400, audio_path="/nonexistent/gone.wav"
    )
    got = await listener.prune_audio(retention_days=5)
    assert got["pruned_rows"] == 1
    assert got["deleted_files"] == 0


async def test_prune_sweeps_orphaned_wavs(listener, tmp_path):
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    orphan = audio_dir / "utt_2_500.wav"
    orphan.write_bytes(b"RIFF")
    import os

    old = time.time() - 20 * 86400
    os.utime(orphan, (old, old))
    got = await listener.prune_audio(retention_days=5)
    assert got["deleted_files"] == 1
    assert not orphan.exists()


# =================== wav writing ===================


def test_wav_is_written_as_16_bit_mono(listener, tmp_path):
    import wave

    samples = (np.sin(np.linspace(0, 40, 16000)) * 0.5).astype(np.float32)
    path = listener._write_wav(
        Utterance(samples=samples, start_ts=NOW, duration_s=1.0, peak_rms=0.5)
    )
    assert path is not None
    with wave.open(path, "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.getnframes() == 16000


def test_config_reads_the_runtime_settings(listener):
    """Model size and retention come from RuntimeConfig when it defines them,
    and fall back to documented defaults when it does not."""
    from backend.runtime import get_runtime

    rt = get_runtime()
    assert listener.model_size() == getattr(rt, "audio_model", None) or "base.en"
    assert listener.audio_retention_days() == float(
        getattr(rt, "audio_retention_days", 0) or 0
    )
    assert isinstance(listener.audio_dir(), Path)


def test_config_defaults_when_runtime_lacks_the_fields(store, repo, tmp_path, monkeypatch):
    class _Bare:
        pass

    listener = AudioListener(store, repo=repo, audio_dir=tmp_path / "a")
    monkeypatch.setattr(listener, "_runtime", lambda: _Bare())
    assert listener.model_size() == "base.en"
    assert listener.audio_retention_days() == 0.0


def test_explicit_model_size_wins_over_runtime(store, repo, tmp_path):
    listener = AudioListener(
        store, repo=repo, model_size="small.en", audio_dir=tmp_path / "a"
    )
    assert listener.model_size() == "small.en"
