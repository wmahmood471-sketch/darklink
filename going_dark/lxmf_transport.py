"""Reticulum + LXMF transport for :class:`going_dark.relay.RelayNode`.

* Each node has a persistent Reticulum identity (``<node_dir>/identity``) and
  one LXMF delivery destination announced with the node label as its display
  name.
* Peers are discovered from ``lxmf.delivery`` announces heard on the node's
  interfaces. Peer IDs are the hex LXMF delivery destination hashes.
* Reports are sent as LXMF messages (``DIRECT`` method, i.e. over a Reticulum
  link, which gives a delivery proof) with title :data:`TITLE` and the report
  JSON as content.

``RNS`` and ``LXMF`` are imported lazily so the rest of the package (and its
unit tests) work without them installed.

API note: written against the public RNS/LXMF APIs as documented upstream
(``RNS.Reticulum``, ``RNS.Identity``, ``RNS.Transport.register_announce_handler``,
``LXMF.LXMRouter``, ``LXMF.LXMessage``). Re-check against the installed
versions if upstream changes them.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

from .report import ValidationError, validate_label

log = logging.getLogger(__name__)

TITLE = "going-dark/report/1"
ASPECT_FILTER = "lxmf.delivery"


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
    ):
        import LXMF  # noqa: N811 — upstream module names
        import RNS

        self._RNS = RNS
        self._LXMF = LXMF
        self.label = label
        self.node_dir = Path(node_dir)
        self.on_message = on_message
        self.on_peer = on_peer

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
        RNS, LXMF = self._RNS, self._LXMF
        dest_hash = bytes.fromhex(peer_hash)
        identity = RNS.Identity.recall(dest_hash)
        if identity is None:
            RNS.Transport.request_path(dest_hash)
            raise PeerUnreachable(f"identity for {peer_hash} not known yet")
        dest = RNS.Destination(identity, RNS.Destination.OUT, RNS.Destination.SINGLE, "lxmf", "delivery")
        message = LXMF.LXMessage(
            dest,
            self.destination,
            payload.decode("utf-8"),
            TITLE,
            desired_method=LXMF.LXMessage.DIRECT,
        )
        message.register_delivery_callback(lambda _m: on_delivered())
        message.register_failed_callback(lambda _m: on_failed())
        self.router.handle_outbound(message)

    # ------------------------------------------------------------------ #
    # Inbound
    # ------------------------------------------------------------------ #
    def _on_lxmf_message(self, message) -> None:
        try:
            title = message.title_as_string()
        except Exception:
            title = ""
        if title != TITLE:
            log.info("[%s] ignoring non-Going-Dark LXMF message (title=%r)", self.label, title)
            return
        source = message.source_hash.hex()
        if not getattr(message, "signature_validated", False):
            # Happens when we have not yet heard the sender's announce. The
            # report content is unverified community data either way.
            log.warning("[%s] LXMF signature from %s not validated", self.label, source)
        content = message.content
        if isinstance(content, str):
            content = content.encode("utf-8")
        if self.on_message:
            self.on_message(content, source)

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
