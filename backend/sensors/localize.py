"""Multi-node WiFi localization — estimate WHERE people are, not just which node.

The honest physics (confirmed by the user's own research + RuView's GitHub
issues): a single 1x1 SISO ESP32 cannot localize within a room or separate
people. But with MULTIPLE nodes placed around the house, each node reports how
STRONGLY it senses presence (RuView's ``presence_score`` / ``motion_energy``).
The node a person is closest to senses them strongest. So we estimate position
as the **signal-weighted centroid** of the nodes currently sensing that person —
classic RSSI/energy-weighted multilateration.

This deliberately needs NO perfect triangle, NO clock sync, and works with 2, 3
or N nodes (and degrades to "at the node" with 1). It won't be centimetre
accurate, but it produces a believable position that slides between nodes as you
walk — which is exactly the "watch the person move through the house" goal.

Pipeline:
  1. Take every online node that senses presence, with its placed world_position
     and a weight derived from how strongly it senses (score above the empty
     baseline of ~1.0, or motion energy).
  2. Cluster nodes whose coverage discs OVERLAP on the same floor — overlapping
     nodes are almost certainly seeing the same person(s), so they fuse into one
     position estimate. Non-overlapping groups (e.g. someone in the kitchen AND
     someone in a far bedroom) stay separate → separate people.
  3. Each cluster → one estimated track at the weighted centroid, with a coarse
     occupancy = the max per-node count in the cluster (capped, never invented).

Smoothing across ticks lives in the FusionEngine (it persists), so the avatar
glides instead of teleporting.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# How sharply the strongest sensor wins the position estimate. 1 = plain weighted
# average (floats between sensors); higher = the nearest sensor dominates so the
# dot snaps onto it. 3 gives a decisive "you're at the table" while still
# interpolating smoothly when two sensors sense you almost equally (walking
# between rooms).
_LOC_SHARPNESS = 4.0


@dataclass
class NodeSense:
    node_id: str
    x: float
    z: float
    floor: int
    weight: float          # how strongly this node senses presence (>0)
    radius: float          # coverage radius (m)
    occupancy: int         # this node's (unreliable) person count
    room: str
    zone: str
    motion: str            # "still" | "active" | "none"
    breathing_bpm: float | None
    heart_bpm: float | None


@dataclass
class PersonEstimate:
    x: float
    z: float
    floor: int
    occupancy: int
    node_ids: list[str]            # nodes that contributed (the cluster)
    dominant_node: str             # strongest-sensing node (stable track key)
    room: str
    zone: str
    motion: str
    breathing_bpm: float | None
    heart_bpm: float | None
    confidence: float              # 0..1, rises with #nodes + signal strength
    kind: str = "person"           # "person" | "pet" | "uncertain"
    contributors: list[NodeSense] = field(default_factory=list)
    # Which signals support this estimate: "breathing" | "motion" | "rti" |
    # "link_drop" | "vitals". Rides through to the emitted PersonObject so the
    # UI can say WHY a person is being reported.
    evidence: list[str] = field(default_factory=list)
    # True when the person came only from simulated/mock sensor nodes.
    is_mock: bool = False


# Human respiration band. A "breathing lock" inside this band means a still
# PERSON is close to that node — our strongest, most reliable position anchor.
# A moving pet/person doesn't produce a steady lock, and pet panting tends to sit
# outside / unstable, so anchors are dominated by still humans.
_BREATH_MIN, _BREATH_MAX = 6.0, 30.0


def _has_lock(n: NodeSense) -> bool:
    return (
        n.breathing_bpm is not None
        and _BREATH_MIN <= float(n.breathing_bpm) <= _BREATH_MAX
    )


def classify_occupant(br, hr, locked: bool, motion: str) -> str:
    """Human vs pet from vital signatures (rule-based, per the research).

    Humans breathe ~12-20/min, heart ~60-100; dogs/cats breathe faster (>22) and
    can have much higher heart rates (>120). We BIAS toward 'person' — wrongly
    calling a human a pet in a security system is far worse than the reverse — so
    only clearly pet-like vitals get the pet tag."""
    if br is None:
        # No vital lock (moving) → can't tell from vitals; assume a person mover.
        return "person" if motion == "active" else "uncertain"
    br = float(br)
    if hr is not None and float(hr) > 125:
        return "pet"
    if br > 24:
        return "pet"
    if 8 <= br <= 22:
        return "person"
    return "uncertain"


def _sharp_centroid(group: list[NodeSense]) -> tuple[float, float, NodeSense]:
    """Signal-weighted centroid with ^_LOC_SHARPNESS so the strongest node wins;
    returns (x, z, dominant_node)."""
    ws = [n.weight ** _LOC_SHARPNESS for n in group]
    wsum = sum(ws) or 1.0
    cx = sum(n.x * w for n, w in zip(group, ws)) / wsum
    cz = sum(n.z * w for n, w in zip(group, ws)) / wsum
    return cx, cz, max(group, key=lambda n: n.weight)


def _seated_anchor(n: NodeSense) -> bool:
    label = f"{n.room} {n.zone} {n.node_id}".lower()
    return any(w in label for w in ("table", "chair", "sofa", "couch"))


def estimate_people(nodes: list[NodeSense]) -> list[PersonEstimate]:
    """Estimate WHERE the occupant is — ONE per floor, vitals-anchored.

    HARD-LEARNED on real hardware: RuView reports only a noisy SCALAR breathing
    rate per node, and one person reads as a DIFFERENT rate on each board (angle/
    multipath/SNR). So per-node breathing rate CANNOT separate people — trying to
    split on it turned one person into three phantoms. The reliable design:

      • ONE occupant per floor (all same-floor nodes are sensing the same person/
        through-wall bleed). No phantom multiplication.
      • POSITION via the breathing LOCK: when the person is still, snap the dot
        over the node(s) actually sensing their breath (→ the table they're
        sitting at). When moving (no lock), use the sharp motion-weighted
        centroid so the dot follows them.
      • Motion-only nodes (a pet pacing in another room) just nudge weighting;
        they never spawn a second body.
      • Classify human vs pet from the locked vitals.

    True same-floor multi-person separation needs raw respiration WAVEFORMS for
    ICA (RuView's scalars can't provide them) or far-apart nodes — deferred to
    the mesh/auto-calibration roadmap. Different FLOORS still separate.
    """
    sensing = [n for n in nodes if n.weight > 0]
    if not sensing:
        return []

    by_floor: dict[int, list[NodeSense]] = {}
    for n in sensing:
        by_floor.setdefault(n.floor, []).append(n)

    out: list[PersonEstimate] = []
    for _floor, fnodes in by_floor.items():
        anchors = [n for n in fnodes if _has_lock(n)]
        locked = bool(anchors)
        # Position over the breathing-lock nodes when still (snap to where the
        # person is), else over all sensing nodes (track motion). If the user has
        # explicitly named a breathing-locked node as a seated place ("table",
        # "chair", "sofa", "couch"), prefer that anchor over through-wall locks
        # from other rooms. This is the live table-chair case.
        seated = [n for n in anchors if _seated_anchor(n)]
        pos_group = seated or anchors if locked else fnodes
        cx, cz, dominant = _sharp_centroid(pos_group)
        vital_node = max(
            pos_group, key=lambda n: (n.breathing_bpm is not None, n.weight)
        )
        br, hr = vital_node.breathing_bpm, vital_node.heart_bpm
        any_active = any(n.motion == "active" for n in fnodes)
        motion = "still" if (locked and not any_active) else (
            "active" if any_active else "still"
        )
        kind = classify_occupant(br, hr, locked, motion)
        conf = (min(0.92, 0.6 + 0.08 * len(anchors)) if locked
                else min(0.65, 0.2 + 0.12 * min(dominant.weight, 3.0)))
        evidence = []
        if locked:
            evidence.append("breathing")
        if hr is not None:
            evidence.append("vitals")
        if any_active:
            evidence.append("motion")
        out.append(
            PersonEstimate(
                x=round(cx, 2), z=round(cz, 2), floor=dominant.floor,
                occupancy=1, node_ids=[n.node_id for n in fnodes],
                dominant_node=dominant.node_id, room=dominant.room,
                zone=dominant.zone, motion=motion,
                breathing_bpm=br if locked else None,
                heart_bpm=hr if locked else None,
                confidence=round(conf, 2), kind=kind, contributors=fnodes,
                evidence=evidence,
            )
        )
    return out
