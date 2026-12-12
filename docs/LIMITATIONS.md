# Technical limitations and open risks (Phases 1–2)

Recorded 2026-12-12. Update this file as items are verified or resolved.

## 1. Verification status (read first)

* **Test results (2026-12-12, macOS, Python 3.15.2, rns 1.6.2, lxmf 1.3.2).**
  Before the reliability fixes the localhost A → B → C simulation failed
  intermittently (1 of 8 runs passed under parallel load). Root causes found
  in per-node logs, and fixed: Reticulum 1.6 announce proof-of-work delaying
  discovery by minutes; reports reaching a peer before it knew the sender's
  identity; a fixed 60 s wait before retrying after a delivery proof; and no
  announce on links that reconnected. After the fixes: full suite 264 passed,
  11 skipped; 42 of 42 localhost simulation runs passed (details in
  TECHNICAL.md). Relay between nodes is still **localhost only**.
* **Manual device tests by the team (2026-12-12).** A MacBook with Wi-Fi off
  using the UI at `localhost`; and one iPhone in Safari, as a browser client of
  the MacBook node over local Wi-Fi (report creation, offline map,
  hazard-aware routing, QR scan and import). The iPhone does not run a relay
  node. Relay between independent physical devices remains untested.
* **Cheaper announce proof-of-work (deliberate trade-off).** DarkLink
  configs set `destination_value = 16`, `destination_cost = 15` instead of
  Reticulum's defaults (25 / 23.5). Stamps stay enforced, but flooding the
  network with announces is cheaper for an attacker. Standard Reticulum
  nodes with default settings reject our announces, and nodes initialised by
  an older version (from before the rename, Going Dark) reject up-to-date ones (re-run `init`; `run`
  warns about this).
* **Held unverified messages are bounded** (32 messages, 8 KB each, 30 s).
  Under a flood of messages from unknown senders, genuine ones can be
  evicted; the sender then retries.
* **The A → B → C demo is a localhost simulation.** Three OS processes on one
  computer exchange data over TCP on `127.0.0.1`. The simulation exercises
  the real Reticulum and LXMF libraries, real cryptographic identities, real
  LXMF delivery proofs and separate SQLite files. It does **not** exercise
  radios, Wi-Fi, hotspots, Bluetooth, LoRa, packet loss, latency, or device
  sleep. It is **not** physical device verification.
* **No physical device has been tested.** Android, iOS, Windows and Linux are
  all untested. The development target is macOS on Apple Silicon.
* **RNS/LXMF API usage is unverified against an installed version.**
  `lxmf_transport.py` uses the documented public API (`RNS.Reticulum`,
  `RNS.Identity`, `RNS.Transport.register_announce_handler`,
  `LXMF.LXMRouter.register_delivery_identity`, `LXMF.LXMessage`,
  `LXMRouter.announce`, `LXMF.display_name_from_app_data`). Upstream may
  change these. `requirements.txt` is unpinned until a working version set is
  recorded with `pip freeze`.

## 2. Delivery and networking

* **No delivery guarantee.** Delivery is best-effort. A report reaches a node
  only if a chain of nodes holding it is, at some point, connected to that
  node while the report is still unexpired.
* **Store-and-forward is application-level, between direct neighbours only.**
  Reticulum transport is disabled, so a node only forwards to peers whose
  announces it hears directly on its own interfaces. Multi-hop delivery comes
  from every node re-forwarding what it has stored (flooding). This is not
  routed delivery to a chosen recipient.
* **Flooding cost.** Every node offers every report to every neighbour. This
  is fine for a handful of nodes and small reports. It does not scale to
  large meshes or low-bandwidth links such as LoRa, where airtime limits
  would apply. There is no rate limiting or bandwidth budgeting.
* **LXMF propagation nodes are not used.** Offline buffering exists only in
  each node's SQLite outbox. LXMF's own outbound queue gives up after its
  built-in attempt limit. The app then retries up to 10 times, and resets the
  budget when the peer announces again.
* **Discovery latency depends on the announce interval.** The default is 30 s
  for `run` and 2–3 s in the simulation. A peer is only used after its
  announce has been heard. Fast announcing wastes bandwidth on real radio
  links.
* **Only explicit TCP interfaces are configured.** `AutoInterface` (IPv6
  multicast discovery) is deliberately left out because it is unreliable on
  phone hotspots and blocked on iOS without a special entitlement. Peers
  therefore need a known `host:port`. Firewalls (macOS application firewall,
  Windows Defender) may block the listening port.
* **Star topology in the demo.** B is the TCP server and A and C are clients.
  If B is down, A and C cannot talk at all.
* **TCP server restart.** The simulation restarts B on the same port. If the
  OS has not released the port yet, B's interface may fail to bind
  (`panic_on_interface_error = No` keeps the process alive). Check
  `sim/node_b.log` if step 4 times out.
* **Unvalidated LXMF signatures are rejected.** If a message arrives before
  the sender's announce has been heard, LXMF cannot validate its signature.
  Such messages (reports and ACKs) are dropped with a warning in the log.
  Because no ACK is sent, the sender retries after the ACK timeout, by which
  time the identity is usually known. A valid signature only proves which
  node sent the message; the report content is still unverified community
  data.

## 3. Data, trust and security

* **Reports are unauthenticated community claims.** Anyone running a node can
  create any report. Report content, `created_at` and `hop_trail` are not
  signed end-to-end. LXMF signs each hop's message, but relays can rewrite
  the report. Labels are self-chosen, so they can collide or be spoofed.
* **Hop-trail loop prevention uses labels.** A node skips a peer whose label
  is already in the trail, and rejects a report that already contains its own
  label. Two nodes that share a label will wrongly suppress each other's
  traffic. Unique labels are the operator's responsibility.
* **No spam or flood protection.** A malicious node can fill neighbours'
  databases with many valid reports. Limits exist only per report (280 chars,
  2048 bytes, 16 hops, 7-day lifetime). There are no per-peer or per-store
  quotas.
* **Identity keys are stored unencrypted** in `<node_dir>/identity`, and the
  SQLite database is unencrypted on disk.
* **Clock skew.** Offline devices drift. `created_at` up to 10 min in the
  future is tolerated. Expiry uses the *receiver's* clock, so a node with a
  fast clock drops reports early and one with a slow clock keeps them longer.
* **De-duplication history is lost on purge.** After an expired report is
  purged, its `id` is forgotten. A re-sent copy is still rejected because it
  is expired, and a node also rejects any report that already lists its own
  label.
* **No edit or revoke.** A report cannot be updated or withdrawn once sent.
* **First copy of an id wins.** A report that reuses a stored `id` with any
  different field other than `hop_trail` is rejected as a conflict and not
  acknowledged. This stops a relay from silently replacing a report, but
  whichever version a node sees first is kept; nodes that first saw a forged
  version keep that version. There is no end-to-end signature to decide which
  is genuine.
* **Migration re-sends some reports once.** Databases with
  `PRAGMA user_version` 0 (all databases created before this change,
  including ones created by the first ACK-aware build) have every
  `delivered` row reset to `failed` when first opened. Peers that already
  have those reports receive them once more, treat them as duplicates and
  re-ACK them. This costs some bandwidth after upgrade; it does not create
  duplicate rows.
  It disappears only when it expires.

## 4. Platform risks (from research, not yet tested)

* **iOS:** no background Python daemon. Native packaging of
  `rns`/`cryptography` is high-friction without a paid developer account. The
  planned approach is a browser UI served by a nearby node, plus the QR
  fallback (later phases).
* **Android:** prototyping is expected via Termux. Android may kill
  background processes (Doze), and packaging (python-for-android/Buildozer)
  from Apple Silicon needs Docker or CI.
* **Stock phones cannot mesh over radio by themselves.** Without a shared
  Wi-Fi network or hotspot, or external LoRa hardware (RNode), there is no
  cross-platform radio link between iPhone, Android and laptops.

## 5. Phase 2 web interface

* **No authentication.** The UI binds to `127.0.0.1` by default. With
  `--host 0.0.0.0`, anyone on the network can read every report and create
  new ones. POSTs require `Content-Type: application/json` and a same-origin
  `Origin` header, which blocks drive-by form posts from other sites but not
  a client on the network. Plain HTTP only: no TLS.
* **The bundled map covers one area only**: the University of Manchester and
  its surroundings (see `docs/MAP_DATA.md`). Elsewhere the map is a coordinate
  grid, and routing returns "outside the offline map area". Pins are
  sender-supplied, unverified positions.
* **Route guidance is unverified and limited.**
  - It uses an OpenStreetMap snapshot (2026-12-12). Closures, locked gates,
    building access, crowds, fire, flooding and debris are unknown unless
    someone reports them.
  - "Avoids reported hazards" only means "stays 75 m from the hazard
    positions this node has". Hazards elsewhere, a wrong position, or a
    hazard bigger than 75 m are not handled.
  - Hazard reports are not verified. A false report can divert routes.
  - There is no turn-by-turn guidance and no live position tracking. The
    route is drawn once from the chosen start.
  - Walking time assumes 1.3 m/s on the flat; there is no accessibility or
    step-free routing.
  - Routes go only to help and resource reports.
* **QR scanning is browser-dependent and not verified on phones.** Generated
  symbols are verified by an independent decoder in the tests (see
  `tests/test_qr.py`), but scanning a printed or on-screen code with a phone
  camera has not been tested. Safari on macOS cannot scan in-page; paste the
  text instead. Large reports produce dense codes (up to version ~33), which
  may be hard to scan from a small screen.
* **Hotspot clients lose browser features that need a secure context.** A
  phone opening another node's UI at `http://<LAN-IP>:8080` is on plain
  HTTP, not localhost. Browsers then block geolocation ("Use this device's
  location" fails) and camera access ("Scan with camera" is hidden). Those
  users must type or map-pick coordinates, and scan QR codes with the
  phone's own camera app and paste the text. Checked manually on one iPhone
  (Safari); Android not checked.
* **Offline app shell** (service worker) only works on `localhost`/HTTPS.
  The last report list is cached in the browser's `localStorage` and is shown
  with a "Cached copy" warning when the node is unreachable.
* **Relay status is a heartbeat file**, so a frozen-but-alive process is
  shown as stopped after 15 s, and a node directory copied with a fresh
  `runtime.json` would look running for up to 15 s.
* **Browser coverage.** Layout and flows were checked in headless Chrome at
  phone (390 px), tablet (820 px) and desktop (1366 px) sizes. Safari and
  Safari on one iPhone was checked manually; there are no automated Safari tests.

## 6. Out of scope so far

Turn-by-turn navigation, maps beyond the bundled Manchester area, propagation nodes, LoRa/RNode interfaces, mobile packaging, end-to-end report signing,
and multi-device field testing.
