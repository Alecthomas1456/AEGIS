"""People counting + per-room readout from the WiFi sensing layer.

The user's #1 goal: **how many people are in the house / each room**, plus each
person's vitals (breathing + heart) so we can tell sitting vs sleeping vs moving.
Position doesn't matter much; the COUNT does.

THE HARD-WON DESIGN RULE: never compare heart-rate *values* across boards.
Each ESP32 produces its OWN rough heart-rate estimate, so the SAME person reads a
DIFFERENT rate on every board (e.g. 72 on the table board, 88 on the kitchen
board, 60 on the living board). Clustering those values across boards splits one
person into phantoms — the exact bug that's bitten this project repeatedly. So we
count in two independent layers:

  1. WITHIN a board — RuView already separates co-located people by subcarrier and
     gives each a heart rate; ``ruview_ingest`` clusters those (one board, one
     consistent measurement) into that board's ``people``/``count``. So a board
     standing next to two people honestly reports count = 2.

  2. ACROSS boards — we take the **MAX of each board's count within a room**, never
     the sum and never a value-cluster. One person heard by three boards → each
     says 1 → max 1, no matter how wildly their HR numbers disagree. Two people the
     nearest board resolves → 2.

Through-wall bleed vs. a genuinely-occupied second room is decided by **relative
signal strength** (how far a board is above its OWN learned empty level), not by
vitals: the board you're next to reads strong; a board hearing you through a wall
reads weak. Weak/bleed rooms show as "motion", never a counted person — and a
second room only contributes its own people when its signal is clearly in-room
AND it resolved its own heartbeat (biased hard toward NOT inventing people).

A higher count must persist a couple of ticks before it shows (anti-spike), and
the count is held briefly on the way DOWN so a 1-packet dropout doesn't blink
2→1→2 (this is the "someone left" debounce). Counts of 2+ are surfaced as
approximate (``~N``) — same-room separation is at the edge of this hardware.
"""
from __future__ import annotations

import time
from collections import deque

# A counted person needs breathing in this human band — this is the key filter:
# a real, still-enough person produces a clean respiration lock; through-wall
# bleed and a moving/noisy person do NOT, so neither can inflate the count.
_HUMAN_BR_MIN, _HUMAN_BR_MAX = 7.0, 24.0
# Pets breathe/beat faster — used to tag (and exclude from the people count).
_PET_BR = 26.0
_PET_HR = 130.0
# Hold the count up for this long after it would drop (leaving the HOUSE) so a
# dropped packet doesn't flicker. Room-to-room is handled by dominant-room
# switching, which is near-immediate.
_COUNT_HOLD_S = 8.0
# A higher count must be seen on this many consecutive ticks before we raise it.
_RAISE_PERSIST = 2
_FRESH_S = 8.0
# Sustained motion energy to call someone "moving" — RuView's raw motion bit is
# far too twitchy (it flickers "active" on a perfectly still seated person).
_MOVE_E = 0.30
# Dominant-room hysteresis: which room a person is in = the board whose signal is
# most above its own empty level. Sticky so it won't flip table↔kitchen↔living
# while you sit; a new room must persist for this many ticks before we switch
# (then the old room clears = "you left").
_DOM_PERSIST = 4
# House-model learning: samples observed before a board's baseline is trustworthy
# (~25 s at the 0.5 s tick) — counted continuously, NOT only when "clear" (with
# through-wall bleed the room is rarely flagged clear, which wrongly pinned the
# learning meter at 0%). Plus how big a sustained baseline shift = "room changed".
_MATURE_CLEAR = 50
_SHIFT_ABS = 0.25
_SHIFT_REL = 0.18
_ADAPT_SHOW_S = 40.0
# Heartbeat/lock strength (echo suppression). Rolling window of recent ticks;
# strength = fraction of them this board got a clean lock. The board you're at
# locks ~every tick (→1.0); a far board catches a flickery echo (→low). A board
# is the person's room only if it's the strongest; a non-dominant board counts a
# SEPARATE person only if its strength clears _STRONG_LOCK (a real independent
# heartbeat, not an echo).
_LOCK_WIN = 16          # ~5 s of history at the 0.3 s tick
_STRONG_LOCK = 0.6      # absolute strength for an independent 2nd-room person
_ECHO_RATIO = 0.6       # a board below this fraction of the strongest = echo
# Persistence gate — the smart part. A PERSON is a persistent, coherent source:
# steady breathing (still) OR sustained motion (walking). A brief disturbance —
# picking up a cup, nudging a chair, a door swinging — spikes for 1-2 ticks then
# decays, so its rolling "evidence" never reaches _PERSON_MIN → it is NOT counted
# as a person. Walking ramps past it in ~1.5 s; a transient never does.
_MOVE_WIN = 16
_PERSON_MIN = 0.32      # rolling evidence (lock or sustained-motion) to BE a person
_MOVER_MIN = 0.45       # sustained-motion fraction to count a no-lock walking person


def activity_label(label: str, motion: str, br, hr, kind: str = "person") -> str:
    """Infer activity from room label + motion + vitals. Shared by the room
    readout and the 3D person figures so they always agree."""
    if kind == "pet":
        return "pet moving" if motion == "active" else "pet resting"
    if motion == "active":
        return "moving"
    l = (label or "").lower()
    if br is not None:
        try:
            brf = float(br)
            hrf = float(hr) if hr is not None else None
            if ("bed" in l or "sleep" in l) and 7.0 <= brf <= 16.0 and (
                hrf is None or hrf < 60.0
            ):
                return "sleeping"
        except (TypeError, ValueError):
            # Unparseable vitals — fall through to the label-based answer below.
            # Nothing user-visible is lost; we just don't say "sleeping".
            pass
    if any(w in l for w in ("table", "chair", "sofa", "couch", "desk", "living")):
        return "sitting"
    if br is not None:
        return "standing"
    return "still"


def _classify(br, hr) -> str:
    """person / pet / uncertain from vitals (biased to person — calling a human
    a pet in a security system is worse than the reverse)."""
    try:
        if hr is not None and float(hr) > _PET_HR:
            return "pet"
        if br is not None and float(br) > _PET_BR:
            return "pet"
        if br is not None and _HUMAN_BR_MIN <= float(br) <= _HUMAN_BR_MAX:
            return "person"
    except (TypeError, ValueError):
        # Unparseable vitals can't classify anything — "uncertain" is the honest
        # answer and, per the bias below, never becomes a "pet" label.
        pass
    return "uncertain"


class RoomPeopleFusion:
    """Per-room / per-floor / whole-house people count + vitals. Holds a per-node
    empty baseline (relative disturbance) and a per-room raise/hold filter."""

    def __init__(self) -> None:
        self._node_base: dict[str, float] = {}      # node_id -> empty presence_score level
        self._hold: dict[str, dict] = {}            # "floor{n}" -> raise/hold filter
        self._last: dict[int, tuple] = {}           # floor -> (room, people) last resolved
        self._dom: dict[int, dict] = {}             # floor -> dominant-room hysteresis state
        # House-model learning: per-node empty-room maturity + change detection so
        # the user can SEE the system learn their house and re-adapt when it
        # changes (e.g. a chair gets moved).
        self._learn: dict[str, dict] = {}
        # Heartbeat/lock STRENGTH per node (the user's echo-suppression idea):
        # a rolling history of how consistently each board gets a breathing lock.
        # The board you're next to locks nearly every tick (strong); far boards
        # catch only a faint, flickery echo of the SAME heartbeat (weak) → that
        # board's reading is treated as an echo and ignored, not a 2nd person.
        self._lock_hist: dict[str, "deque"] = {}
        # Sustained-motion history per node (the cup-pickup vs walking-person
        # discriminator): rolling fraction of recent ticks with real motion.
        self._move_hist: dict[str, "deque"] = {}
        self._sig: dict[str, dict] = {}             # node_id -> {strength, bars, lock}

    @staticmethod
    def _room_label(spec) -> str:
        # Match the label ruview_ingest writes into the scene so groupings align.
        return spec.room or spec.name or spec.node_id

    def _scan(self, state, cfg, now):
        """One pass over the boards → a per-board view + per-room presence meta.

        Per board we compute its OWN locked-person count (RuView already separated
        co-located people by subcarrier; ruview_ingest deduped them by heart rate
        WITHIN this board). We require each to have a clean human breathing lock,
        so a moving/noisy person or through-wall bleed contributes 0 — they can't
        inflate the count. NO heart-rate value is ever compared across boards."""
        scene = getattr(state, "latest_sensor_scene", {}) or {}
        ppv = getattr(state, "per_person_vitals", {}) or {}
        boards: list[dict] = []
        rooms: dict[str, dict] = {}

        for spec in cfg.sensors:
            snap = scene.get(spec.node_id, {})
            fresh = bool(snap) and (now - float(snap.get("ts", 0)) < _FRESH_S)
            present = fresh and bool(snap.get("present"))
            room = self._room_label(spec)
            floor = int(spec.floor)
            wpos = snap.get("world_pos") or list(spec.world_position)

            # Relative disturbance (closest board wins) — used only to pick which
            # board/room to attribute the count to, never to decide the number.
            score = float(snap.get("presence_score", 1.0)) if fresh else 1.0
            base = self._node_base.get(spec.node_id, score)
            base = (0.7 * base + 0.3 * score) if score < base else (0.997 * base + 0.003 * score)
            self._node_base[spec.node_id] = base
            # --- House-model learning (per node) ---------------------------
            # Learn the empty-room reference from CLEAR moments. clear_samples =
            # how much empty-house data we have for this board → maturity. A slow
            # reference (base_ref) lets us notice when the empty level shifts (room
            # rearranged) → flag "adapting" briefly while the baseline re-settles.
            lr = self._learn.setdefault(
                spec.node_id,
                {"clear": 0, "base_ref": score, "recent": score,
                 "adapt_ts": 0.0, "seen_ts": 0.0},
            )
            if fresh:
                lr["seen_ts"] = now
                # Maturity counts EVERY observation (the empty reference is the
                # quiet floor `base`, which down-fast adaptation tracks even while
                # the room reads present from bleed). This climbs steadily so the
                # learning meter actually moves instead of sticking at 0%.
                lr["clear"] = min(lr["clear"] + 1, _MATURE_CLEAR * 4)
                # A sustained shift of the quiet-floor baseline = the room changed
                # (a chair moved) → flag "adapting" while it re-settles. Uses the
                # quiet floor (not raw score), so a present person never trips it.
                ref = lr["base_ref"]
                shifted = lr["clear"] >= _MATURE_CLEAR and abs(base - ref) > max(
                    _SHIFT_ABS, _SHIFT_REL * max(ref, 1e-6)
                )
                lr["shift_n"] = lr.get("shift_n", 0) + 1 if shifted else 0
                if lr["shift_n"] >= 6:
                    lr["adapt_ts"] = now
                lr["base_ref"] = 0.99 * ref + 0.01 * base
            me = float(snap.get("motion_energy", 0.0)) if fresh else 0.0
            rel = (max(0.0, score - base) + 0.5 * me) if present else 0.0

            # This board's locked people (human breathing lock required).
            people: list[dict] = []
            pv = ppv.get(spec.node_id)
            pv_fresh = bool(pv) and (now - float(pv.get("ts", 0)) < _FRESH_S)
            if pv_fresh and pv.get("people"):
                for p in pv["people"]:
                    br, hr = p.get("breathing_bpm"), p.get("heart_bpm")
                    if _classify(br, hr) == "pet":
                        continue
                    if _is_human_breath(br):
                        people.append({"breathing_bpm": br, "heart_bpm": hr})
            if not people and present and _is_human_breath(snap.get("breathing_bpm")):
                people = [{"breathing_bpm": snap.get("breathing_bpm"),
                           "heart_bpm": snap.get("heart_bpm")}]

            # Motion: a person with a steady breathing lock is, by definition, NOT
            # moving — so ignore RuView's twitchy motion bit when we have a lock.
            # Only call it "moving" on sustained real motion energy.
            has_lock = bool(people)
            motion = "active" if (me > _MOVE_E and not has_lock) else "still"

            # --- Heartbeat/lock STRENGTH (echo suppression) ----------------
            # Rolling fraction of recent ticks this board got a clean lock. The
            # board you sit at locks ~every tick; a far board catches only a
            # flickery echo → low strength → echo, not a person.
            hist = self._lock_hist.setdefault(spec.node_id, deque(maxlen=_LOCK_WIN))
            if fresh:
                hist.append(1.0 if has_lock else (0.4 if (present and me > _MOVE_E) else 0.0))
            strength = (sum(hist) / len(hist)) if hist else 0.0
            # Sustained-motion strength: fraction of recent ticks with real motion
            # energy. A cup pickup blips 1-2 ticks (→low); walking stays high.
            mh = self._move_hist.setdefault(spec.node_id, deque(maxlen=_MOVE_WIN))
            if fresh:
                mh.append(1.0 if (present and me > _MOVE_E) else 0.0)
            move_strength = (sum(mh) / len(mh)) if mh else 0.0
            # Signal for the bars + dominant pick: lock strength, lifted a little
            # by how far above the empty baseline this board is right now.
            sig = max(strength, min(1.0, rel / 1.5))
            bars = 0 if sig < 0.12 else 1 if sig < 0.35 else 2 if sig < 0.6 else 3 if sig < 0.82 else 4
            self._sig[spec.node_id] = {
                "strength": round(strength, 2), "signal": round(sig, 2),
                "bars": bars, "lock": has_lock,
            }

            # PERSISTENCE GATE: this board sees a person only if the evidence is
            # sustained — a steady breathing lock (still person) OR sustained
            # motion (walking). A transient (cup, nudge) has neither sustained →
            # is_person False → not counted.
            is_mover = (not has_lock) and move_strength >= _MOVER_MIN
            evidence = max(strength, move_strength if is_mover else 0.0)
            is_person = strength >= _PERSON_MIN or is_mover
            if has_lock and people:
                p_count, p_people = len(people), people
            elif is_person:
                p_count, p_people = 1, [{"breathing_bpm": None, "heart_bpm": None}]
            else:
                p_count, p_people = 0, []

            # Simulated nodes must be labelled all the way out to the API, so a
            # demo/test person can never be mistaken for a real detection.
            is_mock = str(getattr(spec, "source", "")).startswith("mocksensor://")

            boards.append({
                "node_id": spec.node_id,
                "room": room, "floor": floor, "present": present, "rel": rel,
                "motion": motion, "x": float(wpos[0]), "z": float(wpos[2]),
                "count": p_count, "people": p_people, "lock": has_lock,
                "strength": evidence, "is_person": is_person,
                "is_mock": is_mock,
            })
            rm = rooms.setdefault(room, {
                "floor": floor, "present": False, "motion": "none", "rel": 0.0,
                "x": float(wpos[0]), "z": float(wpos[2]), "is_mock": is_mock,
            })
            rm["is_mock"] = rm.get("is_mock", True) and is_mock
            if present:
                rm["present"] = True
                if motion == "active":
                    rm["motion"] = "active"
                elif rm["motion"] != "active":
                    rm["motion"] = "still"
                if rel >= rm["rel"]:
                    rm["x"], rm["z"] = float(wpos[0]), float(wpos[2])
            rm["rel"] = max(rm["rel"], rel)
        return boards, rooms

    def _apply_hold(self, key: str, raw: int, now: float, instant_drop: bool = False) -> int:
        """Raise after a couple of ticks (anti-spike); on the way down, hold for
        a few seconds UNLESS instant_drop (room-switch: clear the old room now,
        no ghost). The time-hold is only for leaving the whole house."""
        h = self._hold.setdefault(
            key, {"count": 0, "hold_ts": now, "pend_val": 0, "pend_n": 0}
        )
        if raw > h["count"]:
            if raw == h["pend_val"]:
                h["pend_n"] += 1
            else:
                h["pend_val"], h["pend_n"] = raw, 1
            if h["pend_n"] >= _RAISE_PERSIST:
                h["count"], h["hold_ts"] = raw, now
        else:
            h["pend_val"], h["pend_n"] = 0, 0
            if raw == h["count"]:
                h["hold_ts"] = now
            elif instant_drop or now - h["hold_ts"] >= _COUNT_HOLD_S:
                h["count"], h["hold_ts"] = raw, now
        return h["count"]

    def _dominant_room(self, floor: int, candidate: str | None,
                       present_rooms: set) -> str | None:
        """Which room the person is in, made STICKY so it won't flicker.

        ``candidate`` is the room where the person was resolved THIS tick — the
        board that got the clean breathing lock (for a still person, that's the
        board next to them; signal-strength alone fails because a motionless body
        gets absorbed into each board's baseline). We hold the current room until
        a different candidate persists for a few ticks (real room change), or the
        current room's board goes quiet — then the old room releases (= you left
        it), instead of leaving a ghost behind."""
        d = self._dom.get(floor)
        if candidate is None:
            # Nobody resolved this tick. Keep the current room only if its board
            # is still present (brief gap); else release.
            if d and d["room"] in present_rooms:
                return d["room"]
            self._dom.pop(floor, None)
            return None
        if d is None:
            self._dom[floor] = {"room": candidate, "cand": candidate, "cand_n": 0}
            return candidate
        cur = d["room"]
        if candidate == cur or cur not in present_rooms:
            d.update(room=candidate, cand=candidate, cand_n=0)
            return candidate
        # A different room is resolving — require it to persist before switching.
        d["cand_n"] = d["cand_n"] + 1 if d["cand"] == candidate else 1
        d["cand"] = candidate
        if d["cand_n"] >= _DOM_PERSIST:
            d.update(room=candidate, cand_n=0)
            return candidate
        return cur

    def compute(self, state, cfg) -> dict:
        now = time.time()
        boards, rooms = self._scan(state, cfg, now)

        by_floor: dict[int, list[dict]] = {}
        for b in boards:
            by_floor.setdefault(b["floor"], []).append(b)

        # Per floor, decide which ROOMS are genuinely occupied using lock STRENGTH
        # (echo suppression). occupied[room] = {n, people, strength, motion}.
        occupied: dict[str, dict] = {}
        floor_counts: dict[int, int] = {}
        for floor, bs in by_floor.items():
            # Only PERSISTENT sources are people now (breathing lock or sustained
            # motion). A board that's merely "present" from a transient/bleed has
            # count 0 → never spawns a person. This is what makes a cup pickup or
            # a nudged chair NOT register as someone.
            counted = [b for b in bs if b["count"] > 0]
            present = [b for b in bs if b["present"]]
            present_rooms = {b["room"] for b in present}

            # PRIMARY person's room = the board with the STRONGEST evidence (echo
            # suppression: the board you sit/stand at has consistent breathing or
            # sustained motion; far boards catch only a faint flickery echo).
            # Sticky so it won't flip while you sit.
            if counted:
                best = max(counted, key=lambda b: (b["strength"], b["count"], b["rel"]))
                cand_room = best["room"]
            else:
                best = None
                cand_room = None
            dom = self._dominant_room(floor, cand_room, present_rooms)
            best_strength = best["strength"] if best else 0.0

            # Which rooms are occupied THIS tick: the dominant room, plus any OTHER
            # board with a strong, INDEPENDENT lock (a real 2nd person in another
            # room — not a faint echo of the dominant). Conservative on purpose.
            tick: dict[str, dict] = {}
            if dom:
                db = max((b for b in bs if b["room"] == dom and b["count"] > 0),
                         key=lambda b: (b["strength"], b["rel"]), default=None)
                # Only register the dominant room as occupied when its board
                # actually has a PERSON this tick. If the source is gone (you left
                # / it was a transient), tick stays empty → the per-room hold
                # decays it instead of fabricating a phantom that lingers.
                if db is not None:
                    tick[dom] = {"n": db["count"], "people": db["people"],
                                 "strength": db["strength"], "motion": db["motion"]}
            for b in counted:
                if b["room"] == dom:
                    continue
                if b["strength"] >= _STRONG_LOCK and b["strength"] >= _ECHO_RATIO * best_strength:
                    tick[b["room"]] = {"n": b["count"], "people": b["people"],
                                       "strength": b["strength"], "motion": b["motion"]}

            # Per-room raise/hold. Room-SWITCH (someone still on the floor but not
            # in this room) clears instantly = no ghost. Whole-floor-empty keeps a
            # brief hold (you left the house).
            cnt_floor = 0
            for room in (r for r, rm in rooms.items() if rm["floor"] == floor):
                raw = tick.get(room, {}).get("n", 0)
                if raw > 0:
                    self._last[room] = tick[room]
                    held = self._apply_hold(f"r:{room}", raw, now)
                else:
                    held = self._apply_hold(f"r:{room}", 0, now,
                                            instant_drop=bool(present))
                if held > 0:
                    info = tick.get(room) or self._last.get(room) or {}
                    occupied[room] = {
                        "n": held, "people": info.get("people", []),
                        "strength": info.get("strength", 0.0),
                        "motion": info.get("motion", "still"),
                    }
                    cnt_floor += held
            floor_counts[floor] = cnt_floor

        # Build the per-room readout + 3D person tracks. ONLY occupied rooms show
        # people; bleed rooms read clear — you're in ONE room, not smeared across
        # three (unless a genuinely-independent strong lock = a real 2nd person).
        room_out: list[dict] = []
        tracks: list[dict] = []
        slot = 0
        for room, rm in rooms.items():
            occ = occupied.get(room)
            cnt = occ["n"] if occ else 0
            strength = occ["strength"] if occ else 0.0
            motion = occ["motion"] if occ else "none"
            people = list(occ["people"])[:cnt] if occ else []
            while len(people) < cnt:
                people.append({"breathing_bpm": None, "heart_bpm": None})
            ppl_out = []
            for p in people:
                kind = _classify(p.get("breathing_bpm"), p.get("heart_bpm"))
                lock = p.get("breathing_bpm") is not None
                act = activity_label(room, motion, p.get("breathing_bpm"),
                                     p.get("heart_bpm"), kind)
                # REAL confidence from the actual signal — no hardcoded number.
                conf = round(min(0.97, 0.4 + (0.3 if lock else 0.0)
                                 + 0.27 * min(strength, 1.0)), 2)
                # WHY we believe this person exists — the real signals behind
                # the count, carried through to the person stream + UI.
                ev: list[str] = []
                if lock:
                    ev.append("breathing")
                if p.get("heart_bpm") is not None:
                    ev.append("vitals")
                if motion == "active":
                    ev.append("motion")
                ppl_out.append({
                    "breathing_bpm": p.get("breathing_bpm"),
                    "heart_bpm": p.get("heart_bpm"), "activity": act, "kind": kind,
                    "confidence": conf, "evidence": ev, "is_estimate": True,
                    "is_mock": bool(rm.get("is_mock")),
                })
                fan = 0.55 * ((slot % 3) - 1)
                tracks.append({
                    "key": f"f{rm['floor']}#{slot}",   # stable per-person (no ghosts)
                    "x": rm["x"] + fan, "z": rm["z"], "floor": rm["floor"],
                    "room": room, "zone": room, "motion": motion,
                    "breathing_bpm": p.get("breathing_bpm"), "heart_bpm": p.get("heart_bpm"),
                    "kind": kind, "activity": act, "confidence": conf,
                    "evidence": ev, "is_estimate": True,
                    "is_mock": bool(rm.get("is_mock")),
                })
                slot += 1
            room_out.append({
                "room": room, "floor": rm["floor"], "count": cnt,
                "present": cnt > 0,
                "motion": motion if cnt > 0 else "none",
                "approx": cnt >= 2,
                "confidence": round(min(0.97, 0.4 + 0.27 * min(strength, 1.0)), 2) if cnt > 0 else 0.0,
                "is_estimate": True,
                "is_mock": bool(rm.get("is_mock")),
                "people": ppl_out,
            })

        room_out.sort(key=lambda x: (x["floor"], -x["count"], x["room"]))
        total = sum(floor_counts.values())
        return {
            "ts": now,
            "total": total,
            "approx": total >= 2,
            "floors": {str(f): c for f, c in floor_counts.items()},
            "rooms": room_out,
            "tracks": tracks,
        }

    def node_maturity(self) -> dict[str, dict]:
        """Per-node baseline-learning progress, for the calibration readout.

        Public accessor over the internal ``_learn`` state so ``calibration.py``
        doesn't reach into privates. ``samples``/``needed`` are raw counts so the
        caller can compute its own ETA.
        """
        return {
            node_id: {
                "samples": int(lr.get("clear", 0)),
                "needed": _MATURE_CLEAR,
                "mature": int(lr.get("clear", 0)) >= _MATURE_CLEAR,
                "last_seen": float(lr.get("seen_ts", 0.0)),
                "adapting_since": float(lr.get("adapt_ts", 0.0)),
            }
            for node_id, lr in self._learn.items()
        }

    def learning_status(self, cfg, now: float | None = None) -> dict:
        """How well AEGIS has learned the empty house, per board + overall. This
        is the noise/baseline model that lets a real person stand out — it keeps
        adapting, so moving furniture is re-learned automatically. (Walls/layout
        come from the 3D scan; this is the RF behaviour of the space.)"""
        now = now or time.time()
        nodes = []
        online_pcts = []
        adapting = False
        for spec in cfg.sensors:
            lr = self._learn.get(spec.node_id)
            if not lr:
                continue
            online = (now - float(lr.get("seen_ts", 0))) < 12.0
            pct = min(1.0, lr["clear"] / _MATURE_CLEAR)
            node_adapting = (now - float(lr.get("adapt_ts", 0))) < _ADAPT_SHOW_S
            if online:
                online_pcts.append(pct)
                adapting = adapting or node_adapting
            nodes.append({
                "node_id": spec.node_id,
                "room": self._room_label(spec),
                "online": online,
                "learned_pct": round(pct * 100),
                "adapting": node_adapting and online,
            })
        overall = round(100 * (sum(online_pcts) / len(online_pcts))) if online_pcts else 0
        if not online_pcts:
            state = "waiting"
            msg = "Waiting for the WiFi sensors to come online."
        elif adapting:
            state = "adapting"
            msg = "Something in the space changed — re-learning it now."
        elif overall < 90:
            state = "learning"
            msg = f"Learning your house — {overall}% (no need to leave; it learns from quiet moments)."
        else:
            state = "ready"
            msg = "House learned · adapting continuously as things change."
        return {
            "state": state,            # waiting | learning | adapting | ready
            "learned_pct": overall,
            "adapting": adapting,
            "message": msg,
            "nodes": nodes,
        }


def _is_human_breath(br) -> bool:
    try:
        return br is not None and _HUMAN_BR_MIN <= float(br) <= _HUMAN_BR_MAX
    except (TypeError, ValueError):
        return False
