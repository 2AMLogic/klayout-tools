"""``klt extract --omit-nets`` (issue #12481).

``nets[]`` is one row per extracted net. Under ``--abstract-cells`` on a
routed block nearly every row is an anonymous ``$N`` net with no device, and
once ``--omit-dead-metal`` has dropped ``dead_metal[]`` the rows are most of a
report committed as a provenance record. ``--omit-nets`` is the opt-in
compaction: ``nets`` becomes ``[]``, ``nets_omitted`` is ``true``, and nothing
else in the report, the netlist or the exit code moves.

These tests pin that contract, and the two readers that need the rows: the
``--check --rerun`` comparison, which rebuilds an anonymous net's identity
from ``devices[]`` instead, and the replay of the flag from the report's own
echo.

Fixtures come from ``test_extract.py`` (the reuse
``test_extract_dead_metal_omit.py`` already makes); ``tests/test_extract.py``
sits at its per-file line ratchet ceiling.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.extract import ExtractError, rerun_extract_report, run_extract
from klayout_tools.extract_omit_nets import omit_net_rows
from klayout_tools.extract_report_canonicalize import (
    _canonicalize_extract_report_for_rerun_diff as _canonical,
)
from klayout_tools.extract_rerun_replay import _replay_omissions
from klayout_tools.extract_runset_flags import refused_flags
from klayout_tools.signoff_classify import _classify
from test_extract import (
    CORPUS_DIR,
    _make_abstract_cells_layout,
    _make_inverter_layout,
    _make_series_nmos_layout,
    _write_gds,
    _write_report,
)
from test_extract_runset import _inputs as _runset_inputs

#: The only fields a flagged run may differ from an unflagged one in, plus
#: the two that differ between any two runs (a wall-clock measurement and
#: the path the netlist was written to).
_MAY_DIFFER = {"nets", "nets_omitted", "timing", "netlist_path"}


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """``tests/test_extract.py``'s own ``tmp_path`` override (issue #2659): a
    ``.git`` marker, so the layout records a locatable ``scope: "repo"``
    ``file`` envelope for ``--check`` to resolve."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _inverter(tmp_path: Path) -> str:
    return _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")


def _series(tmp_path: Path) -> str:
    return _write_gds(_make_series_nmos_layout(), tmp_path / "series.gds")


def _gf180_inverter(tmp_path: Path) -> str:
    """A real gf180mcu inverter, copied under ``tmp_path`` so ``--rerun``
    finds it. Its PMOS body is an anonymous net named by three retained
    fields: ``devices[].nets``, ``single_terminal_nets[]`` and
    ``unbiased_pmos_body_nets[]``."""
    name = "gf180mcu_fd_sc_mcu9t5v0__clkinv_1.gds"
    return shutil.copy(CORPUS_DIR / "gf180mcu" / name, tmp_path / name)


def _abstract_block(tmp_path: Path) -> str:
    """Two abstracted cells, each with an in-cell met2 island that joins no
    surviving net: the reported shape, where neither ``nets[]`` nor
    ``dead_metal[]`` carries a device."""
    layout = _make_abstract_cells_layout()
    layout.cell("SC_BUF").shapes(layout.layer(69, 20)).insert(
        kdb.Box(600, 1400, 1400, 1800)
    )
    return _write_gds(layout, tmp_path / "block.gds")


def _renamed(value: Any, names: dict[str, str]) -> Any:
    """``value`` with every string equal to a key of ``names`` replaced, dict
    keys included: what a build that numbers an anonymous net differently
    would have written."""
    if isinstance(value, dict):
        return {
            names.get(key, key): _renamed(item, names) for key, item in value.items()
        }
    if isinstance(value, list):
        return [_renamed(item, names) for item in value]
    return names.get(value, value) if isinstance(value, str) else value


def _rerun(tmp_path: Path, report: dict[str, Any]) -> dict[str, Any]:
    return rerun_extract_report(_write_report(tmp_path / "committed.json", report))


def test_omit_net_rows_empties_the_list_and_echoes_beside_it():
    report = {"net_count": 1, "nets": [{"name": "A"}], "warnings": []}

    compact = omit_net_rows(report, True)

    assert compact == {"net_count": 1, "nets": [], "nets_omitted": True, "warnings": []}
    assert list(compact) == ["net_count", "nets", "nets_omitted", "warnings"]
    assert report["nets"] == [{"name": "A"}]
    assert omit_net_rows(report, False) == {**report, "nets_omitted": False}
    assert omit_net_rows({"status": "extracted"}, True) == {"status": "extracted"}


def _cli_report(argv: list[str], capsys) -> dict[str, Any]:
    assert main(["extract", *argv, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    del report["timing"]
    return report


def test_flag_and_request_field_emit_the_same_compact_report(tmp_path, capsys):
    """Both forms drop every row, named nets and pins included, and agree on
    the whole report. ``net_count``/``pin_count`` keep the real counts."""
    path = _inverter(tmp_path)
    output = str(tmp_path / "inv.spice")
    full = _cli_report([path, "--deck", "sky130", "-o", output], capsys)
    from_flag = _cli_report(
        [path, "--deck", "sky130", "-o", output, "--omit-nets"], capsys
    )
    request = {"schema": "klt.extract.request/1", "file": path, "deck": "sky130"}
    request |= {"output": output, "omit_nets": True}
    from_doc = _cli_report([json.dumps(request)], capsys)

    assert [net["name"] for net in full["nets"] if net["pin"]] != []
    assert from_flag["nets"] == []
    assert from_flag["nets_omitted"] is True
    assert from_flag["net_count"] == len(full["nets"]) > 0
    assert from_flag["pin_count"] == sum(net["pin"] for net in full["nets"]) > 0
    assert from_doc == from_flag


@pytest.mark.parametrize("field", [{}, {"omit_nets": False}, {"omit_nets": None}])
def test_absent_or_false_keeps_the_rows_and_says_so(tmp_path, capsys, field):
    request = {"schema": "klt.extract.request/1", "file": _inverter(tmp_path)}
    request |= {"deck": "sky130", "output": str(tmp_path / "inv.spice"), **field}

    report = _cli_report([json.dumps(request)], capsys)

    assert report["nets_omitted"] is False
    assert len(report["nets"]) == report["net_count"] > 0


def test_request_field_must_be_a_boolean(tmp_path, capsys):
    request = {"schema": "klt.extract.request/1", "file": _inverter(tmp_path)}
    request |= {"deck": "sky130", "output": str(tmp_path / "inv.spice")}
    request["omit_nets"] = "true"

    assert main(["extract", json.dumps(request), "--format", "json"]) == 1

    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "'omit_nets'" in message and "boolean" in message
    assert not (tmp_path / "inv.spice").exists()


@pytest.mark.parametrize(
    ("layout", "options"),
    [
        (_inverter, {}),
        (_inverter, {"parasitics": True}),
        (_series, {"safe_spice_names": True}),
        (
            _abstract_block,
            {"abstract_cell_patterns": ("SC_BUF",), "omit_dead_metal": True},
        ),
    ],
    ids=["named-pins", "parasitics", "safe-spice-names", "abstract-cells"],
)
def test_only_the_rows_and_the_echo_differ(tmp_path, layout, options):
    """Everything else is computed from the full rows before they are
    dropped: counts, metrics, warnings, device connections, the nested
    ``parasitics.nets[]``, both netlist digests and the written bytes."""
    path = layout(tmp_path)
    full = run_extract(path, "sky130", output=str(tmp_path / "a.spice"), **options)
    omitted = run_extract(
        path, "sky130", output=str(tmp_path / "b.spice"), omit_nets=True, **options
    )

    assert full["nets"] != [] and full["nets_omitted"] is False
    assert omitted["nets"] == [] and omitted["nets_omitted"] is True
    assert list(omitted) == list(full)
    assert {key for key in full if full[key] != omitted[key]} <= _MAY_DIFFER
    assert omitted["net_count"] == len(full["nets"])
    assert omitted["pin_count"] == sum(net["pin"] for net in full["nets"])
    assert omitted["metrics"]["extract__net__count"] == len(full["nets"])
    assert omitted["warnings"] == full["warnings"]
    assert omitted["devices"] == full["devices"]
    assert omitted["netlist_sha256"] == full["netlist_sha256"] is not None
    assert omitted["netlist_normalized_sha256"] == full["netlist_normalized_sha256"]
    assert (tmp_path / "a.spice").read_bytes() == (tmp_path / "b.spice").read_bytes()
    if "parasitics" in options:
        assert omitted["parasitics"]["nets"] == full["parasitics"]["nets"] != []
    if "omit_dead_metal" in options:
        assert omitted["dead_metal"] == [] and omitted["dead_metal_omitted"] is True
        assert omitted["device_count"] == 0 and omitted["net_count"] > 0


def test_signoff_still_recognises_the_compact_report(tmp_path):
    report = run_extract(
        _inverter(tmp_path), "sky130", output=str(tmp_path / "s.spice"), omit_nets=True
    )

    assert _classify(report, "compact.json") == "extract"


def test_cheap_check_pins_the_netlist_of_a_compact_report(tmp_path, capsys):
    """Without the rows the written netlist is the connectivity record, and
    cheap ``--check --netlist`` still verifies it byte for byte."""
    netlist = tmp_path / "inv.spice"
    report = run_extract(
        _inverter(tmp_path), "sky130", output=str(netlist), omit_nets=True
    )
    committed = _write_report(tmp_path / "inv.extract.json", report)
    check = ["extract", "--check", committed, "--netlist", str(netlist)]

    assert main([*check, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"

    netlist.write_bytes(netlist.read_bytes().replace(b"VGND", b"VGNE", 1))

    assert main([*check, "--format", "json"]) == 3
    drifted = json.loads(capsys.readouterr().out)
    assert drifted["status"] == "drifted"
    assert [c["field"] for c in drifted["checks"] if not c["match"]] == [
        "netlist_sha256"
    ]


def test_rerun_replays_the_omission_from_the_echo(tmp_path):
    report = run_extract(
        _inverter(tmp_path), "sky130", output=str(tmp_path / "r.spice"), omit_nets=True
    )

    result = _rerun(tmp_path, report)

    assert result["status"] == "match", result["drift"]
    assert result["fresh"]["nets"] == []
    assert result["fresh"]["nets_omitted"] is True
    assert result["fresh"]["net_count"] == report["net_count"] > 0


def test_full_report_predating_the_echo_still_reruns_as_match(tmp_path):
    """A report written before ``nets_omitted`` existed lacks the key, which
    says what ``false`` says: it reruns with its rows and does not drift on
    the key the fresh report gained."""
    report = run_extract(
        _gf180_inverter(tmp_path), "gf180mcu", output=str(tmp_path / "old.spice")
    )
    del report["nets_omitted"]

    result = _rerun(tmp_path, report)

    assert result["status"] == "match", result["drift"]
    assert result["fresh"]["nets_omitted"] is False
    assert result["fresh"]["nets"] != []
    assert "nets_omitted" not in _canonical(result["fresh"])


def test_replay_reads_only_a_json_true():
    assert _replay_omissions({}) == {"omit_dead_metal": False, "omit_nets": False}
    assert _replay_omissions({"nets_omitted": "true"})["omit_nets"] is False
    assert _replay_omissions({"nets_omitted": 1})["omit_nets"] is False
    assert _replay_omissions({"nets_omitted": True, "dead_metal_omitted": True}) == {
        "omit_dead_metal": True,
        "omit_nets": True,
    }


def _compact_gf180(tmp_path: Path) -> tuple[dict[str, Any], int, str]:
    """A compact gf180mcu inverter report, the index of its PMOS in
    ``devices[]`` and the anonymous net that device's body sits on."""
    report = run_extract(
        _gf180_inverter(tmp_path),
        "gf180mcu",
        output=str(tmp_path / "clkinv.spice"),
        omit_nets=True,
    )
    (pmos,) = [i for i, d in enumerate(report["devices"]) if d["class"] == "pfet"]
    body = report["devices"][pmos]["nets"]["b"]
    assert body.startswith("\\$")
    assert report["unbiased_pmos_body_nets"][0]["net"] == body
    assert report["single_terminal_nets"][0]["net"] == body
    return report, pmos, body


def test_renumbering_an_attached_anonymous_net_is_not_drift(tmp_path):
    """The rows used to supply the anonymous names the comparison rewrites.
    Without them the names come from ``devices[]``, so a report that numbers
    the same net differently in its retained fields still reruns as match."""
    report, pmos, body = _compact_gf180(tmp_path)
    renumbered = _renamed(report, {body: "\\$999"})
    assert renumbered["devices"][pmos]["nets"]["b"] == "\\$999"
    assert renumbered["unbiased_pmos_body_nets"][0]["net"] == "\\$999"
    assert renumbered["single_terminal_nets"][0]["net"] == "\\$999"

    assert _canonical(renumbered) == _canonical(report)
    result = _rerun(tmp_path, renumbered)

    assert result["status"] == "match", result["drift"]
    assert result["fresh"]["devices"][pmos]["nets"]["b"] == body


def test_renumbering_a_safe_spice_alias_is_not_drift(tmp_path):
    """Under ``--safe-spice-names`` the rows also carried each anonymous
    net's ``spice_name``. A compact report keeps that pair in its
    ``safe_spice_names.nets`` map, which is where it is now read from."""
    report = run_extract(
        _series(tmp_path),
        "sky130",
        output=str(tmp_path / "series.spice"),
        safe_spice_names=True,
        omit_nets=True,
    )
    ((name, alias),) = report["safe_spice_names"]["nets"].items()
    assert name.startswith("\\$") and alias.startswith("n_")
    renumbered = _renamed(report, {name: "\\$999", alias: "n_999"})
    assert renumbered["safe_spice_names"]["nets"] == {"\\$999": "n_999"}

    assert _canonical(renumbered) == _canonical(report)
    result = _rerun(tmp_path, renumbered)

    assert result["status"] == "match", result["drift"]
    assert result["fresh"]["safe_spice_names"] == report["safe_spice_names"]
    assert result["fresh"]["nets"] == []


def test_an_alias_is_renamed_only_in_a_rename_map(tmp_path):
    """A damaged ``safe_spice_names`` block is compared as it stands, and an
    intact one does not rename the same text anywhere else in the report."""
    report, pmos, body = _compact_gf180(tmp_path)
    alias = f"n_{body[2:]}"
    report["probes"] = [{"cell": alias}]
    damaged = _canonical({**report, "safe_spice_names": {"nets": None}})
    intact = _canonical({**report, "safe_spice_names": {"nets": {body: alias}}})

    assert damaged["safe_spice_names"] == {"nets": None}
    anonymous = intact["devices"][pmos]["nets"]["b"]
    assert anonymous.startswith("$anon<")
    assert intact["safe_spice_names"] == {"nets": {anonymous: anonymous}}
    assert damaged["probes"] == intact["probes"] == [{"cell": alias}]


def test_a_real_change_in_a_compact_report_still_drifts(tmp_path):
    """Deriving names from ``devices[]`` relabels, it does not forgive: a
    terminal moved to a different named net and a changed ``net_count`` are
    both reported."""
    report, pmos, body = _compact_gf180(tmp_path)
    rewired = json.loads(json.dumps(report))
    rewired["devices"][pmos]["nets"]["b"] = "VDD"
    miscounted = {**report, "net_count": report["net_count"] + 1}

    rewired_drift = _rerun(tmp_path, rewired)
    miscounted_drift = _rerun(tmp_path, miscounted)

    assert rewired_drift["status"] == "drifted"
    # The committed side no longer attaches the anonymous net to anything, so
    # its name stays as written in the two lists that still mention it.
    anonymous = f"$anon<{report['devices'][pmos]['name']}.b>"
    assert rewired_drift["drift"] == [
        {"field": f"devices.{pmos}.nets.b", "committed": "VDD", "fresh": anonymous},
        {"field": "single_terminal_nets.0.net", "committed": body, "fresh": anonymous},
        {
            "field": "unbiased_pmos_body_nets.0.net",
            "committed": body,
            "fresh": anonymous,
        },
    ]
    assert miscounted_drift["status"] == "drifted"
    assert miscounted_drift["drift"] == [
        {
            "field": "net_count",
            "committed": report["net_count"] + 1,
            "fresh": report["net_count"],
        }
    ]


def test_runset_engine_refuses_the_flag_by_name(tmp_path):
    """The same engine restriction ``--omit-dead-metal`` has: the runset
    engine builds its own report and honours neither."""
    gds, deck = _runset_inputs(tmp_path)

    with pytest.raises(ExtractError) as exc:
        run_extract(gds, None, engine="klayout-runset", deck_file=deck, omit_nets=True)

    assert "--omit-nets" in str(exc.value)
    assert "cannot honour" in str(exc.value)
    assert refused_flags({"omit_nets": True}) == ["--omit-nets"]
    assert refused_flags({"omit_nets": False}) == []
