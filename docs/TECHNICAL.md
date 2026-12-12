# DarkLink: technical reference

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
| A → B → C over real Reticulum + LXMF | **Localhost simulation only.** 42 of 42 runs passed after the reliability fixes (below): three processes on one computer over TCP `127.0.0.1` (`tests/test_lxmf_simulation.py`, `python -m going_dark.simulation`) |
| Relay between separate laptops (hotspot, LoRa) | **Not verified.** Physical relay between independent nodes has not been tested. Test plan: [PHYSICAL_TESTING.md](PHYSICAL_TESTING.md) |
| Offline MacBook (Wi-Fi off, UI at `localhost`) | **Manually tested by the team**, 2026-12-12 |
| iPhone Safari as a browser client of a laptop node over local Wi-Fi | **Manually tested by the team** on one iPhone, 2026-12-12: report creation, offline map, hazard-aware routing, QR scan and import. The phone is a *browser*, not a relay node |
| Android / Windows | **Not tested** |
| Phase 2 web UI + JSON API | Integration tests against a real local HTTP server (`tests/test_web.py`); layout and flows checked in headless Chrome at desktop and an emulated 390×844 phone viewport; iPhone Safari checked manually (above) |
| QR encoder | Decoded by an independent reader in `tests/test_qr.py` (reader checked against `segno` when installed). Scanning with an iPhone camera and importing was tested manually by the team |

### Communication reliability (2026-12-12)

The A → B → C simulation used to fail intermittently (1 of 8 runs passed under
parallel load; passing runs took 50–110 s). Per-node logs (which had been
empty: node output was block-buffered and lost on SIGTERM, now fixed) showed
four causes, all fixed:

1. **Announce proof-of-work.** Reticulum 1.6 holds a node's first announce
   until a proof-of-work "stamp" (default cost 25, ~150 s on average on one
   core, random) is computed, so a node could stay undiscoverable for minutes.
   Going Dark configs now set a cheap but still enforced stamp (`[stamps]`
   in `rns_config.py`).
2. **Identity before data.** A report could reach a peer before that peer had
   the sender's identity, so it was rightly dropped ("signature not
   validated"). Nodes now announce back to new peers before offering reports,
   hold reports until their own announce has gone out, and a receiver that
   gets a message from an unknown sender requests the sender's path and
   re-verifies the held signed message with LXMF's own check once the key
   arrives. Nothing unverified is ever accepted or acknowledged.
3. **ACK retry timing.** A sender waited the full 60 s ACK timeout even when
   LXMF had proved delivery in milliseconds. After a delivery proof, a
   missing ACK now triggers a retry after 15 s.
4. **Reconnection.** A link that (re)connected after a node's last announce
   got nothing until the next periodic announce (30 s by default). Nodes now
   announce on any interface as soon as it comes up. Measured: report
   delivered 2.5 s after the hub came back, instead of 62.5 s.

**Test runs after the fixes, 2026-12-12** (macOS on Apple Silicon, Python
3.15.2, rns 1.6.2, lxmf 1.3.2, pytest 9.2.0, fresh virtualenv):

* Full suite: 264 passed, 11 skipped (optional `segno` cross-checks; `segno`
  not installed).
* `tests/test_lxmf_simulation.py` run 10 times in a row: **10 passed**
  (13.7–14.8 s each).
* Simulation driver, 30 more runs (20 with 4 simulations in parallel, 10
  sequential): **30 passed**, 12.7–14.8 s each. In 7 runs a report arrived
  before its sender's announce; all 7 were held and then verified by LXMF.
  No retries, no dropped messages.
* Simulation at the default 30 s announce interval: 2 of 2 passed.

All of this is **localhost only** (one computer). Radios, Wi-Fi, packet loss
and device sleep are not exercised. See [LIMITATIONS.md](LIMITATIONS.md).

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
   peer, announces back if that peer is new or not heard recently (so the
   peer learns our identity first), and offers it every stored, unexpired
   report the peer does not have.
3. Reports are sent as LXMF `DIRECT` messages (over a Reticulum link). The
   LXMF delivery proof is *not* treated as delivery: the receiver sends back a
   signed application ACK only after the report is committed to its SQLite
   store (or was already stored), and only that ACK marks the report
   `delivered` for that peer. An LXMF failure, no ACK within 60 s, or no ACK
   within 15 s of LXMF's delivery proof marks it
   `failed` and it is retried (up to 10 attempts, reset whenever the peer
   announces again). Messages whose sender is still unknown are held briefly
   and verified once the sender's identity arrives; messages that never
   validate are dropped and not acknowledged. All ACK deadlines are handled by one shared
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

### Next step: relay between physical devices (not yet done)

Step-by-step plan for three laptops on a Wi-Fi network with no internet,
including firewall, client-isolation checks, test cases and a results
template: [PHYSICAL_TESTING.md](PHYSICAL_TESTING.md). Record a
result as physical-device verification only after it has been observed.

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
| Map | Bundled offline OpenStreetMap of the University of Manchester area, with pan/zoom/pinch. Help (circle), Hazard (triangle) and Resource (square) markers. Offline walking routes to help/resource reports, with an alternative that avoids reported hazards. Nothing is downloaded |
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

### Offline map and route guidance

The map is bundled: a vector map of the **University of Manchester and the
surrounding area** (Oxford Road station to Whitworth Park, Hulme to Ardwick),
built from OpenStreetMap data, **© OpenStreetMap contributors (ODbL)**. Source,
date, licence and rebuild steps are in [`MAP_DATA.md`](MAP_DATA.md).
No map tiles or other data are fetched at run time.

* **Markers.** Help is a red circle, Hazard an amber triangle and Resource a
  green square. Shape tells them apart, not colour alone. Selecting a marker
  shows the report.
* **Route here.** Help and resource reports have a *Route here* button (on the
  map and on the report page). Choose a start by tapping the map, or with
  *Use this device's location* (only on `localhost`/HTTPS, see LIMITATIONS).
  The node computes a walking route on the bundled path graph
  (`GET /api/route?from=lat,lon&to=<report id>`, A* in `going_dark/routing.py`).
* **Avoiding hazards.** If the shortest route passes within 75 m of a reported
  hazard, a second route is offered that keeps 75 m from every hazard with a
  location. If no such route exists, the planner says so and offers the route
  that passes near the fewest hazards. Hazard zones are drawn as dashed circles.
* **Warnings.** Every route is marked *unverified*. The planner knows only the
  map snapshot and what people have reported: no closures, crowds, fire or
  flooding unless reported, and reports themselves are not verified.

#### Demo launch (about one minute, no internet)

```bash
python -m going_dark init --node-dir nodes/mapdemo --label DEMO --listen 127.0.0.1:42421
python -m going_dark.demo --node-dir nodes/mapdemo   # 5 DEMO: reports at real campus places
python -m going_dark serve --node-dir nodes/mapdemo --port 8080
open http://127.0.0.1:8080/#/map
```

Then select the green square at the Alan Gilbert Learning Commons, press
**Route here**, zoom out one step and tap near Oxford Road station
(north-west, where Oxford Road meets Whitworth Street). The shortest route
runs down Oxford Road through the reported blockage. The green alternative goes
round it. The demo prints the ids. To open a route directly:
`http://127.0.0.1:8080/#/map?route=<resource id>&from=53.4741,-2.2423`.

Seeded reports are ordinary reports. If `run` is active for that node they are
relayed to peers until they expire (6 h), so use a separate demo node.

**Extra image basemap (optional).** An operator can also overlay an image.
Put the image (`.png`, `.jpg` or `.webp`) and `basemap.json` in
`<node-dir>/map/`:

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
GOING_DARK_SKIP_RNS=1 python -m pytest -q tests/test_web.py tests/test_qr.py tests/test_routing.py
```

`test_routing.py` checks the bundled data (attribution, coverage, one
connected graph), that route lengths are plausible, and that the alternative
keeps its distance from hazards. It also covers the fallback when a hazard
cannot be avoided, rejection of points outside the map area, every
`/api/route` error code, that the basemap is served and precached, and the
demo seed.

`test_web.py` starts the real HTTP server on a free port and covers static
files and security headers, path traversal, status from real local state,
report creation and validation, origin/content-type checks, expiry, the
hand-off to the unchanged relay engine, QR/payload round trips between two
nodes, and the basemap config. `test_qr.py` decodes generated symbols with an
independent reader (itself checked against `segno` when installed).

## Not yet done

Turn-by-turn navigation, live position tracking, and maps of other areas.
Also not done: LXMF propagation nodes, mobile packaging, LoRa/RNode hardware,
browser end-to-end tests in CI, and physical-device verification.
