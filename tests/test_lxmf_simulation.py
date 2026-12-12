"""LOCALHOST SIMULATION over the real Reticulum + LXMF stack.

Spawns three independent node processes on 127.0.0.1 and runs the
A -> B -> C store-and-forward scenario from going_dark.simulation.

This is a simulation on one computer, NOT physical device verification.
Skipped automatically when `rns`/`lxmf` are not installed, or when
GOING_DARK_SKIP_RNS=1. Takes roughly 20-60 seconds.
"""

import importlib.util
import os
import socket

import pytest

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(
        importlib.util.find_spec("RNS") is None or importlib.util.find_spec("LXMF") is None,
        reason="rns/lxmf not installed",
    ),
    pytest.mark.skipif(os.environ.get("GOING_DARK_SKIP_RNS") == "1", reason="GOING_DARK_SKIP_RNS=1"),
]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_a_b_c_store_and_forward_localhost_simulation(tmp_path):
    from going_dark.simulation import run_simulation

    result = run_simulation(tmp_path / "sim", _free_port(), announce_interval=2.0, timeout=90, verbose=False)
    assert result.a_marked_delivered_to_b, result.steps
    assert result.hop_trail == ["A", "B", "C"], result.steps
    assert result.copies_on_c == 1, result.steps
