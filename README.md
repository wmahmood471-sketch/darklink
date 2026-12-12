# Going Dark — prototype (Phase 1 relay + Phase 2 web interface)

Decentralised emergency reporting that is meant to keep working when the
internet, cellular networks and power infrastructure fail. Phase 1 is the
store-and-forward relay over Reticulum/LXMF. Phase 2 adds an offline,
responsive web interface served by each node: report creation and feed, an
offline map, a network view and a QR code fallback.

> **Safety notice.** Reports are unverified community information. This
> prototype does **not** guarantee that any message is delivered, and it does
> not guarantee the safety of any location or route.

## Verification status

| Item | Status |
|---|---|
| Report model, validation, SQLite storage, relay rules | Unit tests written (`tests/test_report.py`, `test_storage.py`, `test_relay.py`, `test_cli.py`, `test_rns_config.py`) |
| A → B → C over real Reticulum + LXMF | **Localhost simulation only, currently failing intermittently** (see below): three processes on one computer over TCP `127.0.0.1` (`tests/test_lxmf_simulation.py`, `python -m going_dark.simulation`) |
| Device-to-device (separate phones/laptops, hotspot, LoRa) | **Not verified.** No physical device testing has been done |
| Android / iOS / Windows | **Not tested** |
| Phase 2 web UI + JSON API | Integration tests against a real local HTTP server (`tests/test_web.py`); layout and flows checked in headless Chrome at phone/tablet/desktop sizes. Safari not checked automatically |
| QR encoder | Decoded by an independent reader in `tests/test_qr.py` (reader checked against `segno`). **Phone-camera scanning not verified** |

**Test runs, 2026-12-12** (macOS, Python 3.15.2, rns 1.6.2, lxmf 1.3.2,
pytest 9.2.0, fresh virtualenv):

* Without Reticulum (`GOING_DARK_SKIP_RNS=1`): 246 passed, 12 skipped.
* Full suite: 247 passed, 11 skipped. The 11 skips are optional
  cross-checks against `segno`, which was not installed.
* `test_lxmf_simulation.py` (real Reticulum/LXMF, localhost) run 3 times in a
  row: **2 passed, 1 failed** (timed out after ~93 s). The networking test is
  **flaky**, and a single green run does not prove anything.

Earlier failures of the same test (also seen on the Phase 1 commit, so the
problem predates Phase 2) had two forms. Once, node B dropped A's report with
`LXMF signature not validated`: the message arrived before B had processed
A's announce, and the retry, which waits for the 60 s ACK timeout, did not
get through before the test's 90 s timeout. Once, A → B worked but C never
received the report. The root cause has **not** been fixed. See
[docs/LIMITATIONS.md](docs/LIMITATIONS.md).

## What Phase 1 contains

```
going_dark/
  report.py          Emergency report model (help / hazard / resource), validation, JSON wire format
  storage.py         SQLite: reports (de-duplicated by UUID), peers, per-peer delivery state, expiry purge
  relay.py           Transport-agnostic store-and-forward rules (RelayNode)
  lxmf_transport.py  Reticulum + LXMF adapter (identity, announces, DIRECT delivery, application ACKs)
  scheduler.py       Single-thread deadline scheduler used for ACK timeouts
  rns_config.py      Writes a per-node Reticulum config (explicit TCP interfaces, no shared instance)
  node.py            CLI: init / run / report / list / peers
  simulation.py      A -> B -> C localhost simulation driver
tests/               pytest suite
docs/LIMITATIONS.md  Technical limitations and open risks
```

### Report format (wire version 1)

```json
{
  "v": 1,
  "id": "2f1c7a1e-4b0e-4a59-9b1f-0d7c9b1e2a11",
  "category": "help",
  "text": "2 people trapped, need water",
  "lat": 51.5007, "lon": -0.1246,
  "created_at": 1797000000,
  "expires_at": 1797086400,
  "hop_trail": ["A", "B"]
}
```

| Field | Rule |
|---|---|
| `id` | canonical UUID; the de-duplication key |
| `category` | `help`, `hazard` or `resource` (input is case-insensitive) |
| `text` | 1–280 characters after trimming; no control characters except newline/tab |
| `lat`, `lon` | optional; both or neither; WGS84 range; finite |
| `created_at`, `expires_at` | integer Unix seconds; lifetime 60 s – 7 days; `created_at` may be up to 10 min in the future (clock skew) |
| `hop_trail` | 1–16 node labels (`[A-Za-z0-9_.-]`, ≤32 chars); each relay appends its own label |
| whole report | ≤ 2048 bytes as UTF-8 JSON; unknown fields are rejected |

### How relaying works

1. Each node runs its own Reticulum instance (`share_instance = No`) with a
   persistent identity and one LXMF delivery destination, announced with the
   node label as display name.
2. When a node hears an `lxmf.delivery` announce it records the sender as a
   peer and immediately offers it every stored, unexpired report the peer does
   not have.
3. Reports are sent as LXMF `DIRECT` messages (over a Reticulum link). The
   LXMF delivery proof is *not* treated as delivery: the receiver sends back a
   signed application ACK only after the report is committed to its SQLite
   store (or was already stored), and only that ACK marks the report
   `delivered` for that peer. An LXMF failure or no ACK within 60 s marks it
   `failed` and it is retried (up to 10 attempts, reset whenever the peer
   announces again). Messages whose LXMF signature was not validated are
   dropped and not acknowledged. All ACK deadlines are handled by one shared
   scheduler thread per process (`scheduler.py`), not one timer per send.
4. The receiver validates, drops duplicates (by `id`) and expired reports,
   appends its label to `hop_trail`, stores it, and becomes a relay for it.
   A copy only counts as a duplicate if every field except `hop_trail` matches
   the stored report; a report that reuses a stored `id` with different
   content is rejected and not acknowledged, and the stored report is kept.
   Reports are never sent back to the peer they came from, or to a peer whose
   label already appears in the hop trail.
5. Expired reports are not accepted, listed or forwarded, and are deleted from
   SQLite every 60 s.
6. The SQLite schema is versioned with `PRAGMA user_version`. Opening a
   database written before application ACKs existed (version 0) runs a
   one-time migration that turns its `delivered` rows back into retryable
   `failed` rows with a fresh attempt budget, because those rows were set from
   a bare LXMF proof. Peers that already have the report just re-ACK it.

Reticulum transport (routing) is **disabled** on purpose, so in the A → B → C
setup Reticulum cannot route A ↔ C directly. Only B's application-level
store-and-forward carries the report, which is why it still reaches C after A
has gone offline.

## Quick start (macOS / Linux)

Needs Python 3.10 or later. Everything runs offline once the packages are
installed.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt      # rns, lxmf, pytest
python -m pip freeze > requirements.lock        # record the versions you actually tested

# Unit tests. Fast, and do not need Reticulum.
GOING_DARK_SKIP_RNS=1 python -m pytest -q

# Everything, including the real Reticulum/LXMF localhost simulation (~20-60 s)
python -m pytest -q
```

On Windows use `py -m venv .venv` and `.venv\Scripts\activate`. Windows has
**not been tested**.

### Run the A → B → C localhost simulation

```bash
python -m going_dark.simulation --work-dir sim --port 42420
```

Expected output (abridged):

```
*** LOCALHOST SIMULATION — not physical device verification ***
[1] starting B (TCP server 127.0.0.1:42420) and A (client)
    created HELP report <uuid> on A
    B stored the report
    A recorded B's signed application ACK (B committed the report)
[2] stopping A (A stays offline from now on)
[3] restarting B (report must survive in B's SQLite store)
[4] starting C (has never been connected to A)
[5] C stored the report; waiting 9s to check for duplicates
    hop trail on C: A -> B -> C
    reports stored on C: 1
PASS (localhost simulation only)
```

Per-node logs are written to `sim/node_a.log`, `sim/node_b.log` and
`sim/node_c.log`. `--work-dir` must not exist yet: the simulation refuses an
existing path and never deletes anything, so pick a fresh directory per run.

### Run nodes by hand (three terminals)

```bash
# one-time setup
python -m going_dark init --node-dir nodes/b --label B --listen 127.0.0.1:42420
python -m going_dark init --node-dir nodes/a --label A --connect 127.0.0.1:42420
python -m going_dark init --node-dir nodes/c --label C --connect 127.0.0.1:42420

# terminal 1
python -m going_dark run --node-dir nodes/b --announce-interval 5

# terminal 2
python -m going_dark run --node-dir nodes/a --announce-interval 5

# terminal 3: create a report on A, wait a few seconds, check B
python -m going_dark report --node-dir nodes/a --category hazard --text "Bridge on Mill Rd collapsed"
python -m going_dark list --node-dir nodes/b

# stop A (Ctrl-C in terminal 2), then start C in terminal 2
python -m going_dark run --node-dir nodes/c --announce-interval 5

# terminal 3
python -m going_dark list --node-dir nodes/c      # hops: A -> B -> C
python -m going_dark peers --node-dir nodes/c
```

`report`, `list` and `peers` read or write the node's SQLite file directly,
so they work whether or not that node is running.

### Next step: two physical devices (not yet done)

For a first real test, use a phone hotspot with cellular data switched off.
Initialise B with `--listen 0.0.0.0:42420` on one computer. Initialise A and C
with `--connect <B's hotspot IP>:42420` on other devices, and allow the port
through each device's firewall. Record any result as physical-device
verification only after it has actually been observed.

## Phase 2: offline web interface

```bash
# one-time: create a node (skip if it already exists)
python -m going_dark init --node-dir nodes/demo --label DEMO --listen 127.0.0.1:42420

# serve the UI (standard library only, no internet needed)
python -m going_dark serve --node-dir nodes/demo --port 8080
open -a Safari http://127.0.0.1:8080/

# optional, in another terminal: relay reports to peers
python -m going_dark run --node-dir nodes/demo
```

`serve` shares the node's SQLite database with `run`, exactly like the
`report`/`list` commands. It never talks to Reticulum and does not change the
networking engine: a report created in the browser is stored locally and the
`run` process forwards it on its next flush. The UI works without `run`, but
then reports stay on this device (the top bar says so).

| Page | What it shows |
|---|---|
| Home | Quick "Need help / Hazard / Resource" actions, relay status, peer count, ACK counts, latest reports |
| Reports | Feed sorted by urgency, filter by category, *Unverified* badge on every report, delivery state |
| New | Category, message (280-char counter), optional location (device GPS, typed, or picked on the map), lifetime |
| Report | Full details, relay path (hop trail), per-peer delivery table, QR code, copyable payload |
| Map | Offline Web-Mercator map with pan/zoom/pinch and report pins. No tiles are downloaded |
| Network | Relay heartbeat, configured interfaces, peers actually heard, delivery counts, verification status |
| QR | Import a report by pasted text, file, or camera (where the browser can read QR codes); share any report as QR |

Where connectivity data comes from (nothing is simulated in the UI):

* **Relay running**: `runtime.json` heartbeat written by `run` every 5 s
  (stale after 15 s).
* **Peers**: LXMF announces the relay actually heard (`peers` table);
  "recent" means heard within 3 announce intervals (minimum 90 s).
* **Delivered / ACKed**: only after the peer's signed application ACK.
* **Interfaces**: what `reticulum/config` *configures*. This is not proof of
  a live link.

**Offline basemap (optional).** With no basemap the map is a
latitude/longitude grid. To add one, put an image (`.png`, `.jpg` or `.webp`)
and `basemap.json` in `<node-dir>/map/`:

```json
{"image": "area.png", "north": 51.52, "south": 51.49, "east": -0.10, "west": -0.15,
 "attribution": "© OpenStreetMap contributors"}
```

The image must be in Web-Mercator (for example an exported OSM view), and its
licence terms apply.

**QR fallback.** Each report's QR code holds its compact wire JSON (≤ 2048
bytes, QR level M, or L when M does not fit). Importing validates it exactly
like a report from a peer: duplicates are recognised, conflicting reuse of an
id is rejected, and the importing node appends its label to the hop trail.
Safari on macOS has no built-in QR reader (`BarcodeDetector`), so on a Mac
you scan with a phone camera and paste the text. The encoder is
dependency-free (`going_dark/qr.py`).

**Sharing on a hotspot.** `--host 0.0.0.0` lets other devices on the same
network open the UI. There is no login: anyone on that network can read and
create reports. Service-worker offline caching only works on
`http://127.0.0.1`/`localhost` (or HTTPS). Other devices still work, but
without the offline app-shell cache.

### Phase 2 tests

```bash
GOING_DARK_SKIP_RNS=1 python -m pytest -q tests/test_web.py tests/test_qr.py
```

`test_web.py` starts the real HTTP server on a free port and covers static
files and security headers, path traversal, status from real local state,
report creation and validation, origin/content-type checks, expiry, the
hand-off to the unchanged relay engine, QR/payload round trips between two
nodes, and the basemap config. `test_qr.py` decodes generated symbols with an
independent reader (itself checked against `segno` when installed).

## Not yet done

Navigation/routing, LXMF propagation nodes, mobile packaging, LoRa/RNode
hardware, browser end-to-end tests in CI, and physical-device verification.
