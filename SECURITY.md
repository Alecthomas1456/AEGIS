# Security policy

AEGIS watches a home. A bug in it is not an inconvenience — it is a camera feed,
a face database and a floor plan of where someone lives. Please treat findings
accordingly, and so will I.

## Reporting a vulnerability

**Use GitHub's private vulnerability reporting**, which keeps the report
confidential until there is a fix:

> [Security → Report a vulnerability](https://github.com/Alecthomas1456/AEGIS/security/advisories/new)

If private reporting is unavailable to you, open a normal issue that says only
*"security report, please open a private channel"* — no details — and I will
follow up.

**Please do not** file a public issue with reproduction steps for an
unauthenticated data-disclosure or remote-code-execution bug.

### What helps

- The version or commit you tested.
- Whether AEGIS was on loopback or reachable from the LAN.
- What an attacker gets: read a feed? read the database? execute code? and from
  where — same machine, same LAN, or the internet?
- A minimal reproduction. A curl command beats a paragraph.

### What to expect

This is a personal project maintained by one person, so I will not pretend to a
24-hour SLA. Realistically: acknowledgement within a week, an assessment within
two, and a fix for anything that exposes household data prioritised over
everything else. I will credit you in the release notes unless you would rather
I did not.

### Scope

In scope: this repository — the FastAPI backend, the React frontend, the MCP
server, the onboarding/flashing path, and the auth layer.

Out of scope: vulnerabilities in third-party dependencies (report those
upstream, though do tell me if AEGIS pins a vulnerable version); the security of
the public OpenStreetMap, Nominatim or Esri endpoints; anything that requires
already having a shell on the host, since at that point the game is over.

---

## Security model

Being honest about this matters more than sounding impressive.

### What AEGIS does

**Everything stays local.** There is no AEGIS cloud, no telemetry, no account.
Video, faces, embeddings, clips and the world model live in `data/` on your
machine and are never uploaded. Outbound network traffic happens only for things
you switch on: map tiles and geocoding in the map view, Telegram alerts if you
configure a bot token, an incident webhook if you set a URL, and one-time model
downloads on first run.

**No language model of its own.** AEGIS does not call an LLM. An external agent
connects over MCP and is woken by incidents; the reasoning lives on the other
side of that boundary, under your control.

**A passcode is required.** On first run AEGIS demands you set a household
passcode. It is stored as an `scrypt` hash (`N = 2^15`, `r = 8`, `p = 1`, 32-byte
key, 16-byte random salt) in `data/auth.json`, written with `0600` permissions.
A verification takes 60–90 ms, which is deliberate. The plaintext passcode is
never stored and never returned.

**Everything is authenticated by default.** The auth middleware rejects requests
without a valid principal. The only unauthenticated routes are `/health` and the
three endpoints needed to log in or bootstrap. `/docs`, `/redoc` and
`/openapi.json` are loopback-only. `require_auth_local` defaults to true, so even
localhost must present a passcode.

**Agent tokens are separate from browser sessions.** API tokens are
`aegis_`-prefixed 32-byte URL-safe random values, shown exactly once at mint
time, compared in constant time (`hmac.compare_digest`) against every known token
so a timing side-channel does not leak a prefix. Browser sessions are separate
cookies with a 30-day TTL, and changing the passcode invalidates all of them.

**Sensor nodes are token-gated.** Each ESP32 node is flashed with its own auth
token; the CSI ingest endpoint checks it. WiFi passwords used during flashing
live only in a temporary build directory that is deleted in a `finally` block —
they are not written to the database or the logs.

**Deletion means deletion.** Recycle-bin entries are purged on a retention
schedule, and capture retention is configurable down to zero.

### What AEGIS does not do

**No TLS by default.** The backend speaks plain HTTP. Anyone who can observe
your LAN traffic can read frames, events and session cookies in transit. This is
the single biggest limitation. If your threat model includes an untrusted
network — a shared flat, a rented house, a guest VLAN you do not control — put
AEGIS behind a reverse proxy with a certificate (Caddy will do this in about four
lines) and do not expose it directly.

**It binds `0.0.0.0`, deliberately.** `run.sh` binds all interfaces because the
ESP32 sensor nodes have to reach the CSI ingest endpoint over the LAN. That means
AEGIS is reachable from every device on your network, not just localhost. It is
authenticated, but it is *reachable*. If you do not use WiFi sensing, change the
bind address to `127.0.0.1`.

**It assumes the LAN is not hostile.** The model is "my home network, my
devices". There is no rate limiting on login, no account lockout, no mTLS
between nodes and backend, and no protection against an attacker who is already
inside your network and patient.

**Never expose it to the internet.** Do not port-forward AEGIS. Do not put it on
a public IP. If you need remote access, use a VPN or a tunnel that terminates TLS
and authenticates before traffic reaches AEGIS — Tailscale, WireGuard, or an
authenticating reverse proxy.

**`data/` is not encrypted at rest.** Faces, clips, the SQLite database and the
3D scan of your home are readable by anything running as your user. Full-disk
encryption (FileVault, LUKS) is the answer; AEGIS does not implement its own.

**Model downloads are unpinned.** Weights are fetched over HTTPS from Google and
InsightFace on first use, without checksum verification. You are trusting those
hosts and your TLS chain.

### If you run AEGIS on someone else's behalf

Face recognition of identifiable people is regulated in a lot of places — GDPR
treats face templates as biometric data, and several US states have their own
rules. AEGIS is built for a household watching its own home. Pointing it at a
public space, a workplace, or a shared building is your legal problem, not a
technical one, and this project takes no position beyond: get consent.

## Reporting a privacy problem

A leak of household data is a security bug. Report it the same way.
