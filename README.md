<div align="center">

<img src="going_dark/static/icon.svg" alt="DarkLink logo" width="96" height="96">

# DarkLink

**When networks fail, we stay connected.**

Offline emergency reporting that hops from device to device: no internet,
no mobile network, no central server.

*Built for the **Going Dark** hackathon challenge.*

</div>

> **Safety notice.** DarkLink is a prototype. Reports are unverified
> community information, delivery is **not** guaranteed, and routes are
> **not** guaranteed to be safe. Always follow the emergency services.

---

## Contents

- [The challenge and our solution](#the-challenge-and-our-solution)
- [Features](#features)
- [Screenshots](#screenshots)
- [Offline Manchester map and hazard-aware navigation](#offline-manchester-map-and-hazard-aware-navigation)
- [Architecture](#architecture)
- [Store-and-forward communication](#store-and-forward-communication)
- [QR code sharing](#qr-code-sharing)
- [Technology stack](#technology-stack)
- [Installation](#installation)
- [Running DarkLink](#running-darklink)
- [Demonstration guide](#demonstration-guide)
- [Testing and verified results](#testing-and-verified-results)
- [Limitations and future work](#limitations-and-future-work)
- [Repository layout](#repository-layout)
- [Licence and attribution](#licence-and-attribution)

---

## The challenge and our solution

**The Going Dark problem.** In floods, storms, power cuts or a major
incident, the internet and mobile networks can go down just when people need
to say *"we need help here"*, *"this road is blocked"* or *"there is water and
shelter here"*. Most apps stop working the moment their cloud server is out
of reach.

**DarkLink** makes every laptop a small, self-contained emergency node:

1. **Create reports locally.** Help, Hazard or Resource reports, with an
   optional location. Each one is saved to the device's own database first.
2. **Relay them peer to peer.** Nodes find each other and forward reports
   over [Reticulum](https://reticulum.network/) and LXMF, an encrypted mesh
   networking stack that works over any link: Wi-Fi, a hotspot or Ethernet,
   and (in future) LoRa radio. A report hops A → B → C, even when A and C
   never meet.
3. **Use it from any phone browser.** Each node serves an offline web app.
   Phones on the same local network open it in Safari or Chrome, so nothing
   needs installing.
4. **See and navigate.** A bundled offline map of the University of
   Manchester area shows every report. Walking routes to help and resources
   steer around reported hazards.
5. **Fall back to QR.** With no network at all, a report can travel as a QR
   code from one screen to another camera.

## Features

| | Feature | What it does |
|---|---|---|
| 🆘 | **Three report types** | **Help** (red circle), **Hazard** (amber triangle), **Resource** (green square). Colour, shape and icon all differ, so they are easy to tell apart under stress |
| 📡 | **Decentralised relay** | Store-and-forward over Reticulum/LXMF, with no server. Reports carry their relay path and expire automatically |
| ✅ | **Delivery you can trust** | A report counts as delivered only after the receiving node sends a **signed acknowledgement** that it has stored it |
| 🗺️ | **Offline map** | A vector map of the University of Manchester area built from OpenStreetMap and bundled with the app. No map tiles are downloaded |
| 🧭 | **Hazard-aware navigation** | Walking routes to help and resource reports, plus an alternative route that keeps 75 m away from every reported hazard |
| 🔳 | **QR hand-off** | Show a report as a QR code; scan and import it on another node, with no network at all |
| 📱 | **Phone-friendly web app** | Responsive dashboard for iPhone and MacBook. Reports show live delivery status, and the Network page shows what this node has actually seen |
| 🔒 | **Honest by design** | Every report is labelled *Unverified*. Every route carries a safety warning. The connection status comes from the node's real state |

## Screenshots

All screenshots use the labelled `DEMO:` reports from `python -m going_dark.demo`.

**Desktop dashboard (MacBook)**

![DarkLink desktop dashboard](docs/screenshots/desktop-dashboard.jpg)

**iPhone interface:** home, hazard-aware route and report feed

<p>
<img src="docs/screenshots/iphone-home.jpg" alt="DarkLink on iPhone: situation overview" width="260">
<img src="docs/screenshots/iphone-route.jpg" alt="DarkLink on iPhone: hazard-aware route" width="260">
<img src="docs/screenshots/iphone-reports.jpg" alt="DarkLink on iPhone: report feed" width="260">
</p>

<sub>iPhone images are rendered at the iPhone's 390 × 844 screen size. The
team also tested the same screens manually in Safari on a real iPhone
(see [Testing](#testing-and-verified-results)).</sub>

**Hazard-aware route on desktop:** the dotted blue shortest route crosses the
reported Oxford Road blockage, and the green route goes around it.

![Hazard-aware route](docs/screenshots/desktop-route.jpg)

**QR hand-off**

![QR hand-off page](docs/screenshots/desktop-qr.jpg)

## Offline Manchester map and hazard-aware navigation

- **Coverage.** Oxford Road station and the Oxford Road corridor to Whitworth
  Park and the Royal Infirmary, Hulme to Ardwick (about 2.6 × 2.9 km).
- **The map layer.** Buildings, roads, footpaths, parks, water, rail and about
  600 street and building names, drawn as vectors in the browser
  (`going_dark/static/map/uom-basemap.json`, 0.87 MB). The service worker
  caches it, so the map also works offline.
- **The walking network.** 34,704 path nodes and 40,250 path segments
  (`going_dark/mapdata/uom-routes.json`). Routes are calculated on the node,
  using the standard A* shortest-path algorithm (`going_dark/routing.py`).
  Only the standard library is used.
- **Hazard avoidance.** If the shortest route passes within 75 m of a
  reported hazard, DarkLink offers a second route that keeps 75 m from
  *every* hazard. Hazard zones are drawn on the map. If no such route exists,
  it says so and offers the route that passes near the fewest hazards.
- **Clear warnings.** Every route says it is **unverified**. The map is an
  OpenStreetMap snapshot (2026-12-12). It does not know about closures,
  crowds, fire or flooding unless someone reports them.
- **Rebuilding the map.** Source, licence and rebuild steps are in
  [docs/MAP_DATA.md](docs/MAP_DATA.md).

## Architecture

```mermaid
flowchart LR
    subgraph A["Laptop A · DarkLink node"]
        A_ui["Web app<br/>(serve)"] --- A_db[("SQLite<br/>reports")]
        A_db --- A_relay["Relay<br/>(run)"]
    end
    subgraph B["Laptop B · DarkLink node (hub)"]
        B_ui["Web app<br/>(serve)"] --- B_db[("SQLite<br/>reports")]
        B_db --- B_relay["Relay<br/>(run)"]
    end
    subgraph C["Laptop C · DarkLink node"]
        C_ui["Web app<br/>(serve)"] --- C_db[("SQLite<br/>reports")]
        C_db --- C_relay["Relay<br/>(run)"]
    end

    A_relay <-->|"Reticulum + LXMF<br/>signed, encrypted<br/>TCP over Wi-Fi / hotspot"| B_relay
    B_relay <-->|"Reticulum + LXMF"| C_relay

    P1["📱 iPhone<br/>Safari"] -->|"HTTP on local Wi-Fi<br/>(no internet)"| A_ui
    P2["📱 Phone<br/>browser"] -->|"HTTP on local Wi-Fi"| C_ui
    A_ui -. "QR code<br/>(no network at all)" .-> C_ui
```

- **A node is one laptop** running two processes that share one SQLite
  database:
  - `run`: the Reticulum/LXMF relay;
  - `serve`: the web app and JSON API, using only the standard library.
- **Phones are browser clients.** They do not relay anything themselves.
  They use a laptop node's web app over the local network.
- **Transport is not enabled.** Each node relays reports at the application
  level, so Reticulum's own packet routing (its "transport" mode) is switched
  off and the hub stays an ordinary node.

## Store-and-forward communication

```mermaid
sequenceDiagram
    participant A as Node A
    participant B as Node B (hub)
    participant C as Node C
    Note over A: Report created and saved in A's SQLite
    A->>B: LXMF message: going-dark/report/1 (signed)
    B->>B: Verify signature, validate, store, add "B" to the hop trail
    B-->>A: Signed ACK: going-dark/ack/1
    Note over A: Marked delivered only after the ACK
    Note over B,C: Later, C comes into range
    B->>C: Forward report (hop trail A → B)
    C-->>B: Signed ACK
    Note over C: Report expires everywhere at its expiry time
```

- **Store first, send later.** Every report is written to the local database
  before anything is sent. If no peer is reachable, it waits. When a peer
  appears, the relay offers it every active report that peer does not have.
- **Duplicates are ignored.** Reports have UUIDs. A node that already has a
  report does not store it twice. The hop trail stops loops and records the
  route the report took.
- **Acknowledged delivery.** "Delivered" means the peer *stored* the report
  and sent a signed application acknowledgement. Without one, the sender
  retries.
- **Nothing unverified is accepted.** A message from a sender whose identity
  is not yet known is held briefly. It is accepted only after LXMF has
  verified its signature.
- **Expiry.** Each report has a lifetime (default 24 h, from 1 minute up to 7 days).
  Every node deletes it at the same expiry time.

Details are in [docs/TECHNICAL.md](docs/TECHNICAL.md), including the
reliability investigation and fixes.

## QR code sharing

- Every report has a QR code containing its compact JSON (at most 2048 bytes).
  The encoder is written from scratch, with no dependencies (`going_dark/qr.py`).
- On the receiving node, open **QR → Import**, then paste the scanned text,
  open an image or file, or scan with the camera where the browser supports
  it. The report is validated exactly like one received from a peer:
  - a duplicate is recognised;
  - a different report reusing an existing ID is rejected;
  - the importing node adds itself to the hop trail.
- Safari cannot scan QR codes inside a web page. On an iPhone, scan with the
  **Camera** app and paste the text into the Import box.

## Technology stack

| Layer | Technology |
|---|---|
| Networking | [Reticulum (RNS)](https://reticulum.network/) 1.6.2 · LXMF 1.3.2 (MIT, pure Python) |
| Backend | Python ≥ 3.10, standard library only beyond RNS/LXMF: `sqlite3` (WAL), `http.server`, `argparse` |
| Frontend | Plain HTML, CSS and JavaScript (no framework, no build step), inline SVG icons, system fonts, service worker for offline use |
| Map and routing | OpenStreetMap data (ODbL), compact vector JSON, A* routing in Python |
| QR | Built-in encoder (`going_dark/qr.py`), checked against an independent decoder in the tests |
| Tests | pytest: unit, integration (real HTTP server) and a real Reticulum/LXMF three-node simulation |

**No external assets at run time.** The app loads no CDNs, web fonts,
analytics or online map tiles.

## Installation

You need **Python 3.10 or later** and `git`. Installation needs internet once,
to download Reticulum and LXMF. After that, everything runs offline.

```bash
git clone <your-repo-url> darklink
cd darklink
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate (untested)
python -m pip install -r requirements.txt
```

Check the install. The fast tests take about 5 s:

```bash
GOING_DARK_SKIP_RNS=1 python -m pytest -q
```

> The Python package and commands keep the original name `going_dark`, so the
> network protocol and existing nodes stay compatible.

## Running DarkLink

### 1. One laptop, offline map demo (about one minute)

```bash
python -m going_dark init  --node-dir nodes/demo --label MCR-HUB --listen 127.0.0.1:42430
python -m going_dark.demo  --node-dir nodes/demo      # optional: 5 labelled DEMO reports
python -m going_dark serve --node-dir nodes/demo --port 8080
```

Open **http://127.0.0.1:8080/** in a browser. Stop the server with Ctrl-C.

### 2. Let phones on your local network use it

Use a **trusted** network, such as your own hotspot or a router with no
internet. There is no login, so anyone on that network can read and create
reports.

```bash
IP=$(ipconfig getifaddr en0)       # macOS; on Linux: hostname -I
python -m going_dark serve --node-dir nodes/demo --host "$IP" --port 8080
echo "On the phone, open http://$IP:8080/"
```

When the server listens on a network address like this, the Mac must also
use `http://$IP:8080/` (not `localhost`). Browsers block GPS and in-page
camera access on plain `http` network addresses, so on the phone pick
locations on the map and scan QR codes with the Camera app.

### 3. Relay between nodes

Every node needs both `run` (the relay) and `serve` (the web app), each in
its own terminal:

```bash
# Hub B
python -m going_dark init --node-dir nodes/B --label B --listen 0.0.0.0:42420
python -m going_dark run   --node-dir nodes/B
python -m going_dark serve --node-dir nodes/B --port 8081

# Node A (and C the same way), pointing at B's address
python -m going_dark init --node-dir nodes/A --label A --connect <B-ip>:42420
python -m going_dark run   --node-dir nodes/A
python -m going_dark serve --node-dir nodes/A --port 8080
```

Command-line tools that work without the web app:

```bash
python -m going_dark report --node-dir nodes/A --category hazard --text "Bridge closed" --lat 53.466 --lon -2.233
python -m going_dark list   --node-dir nodes/A
python -m going_dark peers  --node-dir nodes/A
```

The full offline test plan for three laptops is in
[docs/PHYSICAL_TESTING.md](docs/PHYSICAL_TESTING.md).

## Demonstration guide

A five-minute script that runs on one MacBook and one iPhone:

1. **Start offline.** Turn the Mac's Wi-Fi off and run setup 1 above. The
   dashboard, map and routes all work at `http://127.0.0.1:8080/` with no
   internet connection.
2. **Create a report.** Click **New → Hazard**, type a message, click **Pick
   on offline map**, then **Save and relay report**. It appears in the feed,
   on the map (as an amber triangle) and in the dashboard counts.
3. **Hazard-aware navigation.**
   - Open **Map** and select the green square at the Alan Gilbert Learning
     Commons, then click **Route here**.
   - Zoom out one step and tap near Oxford Road station.
   - The dotted shortest route crosses the reported Oxford Road blockage; the
     green route avoids it.
   - Add a new hazard on the green route and open the route again: it
     re-routes.
4. **iPhone.** Run setup 2 on a trusted local network and open the address in
   Safari. Create a report on the phone and show it appearing on the Mac.
5. **QR hand-off.**
   - Start a second node: `init` plus `serve` on another port.
   - Show a report's QR code on the first node.
   - Scan it with the iPhone Camera app and paste the text into **QR →
     Import** on the second node.
   - The hop trail shows the hand-off.
6. **Relay.** Run the three-node simulation:
   `python -m going_dark.simulation --work-dir sim --port 42420`. It runs
   three real Reticulum/LXMF nodes on one computer and shows A → B → C
   delivery with signed ACKs.

## Testing and verified results

| What | How | Result |
|---|---|---|
| Automated suite | `python -m pytest -q` (unit tests, web/API integration tests, map and routing tests, and one real Reticulum/LXMF simulation) | **277 passed, 11 skipped** in the last full run, made before the final rename to DarkLink and the documentation changes (which changed text, branding and the logo, not behaviour). The skipped tests are optional checks against the `segno` QR library, which is not installed |
| A → B → C relay over real Reticulum/LXMF | Three processes on **one computer**, over local TCP | **42/42 runs passed** after the reliability fixes. **16/16** further runs passed during the later map and UI work |
| Offline MacBook | Manual test by the team: Wi-Fi off, app at `localhost` | **Worked** |
| iPhone (Safari) | Manual test by the team, with the iPhone as a browser client of the MacBook node on a local Wi-Fi network: report creation, offline map, hazard-aware routing, QR scan and import | **Worked** on one iPhone |
| Layout | Headless Chrome at 1366–1440 px and an emulated 390 × 844 phone viewport | No horizontal overflow; the main text and button colours meet WCAG AA contrast |

Test environment: macOS on Apple Silicon (M1), Python 3.15.2, rns 1.6.2,
lxmf 1.3.2, pytest 9.2.0.

**Not yet verified:** relay between *separate physical devices* (the relay
results above are all on one computer), Android, Windows, and LoRa radios.

## Limitations and future work

**Current limitations:**

- Relay between physical devices has only been tested on one computer
  (localhost). Phones cannot run a relay node: they use a laptop's web app.
- There is no login or encryption between the browser and the node (plain
  HTTP), so use the web app only on a trusted local network.
- Reports are unverified. Anyone with access can post, and a false hazard
  report can change routes.
- The map covers one area and is a snapshot. There is no live closure data,
  no turn-by-turn guidance and no step-free routing.
- On plain `http` network addresses, browsers block phone GPS and in-page QR
  scanning.

The full list is in [docs/LIMITATIONS.md](docs/LIMITATIONS.md).

**Future improvements:**

- Field test with three or more laptops, then LoRa radios (RNode).
- Native or packaged mobile nodes, so phones relay too.
- HTTPS on the local network, to enable GPS and camera scanning on phones.
- Signed reports from trusted responders, and hazard confirmation by several
  sources.
- More offline map regions and a step-free routing profile.

## Repository layout

```
going_dark/            Python package (kept under its original name)
  report.py            report model, validation, wire format
  storage.py           SQLite store (reports, peers, deliveries)
  relay.py             store-and-forward engine
  lxmf_transport.py    Reticulum/LXMF transport, signed ACKs
  rns_config.py        per-node Reticulum config
  node.py              command-line interface (init/run/report/list/peers/serve)
  web.py               offline web server + JSON API
  routing.py           offline A* routing with hazard avoidance
  qr.py                dependency-free QR encoder
  demo.py              seeds labelled DEMO reports
  simulation.py        three-node localhost simulation
  static/              HTML, CSS, JS, service worker, icon, bundled basemap
  mapdata/             walking graph for routing
tests/                 pytest suite
tools/                 offline map builder (OpenStreetMap → bundled JSON)
docs/                  technical reference, limitations, map data, physical test plan, screenshots
```

## Licence and attribution

- Code: [MIT](LICENSE).
- Map data: © OpenStreetMap contributors, under the
  [ODbL](https://www.openstreetmap.org/copyright).
- Networking: Reticulum and LXMF, by Mark Qvist (MIT).

*DarkLink was built for the **Going Dark** hackathon challenge.*
