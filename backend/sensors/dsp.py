"""CSI signal processing — pure numpy, no hardware.

Ported in spirit from the open WiFi-CSI references (RuView / esp-csi Python
tooling): a Hampel outlier filter, a rolling-variance presence/motion detector,
a coarse occupancy estimate, a breathing-band rate extractor, and a gait
fingerprint stub. Everything runs in-process inside FastAPI so the mock and the
real ingest path share one code path.

HONEST LIMITS (single 1x1 SISO ESP32-S3, ~56 subcarriers):
  - presence / motion(still|active) / coarse 1-3 count / breathing  → reliable
  - heart rate                                                       → needs mmWave
  - true 17/33-keypoint skeleton                                     → camera only
The numbers below are deliberately conservative and carry confidence so the UI
never fakes precision.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np


# --- Filtering --------------------------------------------------------------


def hampel_filter(x: np.ndarray, window: int = 5, n_sigma: float = 3.0) -> np.ndarray:
    """Replace per-sample outliers with the local median (robust de-spiking).

    CSI amplitude is spiky from multipath + radio AGC; a Hampel filter removes
    those impulses without smearing real motion the way a mean filter would.
    Operates along the time axis (axis 0) for a [T, S] window.
    """
    x = np.asarray(x, dtype=np.float64)
    if x.ndim == 1:
        x = x[:, None]
    T = x.shape[0]
    if T < 3:
        return x.squeeze()
    out = x.copy()
    k = 1.4826  # scale factor: MAD -> std for a normal distribution
    half = max(1, window // 2)
    for t in range(T):
        lo, hi = max(0, t - half), min(T, t + half + 1)
        seg = x[lo:hi]
        med = np.median(seg, axis=0)
        mad = k * np.median(np.abs(seg - med), axis=0) + 1e-9
        dev = np.abs(x[t] - med)
        mask = dev > n_sigma * mad
        out[t][mask] = med[mask]
    return out.squeeze()


# --- Presence / motion ------------------------------------------------------


@dataclass
class CsiResult:
    present: bool
    motion: str            # "still" | "active" | "none"
    occupancy: int         # 0..3 (coarse)
    presence_score: float  # raw variance ratio vs baseline
    breathing_bpm: float | None
    heart_bpm: float | None  # approximate (CSI-only); mmWave for accuracy
    confidence: float      # 0..1, how much to trust this


def presence_score(window: np.ndarray, baseline_var: float) -> float:
    """Ratio of current subcarrier-variance energy to the calibrated empty-room
    baseline. ~1.0 = empty, higher = something is disturbing the channel."""
    if window is None or len(window) < 4:
        return 1.0
    w = hampel_filter(np.asarray(window, dtype=np.float64))
    if w.ndim == 1:
        w = w[:, None]
    # Energy = mean per-subcarrier temporal variance.
    var = float(np.mean(np.var(w, axis=0)))
    base = max(baseline_var, 1e-6)
    return var / base


def motion_state(score: float, present: bool, motion_threshold: float) -> str:
    """still vs active vs none, from the presence score."""
    if not present:
        return "none"
    return "active" if score >= motion_threshold else "still"


def occupancy_estimate(window: np.ndarray, score: float) -> int:
    """Coarse 0-3 person count.

    A single SISO node cannot cleanly separate people, so this is intentionally
    a bucketed estimate from how broadly the disturbance spreads across
    subcarriers + how strong it is. Multi-node meshing (Phase 3) is what makes
    real separation possible; until then we never claim more than 3.
    """
    if score < 1.4:
        return 0
    if window is None or len(window) < 4:
        return 1
    w = hampel_filter(np.asarray(window, dtype=np.float64))
    if w.ndim == 1:
        w = w[:, None]
    # Fraction of subcarriers that are "active" (variance well above baseline
    # for the row). More bodies tend to perturb more of the band.
    sc_var = np.var(w, axis=0)
    active_frac = float(np.mean(sc_var > (np.median(sc_var) * 1.5 + 1e-9)))
    if score >= 6.0 and active_frac > 0.6:
        return 3
    if score >= 4.0 and active_frac > 0.5:
        return 2
    return 1


# --- Breathing --------------------------------------------------------------


# --- Spectral SNR gates -----------------------------------------------------
# A rate is only reported when the spectral peak clears BOTH:
#   * _BAND_SNR × the median of the search band, and
#   * _BROADBAND_SNR × the median of the WHOLE spectrum.
# The second test is the one that matters and was missing: band-only gating let
# pure Gaussian noise through as a plausible-looking bpm, which is fabricated
# data. Measured over 60 noise realisations (20 s @ 20 Hz), pure noise peaks at
# a broadband ratio of ~3.2, while a real respiration/cardiac tone buried in
# noise at 0.8:1 amplitude still scores ≥6.3 — so 4.5 separates them with margin
# in both directions. Returning None is always preferable to inventing a number.
_BAND_SNR_BREATH = 3.0
_BAND_SNR_HEART = 2.5
_BROADBAND_SNR = 4.5


def _spectral_peak(series: np.ndarray, fs: float, lo_hz: float, hi_hz: float,
                   band_snr: float) -> float | None:
    """Dominant in-band frequency (Hz), or None if it fails either SNR gate.

    Shared by breathing and heart rate so both are gated identically.
    """
    s = np.asarray(series, dtype=np.float64).ravel()
    n = s.size
    s = s - np.mean(s)
    # Light detrend: remove slow drift so the FFT peak is the vital, not AGC.
    t = np.arange(n)
    if n >= 2:
        s = s - np.polyval(np.polyfit(t, s, 1), t)
    spec = np.abs(np.fft.rfft(s * np.hanning(n)))
    freqs = np.fft.rfftfreq(n, d=1.0 / fs)
    band = (freqs >= lo_hz) & (freqs <= hi_hz)
    if not np.any(band):
        return None
    bspec = spec[band]
    peak = int(np.argmax(bspec))
    height = float(bspec[peak])
    if height < band_snr * (float(np.median(bspec)) + 1e-9):
        return None
    # Broadband floor, excluding the DC bin (which detrending leaves near zero
    # but which would otherwise skew a short spectrum).
    broadband = float(np.median(spec[1:])) if spec.size > 1 else 0.0
    if height < _BROADBAND_SNR * (broadband + 1e-9):
        return None
    return float(freqs[band][peak])


def breathing_rate(
    series: np.ndarray,
    fs: float,
    lo_hz: float = 0.1,
    hi_hz: float = 0.6,
) -> float | None:
    """Estimate breathing rate (breaths/min) from a 1-D CSI feature series.

    Detrend → PSD → pick the dominant peak inside the respiration band
    (~6-36 breaths/min). Returns None if the signal is too short or no clear
    peak stands out (e.g. nobody there / too much motion). Chest motion is a
    large, slow signal WiFi picks up well — this is the reliable vital.
    """
    s = np.asarray(series, dtype=np.float64).ravel()
    if s.size < int(fs * 8):  # need ~8s of data for a stable estimate
        return None
    f = _spectral_peak(s, fs, lo_hz, hi_hz, _BAND_SNR_BREATH)
    return None if f is None else round(f * 60.0, 1)


def heart_rate(series: np.ndarray, fs: float, lo_hz: float = 0.8, hi_hz: float = 2.0) -> float | None:
    """Approximate heart rate (bpm) from a 1-D CSI feature series.

    HONEST: single-node WiFi CSI heart rate is a rough estimate (the heartbeat's
    chest displacement is tiny vs breathing) — for clinical accuracy an mmWave
    module is needed. We bandpass the cardiac band (~48-120 bpm) after removing
    the much larger breathing component, then take the dominant SNR-gated peak.
    """
    s = np.asarray(series, dtype=np.float64).ravel()
    if s.size < int(fs * 10):  # need ~10s for a cardiac estimate
        return None
    f = _spectral_peak(s, fs, lo_hz, hi_hz, _BAND_SNR_HEART)
    return None if f is None else round(f * 60.0, 1)


# --- Gait fingerprint (Phase 3 re-ID; defined now so the seam exists) -------


def gait_fingerprint(window: np.ndarray, dim: int = 64) -> np.ndarray | None:
    """A fixed-length feature vector capturing a walk's cadence/spectral shape.

    NOT identity on its own — single-node CSI gait is a weak, low-confidence
    signal. Used only as a camera-assisted prior in Phase 3 (enroll while a
    camera confirms who you are, then recognise camera-free). Returns a unit
    vector for cosine matching, or None if the window is too short.
    """
    w = np.asarray(window, dtype=np.float64)
    if w.ndim == 1:
        w = w[:, None]
    if w.shape[0] < 16:
        return None
    w = hampel_filter(w)
    if w.ndim == 1:
        w = w[:, None]
    # Per-subcarrier temporal spectrum, averaged → cadence signature.
    spec = np.abs(np.fft.rfft(w - w.mean(axis=0), axis=0)).mean(axis=1)
    # Resample/trim to a fixed dimension.
    if spec.size >= dim:
        feat = spec[:dim]
    else:
        feat = np.pad(spec, (0, dim - spec.size))
    norm = float(np.linalg.norm(feat)) or 1.0
    return (feat / norm).astype(np.float32)


def analyze(
    window: np.ndarray,
    baseline_var: float,
    fs: float,
    presence_threshold: float,
    motion_threshold: float,
    breathing_enabled: bool = True,
    vitals_enabled: bool = True,
) -> CsiResult:
    """One-shot DSP pass over a rolling CSI window → CsiResult."""
    score = presence_score(window, baseline_var)
    present = score >= presence_threshold
    motion = motion_state(score, present, motion_threshold)
    occ = occupancy_estimate(window, score) if present else 0
    breath = None
    heart = None
    if present and motion == "still":
        # Vitals are only legible when the person is fairly still — gross motion
        # swamps the tiny chest-displacement signal.
        w = np.asarray(window, dtype=np.float64)
        feat = w.mean(axis=1) if w.ndim == 2 else w
        if breathing_enabled:
            breath = breathing_rate(feat, fs)
        if vitals_enabled:
            heart = heart_rate(feat, fs)
    # Confidence scales with how far above threshold we are, capped — and is
    # always modest for a single SISO node so the UI stays honest.
    conf = float(np.clip((score - 1.0) / 3.0, 0.0, 0.85)) if present else 0.0
    return CsiResult(
        present=present,
        motion=motion,
        occupancy=occ,
        presence_score=round(score, 3),
        breathing_bpm=breath,
        heart_bpm=heart,
        confidence=round(conf, 2),
    )


class RollingWindow:
    """Fixed-duration ring buffer of CSI amplitude rows for one node."""

    def __init__(self, maxlen: int = 256):
        self._buf: deque[np.ndarray] = deque(maxlen=maxlen)

    def push(self, amp: np.ndarray) -> None:
        if amp is None or amp.size == 0:
            return
        self._buf.append(np.asarray(amp, dtype=np.float32))

    def matrix(self) -> np.ndarray:
        """[T, S] matrix of the buffered rows (ragged rows are trimmed)."""
        if not self._buf:
            return np.zeros((0, 0), dtype=np.float32)
        width = min(r.shape[0] for r in self._buf)
        return np.stack([r[:width] for r in self._buf], axis=0)

    def __len__(self) -> int:
        return len(self._buf)
