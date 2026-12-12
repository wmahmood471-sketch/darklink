"""Reticulum + LXMF transport for :class:`going_dark.relay.RelayNode`.

* Each node has a persistent Reticulum identity (``<node_dir>/identity``) and
  one LXMF delivery destination announced with the node label as its display
  name.
* Peers are discovered from ``lxmf.delivery`` announces heard on the node's
  interfaces. Peer IDs are the hex LXMF delivery destination hashes.
* Reports are sent as LXMF messages (``DIRECT`` method, i.e. over a Reticulum
  link) with title :data:`TITLE` and the report JSON as content.
* Messages whose LXMF signature was not validated are dropped.
* A report counts as delivered only when the receiver sends back a signed
  :data:`ACK_TITLE` message naming the report id, which it does after the
  report is committed to its SQLite store (or was already stored).

Reliability rules (each fixes a failure observed in the per-node logs):

* **Identity before data.** A receiver can only validate a message's
  signature if it has heard the sender's announce. When this node hears a
  peer that is new, or has not been heard for ``peer_fresh_seconds``, it
  announces itself *before* offering that peer any reports (rate-limited).
* **Verify late instead of losing the message.** If a message's sender is
  unknown, its signature cannot be checked yet. The receiver requests a
  path to the sender (the sender answers with an announce) and holds the
  signed LXMF bytes briefly (bounded count, size and age). As soon as the
  sender's identity is known, :meth:`LxmfTransport.retry_held` re-runs
  LXMF's own full signature check on those bytes; only a message that then
  validates is ingested and acknowledged. Until then nothing is accepted or
  ACKed, so signature checks are never bypassed. (Reticulum allows one
  announce per destination per second and defers extras by 2.5 s, so an
  announce sent just before a message can arrive after it.)
* **Announce on (re)connect.** :meth:`LxmfTransport.poll_interfaces`
  announces on any Reticulum interface that has just come up: a TCP client
  that reconnected, or a new client accepted by a TCP server. Without this,
  a peer that connected after our last announce could not reach us until
  the next periodic announce.
* **Retry when a proof arrives without an ACK.** The LXMF delivery proof
  only means the bytes arrived; the application ACK follows within a
  couple of round trips if the receiver stored the report. Once the proof
  is in, the attempt's deadline is moved to ``ack_after_proof`` seconds
  (unless it is already sooner): a missing ACK then means the receiver
  dropped or rejected the message, and the report is retried promptly
  instead of after the full ``ack_timeout``.

``RNS`` and ``LXMF`` are imported lazily so the rest of the package (and its
unit tests) work without them installed.

API note: written against the public RNS/LXMF APIs as documented upstream
(``RNS.Reticulum``, ``RNS.Identity``, ``RNS.Transport.register_announce_handler``,
``LXMF.LXMRouter``, ``LXMF.LXMessage``). Re-check against the installed
versions if upstream changes them.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Callable

from .report import ValidationError, validate_label
from .scheduler import DeadlineScheduler

log = logging.getLogger(__name__)

TITLE = "going-dark/report/1"
ACK_TITLE = "going-dark/ack/1"  # content: the report id the receiver has committed
ACK_TIMEOUT_SECONDS = 60.0       # no LXMF proof and no ACK: give up on this attempt
ACK_AFTER_PROOF_SECONDS = 15.0   # proof arrived, ACK did not: the receiver dropped it
PEER_FRESH_SECONDS = 90.0        # a peer not heard for this long gets an announce back
ANNOUNCE_BACK_MIN_INTERVAL = 2.0  # global floor between announce-backs
UNKNOWN_SENDER_PR_INTERVAL = 10.0  # at most one path request per unknown sender per window
HELD_MAX_MESSAGES = 32           # unverified messages waiting for their sender's identity
HELD_MAX_BYTES = 8 * 1024        # a report message is ~2 KB; larger ones are not held
HELD_SECONDS = 30.0              # after this an unverified message is discarded
ASPECT_FILTER = "lxmf.delivery"

_shared_scheduler: DeadlineScheduler | None = None
_shared_scheduler_lock = threading.Lock()


def shared_ack_scheduler() -> DeadlineScheduler:
    """The process-wide scheduler for ACK deadlines (one thread for all sends)."""
    global _shared_scheduler
    with _shared_scheduler_lock:
        if _shared_scheduler is None:
            _shared_scheduler = DeadlineScheduler(name="going-dark-ack-deadlines")
        return _shared_scheduler


class PeerUnreachable(RuntimeError):
    pass


class LxmfTransport:
    # Class-level defaults, so tuning is per instance and tests that build a
    # transport without RNS (``__new__``) get the same behaviour.
    ack_after_proof = ACK_AFTER_PROOF_SECONDS
    peer_fresh_seconds = PEER_FRESH_SECONDS

    def __init__(
        self,
        label: str,
        node_dir: str | Path,
        *,
        on_message: Callable[[bytes, str], object] | None = None,
        on_peer: Callable[[str, str], None] | None = None,
        scheduler: DeadlineScheduler | None = None,
    ):
        import LXMF  # noqa: N811 — upstream module names
        import RNS

        self._RNS = RNS
        self._LXMF = LXMF
        self.label = label
        self.node_dir = Path(node_dir)
        self.on_message = on_message
        self.on_peer = on_peer
        self.ack_timeout = ACK_TIMEOUT_SECONDS
        # (peer_hash, report_id) ->
        #   [attempt token, on_delivered, on_failed, deadline handle, sent_at (monotonic)]
        self._pending: dict = {}
        self._pending_lock = threading.Lock()
        self._scheduler = scheduler if scheduler is not None else shared_ack_scheduler()

        self.reticulum = RNS.Reticulum(configdir=str(self.node_dir / "reticulum"))

        id_path = self.node_dir / "identity"
        if id_path.exists():
            self.identity = RNS.Identity.from_file(str(id_path))
        else:
            self.identity = RNS.Identity()
            self.identity.to_file(str(id_path))

        lxmf_dir = self.node_dir / "lxmf"
        lxmf_dir.mkdir(parents=True, exist_ok=True)
        self.router = LXMF.LXMRouter(identity=self.identity, storagepath=str(lxmf_dir))
        self.destination = self.router.register_delivery_identity(self.identity, display_name=label)
        self.router.register_delivery_callback(self._on_lxmf_message)
        RNS.Transport.register_announce_handler(_AnnounceHandler(self))

    @property
    def address(self) -> str:
        return self.destination.hash.hex()

    def announce(self, attached_interface=None) -> None:
        """Announce our LXMF delivery destination (on one interface, if given)."""
        try:
            if attached_interface is None:
                self.router.announce(self.destination.hash)
            else:
                self.router.announce(self.destination.hash, attached_interface=attached_interface)
        except (AttributeError, TypeError):  # very old LXMF: announce the destination directly
            self.destination.announce(app_data=self.label.encode("utf-8"))

    def ready(self) -> bool:
        """False while our own announce is still waiting for its proof-of-work
        stamp. Until it has gone out, peers cannot know our identity and would
        drop anything we send, so the relay holds back (see RelayNode.flush)."""
        RNS = self.__dict__.get("_RNS")
        dest = self.__dict__.get("destination")
        if RNS is None or dest is None:
            return True
        if not getattr(getattr(RNS, "Transport", None), "STAMP_DESTINATIONS", False):
            return True  # this Reticulum version does not stamp announces
        return getattr(dest, "stamp", True) is not None

    def _lazy(self, name: str, factory):
        """Per-instance state that also exists on transports built with ``__new__``."""
        value = self.__dict__.get(name)
        if value is None:
            value = self.__dict__.setdefault(name, factory())
        return value

    def poll_interfaces(self) -> int:
        """Announce on every Reticulum interface that has come up since the last
        poll (a reconnected TCP client, or a new client of our TCP server).
        Call regularly from the run loop. Returns the number of announces sent.

        The first poll only records the current state: the startup announce
        already covered interfaces that were up at that point.
        """
        seen = self._lazy("_iface_online", dict)
        first = not self.__dict__.get("_iface_polled", False)
        self.__dict__["_iface_polled"] = True
        try:
            interfaces = list(self._RNS.Transport.interfaces)
        except Exception:
            return 0
        sent = 0
        alive = set()
        for iface in interfaces:
            key = id(iface)
            alive.add(key)
            online = bool(getattr(iface, "online", False))
            was = seen.get(key)
            seen[key] = online
            if first or not online or was:
                continue
            log.info("[%s] interface %s came up; announcing on it", self.label, iface)
            try:
                self.announce(attached_interface=iface)
                sent += 1
            except Exception:
                log.exception("[%s] announce on %s failed", self.label, iface)
        for key in list(seen):
            if key not in alive:
                del seen[key]
        return sent

    # ------------------------------------------------------------------ #
    # Transport protocol
    # ------------------------------------------------------------------ #
    def send(self, peer_hash, payload, on_delivered, on_failed) -> None:
        """Send a report. ``on_delivered`` fires only when ``peer_hash`` returns
        a signed application ACK for this report id (sent after the peer
        committed it to SQLite). An LXMF delivery proof alone is not enough.
        ``on_failed`` fires on LXMF failure, when no ACK arrives within
        ``ack_timeout`` seconds, or when no ACK arrives within
        ``ack_after_proof`` seconds of the LXMF delivery proof, returning the
        report to the retry path."""
        report_id = json.loads(payload)["id"]
        key = (peer_hash, report_id)
        token = object()  # identifies this attempt; a retry replaces it
        with self._pending_lock:
            old = self._pending.get(key)
            self._pending[key] = [token, on_delivered, on_failed, None, time.monotonic()]
        if old is not None:
            self._scheduler.cancel(old[3])  # superseded attempt: drop its deadline

        def fail(_m=None) -> None:
            cb = self._take_pending(key, token)
            if cb is not None:
                cb[2]()  # on_failed

        def proof(_m=None) -> None:
            # The proof is never treated as delivery: it only says the bytes
            # arrived. It does tell us the ACK is now due soon, so a receiver
            # that dropped the message is detected quickly.
            self._expect_ack_soon(key, token, fail)

        try:
            self._send_lxmf(peer_hash, payload.decode("utf-8"), TITLE, on_failed=fail, on_proof=proof)
        except Exception:
            self._take_pending(key, token)
            raise
        # One shared scheduler thread handles every ACK deadline.
        handle = self._scheduler.schedule(self.ack_timeout, fail)
        with self._pending_lock:
            entry = self._pending.get(key)
            if entry is not None and entry[0] is token:
                entry[3] = handle
                handle = None
        if handle is not None:  # attempt already settled (e.g. synchronous LXMF failure)
            self._scheduler.cancel(handle)

    def _expect_ack_soon(self, key, token, fail) -> None:
        """LXMF proof received for attempt ``token``: bring its single deadline
        forward to ``ack_after_proof`` seconds from now, if that is sooner."""
        with self._pending_lock:
            entry = self._pending.get(key)
            if entry is None or entry[0] is not token or entry[3] is None:
                return  # settled, superseded, or deadline not armed yet
            sent_at = entry[4] if len(entry) > 4 else time.monotonic()
            remaining = self.ack_timeout - (time.monotonic() - sent_at)
            if remaining <= self.ack_after_proof:
                return
            old = entry[3]
            entry[3] = self._scheduler.schedule(self.ack_after_proof, fail)
        self._scheduler.cancel(old)

    def _send_lxmf(self, peer_hash: str, content: str, title: str, *, on_failed=None,
                   on_proof=None) -> None:
        RNS, LXMF = self._RNS, self._LXMF
        dest_hash = bytes.fromhex(peer_hash)
        identity = RNS.Identity.recall(dest_hash)
        if identity is None:
            RNS.Transport.request_path(dest_hash)
            raise PeerUnreachable(f"identity for {peer_hash} not known yet")
        dest = RNS.Destination(identity, RNS.Destination.OUT, RNS.Destination.SINGLE, "lxmf", "delivery")
        message = LXMF.LXMessage(dest, self.destination, content, title,
                                 desired_method=LXMF.LXMessage.DIRECT)
        if on_failed is not None:
            message.register_failed_callback(on_failed)
        if on_proof is not None:
            message.register_delivery_callback(on_proof)
        self.router.handle_outbound(message)

    def _take_pending(self, key, token=None):
        """Pop the pending attempt for ``key`` (only if it is ``token``, when given)
        and cancel its ACK deadline."""
        with self._pending_lock:
            entry = self._pending.get(key)
            if entry is None or (token is not None and entry[0] is not token):
                return None
            self._pending.pop(key)
        self._scheduler.cancel(entry[3])
        return entry

    # ------------------------------------------------------------------ #
    # Inbound
    # ------------------------------------------------------------------ #
    def _on_lxmf_message(self, message, _held_retry: bool = False) -> None:
        try:
            title = message.title_as_string()
        except Exception:
            title = ""
        if title not in (TITLE, ACK_TITLE):
            log.info("[%s] ignoring non-Going-Dark LXMF message (title=%r)", self.label, title)
            return
        source = message.source_hash.hex()
        if getattr(message, "signature_validated", False) is not True:
            # Usually: the sender's announce has not been heard yet. Drop it;
            # no ACK is sent, so the sender retries once we know its identity.
            if self._request_unknown_sender(message) and not _held_retry:
                self._hold_unverified(message, source)
                log.warning("[%s] holding %s from %s: sender unknown, signature not validated yet",
                            self.label, title, source)
            else:
                log.warning("[%s] dropping %s from %s: LXMF signature not validated",
                            self.label, title, source)
            return
        content = message.content
        try:
            if isinstance(content, str):
                content = content.encode("utf-8")
            content = bytes(content)
        except (UnicodeEncodeError, TypeError, ValueError):
            log.warning("[%s] dropping %s from %s: content is not valid UTF-8 text",
                        self.label, title, source)
            return

        if title == ACK_TITLE:
            self._on_ack(content, source)
            return
        if not self.on_message:
            return
        try:
            result = self.on_message(content, source)
        except Exception:
            log.exception("[%s] failed to ingest report from %s; not acknowledging", self.label, source)
            return
        if getattr(result, "committed", False):
            try:
                self._send_lxmf(source, result.report.id, ACK_TITLE)
            except Exception:  # sender will time out and retry; the retry is a duplicate -> re-ACK
                log.exception("[%s] could not send ACK for %s to %s", self.label, result.report.id, source)

    def _request_unknown_sender(self, message) -> bool:
        """If the signature could not be checked because the sender is unknown,
        ask for a path to it (the sender answers with an announce) and return
        True. Returns False for anything else, e.g. an invalid signature.
        Nothing is accepted here."""
        LXMF = self.__dict__.get("_LXMF")
        unknown = getattr(getattr(LXMF, "LXMessage", None), "SOURCE_UNKNOWN", None)
        if unknown is None or getattr(message, "unverified_reason", None) != unknown:
            return False  # e.g. an invalid signature: never ask for that sender
        source = bytes(message.source_hash)
        asked = self._lazy("_path_requested", dict)
        now = time.monotonic()
        if now - asked.get(source, float("-inf")) >= UNKNOWN_SENDER_PR_INTERVAL:
            asked[source] = now
            try:
                self._RNS.Transport.request_path(source)
                log.info("[%s] requested path to unknown sender %s", self.label, source.hex())
            except Exception:
                log.exception("[%s] path request for %s failed", self.label, source.hex())
        return True

    def _hold_unverified(self, message, source: str) -> bool:
        """Keep the signed LXMF bytes of a message from an unknown sender so
        that it can be verified once the sender's identity arrives. Bounded by
        count, size and age; the oldest entry is evicted first."""
        packed = getattr(message, "packed", None)
        if not isinstance(packed, (bytes, bytearray)) or len(packed) > HELD_MAX_BYTES:
            return False
        held = self._lazy("_held", dict)
        lock = self._lazy("_held_lock", threading.Lock)
        with lock:
            packed = bytes(packed)
            if packed in held:
                return True
            while len(held) >= HELD_MAX_MESSAGES:
                held.pop(next(iter(held)))  # dicts keep insertion order: oldest first
            held[packed] = (time.monotonic() + HELD_SECONDS, source)
        return True

    def retry_held(self) -> int:
        """Re-verify held messages whose sender's identity is now known. Each
        is re-unpacked with ``LXMF.LXMessage.unpack_from_bytes``, which runs
        LXMF's full signature check; it then goes through the normal inbound
        path, so only a valid message is ingested and acknowledged. Expired
        entries are discarded. Returns the number of messages re-checked."""
        held = self.__dict__.get("_held")
        if not held:
            return 0
        lock = self._lazy("_held_lock", threading.Lock)
        now = time.monotonic()
        ready = []
        with lock:
            for packed, (deadline, source) in list(held.items()):
                if now > deadline:
                    del held[packed]
                    log.info("[%s] discarding unverified message from %s: sender still unknown",
                             self.label, source)
                elif self._RNS.Identity.recall(bytes.fromhex(source)) is not None:
                    del held[packed]
                    ready.append((packed, source))
        for packed, source in ready:
            try:
                message = self._LXMF.LXMessage.unpack_from_bytes(packed)
            except Exception:
                log.exception("[%s] could not re-read held message from %s", self.label, source)
                continue
            log.info("[%s] sender %s now known; verifying held message", self.label, source)
            self._on_lxmf_message(message, _held_retry=True)
        return len(ready)

    def _on_ack(self, content: bytes, source: str) -> None:
        try:
            report_id = content.decode("ascii").strip()
        except UnicodeDecodeError:
            return
        cb = self._take_pending((source, report_id))
        if cb is None:
            log.debug("[%s] ignoring unexpected ACK for %r from %s", self.label, report_id, source)
            return
        cb[1]()  # on_delivered

    def _on_announce(self, destination_hash: bytes, app_data) -> None:
        if destination_hash == self.destination.hash:
            return
        peer_hash = destination_hash.hex()
        label = _label_from_app_data(self._LXMF, app_data) or f"peer-{peer_hash[:8]}"
        try:
            validate_label(label)
        except ValidationError:
            label = f"peer-{peer_hash[:8]}"
        log.debug("[%s] heard announce from %s (%s)", self.label, label, peer_hash)
        # Announce back first, so the peer knows our identity before the
        # reports that on_peer is about to offer it reach it.
        self._announce_back(peer_hash, label)
        # Reticulum stored the announced identity before calling us, so any
        # message held because this sender was unknown can be verified now.
        self.retry_held()
        if self.on_peer:
            self.on_peer(peer_hash, label)

    def _announce_back(self, peer_hash: str, label: str) -> bool:
        """Announce if ``peer_hash`` is new to this process or has not been
        heard for ``peer_fresh_seconds``. Returns True if an announce was sent.

        Converges: once both sides have heard each other recently, neither
        announces back again. A global floor bounds the announce rate."""
        heard = self._lazy("_heard_at", dict)
        lock = self._lazy("_announce_lock", threading.Lock)
        now = time.monotonic()
        with lock:
            last = heard.get(peer_hash)
            heard[peer_hash] = now
            if last is not None and now - last <= self.peer_fresh_seconds:
                return False
            if now - self.__dict__.get("_last_announce_back", float("-inf")) < ANNOUNCE_BACK_MIN_INTERVAL:
                return False
            self.__dict__["_last_announce_back"] = now
        log.info("[%s] announcing back to %s (%s): %s", self.label, label, peer_hash,
                 "new peer" if last is None else "not heard recently")
        try:
            self.announce()
        except Exception:
            log.exception("[%s] announce-back failed", self.label)
            return False
        return True


class _AnnounceHandler:
    def __init__(self, transport: LxmfTransport):
        self.aspect_filter = ASPECT_FILTER
        self._transport = transport

    def received_announce(self, destination_hash, announced_identity, app_data, *args, **kwargs):
        try:
            self._transport._on_announce(destination_hash, app_data)
        except Exception:
            log.exception("announce handler failed")


def _label_from_app_data(LXMF, app_data) -> str | None:
    if not app_data:
        return None
    fn = getattr(LXMF, "display_name_from_app_data", None)
    if fn is not None:
        try:
            name = fn(app_data)
            if name:
                return name
        except Exception:
            pass
    try:
        return bytes(app_data).decode("utf-8")
    except Exception:
        return None
