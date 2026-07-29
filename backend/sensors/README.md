# `backend/sensors` — the WiFi CSI sensing layer

AEGIS's second sensing modality, alongside the cameras. A small mesh of ESP32-S3
boards watches how bodies disturb the WiFi channel and reports **who is in which
room, how many of them, and their breathing** — through walls, in the dark, in
rooms no camera covers.

This document is written so the layer can be debugged from it alone. It is
deliberately blunt about what is measured versus estimated, because half of this
module's history is bugs caused by presenting an estimate as a fact.

---

## 1. The one-paragraph summary

Boards run **RuView firmware** (MIT, built from source in `RuView/firmware/`),
do their DSP **on the board**, and stream finished results over **UDP to
`0.0.0.0:5005`**. `ruview_ingest.py` parses those packets into
`state.latest_sensor_scene`. Three times a second `main._fusion_broadcaster`
runs `people.RoomPeopleFusion.compute()` (how many people, in which room) and
then `fusion.FusionEngine.tick()` (turn that into `PersonObject`s on
`/ws/stream`). Nothing in this layer blocks: the ingest is a
`DatagramProtocol`, everything else is pure numpy over dicts.

---

## 2. Data path

```
ESP32-S3 board (RuView firmware, on-device DSP)
   │
   │  UDP  →  0.0.0.0:5005          ruview_ingest.RuViewIngestProtocol
   │            0xC5110001  raw CSI          → liveness only
   │            0xC5110002  vitals   ~1 Hz   → state.latest_sensor_scene[node]
   │            0xC5110007  link RSSI ~3 Hz  → state.rti_tracker.observe()
   │            0xC5110008  per-person vitals→ state.per_person_vitals[node]
   ▼
state.latest_sensor_scene          # node_id -> {present, motion, breathing…}
state.per_person_vitals            # node_id -> {count, people[]}
state.rti_tracker                  # RTITracker: link map + baselines + blobs
   │
   │  every 0.3 s  (main._fusion_broadcaster)
   ▼
people.RoomPeopleFusion.compute()  → state.room_people  {total, rooms[], tracks[]}
   │                                 → RoomCountMsg on /ws/stream
   ▼
fusion.FusionEngine.tick()         → PersonObject[] in a FrameMsg on /ws/stream
                                      (camera_id="wifi_fusion")
```

An alternative path exists for boards running **our own** `aegis_csi_node.ino`
firmware: they stream raw CSI over the `/ws/sensor-ingest` WebSocket into
`network_source.NetworkSensorSource`, and `pipeline.PerSensorPipeline` runs
`dsp.py` host-side to produce the same scene shape. It is **not** the default —
on-device extraction proved unreliable on this hardware — but the code path is
live and is what `mock_source.MockSensorSource` exercises.

### Who owns what

| File | Responsibility |
|---|---|
| `ruview_ingest.py` | UDP socket, packet parsing + validation, presence hold |
| `rti.py` | The Patwari RTI solver: link deltas → attenuation image → peaks |
| `rti_tracker.py` | Link map, per-link self-calibration, **persistence gate**, blob tracking |
| `people.py` | Per-room people COUNT + activity. The authoritative answer |
| `fusion.py` | Counts → `PersonObject`s; camera↔WiFi identity handoff |
| `localize.py` | Fallback energy/vitals localizer when there is no count data |
| `calibration.py` | Self-calibration readout + plain-English blocking list |
| `dsp.py` | Host-side CSI DSP (presence, motion, breathing, heart) |
| `pipeline.py` | Per-node task for WebSocket-fed (non-RuView) boards |
| `kalman.py` | Constant-velocity position smoother |
| `occupancy.py` | Long-term per-zone occupancy baseline + anomaly score |
| `gait.py` | Camera-supervised WiFi signature enrollment (opt-in matching) |
| `mock_source.py` | Scenario-driven simulator (`is_mock: true` end to end) |
| `source.py` / `network_source.py` | Source ABC + queue-backed WebSocket source |
| `discovery.py` / `tokens.py` / `wifi_memory.py` | mDNS advert, device tokens, saved WiFi |

---

## 3. Packet formats

All packets are **little-endian, packed (no alignment padding)** — every format
string starts with `<`. The magics are quoted from the firmware.

Every one is length-validated *before* `struct.unpack`. A mismatch is dropped
and logged at WARNING naming the packet type and expected vs actual size,
rate-limited to once per `_WARN_EVERY_S` (15 s) per distinct problem.

### 3.1 `0xC5110001` — raw CSI frame (~20 Hz)

```
u32 magic; u8 node_id; ...I/Q payload
```

Only the first 5 bytes are read. CSI starts flowing from boot while vitals only
appear after RuView's ~60 s on-device calibration, so this is used **purely to
mark a board online** — it never writes presence. `_handle_csi_liveness`.

### 3.2 `0xC5110002` — vitals (~1 Hz, 32 bytes exactly)

`_VITALS = struct.Struct("<IBBHIbB2xffII")`

| Field | Type | Notes |
|---|---|---|
| `magic` | u32 | `0xC5110002` |
| `node_id` | u8 | RuView node id, 1..254; maps to a `SensorSpec.ruview_node_id` |
| `flags` | u8 | bit0 presence, bit1 fall, bit2 motion |
| `breathing_bpm` | u16 | × 100 |
| `heartrate_bpm` | u32 | × 10000 |
| `rssi` | i8 | board→AP RSSI, *not* a sensing signal |
| `n_persons` | u8 | **ignored** — see §5 |
| — | 2 pad | |
| `motion_energy` | f32 | drives the sustained-motion gate |
| `presence_score` | f32 | ~1.0 = empty, higher = disturbed |
| `ts_ms` | u32 | ms since board boot — **never** an epoch (see §7) |
| `reserved` | u32 | |

### 3.3 `0xC5110007` — board-to-board link RSSI (~3 Hz)

```
header  _LINK_HDR = "<IBBHQ"   (16 bytes)   magic, node_id, n_links, pad, local_mac(u64)
entry   _LINK_ENT = "<Qb3x"    (12 bytes)   peer_mac(u64), rssi(i8), 3 pad
total   16 + 12 × n_links      → 28, 40, 52, ... NEVER 48
```

Emitted by our addition to RuView's `main.c` (`rv_link_report_cb`), fed from the
per-peer RSSI its ESP-NOW time beacons already carry. This is the RTI input.

### 3.4 `0xC5110003` — LEGACY link report ⚠️

The same layout as `0xC5110007`. It is still accepted **only when structurally
exact**, so a rolling re-flash doesn't black out the mesh.

> **This magic collides with RuView's own 48-byte ADR-069 feature-vector
> packet.** Parsing one as a link report produced garbage 64-bit MACs, inflated
> `mac_to_node` to ~1908 entries, corrupted the link matrix, and put phantom
> people all over the house (2026-06-02). The structural checks below are the
> guard. A packet on the legacy magic that fails them is dropped **silently**
> (debug only) because RuView emits feature packets continuously; a packet on
> our own `0xC5110007` that fails is a real mismatch and is warned about.

Structural checks, all required:
`1 ≤ n_links ≤ 8` · `len(data) == 16 + 12·n_links` (so never 48) ·
`1 ≤ node_id ≤ 254` · `0 < local_mac < 2^48` · at least one peer with
`0 < peer_mac < 2^48` and `-110 ≤ rssi ≤ 0`.

### 3.5 `0xC5110008` — per-person vitals

```
header  _PERSON_HDR = "<IBBH"  (8 bytes)   magic, node_id, n_persons, pad
entry   _PERSON_ENT = "<HIBx"  (8 bytes)   breathing×100(u16), heart×10000(u32),
                                           subcarrier(u8), pad
total   8 + 8 × n_persons      (exact)
```

RuView's edge tier already computes per-person vitals internally
(`EDGE_MAX_PERSONS = 4`) but only transmitted the aggregate; we added the emit.
On receipt the host clusters heart rates **within this one board** at
`HR_TOL = 8 bpm`, because RuView's subcarrier grouping over-splits a single body
into several near-identical rates. Rates outside 40–180 bpm are discarded.

---

## 4. Real vs estimated

Everything this layer emits carries `is_estimate: true`. That is not modesty —
no WiFi output is a direct observation.

| Output | Status | Why |
|---|---|---|
| Board is online | **Real** | A packet arrived from its IP |
| RSSI, `presence_score`, `motion_energy` | **Real** | Measured on the board |
| Link RSSI drop | **Real** | Measured, per link |
| Presence (someone is here) | **Reliable estimate** | The core competence of CSI |
| Breathing rate | **Reliable estimate when still** | Chest displacement is a large, slow, narrowband signal |
| Room attribution | **Estimate** | Strongest sustained breathing lock wins; walls bleed |
| People count | **Estimate, `approx` at ≥2** | See §5 |
| RTI position | **Estimate ±1–2 m** | Needs ≥4-6 well-spread boards to be worth trusting |
| Heart rate | **Rough — do not trust** | Labelled "~ rough" in the UI; real HR needs an mmWave module (MR60BHA2). RuView's README says the same |
| Person identity | **Camera-derived only** | WiFi-alone gait ID is off by default and capped at 0.55 confidence |
| Body pose / skeleton | **Not available** | Camera-only. A 1×1 SISO radio cannot produce keypoints. The 3D figure is a synthesised standing pose at an estimated position |
| Anything from `mocksensor://` | **Simulated** | Carried as `is_mock: true` on the room, the person and the `PersonObject` |

### `evidence`

Every emitted person carries an `evidence` list naming the signals behind it:

| Token | Meaning |
|---|---|
| `breathing` | A clean human-band respiration lock |
| `vitals` | A heart rate was resolved (rough) |
| `motion` | Sustained motion energy above `_MOVE_E` |
| `rti` | A persistence-confirmed radio-tomographic blob |
| `link_drop` | ≥2 disturbed board-to-board links crossed that blob |
| `coasting` | An RTI blob currently held on its TTL with no fresh image support |
| `camera` | A camera confirmed this identity (source becomes `fused`) |

---

## 5. The counting rules (and why they are what they are)

Every rule here exists because its absence shipped a bug.

1. **Never compare heart-rate values across boards.** The same body reads a
   different rate on every board (68 at the table, 88 in the kitchen, 60 in the
   living room — a real capture). Clustering those turned one user into three
   phantom people. Boards resolve co-located people *internally*; across boards
   we take the **max**, never the sum, never a value cluster.
2. **A person is a persistent, coherent source.** Evidence must be sustained
   over a rolling window: a breathing lock (`_PERSON_MIN` = 0.32 of `_LOCK_WIN`)
   or sustained motion (`_MOVER_MIN` = 0.45 of `_MOVE_WIN`). Picking up a cup
   spikes for 1–2 ticks and never reaches either. Walking clears it in ~1.5 s.
3. **Echo suppression.** The room someone is in = the board with the **strongest
   lock**, not the loudest signal (a still body gets absorbed into each board's
   baseline, so raw signal picks the wrong room). A far board catching a
   flickery echo of the same heartbeat only becomes a second person if its lock
   strength clears `_STRONG_LOCK` (0.6) **and** `_ECHO_RATIO` (0.6) × the best.
4. **Leaving a room clears it instantly**; leaving the *house* is held for
   `_COUNT_HOLD_S` so one dropped packet doesn't blink the count.
5. **Track keys are room-independent** (`f{floor}#{slot}`). Room-scoped keys
   flipped every tick as the strongest board changed, and the frontend's 2.5 s
   person TTL turned that into a pile of ghost figures.
6. **Track ids are `crc32`, not `hash()`.** Python salts string hashing per
   process, so ids silently changed identity on every restart.
7. **Confidence is computed, never assigned.** It was once hard-coded to 0.85
   and the user caught it. See §6.

**Honest ceiling:** two people in the *same* room are separated only as well as
one board's subcarrier grouping manages, and two people with near-equal heart
rates merge into one. Counts ≥2 are surfaced as `~N` (`approx: true`).

---

## 6. Multi-person RTI

`rti.py` solves the standard Patwari/Wilson radio-tomographic inverse:

```
x = (WᵀW + λI)⁻¹ Wᵀ Δr
```

`W[link, cell]` is the elliptical weight (a cell affects a link when it sits
inside the ellipse with the two boards at the foci), `Δr` is the per-link RSSI
drop below that link's own learned clear level, and `x` is the attenuation
image. Peaks are people.

Multi-target extraction was **removed** once because reporting raw image peaks
produced phantoms. It is back, behind four independent gates:

1. **Input gate** — if no link dropped by `MIN_LINK_DROP` (1.2 dB), the room is
   empty; image nothing. Scale-invariant.
2. **Non-maximum suppression** at `NMS_RADIUS_M` (1.6 m) — one body cannot
   become two blobs.
3. **Focus gate** — a second peak must be at least `SECONDARY_FOCUS_RATIO`
   (0.6) as *concentrated* as the first. A single body at the centre of a
   symmetric board ring produces side lobes at ~95 % of the peak's **height**
   (so no height ratio can reject them) but only ~30–50 % of its **focus**. Two
   real bodies score comparable focus to each other.
4. **Persistence gate** — `rti_tracker._PERSIST_K` (3) consecutive solves within
   `_PERSIST_RADIUS_M` (1.2 m) before a candidate is ever reported. This is the
   anti-phantom mechanism; the naive version that lacked it is exactly what
   produced phantom people.

Confirmed blobs are tracked frame to frame by nearest neighbour + a per-blob
`KalmanCV2D`, and **coast** (Kalman-held, confidence decaying) for `_BLOB_TTL_S`
when they lose image support, rather than blinking out.

### Blob confidence

Derived from three measured quantities — no constant:

```
focus_term   = clamp((focus - FOCUS_FLOOR) / (FOCUS_GOOD - FOCUS_FLOOR), 0, 1)
link_term    = clamp((links_supporting - 1) / 3, 0, 1)
persist_term = clamp(hits / (2 · _PERSIST_K), 0, 1)

confidence   = 0.15 + 0.35·focus_term + 0.25·link_term + 0.25·persist_term
             × (1 - time_since_last_hit / _BLOB_TTL_S)     # while coasting
             capped at 0.95
```

Peak *height* is deliberately excluded: it scales with how much a body happens
to attenuate, so a strong-but-smeared blob would score high on it. SNR is used
as an accept/reject gate in `locate_peaks`, not as a score.

### Hardware needed for it to be trustworthy

| Boards | Links | What is honest |
|---|---|---|
| 1 | 0 | Presence + breathing in that board's room. No position |
| 2 | 1 | Presence. One link is a *line* of possible positions, not a fix |
| 3 | 3 | **ONE** mover to roughly ±1–2 m. Cannot separate two bodies |
| 4–5 | 6–10 | One mover more reliably; two only when far apart |
| **6+** | **15+** | Two movers to ±2 m — the point where multi-person is worth enabling |

`MULTI_PERSON_MIN_LINKS = 6`. Below it the tracker **refuses to multi-target**
and degrades to a single blob, whatever `wifi_rti_max_people` says. Boards must
be **spread around the room, not clustered on one wall** — the links have to
actually cross for the intersections to be distinct.

Also true: **RTI only sees movers.** A person who holds still has their blocked
link absorbed into that link's own clear-level baseline and fades from the
image. That is by design (it is what makes the system self-calibrating with no
empty room). Still people are counted by the breathing-lock path in `people.py`.
The two are complementary; neither replaces the other.

### Enabling it

`runtime.wifi_rti_enabled` (default `false`) turns RTI on at all.
`runtime.wifi_rti_max_people` (default **1**) is the multi-person opt-in. At the
default, behaviour is identical to before multi-target extraction returned.
Above 1, `fusion._rti_supplement` may add a person the breathing-lock count
missed — but only if the blob is persistence-confirmed, scores ≥ 0.60
confidence, and sits ≥ 2.5 m from every person already counted.

---

## 7. Self-calibration

**There is no manual calibration and no "Calibrate" button.** Two models learn
themselves from ordinary life:

* **Per board** — `people.RoomPeopleFusion` tracks each board's quiet-floor
  presence score and counts samples toward `_MATURE_CLEAR` (50 ≈ 15 s at the
  0.3 s tick). It also detects a sustained baseline shift ("you moved a chair")
  and re-adapts.
* **Per link** — `rti_tracker` keeps a rolling `_HIST_LEN` (160) samples per
  link and takes its clear level as the `_BASE_PCT` (80th) percentile — that
  link's own unobstructed moments. Independent per link, so it calibrates while
  the house is occupied and a dog is wandering around. **This replaced a design
  that required an empty room**, which the user could never actually provide.

`calibration.CalibrationStatus(state, cfg).snapshot()` reports:

```python
{
  "overall_pct": 72, "ready": False,
  "per_link": [{"a": 1, "b": 2, "samples": 9, "needed": 16, "mature": False}, ...],
  "per_node": [{"node_id": "table", "room": "Dining room",
                "baseline_samples": 36, "needed": 50, "mature": False,
                "last_seen": ..., "age_s": 0.3, "reporting": True,
                "placed": True, "is_mock": False}, ...],
  "rti": {"links_mature": 0, "links_total": 15, "geometry_known": True,
          "geometry_source": "house_placement", "nodes_placed": 3,
          "solver_ready": True, "multi_person_capable": True,
          "links_for_multi_person": 6},
  "blocking": ["Kitchen has not been heard from in 4 minutes.", ...],
  "eta_hint": "about 20 seconds of normal activity left — no need to leave...",
  "manual_calibration_required": False,
}
```

`blocking` is the point: plain-English statements of exactly what is missing, so
the UI shows *that* instead of a percentage the user can't act on. A board that
has gone quiet counts as **0 %**, never averaged away behind healthy boards.

`geometry_source` is `house_placement` (boards dragged into position in the
House view), or `unplaced`. `RTITracker.estimate_geometry()` can refine the
layout by classical MDS over link RSSI + Kabsch alignment, but only when
explicitly invoked (`POST /api/sensors/rti/autoposition`), so it is never
claimed as the source.

---

## 8. Constant table

### `rti.py` — the solver

| Constant | Value | Rationale |
|---|---|---|
| `MIN_LINK_DROP` | 1.2 dB | A body drops a link several dB; empty-room noise is well under 1 dB. The scale-invariant "is anyone there" gate |
| `NMS_RADIUS_M` | 1.6 m | Width of one body's blob at this board count. Two people closer than this are not separable and correctly merge |
| `PRIMARY_REL_FLOOR` | 0.70 | Explicit for symmetry; the first peak *is* the maximum |
| `SECONDARY_REL_FLOOR` | 0.45 | A 2nd+ peak's minimum height vs the primary. Was 0.70 for every peak, which is why only one blob was ever emitted |
| `MIN_PEAK_SNR` | 4.0 | Peak vs the image's own robust background floor. Measured: a real body scores 44+, a noise-only image ~0. A wide separator, not a tuned threshold |
| `FOCUS_FLOOR` / `FOCUS_GOOD` | 0.15 / 0.45 | Bounded blob-concentration scale. Measured: a 2-link smear ~0.2, a well-crossed 6-board image ~0.45 |
| `SECONDARY_FOCUS_RATIO` | 0.6 | The real one-body-into-two guard. Measured: true peak focus 0.45 with lobes at 0.22/0.14; two real bodies at 0.22/0.26 |
| `LINK_SUPPORT_DROP_DB` | 1.2 dB | Same gate as the input, so "how many links support this blob" is an honest count |
| `res` (grid) | 0.3 m | Set by `rti_tracker.set_layout`. Finer buys nothing at this link count |
| `ellipse_width` | 0.5 m | Patwari's excess-path-length model |
| `reg` (λ) | 80.0 | Heavy Tikhonov regularisation — few links, very ill-conditioned |

### `rti_tracker.py` — calibration + the persistence gate

| Constant | Value | Rationale |
|---|---|---|
| `_HIST_LEN` | 160 | ~1 min of per-link history to draw the clear percentile from |
| `_BASE_PCT` | 80 | The link's unobstructed level = its own quiet moments |
| `_MIN_HIST` | 16 | ~5 s before a link is trustworthy. No step-out required |
| `_PERSIST_K` | **3** | **THE anti-phantom gate.** ~1 s of coherent evidence at 3 Hz. A walker clears it; a transient never does |
| `_PERSIST_RADIUS_M` | 1.2 m | How far a candidate may wander between solves |
| `_ASSOC_RADIUS_M` | 1.8 m | Wider for confirmed blobs — a known person may move faster than a candidate may wander |
| `_BLOB_TTL_S` | 2.5 s | Coast time before a lost blob is dropped, so figures don't blink |
| `_CANDIDATE_MISS_LIMIT` | 2 | Small, so a flicker can never accumulate to confirmation over minutes |
| `MAX_TRACKED_BLOBS` | 6 | Above ~6 the inverse is resolving noise, not people |
| `MULTI_PERSON_MIN_LINKS` | 6 | ≥4-6 boards. Below this the tracker refuses to multi-target |

### `people.py` — counting

| Constant | Value | Rationale |
|---|---|---|
| `_HUMAN_BR_MIN/MAX` | 7 / 24 br-min | Human respiration band; the key filter on what may be counted |
| `_PET_BR` / `_PET_HR` | 26 / 130 | Pet-rate vitals are tagged and excluded. Biased to "person" — mislabelling a human in a security system is the worse error |
| `_MOVE_E` | 0.30 | Sustained motion energy for "moving". RuView's raw motion bit flickers "active" on a perfectly still seated person |
| `_LOCK_WIN` / `_MOVE_WIN` | 16 ticks (~5 s) | Rolling evidence windows |
| `_PERSON_MIN` | 0.32 | Rolling evidence to BE a person. **The cup-pickup gate** |
| `_MOVER_MIN` | 0.45 | Sustained-motion fraction for a walker with no breathing lock |
| `_STRONG_LOCK` | 0.6 | Absolute lock strength for an independent 2nd-room person |
| `_ECHO_RATIO` | 0.6 | Below this fraction of the strongest board = an echo, not a person |
| `_DOM_PERSIST` | 4 ticks | Room-switch hysteresis, so sitting doesn't flip rooms |
| `_COUNT_HOLD_S` | 8.0 s | Down-hold when the whole floor empties (left the house) |
| `_RAISE_PERSIST` | 2 ticks | Anti-spike on the way up |
| `_FRESH_S` | 8.0 s | A reading older than this is not used |
| `_MATURE_CLEAR` | 50 samples | ~15 s before a board's baseline is trustworthy |
| `_SHIFT_ABS` / `_SHIFT_REL` | 0.25 / 0.18 | Baseline shift that means the room changed (furniture moved) |
| `_ADAPT_SHOW_S` | 40 s | How long "adapting" stays visible |

### `ruview_ingest.py`

| Constant | Value | Rationale |
|---|---|---|
| `RUVIEW_UDP_PORT` | 5005 | Provisioned into the board's NVS at flash time |
| `_PRESENCE_HOLD_S` | 12.0 s | RuView's presence flag flickers and its baseline absorbs a still person. We can't edit its DSP, so we add resilience here |
| `_VITAL_HOLD_S` | 10.0 s | Stops the bpm blinking between 1 Hz packets |
| `_SCORE_PRESENT_FACTOR` | 1.6 | `presence_score` above this × the node's running clear floor = present, even if the boolean flag dropped |
| `_HUMAN_BREATH_MIN/MAX` | 6 / 24 | A fresh human-band lock counts as presence (the seated-at-table case) |
| `HR_TOL` | 8 bpm | Within-board clustering. RuView over-splits one body across subcarriers |
| `_WARN_EVERY_S` | 15.0 s | Malformed-packet warning rate limit — 20 Hz of bad packets must not be 20 warnings/s |

### `dsp.py` — host-side CSI (mock + `csiws://` path)

| Constant | Value | Rationale |
|---|---|---|
| `_BAND_SNR_BREATH` | 3.0 | Peak vs the median of the respiration band |
| `_BAND_SNR_HEART` | 2.5 | Same for the cardiac band |
| `_BROADBAND_SNR` | 4.5 | **Peak vs the median of the WHOLE spectrum.** Band-only gating let pure Gaussian noise through as a plausible bpm — fabricated data. Measured over 60 noise windows: noise peaks at a broadband ratio ~3.2, a real tone buried at 0.8:1 amplitude still scores ≥6.3 |
| breathing band | 0.1–0.6 Hz | 6–36 breaths/min |
| cardiac band | 0.8–2.0 Hz | 48–120 bpm |
| min window | 8 s / 10 s | Breathing / heart. Shorter is not honestly resolvable |

### `pipeline.py`, `fusion.py`, `kalman.py`, `calibration.py`

| Constant | Value | Rationale |
|---|---|---|
| `pipeline._SCORE_ALPHA` | 0.35 | Presence-score EMA. Raw CSI variance is jittery; a person doesn't blink in and out |
| `pipeline._PRESENCE_HOLD_S` | 4.0 s | Presence hold after the last confident detection |
| `pipeline._OFFLINE_AFTER_S` | 8.0 s | Watchdog: mark offline and CLEAR the room, so the UI never freezes on stale "LIVE" data |
| `fusion.WIFI_TRACK_BASE` | 900 000 | Reserved id range so WiFi tracks never collide with camera track ids |
| `fusion._TRACK_TTL_S` | 4.0 s | Stale tracks are dropped, and their bound identity with them, so a new person never inherits the last one's name |
| `fusion._IDENTITY_CONFIRM_TTL_S` | 180 s | How long a camera-confirmed identity rides a WiFi track with no re-confirmation, confidence decaying, before reverting to unknown |
| `fusion.HANDOFF_TTL_S` | 25 s | Zone-level camera identity memory |
| `fusion._RTI_EXTRA_MIN_CONF` | 0.60 | Confidence floor for RTI to ADD a person |
| `fusion._RTI_EXTRA_MIN_SEP_M` | 2.5 m | Separation floor from everyone already counted |
| `kalman._Q_STILL` / `_Q_MOVING` | 0.004 / 0.06 | Adaptive process noise: a seated person is rock-steady, a walker is tracked. Measured: sitting jitter ±0.4 m → ±0.09 m |
| `kalman._R_MEAS` | 0.6 | Measurement distrust |
| `calibration._NOMINAL_TICK_HZ` | 3.0 | Only used to phrase an ETA. No decision depends on it |
| `calibration._NODE_STALE_S` | 12.0 s | A board silent this long is "not reporting" |
| `calibration._READY_PCT` | 95 | A couple of late samples shouldn't hold "ready" hostage |

---

## 9. Debugging

| Symptom | Look at |
|---|---|
| Board shows offline | `GET /api/sensors` → `online`/`streaming`; `state.sensor_ingest_live`. Check the board's LAN IP in `state.sensor_health[node]["ip"]` |
| Board online, nothing detected | `state.latest_sensor_scene[node]` — is `present` ever true? Is `presence_score` moving? RuView calibrates on-device for ~60 s after boot |
| Nothing parses at all | Watch for `aegis.sensors.ruview` WARNINGs. `state.ruview_packet_stats["counts"]` is keyed `magic/lenN` — if you see a magic/length pair the code doesn't expect, the firmware layout has changed |
| Phantom people | Check `blob["evidence"]` and `hits`. Confirm `wifi_rti_max_people` is 1. Check `rti_tracker.status()["blobs_tracked"]` vs `blobs_confirmed` |
| "N boards" is absurd | The magic collision is back. `len(set(rti_tracker.mac_to_node.values()))` is the honest board count; the structural checks in `_handle_link_report` are the guard |
| One person shows as several | `state.room_people["rooms"]` — which rooms claim a count, and at what `strength`? Echo suppression is `_STRONG_LOCK` / `_ECHO_RATIO` |
| Figures pile up in the 3D view | Track-key stability. `state.room_people["tracks"]` keys must be `f{floor}#{slot}` and constant for a stationary person |
| Calibration stuck | `calibration_snapshot(state)["blocking"]` says exactly what is missing |

Useful endpoints: `/api/sensors`, `/api/sensors/people`, `/api/sensors/learning`,
`/api/sensors/rti`, `/api/sensors/occupancy`.

---

## 10. Tests

```bash
.venv/bin/python -m pytest tests/test_ruview_ingest.py tests/test_rti.py \
                           tests/test_people_count.py tests/test_sensor_dsp.py -v
```

* `test_ruview_ingest.py` — every packet type round-tripped through `struct.pack`
  with formats written out **literally** (not imported), so editing a `Struct`
  fails the tests. Includes the 48-byte ADR-069 collision regression and
  malformed/short-packet rejection.
* `test_rti.py` — synthesised link observations from an *independent* forward
  model; single- and two-body recovery tolerances; the persistence gate rejecting
  a single-frame spike; multi-person refusal below the link threshold.
* `test_people_count.py` — scripted scenarios (empty → sits → second person →
  both leave; cup pickup; settled furniture; pet; through-wall bleed), plus the
  `FusionEngine` emission contract and the calibration readout.
* `test_sensor_dsp.py` — breathing/heart recovery at known frequencies, and 200
  pure-noise windows that must all return `None` rather than a fabricated bpm.

---

## 11. Known limits — state these, don't work around them

* Two people in the same room with near-equal heart rates merge into one.
* Two people in *different* rooms need genuinely strong independent locks; faint
  echoes stay one person. Erring toward one is deliberate — **a false person is
  worse than a missed one**.
* Heart rate is rough. It needs an mmWave module to be trustworthy.
* Body pose, gestures and identity are camera capabilities. WiFi does not do them.
* A perfectly static person eventually fades from RTI by construction; the
  breathing-lock path is what keeps them counted.
* Position accuracy is capped by whether the boards' `world_position` matches
  where they physically are. Nothing in software can fix a mis-placed board.
