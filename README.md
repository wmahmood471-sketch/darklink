# Going Dark — Phase 1 prototype

Decentralised emergency reporting that is meant to keep working when the
internet, cellular networks and power infrastructure fail. **Phase 1 covers
communication only**: there is no frontend, no map and no QR code yet.

> **Safety notice.** Reports are unverified community information. This
> prototype does **not** guarantee that any message is delivered, and it does
> not guarantee the safety of any location or route.

## Verification status

| Item | Status |
|---|---|
| Report model, validation, SQLite storage, relay rules | Unit tests written (`tests/test_report.py`, `test_storage.py`, `test_relay.py`, `test_cli.py`, `test_rns_config.py`) |
| A → B → C over real Reticulum + LXMF | **Localhost simulation only**: three processes on one computer over TCP `127.0.0.1` (`tests/test_lxmf_simulation.py`, `python -m going_dark.simulation`) |
| Device-to-device (separate phones/laptops, hotspot, LoRa) | **Not verified.** No physical device testing has been done |
| Android / iOS / Windows | **Not tested** |

**The tests have not been run yet.** The code was written in a session where
running Python was not allowed. Run the commands in "Quick start" below and
record the results before relying on any of the statuses above. See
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

## Not in Phase 1

Frontend, maps, navigation, QR code fallback, LXMF propagation nodes, mobile
packaging, LoRa/RNode hardware.
