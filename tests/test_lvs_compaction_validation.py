"""Malformed saved LVS compaction metadata must not pass full replay."""

from __future__ import annotations

import json
import shutil

import pytest

from klayout_tools.cli import main
from klayout_tools.lvs import run_lvs
from test_lvs_omit_net_correspondence import _request, _runset_request
from test_lvs_omit_net_correspondence import fake_klayout as fake_klayout
from test_lvs_omit_net_correspondence import tmp_path as tmp_path


@pytest.mark.parametrize(
    ("omit", "value"), [(True, 1), (False, 0), (True, "true"), (False, None)]
)
def test_rerun_refuses_non_boolean_omission_marker(tmp_path, capsys, omit, value):
    report = run_lvs(_request(tmp_path), omit_net_correspondence=omit)
    report["net_correspondence_omitted"] = value
    path = tmp_path / "lvs.json"
    path.write_text(json.dumps(report))

    assert main(["lvs", "--check", str(path), "--rerun", "--format", "json"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert "net_correspondence_omitted must be a boolean" in error["message"]


@pytest.mark.parametrize("value", [False, 0.0, -1, None])
@pytest.mark.skipif(
    not any(shutil.which(name) for name in ("netgen", "netgen-lvs")),
    reason="netgen is not installed",
)
def test_rerun_refuses_invalid_count_on_compacted_netgen(tmp_path, capsys, value):
    request = {**json.loads(_request(tmp_path)), "engine": "netgen"}
    report = run_lvs(json.dumps(request), omit_net_correspondence=True)
    assert report["net_correspondence_count"] == 0
    report["net_correspondence_count"] = value
    path = tmp_path / "lvs.json"
    path.write_text(json.dumps(report))

    assert main(["lvs", "--check", str(path), "--rerun", "--format", "json"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert "net_correspondence_count must be a nonnegative integer" in error["message"]


def test_runset_rerun_refuses_numeric_omission_marker(tmp_path, fake_klayout, capsys):
    report = run_lvs(_runset_request(tmp_path, 1), omit_net_correspondence=True)
    report["net_correspondence_omitted"] = 1
    path = tmp_path / "lvs.json"
    path.write_text(json.dumps(report))

    assert main(["lvs", "--check", str(path), "--rerun", "--format", "json"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert "net_correspondence_omitted must be a boolean" in error["message"]
