"""WiFi gait / signature enrollment — Phase B (camera-assisted person ID).

HONEST SCOPE: a single 1x1 SISO ESP32 node's "gait" is a weak biometric (the
research + RuView's own issues are clear about this). So this module does the
defensible thing:

  1. ENROLL continuously — whenever a CAMERA confirms who someone is and they're
     co-located with a WiFi track, we fold the WiFi-observable features of that
     moment (breathing-rate band, heart-rate band, motion energy, which nodes
     see them) into a per-person signature vector. This builds real data over
     time with ground-truth labels from the camera.
  2. MATCH only as a LOW-CONFIDENCE ASSIST, and only when the user opts in
     (runtime ``wifi_gait_id_enabled``). It never exceeds ~0.55 confidence and
     must clearly beat the runner-up, so it can suggest "probably Alec" in a
     camera-blind room but NEVER be the sole basis for a watchlist/critical
     alert. Camera identity always wins.

Persisted as JSON (data/gait_signatures.json). When raw-CSI gait features land
later, the same enroll/match interface upgrades in place.
"""
from __future__ import annotations

import json
import logging
import math
import time
from pathlib import Path
from threading import Lock

log = logging.getLogger("aegis.sensors.gait")

# Feature vector layout (fixed length). Coarse, WiFi-observable, person-ish:
#   [0]   breathing rate (normalised ~ /30 br/min)
#   [1]   heart rate (normalised ~ /120 bpm)
#   [2]   motion energy (already 0..~1)
#   [3..] reserved for raw-CSI cadence features (future) — kept zero for now
_DIM = 8
_ENROLL_ALPHA = 0.15          # EMA rate folding new observations into a signature
_MIN_ENROLL_SAMPLES = 30      # before a signature is usable for matching
_MATCH_MIN_COS = 0.86         # cosine similarity floor to even consider a match
_MATCH_MIN_MARGIN = 0.06      # must beat the 2nd-best by this much
_MATCH_MAX_CONF = 0.55        # WiFi-alone ID is capped low — camera always wins


def featurize(breathing_bpm, heart_bpm, motion_energy) -> list[float]:
    """Build a fixed-length feature vector from one moment's WiFi observables."""
    v = [0.0] * _DIM
    v[0] = (float(breathing_bpm) / 30.0) if breathing_bpm else 0.0
    v[1] = (float(heart_bpm) / 120.0) if heart_bpm else 0.0
    v[2] = max(0.0, min(1.0, float(motion_energy or 0.0)))
    return v


def _cos(a: list[float], b: list[float]) -> float:
    na = math.sqrt(sum(x * x for x in a)) or 1e-9
    nb = math.sqrt(sum(x * x for x in b)) or 1e-9
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


class GaitStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = Lock()
        # person_id -> {"vec": [...], "n": samples, "name": str, "ts": last}
        self._sigs: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        try:
            self._sigs = json.loads(self.path.read_text()).get("signatures", {})
            log.info("gait store loaded: %d signatures", len(self._sigs))
        except FileNotFoundError:
            # First run — no signatures enrolled yet. Not an error.
            log.debug("no gait store at %s yet", self.path)
        except Exception as e:  # noqa: BLE001
            log.warning("gait store load failed: %s", e)

    def save(self) -> None:
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"signatures": self._sigs}))
                tmp.replace(self.path)
            except Exception as e:  # noqa: BLE001
                log.warning("gait store save failed: %s", e)

    def enroll(self, person_id: str, name: str, feat: list[float]) -> None:
        """Fold a camera-confirmed observation into this person's signature."""
        if not person_id or not feat:
            return
        with self._lock:
            sig = self._sigs.get(person_id)
            if sig is None:
                self._sigs[person_id] = {
                    "vec": list(feat), "n": 1, "name": name, "ts": time.time(),
                }
            else:
                vec = sig["vec"]
                for i in range(min(len(vec), len(feat))):
                    vec[i] = (1 - _ENROLL_ALPHA) * vec[i] + _ENROLL_ALPHA * feat[i]
                sig["n"] += 1
                sig["name"] = name or sig.get("name", "")
                sig["ts"] = time.time()

    def match(self, feat: list[float]):
        """Best low-confidence guess for who this WiFi signature is, or None.

        Returns (person_id, name, confidence) only when a single enrolled
        signature clearly wins. Confidence is capped low by design."""
        ready = {
            pid: s for pid, s in self._sigs.items()
            if s.get("n", 0) >= _MIN_ENROLL_SAMPLES
        }
        if not ready:
            return None
        scored = sorted(
            ((pid, _cos(feat, s["vec"]), s) for pid, s in ready.items()),
            key=lambda t: t[1], reverse=True,
        )
        pid, best, sig = scored[0]
        second = scored[1][1] if len(scored) > 1 else 0.0
        if best < _MATCH_MIN_COS or (best - second) < _MATCH_MIN_MARGIN:
            return None
        # Map cosine [_MATCH_MIN_COS..1] → confidence [0.3.._MATCH_MAX_CONF].
        conf = 0.3 + (_MATCH_MAX_CONF - 0.3) * (best - _MATCH_MIN_COS) / (1 - _MATCH_MIN_COS)
        return pid, sig.get("name", ""), round(min(_MATCH_MAX_CONF, conf), 2)

    def snapshot(self) -> dict:
        return {
            pid: {"name": s.get("name", ""), "samples": s.get("n", 0),
                  "ready": s.get("n", 0) >= _MIN_ENROLL_SAMPLES}
            for pid, s in self._sigs.items()
        }
