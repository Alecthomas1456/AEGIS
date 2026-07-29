"""Wire-format tests for the RuView/AEGIS UDP ingest.

This layer parses raw bytes off the network with hand-written ``struct`` format
strings. Before these tests a mismatch between the firmware's layout and ours
failed **completely silently** — the packet was swallowed by a bare
``except: pass`` and a debug log, so a board could stream all day while AEGIS
showed nothing.

Every packet here is built with a struct format written out LITERALLY, quoted
from the firmware, rather than by reusing the module's own ``Struct`` objects.
That is deliberate: if someone edits ``_VITALS`` / ``_LINK_HDR`` / ``_PERSON_*``
these tests must fail, which is exactly what silently did not happen before.

It also pins the anti-phantom guard from 2026-06-02: RuView's 48-byte ADR-069
feature packet shares magic 0xC5110003 with the legacy AEGIS link report, and
parsing one as the other produced garbage MACs, "1908 boards" and phantom
people. That packet MUST still be rejected.
"""
from __future__ import annotations

import logging
import struct
import time

import pytest

from backend.sensors.ruview_ingest import (
    CSI_MAGIC,
    LEGACY_LINK_MAGIC,
    LINK_MAGIC,
    PERSON_MAGIC,
    VITALS_MAGIC,
    RuViewIngestProtocol,
)
from backend.sensors.rti_tracker import RTITracker
from backend.world import SensorSpec

ADDR = ("192.168.1.50", 5005)


# --- packet builders (formats quoted from the firmware, NOT imported) -------

def pack_vitals(node_id=3, present=True, fall=False, motion=False,
                breathing=16.5, heart=72.0, rssi=-48, n_persons=1,
                motion_energy=0.05, presence_score=2.4, ts_ms=48_000) -> bytes:
    """edge_processing.h ADR-018: u32 magic; u8 node_id; u8 flags; u16 br*100;
    u32 hr*10000; i8 rssi; u8 n_persons; u8 rsv[2]; f32 motion_energy;
    f32 presence_score; u32 ts_ms; u32 rsv2  → 32 bytes."""
    flags = (1 if present else 0) | (2 if fall else 0) | (4 if motion else 0)
    return struct.pack(
        "<IBBHIbB2xffII", VITALS_MAGIC, node_id, flags, int(breathing * 100),
        int(heart * 10000), rssi, n_persons, motion_energy, presence_score,
        ts_ms, 0,
    )


def pack_link(node_id=1, local_mac=0xAABBCCDDEE01, peers=((0xAABBCCDDEE02, -55),),
              magic=LINK_MAGIC) -> bytes:
    """main.c rv_link_report_cb: u32 magic; u8 node_id; u8 n_links; u16 pad;
    u64 local_mac; then n × {u64 peer_mac; i8 rssi; u8 pad[3]} → 16 + 12n."""
    out = struct.pack("<IBBHQ", magic, node_id, len(peers), 0, local_mac)
    for mac, rssi in peers:
        out += struct.pack("<Qb3x", mac, rssi)
    return out


def pack_person(node_id=3, people=((16.0, 70.0, 12), (16.2, 95.0, 20))) -> bytes:
    """edge_processing.c per-person emit: u32 magic; u8 node_id; u8 n_persons;
    u16 pad; then n × {u16 br*100; u32 hr*10000; u8 subcarrier; u8 pad} → 8+8n."""
    out = struct.pack("<IBBH", PERSON_MAGIC, node_id, len(people), 0)
    for br, hr, sub in people:
        out += struct.pack("<HIBx", int(br * 100), int(hr * 10000), sub)
    return out


def pack_csi(node_id=3, payload_len=64) -> bytes:
    """0xC5110001 raw CSI: u32 magic; u8 node_id; ...I/Q payload."""
    return struct.pack("<IB", CSI_MAGIC, node_id) + bytes(payload_len)


def pack_ruview_feature(node_id=3) -> bytes:
    """RuView's OWN 48-byte ADR-069 feature-vector packet, which collides with
    the LEGACY AEGIS link magic. Byte 5 (our ``n_links``) is a reserved 0."""
    return struct.pack("<IBBH", LEGACY_LINK_MAGIC, node_id, 0, 0) + bytes(40)


# --- fixtures ---------------------------------------------------------------

class _Store:
    def __init__(self, sensors):
        self._cfg = type("Cfg", (), {"sensors": sensors})()

    def get(self):
        return self._cfg


class _State:
    def __init__(self, sensors):
        self.world_store = _Store(sensors)
        self.latest_sensor_scene = {}
        self.per_person_vitals = {}
        self.sensor_ingest_live = {}
        self.sensor_health = {}
        self.unknown_ruview_nodes = {}
        self.rti_tracker = RTITracker()
        self.on_fall = None


def make_spec(node_id="table", ruview_id=3, room="Dining room"):
    return SensorSpec(
        node_id=node_id, source=f"ruview://{ruview_id}", name=room, room=room,
        firmware="ruview", ruview_node_id=ruview_id,
        world_position=[-1.1, 1.0, 1.5], floor=0,
    )


@pytest.fixture
def proto():
    state = _State([make_spec()])
    return RuViewIngestProtocol(state), state


# --- vitals (0xC5110002) ----------------------------------------------------

def test_vitals_packet_parsed_into_scene(proto):
    p, state = proto
    p.datagram_received(pack_vitals(breathing=16.5, heart=72.0, rssi=-48), ADDR)

    snap = state.latest_sensor_scene["table"]
    assert snap["present"] is True
    assert snap["breathing_bpm"] == 16.5
    assert snap["heart_bpm"] == 72.0
    assert snap["rssi"] == -48
    assert snap["room"] == "Dining room"
    assert snap["presence_score"] == pytest.approx(2.4, abs=1e-3)
    # A single SISO board can only honestly say "someone is here", never a count.
    assert snap["occupancy"] == 1
    # Liveness + board health are captured from the same packet.
    assert state.sensor_ingest_live["table"]["ts"] > 0
    assert state.sensor_health["table"]["ip"] == "192.168.1.50"


def test_vitals_fall_flag_fires_the_handler(proto):
    p, state = proto
    fired = []
    state.on_fall = fired.append
    p.datagram_received(pack_vitals(fall=True), ADDR)
    assert len(fired) == 1
    assert fired[0].node_id == "table"


def test_vitals_from_unmapped_board_is_offered_for_reconnect():
    """A flashed board that isn't in the world config is recorded so the UI can
    offer one-click 'Reconnect', never silently dropped and never guessed onto
    an existing node. (With exactly ONE ruview node the ingest deliberately
    falls back to it, so this needs two configured boards to exercise.)"""
    state = _State([make_spec("table", 3), make_spec("kitchen", 4, "Kitchen")])
    p = RuViewIngestProtocol(state)
    p.datagram_received(pack_vitals(node_id=99), ADDR)
    assert 99 in state.unknown_ruview_nodes
    assert state.latest_sensor_scene == {}


# --- per-person vitals (0xC5110008) ----------------------------------------

def test_person_vitals_counts_distinct_heartbeats(proto):
    """RuView over-splits one body across subcarriers, so near-equal heart rates
    are the SAME person. Two distinct rates = two people."""
    p, state = proto
    p.datagram_received(
        pack_person(people=((16.0, 70.0, 4), (15.8, 72.0, 9), (14.0, 95.0, 21))),
        ADDR,
    )
    entry = state.per_person_vitals["table"]
    assert entry["count"] == 2
    rates = sorted(pp["heart_bpm"] for pp in entry["people"])
    assert rates == [70.0, 95.0]


def test_person_vitals_rejects_implausible_heart_rates(proto):
    p, state = proto
    p.datagram_received(pack_person(people=((16.0, 5.0, 4), (16.0, 400.0, 9))), ADDR)
    assert state.per_person_vitals["table"]["count"] == 0


# --- CSI liveness (0xC5110001) ---------------------------------------------

def test_csi_frame_marks_the_board_online(proto):
    p, state = proto
    p.datagram_received(pack_csi(), ADDR)
    assert state.sensor_ingest_live["table"]["ts"] > 0
    assert state.sensor_health["table"]["fw"] == "ruview"
    # CSI alone is liveness, not a reading — it must not fabricate presence.
    assert "table" not in state.latest_sensor_scene


# --- link reports (0xC5110007 + legacy 0xC5110003) -------------------------

def test_link_report_feeds_the_rti_tracker(proto):
    p, state = proto
    # Board 1 and board 2 must each announce themselves before the tracker can
    # resolve a peer MAC to a node id.
    p.datagram_received(pack_link(node_id=1, local_mac=0xA1, peers=((0xA2, -55),)), ADDR)
    p.datagram_received(pack_link(node_id=2, local_mac=0xA2, peers=((0xA1, -57),)), ADDR)
    p.datagram_received(pack_link(node_id=1, local_mac=0xA1, peers=((0xA2, -55),)), ADDR)

    tracker = state.rti_tracker
    assert tracker.mac_to_node == {0xA1: 1, 0xA2: 2}
    assert tracker.link_dir[(1, 2)][0] == -55.0
    assert tracker.link_dir[(2, 1)][0] == -57.0


def test_legacy_link_magic_accepted_when_structurally_exact(proto):
    """A rolling reflash leaves some boards on 0xC5110003. A STRUCTURALLY EXACT
    legacy packet is still accepted so the mesh doesn't go dark mid-upgrade."""
    p, state = proto
    p.datagram_received(
        pack_link(node_id=1, local_mac=0xA1, peers=((0xA2, -60),), magic=LEGACY_LINK_MAGIC),
        ADDR,
    )
    assert state.rti_tracker.mac_to_node == {0xA1: 1}


def test_ruview_feature_packet_cannot_pollute_the_link_map(proto, caplog):
    """REGRESSION (2026-06-02): RuView's 48-byte ADR-069 feature packet shares
    magic 0xC5110003. Parsing it as a link report bloated mac_to_node to ~1908
    entries and put phantom people in the house. It must be dropped — and
    dropped QUIETLY, because RuView emits these continuously."""
    p, state = proto
    with caplog.at_level(logging.WARNING, logger="aegis.sensors.ruview"):
        for _ in range(20):
            p.datagram_received(pack_ruview_feature(), ADDR)

    assert state.rti_tracker.mac_to_node == {}
    assert state.rti_tracker.link_dir == {}
    assert caplog.records == [], "legacy-magic collisions must not spam WARNING"


def test_link_report_with_lying_link_count_is_rejected_with_a_warning(proto, caplog):
    p, state = proto
    good = pack_link(node_id=1, local_mac=0xA1, peers=((0xA2, -55), (0xA3, -61)))
    # Claim 2 links but only carry the bytes for 1.
    bad = good[:-12]
    with caplog.at_level(logging.WARNING, logger="aegis.sensors.ruview"):
        p.datagram_received(bad, ADDR)

    assert state.rti_tracker.mac_to_node == {}
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "link" in text and "28" in text and "40" in text


# --- malformed input --------------------------------------------------------

def test_short_vitals_packet_is_rejected_with_a_warning_and_does_not_raise(proto, caplog):
    """The critical case: a firmware/host struct mismatch. It must be dropped,
    logged at WARNING naming the packet type and expected vs actual size, and
    must NOT raise or write a half-parsed scene."""
    p, state = proto
    truncated = pack_vitals()[:20]
    with caplog.at_level(logging.WARNING, logger="aegis.sensors.ruview"):
        p.datagram_received(truncated, ADDR)   # must not raise

    assert state.latest_sensor_scene == {}
    assert len(caplog.records) == 1
    msg = caplog.records[0].getMessage()
    assert "vitals" in msg
    assert "32" in msg and "20" in msg


def test_short_person_packet_is_rejected_with_a_warning(proto, caplog):
    p, state = proto
    bad = pack_person(people=((16.0, 70.0, 4), (14.0, 95.0, 21)))[:-8]  # says 2, has 1
    with caplog.at_level(logging.WARNING, logger="aegis.sensors.ruview"):
        p.datagram_received(bad, ADDR)

    assert state.per_person_vitals == {}
    msg = " ".join(r.getMessage() for r in caplog.records)
    assert "person" in msg and "24" in msg and "16" in msg


def test_runt_packet_is_rejected(proto, caplog):
    p, state = proto
    with caplog.at_level(logging.WARNING, logger="aegis.sensors.ruview"):
        p.datagram_received(b"\x01\x02", ADDR)
    assert state.latest_sensor_scene == {}
    assert caplog.records


def test_unknown_magic_is_warned_about_not_silently_dropped(proto, caplog):
    p, state = proto
    with caplog.at_level(logging.WARNING, logger="aegis.sensors.ruview"):
        p.datagram_received(struct.pack("<I", 0xDEADBEEF) + bytes(28), ADDR)
    msg = " ".join(r.getMessage() for r in caplog.records)
    assert "0xdeadbeef" in msg.lower()


def test_repeated_malformed_packets_do_not_flood_the_log(proto, caplog):
    """20 Hz of malformed packets must not produce 20 warnings a second."""
    p, _state = proto
    with caplog.at_level(logging.WARNING, logger="aegis.sensors.ruview"):
        for _ in range(50):
            p.datagram_received(pack_vitals()[:20], ADDR)
    assert len(caplog.records) == 1


def test_packet_statistics_are_recorded_for_diagnostics(proto):
    p, state = proto
    p.datagram_received(pack_vitals(), ADDR)
    p.datagram_received(pack_csi(), ADDR)
    counts = state.ruview_packet_stats["counts"]
    assert counts[f"{VITALS_MAGIC:#010x}/len32"] == 1
    assert state.ruview_packet_stats["last_ip"] == "192.168.1.50"


def test_ingest_never_blocks_or_raises_on_random_bytes(proto):
    """Fuzz guard: whatever lands on the socket, the event loop keeps running."""
    import random

    p, state = proto
    rng = random.Random(1234)
    started = time.time()
    for _ in range(300):
        n = rng.randrange(0, 80)
        p.datagram_received(bytes(rng.randrange(256) for _ in range(n)), ADDR)
    assert time.time() - started < 2.0
    assert state.rti_tracker.link_dir == {} or all(
        -110 <= v[0] <= 0 for v in state.rti_tracker.link_dir.values()
    )
