"""Ingest RuView ESP32 firmware telemetry over UDP.

This is the bridge that lets AEGIS use RuView's *proven* sensing firmware. The
RuView esp32-csi-node firmware captures CSI and runs its on-device DSP (Tier 2),
then streams two UDP packet types to a target IP:port (we point it at AEGIS):

  • 0xC5110001  raw CSI frame   (20-byte header + I/Q)        ~20 Hz
  • 0xC5110002  vitals packet   (32 bytes, on-device results)  ~1 Hz

We parse the vitals packet — which already contains presence / motion /
breathing / heart rate / person-count / fall — and write it straight into
``state.latest_sensor_scene`` in the SAME shape the rest of AEGIS expects, so
the existing FusionEngine renders presence orbs in the 3D house, the identity
panel shows vitals, fall fires an alert, and the AI brain sees it all. No
RuView server needed; the board does the DSP, AEGIS does the intelligence.

Wire format quoted from RuView firmware edge_processing.h (ADR-018):
  u32 magic; u8 node_id; u8 flags(bit0 presence,bit1 fall,bit2 motion);
  u16 breathing_bpm*100; u32 heartrate_bpm*10000; i8 rssi; u8 n_persons;
  u8 reserved[2]; f32 motion_energy; f32 presence_score; u32 ts_ms; u32 rsv2;
"""
from __future__ import annotations

import asyncio
import logging
import struct
import time

log = logging.getLogger("aegis.sensors.ruview")

RUVIEW_UDP_PORT = 5005
CSI_MAGIC = 0xC5110001
VITALS_MAGIC = 0xC5110002
LINK_MAGIC = 0xC5110007          # board-to-board link RSSI report (AEGIS RTI)
LEGACY_LINK_MAGIC = 0xC5110003   # pre-2026-06-02 AEGIS link report; collides with RuView features
PERSON_MAGIC = 0xC5110008        # per-person vitals (multi-heartbeat → people count)
# <  little-endian, packed (no alignment padding)
_VITALS = struct.Struct("<IBBHIbB2xffII")  # 32 bytes
# Link report header: magic, node_id, n_links, pad, local_mac(u64)
_LINK_HDR = struct.Struct("<IBBHQ")          # 16 bytes
_LINK_ENT = struct.Struct("<Qb3x")           # 12 bytes each: peer_mac, rssi
# Per-person vitals: header {magic, node_id, n_persons, pad}=8, then per person
# {breathing*100 u16, heart*10000 u32, subcarrier u8, pad}=8.
_PERSON_HDR = struct.Struct("<IBBH")         # 8 bytes
_PERSON_ENT = struct.Struct("<HIBx")         # 8 bytes each: br*100, hr*10000, sub


# RuView reports presence on-device, but its boolean flag flickers and — like
# all CSI presence — its baseline slowly "absorbs" a person who holds still, so a
# seated/sleeping person can read clear after a while. We can't edit RuView's
# compiled firmware, so we add resilience here on the AEGIS side:
#   • PRESENCE_HOLD_S: stay "present" for a few seconds after the last present
#     reading, so brief flag dropouts don't blank the card/avatar.
#   • a presence_score backup: if RuView's own score is clearly elevated we keep
#     presence even when its boolean flag momentarily drops.
#   • VITAL_HOLD_S: keep the last breathing/heart number briefly so it doesn't
#     blink to nothing between 1 Hz vitals packets.
_PRESENCE_HOLD_S = 12.0
_VITAL_HOLD_S = 10.0
_SCORE_PRESENT_FACTOR = 1.6  # score above this × the node's running floor = present
_HUMAN_BREATH_MIN = 6.0
_HUMAN_BREATH_MAX = 24.0

# Packets arrive at up to 20 Hz per board. A malformed stream must be VISIBLE
# (a wrong struct format used to fail completely silently) without flooding the
# log, so each distinct problem is warned about at most once per interval.
_WARN_EVERY_S = 15.0

# Human-readable names for the magics, used in the malformed-packet warnings.
_MAGIC_NAMES = {
    CSI_MAGIC: "csi(0xC5110001)",
    VITALS_MAGIC: "vitals(0xC5110002)",
    LEGACY_LINK_MAGIC: "legacy-link(0xC5110003)",
    LINK_MAGIC: "link(0xC5110007)",
    PERSON_MAGIC: "person-vitals(0xC5110008)",
}


class RuViewIngestProtocol(asyncio.DatagramProtocol):
    def __init__(self, state):
        self.state = state
        # Per-node smoothing/hold state, keyed by ruview node id.
        self._hold: dict[int, dict] = {}
        # (packet kind, reason) -> last time we warned about it.
        self._warned: dict[tuple[str, str], float] = {}

    # --- packet validation -------------------------------------------------

    def _warn(self, kind: str, reason: str, msg: str, *args) -> None:
        """Rate-limited WARNING. A malformed packet is a real failure (the board
        is on the wrong firmware, or a magic collided) and must not be silent."""
        key = (kind, reason)
        now = time.time()
        if now - self._warned.get(key, 0.0) < _WARN_EVERY_S:
            return
        self._warned[key] = now
        log.warning(msg + " [further identical warnings suppressed for %.0fs]",
                    *args, _WARN_EVERY_S)

    def _check_len(self, magic: int, data: bytes, expected: int, addr,
                   exact: bool = False, what: str = "packet") -> bool:
        """Validate a packet's length BEFORE unpacking it.

        struct.unpack_from raises on a short buffer and silently ignores trailing
        bytes on a long one, so without this a firmware/host format mismatch
        either vanished into a debug log or produced garbage fields (the
        0xC5110003 magic collision that manufactured "1908 boards").
        """
        n = len(data)
        name = _MAGIC_NAMES.get(magic, f"unknown({magic:#010x})")
        ip = addr[0] if addr else "?"
        if n < expected:
            self._warn(
                name, f"short:{what}",
                "ruview %s %s from %s is too short: expected %s%d bytes, got %d — dropped",
                name, what, ip, "exactly " if exact else "at least ", expected, n,
            )
            return False
        if exact and n != expected:
            self._warn(
                name, f"size:{what}",
                "ruview %s %s from %s has the wrong size: expected exactly %d "
                "bytes, got %d — dropped",
                name, what, ip, expected, n,
            )
            return False
        if not exact and n > expected:
            # Tolerated (forward-compatible firmware may append fields) but
            # recorded so an unexpected format change is traceable.
            log.debug("ruview %s from %s has %d trailing byte(s) (expected %d)",
                      name, ip, n - expected, expected)
        return True

    def connection_made(self, transport):
        self.transport = transport
        log.info("RuView UDP ingest listening on :%d", RUVIEW_UDP_PORT)

    def datagram_received(self, data: bytes, addr) -> None:
        try:
            if len(data) < 4:
                self._warn("header", "runt",
                           "ruview packet from %s is %d bytes — too short to even "
                           "hold a magic (need 4) — dropped",
                           addr[0] if addr else "?", len(data))
                return
            magic = struct.unpack_from("<I", data, 0)[0]
            self._record_packet(magic, len(data), addr)
            if magic == VITALS_MAGIC:
                if self._check_len(magic, data, _VITALS.size, addr, what="vitals"):
                    self._handle_vitals(data, addr)
            elif magic in (LINK_MAGIC, LEGACY_LINK_MAGIC):
                self._handle_link_report(data, addr, legacy=(magic == LEGACY_LINK_MAGIC))
            elif magic == PERSON_MAGIC:
                if self._check_len(magic, data, _PERSON_HDR.size, addr,
                                   what="per-person header"):
                    self._handle_person_vitals(data, addr)
            elif magic == CSI_MAGIC:
                # Raw CSI: the board does its own DSP and sends vitals separately,
                # but CSI starts flowing immediately (vitals only after RuView's
                # ~60s calibration). Use CSI to mark the board ONLINE right away
                # so it never looks dead while warming up. We only read the
                # node id (byte 4), so 5 bytes is the whole requirement.
                if self._check_len(magic, data, 5, addr, what="csi header"):
                    self._handle_csi_liveness(data, addr)
            else:
                self._warn(f"unknown({magic:#010x})", "magic",
                           "ruview packet from %s has unrecognised magic %#010x "
                           "(%d bytes) — dropped; is the board on a newer firmware?",
                           addr[0] if addr else "?", magic, len(data))
        except Exception as e:  # noqa: BLE001
            # Nothing above should raise now that lengths are validated, so if we
            # land here the format really has diverged — say so loudly.
            log.warning("ruview packet from %s (%d bytes) could not be parsed: %s",
                        addr[0] if addr else "?", len(data), e)

    def _record_packet(self, magic: int, size: int, addr) -> None:
        stats = getattr(self.state, "ruview_packet_stats", None)
        if stats is None:
            stats = {
                "counts": {},
                "latest_links": [],
                "latest_links_by_node": {},
                "ts": 0.0,
            }
            setattr(self.state, "ruview_packet_stats", stats)
        key = f"{magic:#010x}/len{size}"
        counts = stats.setdefault("counts", {})
        counts[key] = int(counts.get(key, 0)) + 1
        stats["ts"] = time.time()
        stats["last_ip"] = addr[0] if addr else ""

    def _spec_for(self, ruview_node_id: int):
        """Map an incoming RuView node id → an AEGIS SensorSpec."""
        store = getattr(self.state, "world_store", None)
        if store is None:
            return None
        cfg = store.get()
        ruview = [s for s in cfg.sensors if s.firmware == "ruview"]
        for s in ruview:
            if s.ruview_node_id == ruview_node_id:
                return s
        # Fallback: a single RuView node, ids not yet aligned → use it.
        if len(ruview) == 1:
            return ruview[0]
        return None

    def _handle_link_report(self, data: bytes, addr, legacy: bool = False) -> None:
        """Board-to-board link RSSI (0xC5110007) → feed the RTI tracker so the
        host can triangulate people from which links a body disturbs."""
        tracker = getattr(self.state, "rti_tracker", None)
        if tracker is None:
            return
        magic = LEGACY_LINK_MAGIC if legacy else LINK_MAGIC
        # PRESERVED ANTI-PHANTOM GUARD (do not relax): legacy AEGIS firmware used
        # 0xC5110003, which COLLIDES with RuView's 48-byte ADR-069 feature-vector
        # packet. Parsing one of those as a link report produced garbage MACs, a
        # corrupt link matrix, "1908 boards" and phantom people. Every structural
        # check below exists because of that incident. A legacy-magic packet that
        # fails them is REJECTED SILENTLY (debug only) — RuView emits feature
        # packets continuously, so warning on each would flood the log; a packet
        # on our OWN magic that fails is a genuine firmware/host mismatch and is
        # warned about.
        def reject(reason: str, *args) -> None:
            if legacy:
                log.debug("legacy 0xC5110003 packet rejected (%s)", reason % args
                          if args else reason)
            else:
                self._warn(_MAGIC_NAMES[LINK_MAGIC], reason,
                           "ruview link report from %s rejected: " + reason,
                           addr[0] if addr else "?", *args)

        if not self._check_len(magic, data, _LINK_HDR.size, addr, what="link header"):
            return
        try:
            _magic, node_id, n_links, _pad, local_mac = _LINK_HDR.unpack_from(data, 0)
            if not (1 <= n_links <= 8):
                reject("n_links=%d out of range 1..8", n_links)
                return
            expected = _LINK_HDR.size + n_links * _LINK_ENT.size
            if len(data) != expected:
                reject("declares %d links so must be exactly %d bytes, got %d",
                       n_links, expected, len(data))
                return
            if not (1 <= node_id <= 254):
                reject("node_id=%d out of range 1..254", node_id)
                return
            if local_mac == 0 or local_mac >= (1 << 48):
                reject("local_mac %#x is not a 48-bit MAC", local_mac)
                return
            off = _LINK_HDR.size
            peers = []
            for _ in range(n_links):
                peer_mac, rssi = _LINK_ENT.unpack_from(data, off)
                off += _LINK_ENT.size
                # Only plausible 48-bit MACs with a real RSSI (-100..0 dBm).
                if 0 < peer_mac < (1 << 48) and -110 <= rssi <= 0:
                    peers.append((peer_mac, rssi))
            if not peers:
                reject("none of its %d peer entries were a plausible MAC + RSSI",
                       n_links)
                return
            tracker.observe(int(node_id), int(local_mac), peers, time.time())
            stats = getattr(self.state, "ruview_packet_stats", None)
            if stats is not None:
                latest_by_node = stats.setdefault("latest_links_by_node", {})
                latest_by_node[str(int(node_id))] = {
                    "magic": f"{_magic:#010x}",
                    "node_id": int(node_id),
                    "legacy": bool(legacy),
                    "local_mac": f"{int(local_mac):012x}",
                    "ip": addr[0] if addr else "",
                    "peers": [
                        {"peer_mac": f"{int(peer):012x}", "rssi": int(rssi)}
                        for peer, rssi in peers
                    ],
                    "ts": time.time(),
                }
                stats["latest_links"] = sorted(
                    latest_by_node.values(),
                    key=lambda x: int(x.get("node_id", 0)),
                )
            # Mark the reporting board online (link reports prove it's alive).
            spec = self._spec_for(int(node_id))
            if spec is not None:
                live = getattr(self.state, "sensor_ingest_live", None)
                if live is not None:
                    live[spec.node_id] = {"conn": addr, "ts": time.time()}
        except (struct.error, ValueError, TypeError) as e:
            self._warn(_MAGIC_NAMES[magic], "unpack",
                       "ruview link report from %s failed to unpack (%s) — the "
                       "board's link-packet layout does not match _LINK_HDR/_LINK_ENT",
                       addr[0] if addr else "?", e)

    def _handle_person_vitals(self, data: bytes, addr) -> None:
        """Per-person vitals (0xC5110008) → count people by DISTINCT heartbeats.

        The board sends each detected person's breathing+heart. We cluster the
        heart rates (within HR_TOL = same person; RuView over-splits one body
        across subcarriers, so merging near-equal rates corrects the count) →
        the number of distinct stable heartbeats = the people count for that
        board's room, and we keep each person's vitals to display."""
        HR_TOL = 8.0  # bpm — within this = same person
        name = _MAGIC_NAMES[PERSON_MAGIC]
        ip = addr[0] if addr else "?"
        try:
            _magic, node_id, n_persons, _pad = _PERSON_HDR.unpack_from(data, 0)
            if not (1 <= node_id <= 254):
                self._warn(name, "node_id",
                           "ruview per-person vitals from %s has node_id=%d "
                           "(expected 1..254) — dropped", ip, node_id)
                return
            off = _PERSON_HDR.size
            # The declared person count must match the payload exactly. A
            # mismatch means the firmware's struct and ours have diverged, which
            # is precisely the silent failure this validation exists to catch.
            expected = _PERSON_HDR.size + n_persons * _PERSON_ENT.size
            if len(data) != expected:
                self._warn(name, "size",
                           "ruview per-person vitals from %s declares %d people so "
                           "must be exactly %d bytes, got %d — dropped",
                           ip, n_persons, expected, len(data))
                return
            raw = []
            for _ in range(n_persons):
                br_x, hr_x, _sub = _PERSON_ENT.unpack_from(data, off)
                off += _PERSON_ENT.size
                br = round(br_x / 100.0, 1) if br_x else None
                hr = round(hr_x / 10000.0, 1) if hr_x else None
                if hr and 40 <= hr <= 180:        # plausible human heart rate only
                    raw.append({"breathing_bpm": br, "heart_bpm": hr})
            # Cluster by heart rate → distinct people. Sort, then greedily group
            # readings within HR_TOL of the cluster's first member.
            raw.sort(key=lambda d: d["heart_bpm"])
            people = []
            for d in raw:
                if people and abs(d["heart_bpm"] - people[-1]["heart_bpm"]) <= HR_TOL:
                    continue  # same person as the previous cluster
                people.append(d)
        except (struct.error, ValueError, TypeError) as e:
            self._warn(name, "unpack",
                       "ruview per-person vitals from %s failed to unpack (%s) — "
                       "the board's layout does not match _PERSON_HDR/_PERSON_ENT",
                       ip, e)
            return
        spec = self._spec_for(int(node_id))
        if spec is None:
            return
        store = getattr(self.state, "per_person_vitals", None)
        if store is None:
            store = self.state.per_person_vitals = {}
        store[spec.node_id] = {"ts": time.time(), "count": len(people), "people": people}

    def _handle_csi_liveness(self, data: bytes, addr) -> None:
        """A CSI frame arrived — mark the board online (it's connected even if
        still calibrating). CSI header: magic(4) node_id(1) ..."""
        node_id = data[4]
        now = time.time()
        spec = self._spec_for(node_id)
        if spec is None:
            unk = getattr(self.state, "unknown_ruview_nodes", None)
            if unk is not None and int(node_id) not in unk:
                unk[int(node_id)] = {
                    "ruview_node_id": int(node_id),
                    "ip": addr[0] if addr else "",
                    "ts": now, "present": False, "breathing_bpm": None, "rssi": 0,
                }
            return
        live = getattr(self.state, "sensor_ingest_live", None)
        if live is not None:
            live[spec.node_id] = {"conn": addr, "ts": now}
        health = getattr(self.state, "sensor_health", None)
        if health is not None:
            h = health.get(spec.node_id) or {}
            h.update({"fw": "ruview", "ip": addr[0] if addr else "", "ts": now})
            health[spec.node_id] = h

    def _handle_vitals(self, data: bytes, addr) -> None:
        # Length was validated in datagram_received (_VITALS.size == 32 bytes).
        try:
            (
                _magic, node_id, flags, breathing_x100, heart_x10000, rssi,
                n_persons, motion_energy, presence_score, ts_ms, _rsv2,
            ) = _VITALS.unpack_from(data, 0)
        except (struct.error, ValueError) as e:
            self._warn(_MAGIC_NAMES[VITALS_MAGIC], "unpack",
                       "ruview vitals from %s failed to unpack (%s) — the board's "
                       "layout does not match _VITALS ('%s', %d bytes)",
                       addr[0] if addr else "?", e, _VITALS.format, _VITALS.size)
            return
        if not (1 <= node_id <= 254):
            self._warn(_MAGIC_NAMES[VITALS_MAGIC], "node_id",
                       "ruview vitals from %s has node_id=%d (expected 1..254) — dropped",
                       addr[0] if addr else "?", node_id)
            return

        present = bool(flags & 0x01)
        fall = bool(flags & 0x02)
        motion_flag = bool(flags & 0x04)
        breathing = round(breathing_x100 / 100.0, 1) if breathing_x100 else None
        heart = round(heart_x10000 / 10000.0, 1) if heart_x10000 else None

        # --- Presence resilience (see notes at top) -----------------------
        now = time.time()
        st = self._hold.setdefault(
            int(node_id),
            {"last_present_ts": 0.0, "floor": None,
             "breath": None, "breath_ts": 0.0, "heart": None, "heart_ts": 0.0},
        )
        score = float(presence_score)
        # Track a slow running floor of the score ONLY while RuView says clear, so
        # we have an "empty" reference to compare against (never trained upward by
        # a present body).
        if not present:
            st["floor"] = score if st["floor"] is None else min(
                st["floor"] * 1.02, 0.97 * st["floor"] + 0.03 * score
            )
        floor = st["floor"] if st["floor"] is not None else max(score * 0.5, 1e-6)
        score_says_present = score >= _SCORE_PRESENT_FACTOR * floor
        if present or score_says_present:
            st["last_present_ts"] = now
        # Hold presence briefly so flag flicker / a still person doesn't blank out.
        present = (now - st["last_present_ts"]) < _PRESENCE_HOLD_S

        # Hold the last good vital during a present streak so the bpm doesn't blink.
        breath_fresh = breathing is not None
        if breathing is not None:
            st["breath"], st["breath_ts"] = breathing, now
        elif present and (now - st["breath_ts"]) < _VITAL_HOLD_S:
            breathing = st["breath"]
        if heart is not None:
            st["heart"], st["heart_ts"] = heart, now
        elif present and (now - st["heart_ts"]) < _VITAL_HOLD_S:
            heart = st["heart"]
        # RuView can keep extracting a plausible human respiration rate while
        # its boolean presence flag flickers low. Treat a fresh human breathing
        # lock as presence; this is the seated-at-table case that otherwise
        # fades and lets through-wall nodes pull the avatar into the wrong room.
        vital_says_human_present = (
            breath_fresh
            and breathing is not None
            and _HUMAN_BREATH_MIN <= float(breathing) <= _HUMAN_BREATH_MAX
        )
        if vital_says_human_present:
            st["last_present_ts"] = now
            present = True
        if not present:
            breathing = heart = None

        spec = self._spec_for(node_id)
        if spec is None:
            # Unmapped board — it's flashed + on WiFi + streaming, but not added
            # to AEGIS (e.g. the user deleted its node, or it's a fresh board on
            # a previously-used id). Record it so the UI can offer a one-click
            # "Reconnect?" — no re-plugging or re-flashing needed.
            unk = getattr(self.state, "unknown_ruview_nodes", None)
            if unk is not None:
                unk[int(node_id)] = {
                    "ruview_node_id": int(node_id),
                    "ip": addr[0] if addr else "",
                    "ts": time.time(),
                    "present": present,
                    "breathing_bpm": breathing,
                    "rssi": int(rssi),
                }
            return

        # RuView's motion bit is very sensitive on the live boards: a seated
        # person and multipath often read "active" forever. If this packet has a
        # fresh human breathing lock, classify it as still unless there is no
        # presence. Gross walking will lose the lock and return to active.
        motion = "still" if vital_says_human_present else (
            "active" if (motion_flag or motion_energy > 0.15) else (
                "still" if present else "none"
            )
        )
        # RuView's single-node n_persons is unreliable (its own issues confirm a
        # ÷2 subcarrier trick that produced the bogus "3"/"4"). A single SISO node
        # can only honestly say "someone is here" — NOT how many. So we report 1
        # when present. Real multi-person counting comes from the cross-node
        # localizer once the mesh supports it — never from one board guessing.
        occupancy = 1 if present else 0

        # Write into the shared scene in the canonical AEGIS shape → FusionEngine
        # picks it up and renders/hands-off automatically.
        scene = getattr(self.state, "latest_sensor_scene", None)
        if scene is not None:
            scene[spec.node_id] = {
                "node_id": spec.node_id,
                "room": spec.room or spec.name or spec.node_id,
                "zone": spec.zone,
                "floor": spec.floor,
                "world_pos": list(spec.world_position),
                "present": present,
                "motion": motion,
                "occupancy": occupancy,
                "presence_score": round(float(presence_score), 3),
                "motion_energy": round(float(motion_energy), 4),
                "breathing_bpm": breathing,
                "heart_bpm": heart,
                "fall": fall,
                "rssi": int(rssi),
                "confidence": round(float(presence_score), 2),
                "ts": now,
            }
        # Liveness (drives the online dot) + board health.
        live = getattr(self.state, "sensor_ingest_live", None)
        if live is not None:
            live[spec.node_id] = {"conn": addr, "ts": now}
        health = getattr(self.state, "sensor_health", None)
        if health is not None:
            health[spec.node_id] = {
                "fw": "ruview", "uptime": ts_ms // 1000 if ts_ms else 0,
                "heap": 0, "rssi": int(rssi), "ts": now,
                # The board's LAN IP — captured from where its UDP came from.
                # This is what lets AEGIS push OTA updates to it over WiFi.
                "ip": addr[0] if addr else "",
            }
        # Fall = a life-safety event → flag for the alert/brain layer.
        if fall:
            self._fire_fall(spec)

    def _fire_fall(self, spec) -> None:
        cb = getattr(self.state, "on_fall", None)
        if not cb:
            log.warning(
                "fall detected on sensor %s but no on_fall handler is wired — "
                "the alert was NOT raised", getattr(spec, "node_id", "?"),
            )
            return
        try:
            cb(spec)
        except Exception as e:  # noqa: BLE001
            # A fall is a life-safety event. Swallowing this silently would mean
            # a real fall never reaches the user — always log it as an error.
            log.error("fall handler failed for sensor %s: %s",
                      getattr(spec, "node_id", "?"), e, exc_info=True)


async def start_ruview_ingest(state, port: int = RUVIEW_UDP_PORT):
    """Bind the UDP ingest socket. Returns the transport (close on shutdown)."""
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(
        lambda: RuViewIngestProtocol(state),
        local_addr=("0.0.0.0", port),
        reuse_port=False,
    )
    return transport
