"""Control characters in report-carried values on five tier-report text lines
(issue #10495).

``klt signoff --manifest --format text`` names what it graded: a changed
simulation include, a physical report on another layout stream, a citation
whose deck drifted, a bound artifact's member and a compound citation's part.
Each name is a cited report's or a manifest's own text, and printed raw a
line break in one started a row. Each line now prints its values through
:func:`cli._stdout_encoding.escaped`. These cases drive the renderers with a
value holding a line break and a tab and pin that both show as ``\\n`` and
``\\t``, that the line keeps the shape it has for a plain value, that
``café`` stays ``café``, and that the report keeps the original value for
``--format json``.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from klayout_tools.cli.color import PLAIN
from klayout_tools.cli.signoff_cmd import (
    _print_input_verified,
    _print_tier_report_text,
)
from klayout_tools.cli.signoff_tier_text import (
    _print_stale_deck_drift,
    print_binding_members,
    print_citation_disclosures,
)
from klayout_tools.cli.signoff_unmet_text import print_layout_stream_mismatch
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_unmet_reasons import _REASON_LAYOUT_STREAM_MISMATCH
from test_signoff import _manifest, _power_delivery_evidence

#: A cited report's or a manifest's own text with a line break and a tab, around
#: a printable non-ASCII word that has to stay readable.
HOSTILE = "café\n\tdeck.json"
#: ``HOSTILE`` as the text report shows it.
SHOWN = r"café\n\tdeck.json"
#: Each renderer runs with a plain value -- today's output, byte for byte --
#: and with ``HOSTILE``: the same output with ``SHOWN`` in the value's place.
VALUES = [("café.json", "café.json"), (HOSTILE, SHOWN)]

ATTESTED = "sha256:" + "a" * 64
CITED = "sha256:" + "b" * 64
RUNNING = "sha256:" + "c" * 64
VERSION = "0.8.0"


def _drift(state: str = "current", **fields) -> dict:
    return {
        "state": state,
        "cited_deck_content_hash": CITED,
        "running_deck_content_hash": RUNNING,
        "cited_klt_version": VERSION,
        **fields,
    }


def _stale_line(where: str, drift: dict | None = None) -> str:
    """The ``deck_drift: stale`` line; ``where`` is its parenthetical."""
    drift = drift or _drift("stale")
    return (
        f"        deck_drift: stale{where} -- the cited report ran against a deck "
        "this klt does not ship "
        f"(cited_deck_content_hash={drift['cited_deck_content_hash']}, "
        f"running_deck_content_hash={drift['running_deck_content_hash']}, "
        f"cited_klt_version={drift['cited_klt_version']})"
    )


@pytest.mark.parametrize(("path", "shown"), [*VALUES, (None, "(unnamed)")])
def test_stale_simulation_includes_stay_on_the_input_line(capsys, path, shown):
    stale = [{"path": path}, {"path": "lower.spice"}]
    citation = {
        "input_verified": False,
        "sim_closure": {"status": "stale", "stale": stale},
    }

    _print_input_verified(citation)

    assert capsys.readouterr().out == (
        "        input: CHANGED -- recorded hashes differ for simulation includes "
        f"{shown}, lower.spice\n"
    )
    assert [row["path"] for row in stale] == [path, "lower.spice"]


@pytest.mark.parametrize(("value", "shown"), VALUES)
def test_layout_stream_conflict_stays_on_its_line(capsys, value, shown):
    conflict = {
        "item": 3,
        "kind": "drc",
        "citation": value,
        "pointer": f"/cells/{value}",
        "cwd": f"/wd/{value}",
        # The cited report's own ``provenance.input.content_hash``, as recorded.
        "content_hash": f"sha256:{value}",
    }
    block = {"attested": [ATTESTED, f"sha256:{value}"], "conflicts": [conflict]}
    item = {"detail": {_REASON_LAYOUT_STREAM_MISMATCH: block}}

    print_layout_stream_mismatch(item)

    assert capsys.readouterr().out == (
        f"        layout stream: item 2 attests {ATTESTED}, sha256:{shown}\n"
        f"        layout stream: item 3 drc ({shown}#/cells/{shown} "
        f"[cwd=/wd/{shown}]) hashed sha256:{shown}, which item 2 did not attest\n"
    )
    assert conflict["citation"] == value
    assert (conflict["pointer"], conflict["cwd"]) == (
        f"/cells/{value}",
        f"/wd/{value}",
    )
    assert conflict["content_hash"] == f"sha256:{value}"
    assert block["attested"] == [ATTESTED, f"sha256:{value}"]


@pytest.mark.parametrize(("value", "shown"), VALUES)
def test_stale_deck_drift_keeps_a_list_member_label_on_its_line(capsys, value, shown):
    graded = [{"citation": "a.json"}, {"citation": value}]
    item = {
        "citations": [{"deck_drift": _drift()}, {"deck_drift": _drift("stale")}],
        "citations_graded": graded,
    }

    print_citation_disclosures(item["citations"][0], item)

    assert capsys.readouterr().out == _stale_line(f" (member 2 of 2: {shown})") + "\n"
    assert [entry["citation"] for entry in graded] == ["a.json", value]


@pytest.mark.parametrize("key", ["file", "command"])
@pytest.mark.parametrize(("value", "shown"), VALUES)
def test_stale_deck_drift_keeps_a_compound_part_on_its_line(capsys, key, value, shown):
    part = {"kind": "lvs", "file": None, "command": None, "deck_drift": _drift("stale")}
    part[key] = value
    citation = {
        "parts": [
            {
                "kind": "erc",
                "file": "erc.json",
                "command": None,
                "deck_drift": _drift(),
            },
            part,
        ]
    }

    print_citation_disclosures(citation)

    assert capsys.readouterr().out == _stale_line(f" (lvs: {shown})") + "\n"
    assert part[key] == value


@pytest.mark.parametrize(("value", "shown"), VALUES)
def test_stale_deck_drift_keeps_the_cited_provenance_on_its_line(capsys, value, shown):
    drift = _drift("stale", cited_klt_version=value)
    drift["cited_deck_content_hash"] = f"sha256:{value}"
    original = dict(drift)

    _print_stale_deck_drift(drift)

    expected = _drift("stale", cited_klt_version=shown)
    expected["cited_deck_content_hash"] = f"sha256:{shown}"
    assert capsys.readouterr().out == _stale_line("", expected) + "\n"
    assert drift == original


@pytest.mark.parametrize(("value", "shown"), VALUES)
def test_binding_member_label_stays_on_its_line(capsys, value, shown):
    member = {"path": value, "status": "match"}

    print_binding_members([member])

    assert capsys.readouterr().out == f"        member {shown}: match\n"
    assert member["path"] == value


def _item_11(tmp_path: Path, lvs_name: str) -> tuple[dict, dict]:
    """A digital block's tier report whose item 11 cites ``lvs_name`` for its
    LVS part, and that part's citation."""
    erc, lvs, par = _power_delivery_evidence(tmp_path, kind="digital")
    named = tmp_path / lvs_name
    Path(lvs).rename(named)
    report = build_tier_report(
        _manifest(kind="digital", evidence={"11": [erc, str(named), par]})
    )
    citation = next(i for i in report["items"] if i["id"] == 11)["citation"]
    return report, next(p for p in citation["parts"] if p["kind"] == "lvs")


def _also_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.lstrip().startswith("also: ")]


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("pd-lvs.json", "pd-lvs.json"),
        pytest.param(
            "café\n\tpd-lvs.json",
            r"café\n\tpd-lvs.json",
            marks=pytest.mark.skipif(
                os.name == "nt", reason="Windows forbids LF in filenames"
            ),
        ),
    ],
)
def test_also_line_keeps_a_cited_file_on_its_line(tmp_path, capsys, name, shown):
    """End to end: the manifest names the file, so its name reaches the
    renderer the way a real report's does."""
    report, part = _item_11(tmp_path, name)

    _print_tier_report_text(report, PLAIN)

    assert _also_lines(capsys.readouterr().out) == [
        f"        also: {tmp_path}/{shown} (kind=lvs, status=match)",
        f"        also: {tmp_path}/pd-par.json (kind=place-and-route, status=ok)",
    ]
    assert part["file"] == str(tmp_path / name)


@pytest.mark.parametrize(("value", "shown"), VALUES)
def test_also_line_keeps_a_cited_command_on_its_line(tmp_path, capsys, value, shown):
    report, part = _item_11(tmp_path, "pd-lvs.json")
    part.update(file=None, command=value)

    _print_tier_report_text(report, PLAIN)

    assert _also_lines(capsys.readouterr().out)[0] == (
        f"        also: {shown} (kind=lvs, status=match)"
    )
    assert part["command"] == value
