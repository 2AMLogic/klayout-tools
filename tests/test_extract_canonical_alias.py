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


@pytest.mark.parametrize("omit_nets", [True, False], ids=["compact", "full"])
def test_one_wrong_alias_is_drift_wherever_it_is(tmp_path, omit_nets):
    """A row's ``spice_name`` and the rename map are checked independently,
    so an edit to one is not excused by the other. The raw name and the
    structural name the comparison itself uses are wrong aliases as well:
    neither may be taken for the renamed form of the right one."""
    report = _multi_single_terminal(
        tmp_path, safe_spice_names=True, omit_nets=omit_nets
    )
    first, second = list(report["safe_spice_names"]["nets"])[:2]
    other = report["safe_spice_names"]["nets"][second]
    anonymous = next(iter(_canonical(report)["safe_spice_names"]["nets"]))
    assert first.startswith("\\$") and anonymous.startswith("$anon<")

    for wrong in ("VDD", first, other, anonymous, f"${anonymous}", None):
        edited = json.loads(json.dumps(report))
        edited["safe_spice_names"]["nets"][first] = wrong
        result = _rerun(tmp_path, edited)
        fields = [entry["field"] for entry in result["drift"]]
        assert fields == [f"safe_spice_names.nets.{anonymous}"], wrong
        if omit_nets:
            continue
        edited = json.loads(json.dumps(report))
        (row,) = [row for row in edited["nets"] if row["name"] == first]
        row["spice_name"] = wrong
        (drift,) = _rerun(tmp_path, edited)["drift"]
        assert drift["field"].endswith(".spice_name"), wrong
        assert drift["fresh"] == anonymous != drift["committed"]


@pytest.mark.parametrize("safe_spice_names", [True, False], ids=["safe", "plain"])
def test_a_wrong_parasitics_alias_is_compared(tmp_path, safe_spice_names):
    """``parasitics.nets[].spice_name`` is checked against its own ``net``.
    Without ``--safe-spice-names`` the deck spells an anonymous net as the
    report does, so there ``n_6`` is the wrong one and ``\\$6`` the right."""
    report = _multi_single_terminal(
        tmp_path, safe_spice_names=safe_spice_names, parasitics=True
    )
    row = report["parasitics"]["nets"][0]
    raw, alias = row["net"], f"n_{row['net'][2:]}"
    right, wrong = (alias, raw) if safe_spice_names else (raw, alias)
    assert row["spice_name"] == right
    expected = _canonical(report)
    canonical = expected["parasitics"]["nets"][0]
    assert canonical["spice_name"] == canonical["net"] != raw

    for value in (wrong, canonical["net"], f"{right}0"):
        row["spice_name"] = value
        assert _canonical(report) != expected, value


@pytest.mark.parametrize("omit_nets", [True, False], ids=["compact", "full"])
def test_a_structural_name_written_into_a_report_is_drift(tmp_path, omit_nets):
    """A net reference that already reads like the comparison's own name for
    that net is not what ``klt extract`` wrote there."""
    report = _multi_single_terminal(tmp_path, omit_nets=omit_nets)
    view = _canonical(report)
    assert _canonical(view) == view  # which has no counters left to rename
    entry = report["single_terminal_nets"][0]
    assert entry["net"].startswith("\\$")
    entry["net"] = f"$anon<{entry['device']}.{entry['terminal']}>"
    assert entry in view["single_terminal_nets"]

    assert _rerun(tmp_path, report)["status"] == "drifted"


@pytest.mark.parametrize("omit_nets", [True, False], ids=["compact", "full"])
def test_a_cell_spelled_like_an_alias_is_not_renamed(tmp_path, omit_nets):
    """An alias is renamed only where the report names a net's alias. A top
    cell called ``n_2`` keeps its name, so renumbering the net ``\\$2``
    does not read as a different top cell, and a different cell still does."""
    layout = _make_series_nmos_layout(top_name="n_2")
    report = run_extract(
        _write_gds(layout, tmp_path / "n_2.gds"),
        "sky130",
        output=str(tmp_path / "n_2.spice"),
        safe_spice_names=True,
        omit_nets=omit_nets,
    )
    assert report["top"] == "n_2"
    assert report["safe_spice_names"]["nets"] == {"\\$2": "n_2"}
    names = {"\\$2": "\\$999", "n_2": "n_999"}
    renumbered = dict(report)
    for key in ("devices", "nets", "safe_spice_names"):  # every net reference
        renumbered[key] = _renamed(report[key], names)
    assert renumbered["devices"] != report["devices"]

    result = _rerun(tmp_path, renumbered)

    assert result["status"] == "match", result["drift"]
    assert _canonical(renumbered)["top"] == "n_2"
    assert _canonical({**renumbered, "top": "n_999"}) != _canonical(report)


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
