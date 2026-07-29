"""Local microphone capture → VAD → transcription → name learning.

Threading model
---------------
* ``sounddevice`` delivers audio on its own PortAudio callback thread. That
  callback does nothing but copy bytes into a queue — no allocation-heavy work,
  no locks held across it.
* A dedicated worker thread drains the queue, runs the energy VAD, cuts
  utterances and calls faster-whisper. Transcription takes seconds; it must
  never touch the event loop (spec §1 — this system froze the user's Mac once).
* DB writes and the ``on_transcript`` hook are marshalled back onto the asyncio
  loop with ``run_coroutine_threadsafe``.

Honesty
-------
If ``faster-whisper`` is not importable there is **no transcription** — no
placeholder text, no "[inaudible]" rows. ``AudioListener.available()`` reports
``available: False`` with the install hint and ``start()`` refuses to run.

Name extraction (:func:`extract_names`) is pure string logic with no
dependencies and is unit-tested in ``tests/test_intel_audio_names.py``.
"""
from __future__ import annotations

import asyncio
import logging
import queue
import re
import threading
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Sequence

import numpy as np

log = logging.getLogger("aegis.intel.audio")

SAMPLE_RATE = 16_000
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000

# --- VAD tuning -------------------------------------------------------------
MIN_UTTERANCE_S = 0.6      # shorter than this is a door click, not speech
MAX_UTTERANCE_S = 30.0     # hard cut so one long noise can't grow unbounded
TRAILING_SILENCE_S = 0.8   # silence that ends an utterance
PRE_ROLL_S = 0.3           # keep this much audio from before the trigger
OPEN_RATIO = 3.0           # rms must exceed noise_floor * this to open
CLOSE_RATIO = 1.6          # ... and drop below noise_floor * this to close
ABS_FLOOR = 2.0e-3         # absolute rms gate so a silent room never triggers


# ===========================================================================
# Name extraction — pure string logic
# ===========================================================================

# Words that follow "I'm ..." / "this is ..." constantly and are never names.
# A false rename is far more damaging than a missed one, so this list is
# aggressive: anything ambiguous stays out of the name space.
NAME_STOPWORDS: frozenset[str] = frozenset(
    """
    a an the and but or so if then than that this these those there here
    i me my mine myself you your yours he him his she her hers it its we us
    our ours they them their theirs who whom whose what which when where why how
    am is are was were be been being do does did done have has had
    home back late early sorry fine good great fun okay ok well bad sick tired
    hungry thirsty cold hot busy ready done free sure right wrong lost new old
    happy sad glad afraid scared angry upset excited nervous fed bored
    not no yes just only still also very really too much more most less
    going coming leaving trying working looking waiting talking calling telling
    thinking wondering hoping sorry kidding joking serious about around
    with without from for to at on off in out up down over under near next
    police delivery mail postman courier amazon security maintenance
    someone somebody anyone anybody everyone everybody nobody noone
    mum mom dad mother father son daughter brother sister wife husband
    friend neighbour neighbor boss doctor nurse driver guy man woman person
    later tomorrow today tonight yesterday now soon again already
    all any both each few many some such own same
    yeah yep nope nah hey hi hello bye thanks thank please sir madam
    one two three four five six seven eight nine ten
    """.split()
)

_NAME_TOKEN = r"[A-Za-z][A-Za-z'\-]{1,19}"
# A second token is only taken when capitalised, so "my name is mary and ..."
# does not become "Mary And". The `(?-i:...)` scope matters: these patterns are
# compiled with re.I for the literal cue words, and without the scoped
# override the [A-Z] would happily match lowercase and swallow the next word.
_NAME_CAPTURE = rf"(?P<name>{_NAME_TOKEN}(?:\s+(?-i:[A-Z])[A-Za-z'\-]{{1,19}})?)"


@dataclass(frozen=True)
class _Pattern:
    key: str
    regex: re.Pattern[str]
    confidence: float
    #: Only an explicit self-declaration ("my name is", "call me") is trusted
    #: on lowercase text. For everything else the candidate must be
    #: capitalised — Whisper capitalises names, and without that gate
    #: "This is ridiculous" becomes a person called Ridiculous.
    require_capitalised: bool


_PATTERNS: tuple[_Pattern, ...] = (
    _Pattern(
        "my_name_is",
        re.compile(rf"\bmy name(?:'s|\s+is|\s+was)\s+{_NAME_CAPTURE}", re.I),
        0.90, False,
    ),
    _Pattern(
        "call_me",
        re.compile(rf"\b(?:you\s+can\s+)?call me\s+{_NAME_CAPTURE}", re.I),
        0.75, False,
    ),
    _Pattern(
        "i_am",
        re.compile(rf"\bi\s+am\s+{_NAME_CAPTURE}", re.I),
        0.65, True,
    ),
    _Pattern(
        "im",
        re.compile(rf"\bi'm\s+{_NAME_CAPTURE}", re.I),
        0.60, True,
    ),
    _Pattern(
        "this_is",
        re.compile(rf"\bthis is\s+{_NAME_CAPTURE}", re.I),
        0.55, True,
    ),
    _Pattern(
        "its",
        re.compile(rf"\bit'?s\s+{_NAME_CAPTURE}", re.I),
        0.45, True,
    ),
    _Pattern(
        "x_here",
        re.compile(rf"(?:^|[.!?]\s+){_NAME_CAPTURE}\s*,?\s+here\b"),
        0.50, True,
    ),
)


def _normalise_text(text: str) -> str:
    """Fold the typographic apostrophes Whisper emits onto ASCII."""
    return text.replace("’", "'").replace("‘", "'").replace("ʼ", "'")


def is_plausible_name(candidate: str) -> bool:
    """Token-level validation: 1-2 alphabetic tokens, 2-20 chars, no digits,
    no stopwords. Deliberately strict."""
    tokens = candidate.split()
    if not 1 <= len(tokens) <= 2:
        return False
    for tok in tokens:
        stripped = tok.strip("'-")
        if not 2 <= len(stripped) <= 20:
            return False
        if any(ch.isdigit() for ch in tok):
            return False
        if not all(ch.isalpha() or ch in "'-" for ch in tok):
            return False
        if stripped.lower() in NAME_STOPWORDS:
            return False
    return True


def _title_case(name: str) -> str:
    """Title-case a name without destroying internal capitals in hyphenated or
    apostrophe names (``jean-luc`` → ``Jean-Luc``, ``o'brien`` → ``O'Brien``)."""
    out_words = []
    for word in name.split():
        parts = re.split(r"(['\-])", word.lower())
        out_words.append(
            "".join(p.capitalize() if p not in "'-" else p for p in parts)
        )
    return " ".join(out_words)


def extract_names(text: str) -> list[dict]:
    """Pull self-identification name candidates out of a transcript line.

    Returns ``[{name, confidence, pattern, span}]`` sorted by descending
    confidence, deduplicated by name (highest-confidence pattern wins).

    Pure function, no I/O — call it from anywhere.
    """
    if not text or not text.strip():
        return []
    norm = _normalise_text(text)
    best: dict[str, dict] = {}
    for pat in _PATTERNS:
        for m in pat.regex.finditer(norm):
            raw = m.group("name").strip().rstrip(",.;:!?")
            if not raw or not is_plausible_name(raw):
                continue
            capitalised = raw[0].isupper()
            if pat.require_capitalised and not capitalised:
                continue
            conf = pat.confidence
            if capitalised:
                conf += 0.10
            if len(raw.split()) == 2:
                conf += 0.05
            conf = round(min(0.95, conf), 3)
            name = _title_case(raw)
            span = (m.start("name"), m.start("name") + len(raw))
            prev = best.get(name.lower())
            if prev is None or conf > prev["confidence"]:
                best[name.lower()] = {
                    "name": name,
                    "confidence": conf,
                    "pattern": pat.key,
                    "span": span,
                }
    return sorted(best.values(), key=lambda d: (-d["confidence"], d["name"]))


# ===========================================================================
# Energy VAD
# ===========================================================================


@dataclass
class Utterance:
    samples: np.ndarray
    start_ts: float
    duration_s: float
    peak_rms: float


class EnergyVad:
    """Frame-wise energy VAD with hysteresis and an adaptive noise floor.

    Pure DSP over float32 frames in [-1, 1]; no I/O, fully unit-testable.
    Push 20 ms frames with :meth:`push`; it returns an :class:`Utterance` on
    the frame that closes one, otherwise ``None``.
    """

    def __init__(
        self,
        *,
        sample_rate: int = SAMPLE_RATE,
        min_utterance_s: float = MIN_UTTERANCE_S,
        max_utterance_s: float = MAX_UTTERANCE_S,
        trailing_silence_s: float = TRAILING_SILENCE_S,
        open_ratio: float = OPEN_RATIO,
        close_ratio: float = CLOSE_RATIO,
        abs_floor: float = ABS_FLOOR,
    ) -> None:
        self.sr = sample_rate
        self.min_s = min_utterance_s
        self.max_s = max_utterance_s
        self.trail_s = trailing_silence_s
        self.open_ratio = open_ratio
        self.close_ratio = close_ratio
        self.abs_floor = abs_floor
        self._floor = abs_floor
        self._speaking = False
        self._buf: list[np.ndarray] = []
        self._pre: list[np.ndarray] = []
        self._silence_s = 0.0
        self._voiced_s = 0.0
        self._peak = 0.0
        self._start_ts = 0.0

    @property
    def noise_floor(self) -> float:
        return self._floor

    @property
    def speaking(self) -> bool:
        return self._speaking

    def push(self, frame: np.ndarray, ts: float | None = None) -> Utterance | None:
        now = time.time() if ts is None else ts
        frame = np.asarray(frame, dtype=np.float32).reshape(-1)
        if frame.size == 0:
            return None
        dur = frame.size / float(self.sr)
        rms = float(np.sqrt(np.mean(np.square(frame))) + 1e-12)

        if not self._speaking:
            # Track the noise floor only while nobody is talking, so a long
            # utterance can't drag the floor up and mute itself.
            self._floor = max(self.abs_floor, 0.97 * self._floor + 0.03 * rms)
            self._pre.append(frame)
            max_pre = int(PRE_ROLL_S / dur) + 1
            if len(self._pre) > max_pre:
                self._pre = self._pre[-max_pre:]
            if rms > max(self.abs_floor, self._floor * self.open_ratio):
                self._speaking = True
                self._buf = list(self._pre)
                self._pre = []
                self._silence_s = 0.0
                self._voiced_s = dur
                self._peak = rms
                self._start_ts = now - PRE_ROLL_S
            return None

        self._buf.append(frame)
        self._peak = max(self._peak, rms)
        if rms < self._floor * self.close_ratio:
            self._silence_s += dur
        else:
            self._silence_s = 0.0
            self._voiced_s += dur

        total_s = sum(f.size for f in self._buf) / float(self.sr)
        if self._silence_s >= self.trail_s:
            return self._close(now, total_s, "silence")
        if total_s >= self.max_s:
            return self._close(now, total_s, "max_length")
        return None

    def flush(self, ts: float | None = None) -> Utterance | None:
        """Close any in-flight utterance (e.g. on shutdown)."""
        if not self._speaking:
            return None
        total_s = sum(f.size for f in self._buf) / float(self.sr)
        return self._close(time.time() if ts is None else ts, total_s, "flush")

    def _close(self, now: float, total_s: float, reason: str) -> Utterance | None:
        samples = np.concatenate(self._buf) if self._buf else np.zeros(0, np.float32)
        voiced = self._voiced_s
        peak = self._peak
        start = self._start_ts
        self._speaking = False
        self._buf = []
        self._pre = []
        self._silence_s = 0.0
        self._voiced_s = 0.0
        self._peak = 0.0
        # Only a silence-triggered close has trailing silence to discount; a
        # max-length or shutdown cut is all speech, and subtracting the tail
        # there would throw away a full-length utterance.
        speech_s = total_s - self.trail_s if reason == "silence" else total_s
        if speech_s < self.min_s or voiced < self.min_s:
            return None
        return Utterance(
            samples=samples, start_ts=start, duration_s=total_s, peak_rms=peak
        )


# ===========================================================================
# Listener
# ===========================================================================


@dataclass
class NameSuggestion:
    """A *suggestion*, never an applied rename."""

    person_id: str
    name: str
    confidence: float
    transcript_id: int | None
    ts: float
    reason: str

    def to_dict(self) -> dict:
        return {
            "person_id": self.person_id,
            "name": self.name,
            "confidence": round(self.confidence, 3),
            "transcript_id": self.transcript_id,
            "ts": self.ts,
            "reason": self.reason,
            "applied": False,
        }


@dataclass
class AudioStatus:
    running: bool = False
    available: bool = False
    reason: str | None = None
    hint: str | None = None
    model: str | None = None
    device: str | None = None
    utterances: int = 0
    transcribed: int = 0
    last_ts: float | None = None
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "running": self.running, "available": self.available,
            "reason": self.reason, "hint": self.hint, "model": self.model,
            "device": self.device, "utterances": self.utterances,
            "transcribed": self.transcribed, "last_ts": self.last_ts,
            "errors": self.errors[-5:],
        }


WHISPER_HINT = "pip install faster-whisper"
SOUNDDEVICE_HINT = "pip install sounddevice (and grant microphone access in System Settings)"

#: Rename suggestions below this confidence are recorded as evidence but never
#: surfaced as a suggestion.
NAME_LINK_THRESHOLD = 0.70
#: Presence window either side of the utterance, in seconds.
NAME_LINK_WINDOW_S = 20.0


def capability() -> dict:
    """``{available, reason, hint}`` for the audio subsystem."""
    missing: list[str] = []
    hints: list[str] = []
    try:
        import sounddevice  # noqa: F401
    except Exception as exc:  # noqa: BLE001 - PortAudio raises OSError too
        missing.append(f"sounddevice unusable ({exc})")
        hints.append(SOUNDDEVICE_HINT)
    try:
        import faster_whisper  # noqa: F401
    except ImportError as exc:
        missing.append(f"faster-whisper not installed ({exc})")
        hints.append(WHISPER_HINT)
    if missing:
        return {
            "available": False,
            "reason": "; ".join(missing),
            "hint": " ; ".join(hints),
        }
    return {"available": True, "reason": None, "hint": None}


class AudioListener:
    """Continuous mic capture, VAD segmentation and local transcription."""

    def __init__(
        self,
        store,
        *,
        repo: Any | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        on_transcript: Callable[[dict], Awaitable[None]] | None = None,
        model_size: str | None = None,
        audio_dir: Path | str | None = None,
        keep_audio: bool = False,
        device: int | str | None = None,
    ) -> None:
        self.store = store
        self.repo = repo
        self._loop = loop
        self.on_transcript = on_transcript
        self._model_size = model_size
        self._device = device
        self._keep_audio = keep_audio
        self._audio_dir = Path(audio_dir) if audio_dir else None
        self._queue: "queue.Queue[np.ndarray | None]" = queue.Queue(maxsize=400)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._stream: Any = None
        self._model: Any = None
        self.status = AudioStatus()

    # -- config ---------------------------------------------------------

    def _runtime(self) -> Any:
        try:
            from ..runtime import get_runtime

            return get_runtime()
        except Exception as exc:  # noqa: BLE001 - config is optional here
            log.debug("runtime config unavailable (%s)", exc)
            return None

    def model_size(self) -> str:
        if self._model_size:
            return self._model_size
        rt = self._runtime()
        return str(getattr(rt, "audio_model", None) or "base.en")

    def audio_retention_days(self) -> float:
        rt = self._runtime()
        return float(getattr(rt, "audio_retention_days", 0) or 0)

    def audio_dir(self) -> Path:
        if self._audio_dir is not None:
            return self._audio_dir
        from ..config import get_settings

        return get_settings().abs_path("data/audio")

    @staticmethod
    def available() -> dict:
        return capability()

    # -- lifecycle ------------------------------------------------------

    def start(self) -> dict:
        """Open the mic and start the worker thread. Returns the status dict.

        Safe to call from the event loop: it only *starts* threads, it never
        blocks on audio.
        """
        cap = capability()
        self.status.available = bool(cap["available"])
        self.status.reason = cap["reason"]
        self.status.hint = cap["hint"]
        if not cap["available"]:
            log.info("audio listener not started — %s", cap["reason"])
            return self.status.to_dict()
        if self._thread is not None and self._thread.is_alive():
            return self.status.to_dict()
        if self._loop is None:
            try:
                self._loop = asyncio.get_running_loop()
            except RuntimeError:
                log.warning(
                    "AudioListener.start() called with no running loop and no "
                    "loop= argument — transcripts will not be persisted"
                )

        import sounddevice as sd

        self._stop.clear()

        def _callback(indata, _frames, _time_info, status) -> None:  # PortAudio thread
            if status:
                log.debug("sounddevice status: %s", status)
            try:
                self._queue.put_nowait(indata[:, 0].copy())
            except queue.Full:
                # Dropping is correct here: blocking the PortAudio callback
                # glitches the whole audio system.
                log.warning("audio queue full — dropped %d samples", len(indata))

        try:
            self._stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="float32",
                blocksize=FRAME_SAMPLES,
                device=self._device,
                callback=_callback,
            )
            self._stream.start()
        except Exception as exc:  # noqa: BLE001 - surfaced in status
            self.status.available = False
            self.status.reason = f"could not open microphone: {exc}"
            self.status.hint = SOUNDDEVICE_HINT
            self.status.errors.append(str(exc))
            log.warning("audio listener failed to open the mic: %s", exc)
            self._stream = None
            return self.status.to_dict()

        self.status.device = str(self._device) if self._device is not None else "default"
        self.status.model = self.model_size()
        self._thread = threading.Thread(
            target=self._worker, name="aegis-audio", daemon=True
        )
        self._thread.start()
        self.status.running = True
        log.info("audio listener running (%s, %d Hz)", self.status.model, SAMPLE_RATE)
        return self.status.to_dict()

    def stop(self) -> None:
        self._stop.set()
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception as exc:  # noqa: BLE001
                log.warning("audio stream close failed: %s", exc)
            self._stream = None
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            # Nothing is hidden here: the sentinel is only a fast-path wakeup.
            # The worker re-checks self._stop every 0.5 s, so a full queue just
            # means shutdown takes one poll interval longer.
            log.debug("audio queue full at shutdown — worker will exit on poll")
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
        self.status.running = False

    # -- worker ---------------------------------------------------------

    def _worker(self) -> None:
        vad = EnergyVad()
        while not self._stop.is_set():
            try:
                frame = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if frame is None:
                break
            try:
                utt = vad.push(frame)
            except Exception as exc:  # noqa: BLE001 - never kill the thread
                log.warning("VAD failed on a frame: %s", exc)
                self.status.errors.append(f"vad: {exc}")
                continue
            if utt is not None:
                self.status.utterances += 1
                self._handle_utterance(utt)
        trailing = vad.flush()
        if trailing is not None:
            self.status.utterances += 1
            self._handle_utterance(trailing)

    def _handle_utterance(self, utt: Utterance) -> None:
        text, conf = self._transcribe(utt.samples)
        if not text:
            return
        audio_path: str | None = None
        if self._keep_audio or self.audio_retention_days() > 0:
            audio_path = self._write_wav(utt)
        self.status.transcribed += 1
        self.status.last_ts = utt.start_ts
        self._submit(
            self._persist(
                text=text,
                confidence=conf,
                ts=utt.start_ts,
                duration_s=utt.duration_s,
                audio_path=audio_path,
            )
        )

    def _transcribe(self, samples: np.ndarray) -> tuple[str, float | None]:
        model = self._get_model()
        if model is None:
            return "", None
        try:
            segments, _info = model.transcribe(
                samples.astype(np.float32),
                language="en" if self.model_size().endswith(".en") else None,
                vad_filter=False,
                beam_size=1,
            )
            parts: list[str] = []
            logprobs: list[float] = []
            for seg in segments:
                parts.append(seg.text)
                lp = getattr(seg, "avg_logprob", None)
                if lp is not None:
                    logprobs.append(float(lp))
        except Exception as exc:  # noqa: BLE001 - surfaced in status
            log.warning("transcription failed: %s", exc)
            self.status.errors.append(f"transcribe: {exc}")
            return "", None
        text = " ".join(p.strip() for p in parts).strip()
        if not text:
            return "", None
        # avg_logprob is a log-probability; exp() maps it to a 0..1 confidence.
        conf = float(np.exp(np.mean(logprobs))) if logprobs else None
        return text, conf

    def _get_model(self):
        if self._model is not None:
            return self._model
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            self.status.available = False
            self.status.reason = f"faster-whisper not installed ({exc})"
            self.status.hint = WHISPER_HINT
            return None
        try:
            self._model = WhisperModel(
                self.model_size(), device="cpu", compute_type="int8"
            )
        except Exception as exc:  # noqa: BLE001 - surfaced in status
            self.status.available = False
            self.status.reason = f"could not load whisper model: {exc}"
            self.status.hint = WHISPER_HINT
            self.status.errors.append(str(exc))
            log.warning("whisper model load failed: %s", exc)
            return None
        return self._model

    def _write_wav(self, utt: Utterance) -> str | None:
        try:
            d = self.audio_dir()
            d.mkdir(parents=True, exist_ok=True)
            path = d / f"utt_{int(utt.start_ts)}_{int(utt.duration_s * 1000)}.wav"
            pcm = np.clip(utt.samples, -1.0, 1.0)
            pcm16 = (pcm * 32767.0).astype(np.int16)
            with wave.open(str(path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(pcm16.tobytes())
            return str(path)
        except Exception as exc:  # noqa: BLE001 - surfaced in status
            log.warning("could not write utterance wav: %s", exc)
            self.status.errors.append(f"wav: {exc}")
            return None

    def _submit(self, coro: Awaitable[Any]) -> None:
        """Hand a coroutine back to the event loop from the worker thread."""
        loop = self._loop
        if loop is None or loop.is_closed():
            log.warning("no event loop for audio persistence — transcript dropped")
            coro.close()  # type: ignore[union-attr]
            return
        fut = asyncio.run_coroutine_threadsafe(coro, loop)

        def _done(f) -> None:
            exc = f.exception()
            if exc is not None:
                log.warning("audio persistence task failed: %s", exc)
                self.status.errors.append(f"persist: {exc}")

        fut.add_done_callback(_done)

    # -- persistence + name learning (async, on the loop) ---------------

    async def _persist(
        self,
        *,
        text: str,
        confidence: float | None,
        ts: float,
        duration_s: float,
        audio_path: str | None,
    ) -> None:
        transcript_id = await self.store.add_transcript(
            text=text, ts=ts, source="mic", confidence=confidence,
            duration_s=duration_s, audio_path=audio_path,
        )
        payload = {
            "id": transcript_id, "ts": ts, "text": text,
            "confidence": confidence, "duration_s": duration_s,
            "source": "mic",
        }
        names = extract_names(text)
        if names:
            payload["names"] = names
            for cand in names:
                await self.store.add_name_evidence(
                    name=cand["name"], source="speech",
                    confidence=cand["confidence"], transcript_id=transcript_id,
                    note=f"pattern={cand['pattern']}", ts=ts,
                )
        if self.on_transcript is not None:
            try:
                await self.on_transcript(payload)
            except Exception as exc:  # noqa: BLE001 - a bad hook must not
                # take down transcription; the failure is logged and recorded.
                log.warning("on_transcript hook raised: %s", exc)
                self.status.errors.append(f"hook: {exc}")

    async def link_names_to_people(
        self,
        ts: float,
        names: Sequence[dict],
        present_person_ids: Iterable[str],
        *,
        transcript_id: int | None = None,
        threshold: float = NAME_LINK_THRESHOLD,
    ) -> list[dict]:
        """Attach name evidence to whoever was on camera, and *suggest* a rename.

        A suggestion is only produced when exactly one **unknown** person was
        present in the ±20 s window and the pattern confidence clears
        ``threshold``. Nothing is renamed here — the caller (or the user)
        decides. Returns the suggestion dicts.
        """
        present = [p for p in present_person_ids if p]
        unknown = await self._unknown_among(present)
        suggestions: list[dict] = []
        for cand in names:
            target = unknown[0] if len(unknown) == 1 else None
            await self.store.add_name_evidence(
                name=cand["name"],
                person_id=target,
                source="speech",
                confidence=cand["confidence"],
                transcript_id=transcript_id,
                note=(
                    f"pattern={cand['pattern']}; present={len(present)}; "
                    f"unknown_present={len(unknown)}; window=±{NAME_LINK_WINDOW_S:g}s"
                ),
                ts=ts,
            )
            if target is None:
                continue
            if float(cand["confidence"]) < threshold:
                continue
            suggestions.append(
                NameSuggestion(
                    person_id=target,
                    name=cand["name"],
                    confidence=float(cand["confidence"]),
                    transcript_id=transcript_id,
                    ts=ts,
                    reason=(
                        f'heard "{cand["pattern"]}" while exactly one unknown '
                        f"person was on camera within ±{NAME_LINK_WINDOW_S:g}s"
                    ),
                ).to_dict()
            )
        return suggestions

    async def _unknown_among(self, person_ids: Sequence[str]) -> list[str]:
        """Which of these ids are still unidentified. Without a repository we
        cannot tell, so we return an empty list (no suggestion) rather than
        assuming."""
        if not person_ids:
            return []
        if self.repo is None:
            log.debug("no repository wired — cannot classify present people")
            return []
        out: list[str] = []
        for pid in person_ids:
            rec = await self.repo.get(pid)
            if rec is not None and rec.status in ("unknown", "repeat_unknown"):
                out.append(pid)
        return out

    # -- retention ------------------------------------------------------

    async def prune_audio(self, retention_days: float | None = None) -> dict:
        """Delete stored utterance audio (and its transcript rows) older than
        ``runtime.audio_retention_days``. 0/None disables pruning."""
        days = self.audio_retention_days() if retention_days is None else retention_days
        if not days or days <= 0:
            return {"pruned_rows": 0, "deleted_files": 0, "enabled": False}
        paths = await self.store.prune_transcripts(days)
        deleted = 0
        for p in paths:
            try:
                Path(p).unlink()
                deleted += 1
            except FileNotFoundError:
                continue
            except OSError as exc:
                log.warning("could not delete audio file %s: %s", p, exc)
        # Sweep orphaned wavs the DB never knew about.
        cutoff = time.time() - days * 86400
        d = self.audio_dir()
        if d.exists():
            for f in d.glob("utt_*.wav"):
                try:
                    if f.stat().st_mtime < cutoff:
                        f.unlink()
                        deleted += 1
                except OSError as exc:
                    log.warning("could not sweep audio file %s: %s", f, exc)
        return {"pruned_rows": len(paths), "deleted_files": deleted, "enabled": True}
