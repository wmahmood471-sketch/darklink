import json

from going_dark.node import main


def test_init_report_list(tmp_path, capsys):
    node = tmp_path / "node_a"
    assert main(["init", "--node-dir", str(node), "--label", "A", "--connect", "127.0.0.1:4242"]) == 0
    assert (node / "reticulum" / "config").exists()
    assert (node / "reports.sqlite3").exists()
    capsys.readouterr()

    assert main(["report", "--node-dir", str(node), "--category", "hazard",
                 "--text", "Road blocked", "--lat", "1.5", "--lon", "2.5"]) == 0
    rid = capsys.readouterr().out.strip()

    assert main(["list", "--node-dir", str(node), "--json"]) == 0
    reports = json.loads(capsys.readouterr().out)
    assert [r["id"] for r in reports] == [rid]
    assert reports[0]["hop_trail"] == ["A"]

    assert main(["list", "--node-dir", str(node)]) == 0
    out = capsys.readouterr().out
    assert "unverified" in out.lower()
    assert "Road blocked" in out


def test_invalid_report_text(tmp_path, capsys):
    node = tmp_path / "n"
    main(["init", "--node-dir", str(node), "--label", "A", "--listen", "127.0.0.1:4242"])
    assert main(["report", "--node-dir", str(node), "--category", "help", "--text", "x" * 500]) == 2
    assert "invalid report" in capsys.readouterr().err


def test_invalid_label(tmp_path):
    assert main(["init", "--node-dir", str(tmp_path / "n"), "--label", "bad label",
                 "--listen", "127.0.0.1:1"]) == 2


def test_reinit_upgrades_config_and_keeps_identity_and_reports(tmp_path, capsys):
    """Nodes made before the [stamps] section must be upgradable in place."""
    from going_dark.node import warn_outdated_config

    node = tmp_path / "n"
    args = ["init", "--node-dir", str(node), "--label", "A", "--connect", "127.0.0.1:4242"]
    assert main(args) == 0
    cfg = node / "reticulum" / "config"
    old = "\n".join(l for l in cfg.read_text().splitlines()
                    if "stamps" not in l and "destination_" not in l and "proof-of-work" not in l
                    and "discoverable" not in l and "rns_config.py" not in l)
    cfg.write_text(old)  # what an older version wrote
    (node / "identity").write_bytes(b"existing-identity-key")
    capsys.readouterr()
    assert main(["report", "--node-dir", str(node), "--category", "help", "--text", "keep me"]) == 0
    rid = capsys.readouterr().out.strip()

    assert warn_outdated_config(node) is True
    assert "older Going Dark version" in capsys.readouterr().err

    assert main(args) == 0  # the documented upgrade step
    assert "[stamps]" in cfg.read_text()
    assert warn_outdated_config(node) is False
    assert (node / "identity").read_bytes() == b"existing-identity-key"
    capsys.readouterr()
    assert main(["list", "--node-dir", str(node), "--json"]) == 0
    assert [r["id"] for r in json.loads(capsys.readouterr().out)] == [rid]
