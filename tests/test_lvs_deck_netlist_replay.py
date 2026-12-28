"""Replay uses the recorded input form for deck-qualified layouts (#8738)."""

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.lvs import _reconstruct_lvs_request
from test_lvs_layout_netlist_closure import LEAF_EDITED, _nested


def test_deck_qualified_netlist_replay_detects_a_changed_reference(tmp_path, capsys):
    request, _ = _nested(tmp_path)
    document = json.loads(request.read_text())
    document["layout"]["deck"] = "sky130"
    request.write_text(json.dumps(document))
    assert main(["lvs", str(request), "--format", "json"]) == 0
    saved = capsys.readouterr().out
    assert json.loads(saved)["status"] == "match"
    report_path = tmp_path / "saved.json"
    report_path.write_text(saved)
    replay = ["lvs", "--check", str(report_path), "--rerun", "--format", "json"]
    assert main(replay) == 0
    clean = json.loads(capsys.readouterr().out)
    assert (clean["status"], clean["drift"]) == ("match", [])

    (tmp_path / "ref.spice").write_text(LEAF_EDITED)
    assert main(replay) == 3
    fault = json.loads(capsys.readouterr().out)
    assert fault["status"] == "drifted"
    assert fault["fresh"]["status"] == "mismatch"


@pytest.mark.parametrize(
    ("environment", "field"),
    [
        ({"layout_netlist_closure": []}, "netlist"),
        ({"layout_netlist_closure_error": "over quota"}, "netlist"),
        ({"layout_sha256": "legacy"}, "file"),
    ],
)
def test_deck_replay_uses_recorded_form_with_override(tmp_path, environment, field):
    committed = {
        "layout": "original",
        "provenance": {"deck": {"name": "sky130"}},
        "environment": environment,
        "top": "top",
    }
    override = str(tmp_path / "replacement")
    request = _reconstruct_lvs_request(committed, layout_path=override)
    assert request["layout"] == {"top": "top", field: override, "deck": "sky130"}
