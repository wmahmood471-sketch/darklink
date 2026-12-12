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
