# Contributing to AEGIS

Thanks for looking. AEGIS is a local-first home security system: a FastAPI
backend, a React frontend, and an MCP server that lets an external agent watch
the house. Everything runs on your own machine.

Before anything else, please read [`SECURITY.md`](SECURITY.md) — if you have
found a vulnerability, do not open a normal issue.

---

## Setting up

### Requirements

- **Python 3.11.** Not 3.12+, not 3.14 — the pinned `numpy==1.26.4` has no
  wheels for newer interpreters and building it from source will ruin your
  afternoon.
- **Node 22** (or 20.19+; `jsdom` requires 22.22+, so 22 is the safe choice).
- macOS or Linux. AEGIS is developed on Apple Silicon; nothing is
  macOS-specific except the optional Apple Vision OCR path and the native
  notification banner.

### First run

```bash
git clone https://github.com/Alecthomas1456/AEGIS.git
cd AEGIS
./setup.sh
```

`setup.sh` creates `.venv` with python3.11, installs `requirements.txt`, installs
the vision stack (MediaPipe + InsightFace + ONNX Runtime), copies
`.env.example` to `.env`, installs frontend dependencies, and creates the `data/`
directories. Set `AEGIS_SKIP_ML=1` to skip the heavy vision installs — mock mode
does not need them.

```bash
./run.sh mock     # 4 synthetic cameras, no webcam, no hardware — start here
./run.sh          # live mode: your webcam + face recognition
./run.sh mcp      # just the MCP server on stdio
```

Both processes come up together and shut down together on Ctrl+C. The UI is at
<http://localhost:5173>, the API at <http://localhost:8000>.

**Develop in mock mode.** Live mode writes real faces and clips into `data/`, and
`data/` is git-ignored for a reason: it holds someone's home. Mock mode shares
the same database, so if you want a genuinely clean slate, point `DB_PATH` and
the `data/` paths in `.env` somewhere disposable.

### Optional extras

```bash
./setup.sh --recon              # local 3D reconstruction (ffmpeg, COLMAP, Brush)
./setup_firmware.sh             # arduino-cli toolchain for the ESP32 sketch
./scripts/setup_ruview_firmware.sh   # prebuilt ESP32-S3 CSI firmware
```

WiFi sensing hardware is documented in
[`docs/wifi-sensing-hardware.md`](docs/wifi-sensing-hardware.md).

---

## Running the tests

Everything must pass before a pull request. CI runs exactly these.

### Backend

```bash
.venv/bin/python -m pytest tests/ -q
```

492 tests, about 25 seconds, no network and no hardware required. A handful skip
if no OCR backend is installed; that is expected.

Eight of them need `scikit-learn` (colour clustering in the clothing and vehicle
attribute code). It is not in `requirements.txt` because the feature degrades
honestly without it, but you want it installed:

```bash
.venv/bin/pip install scikit-learn
```

Lint the Python with:

```bash
.venv/bin/ruff check .
```

### Frontend

```bash
cd frontend
npm run typecheck    # tsc --noEmit
npm run lint         # eslint .
npm run build        # tsc -b && vite build
npm test             # vitest run
```

---

## Code conventions

These are not style preferences. They are the reasons the codebase is
trustworthy, and a pull request that breaks them will get comments.

### Python

**Type hints everywhere.** Every function signature, including returns. The
codebase uses `from __future__ import annotations` and modern syntax
(`str | None`, not `Optional[str]`).

**No silent excepts.** This is the one that matters most. Never write:

```python
try:
    thing()
except Exception:
    pass
```

Catch what you can actually handle, log what you swallow, and surface what the
user needs to know. Where the codebase does use a broad catch it logs the
exception and marks it `# noqa: BLE001` so the choice is visible. A failure that
disappears in a home security system is a failure that gets someone burgled.

**Never fabricate data.** If a subsystem cannot do its job, it says so. The
pattern used throughout `backend/intel/` is to return
`{"available": False, "reason": ..., "hint": ...}` rather than a plausible
guess. No made-up confidence scores, no interpolated readings from hardware that
is not reporting, no "probably a person". If AEGIS tells you someone is at the
door, that has to be true.

**Validate at the boundary.** Every request body is a Pydantic model. Every
parameter that reaches SQL is bound, never interpolated. Every path derived from
user input is resolved and checked.

**Comments explain why.** The code already says what it does. Comments in this
repository exist to record the non-obvious decision — why the esp32 core is
pinned to 2.0.17, why scrypt needs `maxmem` raised, why the RuView feature packet
cannot be allowed into the link map. Keep that standard; delete comments that
merely restate the line below them.

**Keep the mock path clean.** Mock mode must run with no ML dependencies, no
camera and no hardware. Heavy imports are lazy for exactly this reason — do not
hoist `import mediapipe` to module scope.

### TypeScript / React

**Strict TypeScript.** No `any`, no `@ts-ignore` without a comment explaining
what you tried first. `npm run typecheck` must be clean.

**Tokens-only CSS.** Colours, spacing, radii and type scale come from the design
tokens. Do not write a raw hex value, a magic `padding: 13px`, or a one-off
border radius into a component. One accent colour, one radius system, one theme.
If you need a value that does not exist, add a token.

**Handle every state.** Loading, empty, and error are not optional. A component
that only renders the happy path is half a component.

**Accessibility is not a follow-up.** WCAG AA contrast, labels above inputs
(never placeholder-as-label), keyboard reachable, and motion that respects
`prefers-reduced-motion`.

**No fabricated UI either.** Do not render a placeholder number where real data
has not arrived. Show that it has not arrived.

### Commits

Conventional prefixes — `feat:`, `fix:`, `refactor:`, `docs:`, `test:`,
`chore:`. Small and focused beats one heroic commit. Never commit anything from
`data/`, a `.env`, or a credential.

---

## Pull requests

1. Branch off `main`.
2. Make the change, with tests. New behaviour needs a test; a bug fix needs a
   test that fails before your fix.
3. Run the full suite above — backend and frontend.
4. Describe what changed and, more usefully, *why*. If you made a judgement
   call, say so; that is the part a reviewer cannot reconstruct.

Small PRs get merged. Large ones get questions. If you are planning something
substantial, open an issue first so we can agree on the shape before you spend a
weekend on it.

## What AEGIS is not looking for

- Cloud sync, accounts, or anything that sends household data off the machine.
- A built-in LLM. AEGIS deliberately has no brain of its own; agents attach over
  MCP.
- Dependencies that are heavy, unmaintained, or exotic. Check
  `requirements.txt` / `package.json` first — the boring option is usually
  correct.
- Features that guess. See "never fabricate data" above.

## Licence

By contributing you agree that your contribution is licensed under the MIT
License, the same as the rest of the project. See [`LICENSE`](LICENSE), and
[`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md) for the obligations that
come with AEGIS's dependencies — in particular, the InsightFace `buffalo_l`
weights are **non-commercial research only** and are not covered by AEGIS's MIT
grant.
