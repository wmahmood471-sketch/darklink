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
from pathlib import Path
from typing import Callable

from .report import ValidationError, validate_label
from .scheduler import DeadlineScheduler

log = logging.getLogger(__name__)

TITLE = "going-dark/report/1"
ACK_TITLE = "going-dark/ack/1"  # content: the report id the receiver has committed
ACK_TIMEOUT_SECONDS = 60.0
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
        # (peer_hash, report_id) -> [attempt token, on_delivered, on_failed, deadline handle]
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

    def announce(self) -> None:
        try:
            self.router.announce(self.destination.hash)
        except AttributeError:  # very old LXMF: announce the destination directly
            self.destination.announce(app_data=self.label.encode("utf-8"))

    # ------------------------------------------------------------------ #
    # Transport protocol
    # ------------------------------------------------------------------ #
    def send(self, peer_hash, payload, on_delivered, on_failed) -> None:
        """Send a report. ``on_delivered`` fires only when ``peer_hash`` returns
        a signed application ACK for this report id (sent after the peer
        committed it to SQLite). An LXMF delivery proof alone is not enough.
        ``on_failed`` fires on LXMF failure or when no ACK arrives within
        ``ack_timeout`` seconds, returning the report to the retry path."""
        report_id = json.loads(payload)["id"]
        key = (peer_hash, report_id)
        token = object()  # identifies this attempt; a retry replaces it
        with self._pending_lock:
            old = self._pending.get(key)
            self._pending[key] = [token, on_delivered, on_failed, None]
        if old is not None:
            self._scheduler.cancel(old[3])  # superseded attempt: drop its deadline

        def fail(_m=None) -> None:
            cb = self._take_pending(key, token)
            if cb is not None:
                cb[2]()  # on_failed

        try:
            # The LXMF delivery proof is deliberately ignored: it only says the
            # bytes arrived, not that the receiver validated and stored them.
            self._send_lxmf(peer_hash, payload.decode("utf-8"), TITLE, on_failed=fail)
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

    def _send_lxmf(self, peer_hash: str, content: str, title: str, *, on_failed=None) -> None:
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
    def _on_lxmf_message(self, message) -> None:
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
        if self.on_peer:
            self.on_peer(peer_hash, label)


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
