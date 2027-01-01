"""What the ``klt extract --check --rerun`` comparison forgives and what it does
not, for ``--safe-spice-names`` aliases and for a renumbering that reorders
``single_terminal_nets[]`` (PR #12490), on compact (``--omit-nets``) and full
reports alike."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from klayout_tools.extract_report_canonicalize import (
    _canonicalize_extract_report_for_rerun_diff as _canonical,
)
from test_extract import (
    _make_multi_single_terminal_layout,
    _make_series_nmos_layout,
    _write_gds,
)
from test_extract_omit_nets import _renamed, _rerun


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """A ``.git`` marker, so ``--check`` can resolve the recorded layout."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _multi_single_terminal(tmp_path: Path, **options: Any) -> dict[str, Any]:
    """A report with three anonymous nets, each on exactly one terminal."""
    path = _write_gds(_make_multi_single_terminal_layout(), tmp_path / "multi.gds")
    return run_extract(path, "sky130", output=str(tmp_path / "multi.spice"), **options)


@pytest.mark.parametrize("omit_nets", [True, False], ids=["compact", "full"])
def test_a_wrong_safe_spice_alias_is_drift(tmp_path, omit_nets):
    """An alias is normalized only when the writer's rule yields it from the
    net it is filed under. Two swapped aliases, an alias that is another
    name, and a collision suffix the deck does not have are all compared as
    written, including when a full report's rows repeat the wrong alias."""
    report = _multi_single_terminal(
        tmp_path, safe_spice_names=True, omit_nets=omit_nets
    )
    renames = report["safe_spice_names"]["nets"]
    first, second = list(renames)[:2]
    wrong = [
        {first: "VDD"},
        {first: renames[second], second: renames[first]},
        {first: f"{renames[first]}_dup1"},
        {first: f"{renames[first]}0"},
    ]

    assert _rerun(tmp_path, report)["status"] == "match"
    for edit in wrong:
        edited = json.loads(json.dumps(report))
        edited["safe_spice_names"]["nets"] |= edit
        for row in edited["nets"]:
            row["spice_name"] = edit.get(row["name"], row["spice_name"])
        result = _rerun(tmp_path, edited)
        assert result["status"] == "drifted", edit
        fields = [entry["field"] for entry in result["drift"]]
        assert any(field.startswith("safe_spice_names.nets.") for field in fields)


def _series_beside_pin_n_2(tmp_path: Path) -> str:
    """The series pair, whose anonymous middle net would be ``n_2``, beside a
    drawn net already labelled ``n_2``."""
    layout = _make_series_nmos_layout()
    top = layout.top_cell()
    top.shapes(layout.layer(67, 20)).insert(kdb.Box(20000, 0, 21000, 1000))
    top.shapes(layout.layer(67, 5)).insert(kdb.Text("n_2", kdb.Trans(20500, 500)))
    return _write_gds(layout, tmp_path / "collision.gds")


def test_a_collision_suffix_is_kept_and_compared(tmp_path):
    """A pin that owns ``n_2`` pushes the anonymous net to ``n_2_dup1``: a
    legitimate alias that matches, while a different suffix, or the spelling
    the pin holds, is drift."""
    report = run_extract(
        _series_beside_pin_n_2(tmp_path),
        "sky130",
        output=str(tmp_path / "collision.spice"),
        safe_spice_names=True,
        omit_nets=True,
    )
    block = report["safe_spice_names"]
    assert block["nets"] == {"\\$2": "n_2_dup1"}
    assert block["collisions"] == ["\\$2"]
    ((name, alias),) = _canonical(report)["safe_spice_names"]["nets"].items()
    assert name.startswith("$anon<") and alias == f"{name}_dup1"

    assert _rerun(tmp_path, report)["status"] == "match"
    for wrong in ("n_2_dup7", "n_2", "n_2_dup", "n_2_dup01"):
        edited = {**report, "safe_spice_names": {**block, "nets": {"\\$2": wrong}}}
        assert _rerun(tmp_path, edited)["status"] == "drifted", wrong


@pytest.mark.parametrize("omit_nets", [True, False], ids=["compact", "full"])
@pytest.mark.parametrize(
    "options",
    [{}, {"safe_spice_names": True}, {"safe_spice_names": True, "parasitics": True}],
    ids=["plain", "safe-spice-names", "safe-spice-names-parasitics"],
)
def test_renumbering_several_attached_nets_is_not_drift(tmp_path, options, omit_nets):
    """``klt extract`` lists ``single_terminal_nets[]`` by raw net name, so
    exchanging two counters also exchanges two entries. The order is as
    unstable as the counters; what each entry says is still compared."""
    report = _multi_single_terminal(tmp_path, omit_nets=omit_nets, **options)
    nets = [entry["net"] for entry in report["single_terminal_nets"]]
    assert len(nets) == 3 and all(net.startswith("\\$") for net in nets)
    # Rotate the three counters, in every spelling that carries one.
    names = {}
    for old, new in zip(nets, [*nets[1:], nets[0]], strict=True):
        names |= {old: new, f"{old}__t0": f"{new}__t0"}
        alias, renamed = f"n_{old[2:]}", f"n_{new[2:]}"
        names |= {alias: renamed, f"{alias}__t0": f"{renamed}__t0"}
    renumbered = _renamed(report, names)
    renumbered["single_terminal_nets"].sort(key=lambda entry: entry["net"])
    assert renumbered["single_terminal_nets"] != report["single_terminal_nets"]
    assert [entry["net"] for entry in renumbered["single_terminal_nets"]] == nets

    moved = json.loads(json.dumps(renumbered))
    moved["single_terminal_nets"][0]["terminal"] = "b"

    assert _canonical(renumbered) == _canonical(report)
    assert _canonical(moved) != _canonical(report)
    if "parasitics" not in options:  # which --rerun does not replay
        result = _rerun(tmp_path, renumbered)
        assert result["status"] == "match", result["drift"]
        assert _rerun(tmp_path, moved)["status"] == "drifted"
