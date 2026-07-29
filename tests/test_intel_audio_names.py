"""Name extraction from transcripts — pure string logic, tested exhaustively.

This is the one part of the audio pipeline that runs without faster-whisper,
and it is the part that can do damage: a bad extraction ends up as a rename
suggestion against a real person. The negative cases matter more than the
positive ones.
"""
from __future__ import annotations

import pytest

from backend.intel.audio import (
    NAME_LINK_THRESHOLD,
    EnergyVad,
    extract_names,
    is_plausible_name,
)


def _names(text: str) -> list[str]:
    return [c["name"] for c in extract_names(text)]


# --- positives -------------------------------------------------------------

POSITIVE: list[tuple[str, str, str]] = [
    # (utterance, expected name, expected pattern)
    ("Hi, my name is Alec.", "Alec", "my_name_is"),
    ("My name's Priya", "Priya", "my_name_is"),
    ("my name is oliver", "Oliver", "my_name_is"),
    ("My name was Katherine before I married.", "Katherine", "my_name_is"),
    ("My name is Mary Jane.", "Mary Jane", "my_name_is"),
    ("My name is Jean-Luc", "Jean-Luc", "my_name_is"),
    ("Call me Dave.", "Dave", "call_me"),
    ("You can call me Nikki.", "Nikki", "call_me"),
    ("call me o'brien", "O'Brien", "call_me"),
    ("I am Elena.", "Elena", "i_am"),
    ("Hello, I am Amara.", "Amara", "i_am"),
    ("I am Ahmed and I'm here to read the meter.", "Ahmed", "i_am"),
    ("I'm Marcus, I live next door.", "Marcus", "im"),
    ("This is Sarah from the letting agency.", "Sarah", "this_is"),
    ("this is Katya", "Katya", "this_is"),
    ("Hey, it's Tom.", "Tom", "its"),
    ("It's Rebecca, from upstairs.", "Rebecca", "its"),
    ("Jordan here, just dropping off a parcel.", "Jordan", "x_here"),
]


@pytest.mark.parametrize("text,expected,pattern", POSITIVE)
def test_extracts_self_declared_names(text: str, expected: str, pattern: str) -> None:
    got = extract_names(text)
    assert got, f"no name extracted from {text!r}"
    assert got[0]["name"] == expected
    assert got[0]["pattern"] == pattern
    assert 0.0 < got[0]["confidence"] <= 0.95


@pytest.mark.parametrize("text,expected,_pattern", POSITIVE)
def test_span_points_at_the_name(text: str, expected: str, _pattern: str) -> None:
    got = extract_names(text)[0]
    start, end = got["span"]
    # The span indexes the *normalised* text (typographic apostrophes folded),
    # which for these inputs is identical to the original.
    assert text.replace("’", "'")[start:end].lower() == expected.lower()


# --- negatives -------------------------------------------------------------

NEGATIVE: list[str] = [
    "I'm home.",
    "I'm fine, thanks.",
    "I'm sorry about that.",
    "I'm not sure.",
    "I'm going to the shop.",
    "I am tired.",
    "I am exhausted honestly",
    "It's cold out here.",
    "It's me.",
    "It's the delivery guy",
    "This is ridiculous.",
    "This is the police.",
    "Call me later.",
    "My name is 12345",
    "I'm K",
    "",
    "   ",
    "The dog is barking again.",
]


@pytest.mark.parametrize("text", NEGATIVE)
def test_rejects_non_names(text: str) -> None:
    assert extract_names(text) == [], f"false positive on {text!r}"


# --- validation rules ------------------------------------------------------


@pytest.mark.parametrize(
    "candidate,ok",
    [
        ("Alec", True),
        ("Mary Jane", True),
        ("Jean-Luc", True),
        ("O'Brien", True),
        ("K", False),                 # single character
        ("A" * 21, False),            # too long
        ("Alec3", False),             # digits
        ("home", False),              # stopword
        ("Alec Home", False),         # stopword in the second token
        ("One Two Three", False),     # more than two tokens
    ],
)
def test_name_validation(candidate: str, ok: bool) -> None:
    assert is_plausible_name(candidate) is ok


def test_strong_patterns_beat_weak_ones_for_the_same_name() -> None:
    got = extract_names("I'm Marcus. My name is Marcus.")
    assert len(got) == 1, "the same name must be deduplicated"
    assert got[0]["pattern"] == "my_name_is"


def test_lowercase_only_helps_explicit_declarations() -> None:
    # "my name is" is unambiguous, so casing is not required...
    assert _names("my name is oliver") == ["Oliver"]
    # ...but a weak cue on lowercase text is not trusted.
    assert _names("this is oliver") == []


def test_typographic_apostrophes_are_handled() -> None:
    assert _names("My name’s Priya") == ["Priya"]
    assert _names("I’m Marcus.") == ["Marcus"]


def test_multiple_distinct_names_are_all_returned() -> None:
    got = extract_names("My name is Alec. This is Sarah.")
    assert {c["name"] for c in got} == {"Alec", "Sarah"}
    # Sorted by descending confidence.
    assert got[0]["confidence"] >= got[1]["confidence"]


def test_link_threshold_is_above_the_weakest_patterns() -> None:
    """A bare "it's Tom" must not on its own clear the rename bar."""
    weak = extract_names("Hey, it's Tom.")[0]
    assert weak["confidence"] < NAME_LINK_THRESHOLD
    strong = extract_names("My name is Alec.")[0]
    assert strong["confidence"] >= NAME_LINK_THRESHOLD


# --- VAD -------------------------------------------------------------------


def _frames(vad: EnergyVad, amplitude: float, seconds: float, sr: int = 16000):
    import numpy as np

    n = int(seconds * sr / 320)
    rng = np.random.default_rng(0)
    out = []
    for _ in range(n):
        out.append(rng.normal(0.0, amplitude, 320).astype("float32"))
    return out


def test_vad_cuts_an_utterance_after_trailing_silence() -> None:
    vad = EnergyVad()
    got = None
    ts = 0.0
    for frame in _frames(vad, 1e-4, 1.0):        # quiet: settle the noise floor
        ts += 0.02
        assert vad.push(frame, ts) is None
    for frame in _frames(vad, 0.05, 1.5):        # speech
        ts += 0.02
        got = vad.push(frame, ts) or got
    assert got is None, "must not cut while speech is still going"
    for frame in _frames(vad, 1e-4, 1.2):        # trailing silence
        ts += 0.02
        got = vad.push(frame, ts) or got
    assert got is not None, "silence should have closed the utterance"
    assert got.duration_s >= 1.5
    assert got.samples.size > 0


def test_vad_ignores_a_short_click() -> None:
    vad = EnergyVad()
    ts = 0.0
    for frame in _frames(vad, 1e-4, 1.0):
        ts += 0.02
        vad.push(frame, ts)
    got = None
    for frame in _frames(vad, 0.05, 0.2):        # 200 ms burst
        ts += 0.02
        got = vad.push(frame, ts) or got
    for frame in _frames(vad, 1e-4, 1.2):
        ts += 0.02
        got = vad.push(frame, ts) or got
    assert got is None, "a 200 ms burst is below the 0.6 s minimum"


def test_vad_never_exceeds_the_maximum_utterance() -> None:
    vad = EnergyVad(max_utterance_s=1.0)
    ts = 0.0
    for frame in _frames(vad, 1e-4, 0.5):
        ts += 0.02
        vad.push(frame, ts)
    got = None
    for frame in _frames(vad, 0.05, 3.0):
        ts += 0.02
        got = vad.push(frame, ts) or got
        if got:
            break
    assert got is not None
    assert got.duration_s <= 1.1
