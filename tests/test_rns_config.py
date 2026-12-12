import pytest

from going_dark.rns_config import Endpoint, NodeNetConfig, render_config, write_config


def test_endpoint_parse():
    assert Endpoint.parse("127.0.0.1:4242") == Endpoint("127.0.0.1", 4242)
    assert Endpoint.parse("[::1]:4242") == Endpoint("::1", 4242)
    for bad in ("4242", ":4242", "host:", "host:0", "host:70000", "host:abc"):
        with pytest.raises(ValueError):
            Endpoint.parse(bad)


def test_render_server_and_clients():
    text = render_config(
        NodeNetConfig(
            listen=Endpoint("127.0.0.1", 4242),
            connect=[Endpoint("10.0.0.2", 4243), Endpoint("10.0.0.3", 4244)],
        )
    )
    assert "share_instance = No" in text
    assert "enable_transport = No" in text
    assert "type = TCPServerInterface" in text
    assert "listen_port = 4242" in text
    assert text.count("type = TCPClientInterface") == 2
    assert "target_host = 10.0.0.3" in text and "target_port = 4244" in text
    assert "AutoInterface" not in text


def test_announce_stamps_are_cheap_but_enforced():
    """Reticulum 1.6 holds the first announce until its proof-of-work stamp
    exists; the upstream default (25) took minutes and made nodes
    undiscoverable. Nodes must emit a stamp at least as strong as they require."""
    from going_dark.rns_config import ANNOUNCE_STAMP_COST, ANNOUNCE_STAMP_VALUE

    text = render_config(NodeNetConfig(listen=Endpoint("127.0.0.1", 4242)))
    assert "[stamps]" in text
    assert f"destination_value = {ANNOUNCE_STAMP_VALUE}" in text
    assert f"destination_cost = {ANNOUNCE_STAMP_COST}" in text
    assert ANNOUNCE_STAMP_COST <= ANNOUNCE_STAMP_VALUE <= 20
    assert ANNOUNCE_STAMP_COST > 0  # still enforced, never switched off
    assert "enforce_stamps" not in text


def test_transport_flag():
    text = render_config(NodeNetConfig(listen=Endpoint("0.0.0.0", 1), enable_transport=True))
    assert "enable_transport = Yes" in text


def test_requires_an_interface():
    with pytest.raises(ValueError):
        render_config(NodeNetConfig())


def test_write_config(tmp_path):
    path = write_config(tmp_path / "rns", NodeNetConfig(connect=[Endpoint("127.0.0.1", 9)]))
    assert path.name == "config"
    assert "TCPClientInterface" in path.read_text()
