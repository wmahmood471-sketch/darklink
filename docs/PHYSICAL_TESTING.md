# Testing Going Dark between physical devices without internet

**Status: not yet carried out.** Everything below is a test plan. Until you
have run it and recorded the results (section 8), physical device-to-device
relaying is *not verified*. Only the localhost simulation has been verified
(see `docs/LIMITATIONS.md`).

What this tests: three laptops relaying a report A → B → C over a local Wi-Fi
network that has **no internet connection**, using the real Reticulum + LXMF
stack. Phones take part only as web browsers (see "Phones" below).

```
           Local Wi-Fi with NO internet (hotspot or router without uplink)
     ┌──────────────────────────┼──────────────────────────┐
 Laptop A                   Laptop B                   Laptop C
 --connect B_IP:42420     --listen 0.0.0.0:42420     --connect B_IP:42420
 (TCP client)             (TCP server, the hub)      (TCP client)
```

B is the hub. If B is off, A and C cannot reach each other (star topology).

---

## 1. Before you go offline (needs internet once)

On **every** laptop (macOS or Linux, Python 3.10+):

```bash
git clone <this repository> going-dark && cd going-dark
git checkout <the branch or commit you are testing>
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip freeze > requirements.lock      # record exact versions per laptop

# Must pass on each laptop before going further
python -m pytest -q
python -m going_dark.simulation --work-dir "sim-$(date +%s)" --port 42420
```

The simulation must print `PASS (localhost simulation only)`. All laptops should
have the **same rns and lxmf versions** (compare `requirements.lock`).

If any laptop has node directories from an older Going Dark version, `run`
prints a warning about a missing `[stamps]` section. Re-run `init` with the same
options (it keeps the identity and reports) or use fresh directories. Mixed
old/new nodes cannot hear each other.

## 2. Create a network with no internet

Use one of these, in order of preference:

1. **A Wi-Fi router whose internet (WAN) cable is unplugged.** Most reliable.
2. **An Android phone hotspot with mobile data switched off** (and Wi-Fi on the
   phone itself off).
3. **An iPhone Personal Hotspot.** iOS may not offer the hotspot while mobile
   data is off. If it does not, remove the SIM or use option 1 or 2. Do not
   claim "no internet" unless step 2b below fails as expected.

a. Join all three laptops to that network. Turn off Bluetooth tethering and
   wired Ethernet on the laptops.

b. **Prove there is no internet** on each laptop. Both commands must fail:

```bash
curl -m 5 -sS https://example.com >/dev/null && echo "INTERNET IS AVAILABLE - stop" || echo "no internet: ok"
ping -c 2 -t 3 1.1.1.1 || true      # Linux: ping -c 2 -W 3 1.1.1.1
```

c. Find **B's IP address** on that network (write it down as `B_IP`):

```bash
ipconfig getifaddr en0           # macOS (Wi-Fi is usually en0)
ip -4 -br addr show              # Linux
```

## 3. Open the firewall on B

* **macOS:** the first time `run` starts on B, macOS may ask whether Python may
  "accept incoming network connections": choose **Allow**. If no dialog
  appears and connections fail, check System Settings › Network › Firewall ›
  Options and allow the Python in `.venv`.
* **Linux with ufw:** `sudo ufw allow 42420/tcp` (and `sudo ufw allow 8080/tcp`
  if phones will open B's web UI).

## 4. Create the nodes (one-time)

Use fresh directories and **unique labels**.

```bash
# Laptop B
python -m going_dark init --node-dir nodes/b --label B --listen 0.0.0.0:42420

# Laptop A
python -m going_dark init --node-dir nodes/a --label A --connect B_IP:42420

# Laptop C
python -m going_dark init --node-dir nodes/c --label C --connect B_IP:42420
```

## 5. Check that A and C can reach B's port

Start B's relay first (step 6), then on A and on C:

```bash
python3 -c "import socket,sys; socket.create_connection((sys.argv[1], 42420), 3); print('B reachable')" B_IP
```

If this fails while both are on the same network, the network probably blocks
device-to-device traffic ("client isolation" / "AP isolation", common on phone
hotspots and guest Wi-Fi). Turn isolation off or use a different network.

## 6. Start the nodes (keep logs)

Each laptop, terminal 1 (relay, verbose, logged to a file):

```bash
PYTHONUNBUFFERED=1 python -m going_dark -v run --node-dir nodes/b --announce-interval 5 2>&1 | tee nodes/b/run.log
```

(use `nodes/a` / `nodes/c` on the other laptops). `PYTHONUNBUFFERED=1` matters:
without it Python buffers output going into a pipe and the log can lose its
last lines. Terminal 2 (web UI):

```bash
python -m going_dark serve --node-dir nodes/b --host 0.0.0.0 --port 8080   # on B, to share with phones
python -m going_dark serve --node-dir nodes/a                              # on A and C: http://127.0.0.1:8080
```

`--announce-interval 5` makes discovery quick for a demo. The default (30 s)
also works: new and reconnected links are announced on immediately.

## 7. Test cases

Record start and end times for each test (section 8). Report IDs come from the
`report` command or the web UI's report page.

| # | Steps | Pass when |
|---|---|---|
| T1 Discovery | Start B, then A, then C. Wait 15 s. Run `python -m going_dark peers --node-dir nodes/<x>` on each. | A and C each list B; B lists A and C. Logs show `heard announce from …`. |
| T2 A → B | On A: `python -m going_dark report --node-dir nodes/a --category help --text "PHYSICAL TEST 1"`. | Within ~10 s `list` on B shows it with hops `A -> B`. On A, the web UI report page shows **ACK received** for B. |
| T3 Store-and-forward (sender gone) | Stop C first (Ctrl-C). Do T2. Then stop A (Ctrl-C, or switch off A's Wi-Fi). Start C. | C stores the report with hops `A -> B -> C` while A is offline. `list` on C shows exactly one copy. |
| T4 Hub restart | Ctrl-C B's `run`, wait 10 s, start it again. Create a new report on A. | A's TCP client reconnects (log: `Reconnected socket`), A announces on it (`interface … came up; announcing on it`), and the new report reaches B and then C. |
| T5 Wi-Fi drop and return | On C, switch Wi-Fi off. Create a report on A. Wait 60 s. Switch C's Wi-Fi back on. | C stores the report. Expect up to ~30 s for the dead link to be noticed and ~5 s for the reconnect, then seconds to deliver. Record the actual time. |
| T6 Phone browser | Phone joins the same network, opens `http://B_IP:8080`. | Feed shows B's reports; a report created on the phone is stored on B and reaches A/C. GPS and camera scanning are unavailable there (plain HTTP). |
| T7 QR (no network at all) | A device not on the network: on C open a report, show its QR code; scan it with the other device's camera app and paste the text into that node's **QR / Import** page. | Import succeeds; the hop trail gains that node's label. |

### What the log lines mean

| Log line | Meaning |
|---|---|
| `heard announce from X` | Discovery works in that direction. |
| `announcing back to X …: new peer` | Normal: this node introduces itself before offering reports. |
| `interface … came up; announcing on it` | Normal: a link (re)connected and was announced on immediately. |
| `holding going-dark/report/1 from …: sender unknown` | Normal if followed within seconds by `verifying held message` and `stored …`. |
| `discarding unverified message …: sender still unknown` | **Problem:** the sender's announce never arrived within 30 s. The sender retries; investigate if it repeats. |
| `delivery of … failed (will retry)` | No ACK in time. Occasional is fine; repeated means a link problem. |
| `Initial connection … could not be established: Connection refused` | B not running yet or firewall/port wrong. Clients retry every 5 s. |
| `WARNING: … no [stamps] section` | Node from an older version: re-run `init`. |

## 8. Record the results

Only after observing a result, add it to `docs/LIMITATIONS.md` §1 and the
README verification table. Keep the `run.log` files.

```
Date / place:
Network (router model, or phone + OS), internet proven absent (step 2b): yes/no
Laptops (model, OS version), Python, rns, lxmf (from requirements.lock):
A:            B:            C:
Announce interval:
T1 ... T7: PASS/FAIL, time taken, notes (attach the relevant log lines)
```

## Phones

Phones do not run the Python relay. They use a laptop node's web UI over the
same network (T6), or exchange reports by QR (T7). Android (Termux), iOS,
Windows and LoRa/RNode radios are untested.
