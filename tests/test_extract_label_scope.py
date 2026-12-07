"""``klt extract --label-scope top``: only top-cell labels name nets (issue #9298).

Extraction is flat, so by default a label drawn inside an instanced sub-cell
lands on whatever parent net touches it and joins its string onto that net's
name: a buffer built from two labelled inverters promotes the net between
the child pins as an ``A|Y`` pin, splits ``A``/``Y`` over two nets each, and
reports both as findings. ``label_scope="top"`` registers only the text drawn
directly in the resolved top cell with the connectivity graph, so the
extraction equals the one of the same layout with the child text removed --
the "child-text-stripped control" every test here compares against. Conductors,
vias and devices stay recursive and the layout is still inlined; the report
says so.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.label_scope_fixtures import LI1_ALT_TEXT, buf_pin_names, write_buf_gds
from klayout_tools.cli import main
from klayout_tools.extract import ExtractError, rerun_extract_report, run_extract
from klayout_tools.extract_runset_flags import refused_flags

_TOP = "top"


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """``test_extract.py``'s own override: seed a ``.git`` marker so a
    committed report's ``file`` is ``scope: "repo"`` and ``--rerun`` can
    locate it."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _extract(tmp_path: Path, name: str, **layout_and_scope) -> dict:
    """``run_extract`` of ``make_buf_layout(**layout_kwargs)`` on sky130.

    Everything under ``scope`` is passed to :func:`run_extract` (``top`` of
    the layout, ``label_layers``, ``label_scope``); everything else builds
    the layout. The netlist is always written so two runs can be compared
    byte for byte."""
    scope = layout_and_scope.pop("scope", {})
    path = write_buf_gds(tmp_path / f"{name}.gds", **layout_and_scope)
    return run_extract(path, "sky130", output=str(tmp_path / f"{name}.spice"), **scope)


def _control(tmp_path: Path, **layout_and_scope) -> dict:
    """The child-text-stripped control: the same layout kwargs, no label in
    ``INV``."""
    return _extract(tmp_path, "control", child_labels=False, **layout_and_scope)


def _stable(report: dict) -> dict:
    """The report without the per-run output path and timings."""
    per_run_fields = ("netlist_path", "timing")
    return {key: value for key, value in report.items() if key not in per_run_fields}


def _warning(report: dict, *needles: str) -> str:
    """The single ``warnings[]`` entry containing every ``needles``."""
    (found,) = [
        warning
        for warning in report["warnings"]
        if all(needle in warning for needle in needles)
    ]
    return found


def _spice(report: dict) -> str:
    return Path(report["netlist_path"]).read_text()


# --------------------------------------------------------------------------- #
# The core regression: child pin labels no longer leak into the parent
# --------------------------------------------------------------------------- #


def test_default_recursive_scope_gathers_child_pin_names_into_the_top(tmp_path):
    """The issue's reproduction, and the byte-identical default: without the
    setting the net joining ``inv1.Y`` and ``inv2.A`` is named ``A|Y`` and
    promoted, ``A``/``Y`` each name two nets, and the report carries no
    ``label_scope`` field whether the parameter is omitted or ``None``."""
    # A second GDS write can embed different timestamps and change the input hash.
    path = write_buf_gds(tmp_path / "buf.gds")
    report = run_extract(path, "sky130", output=str(tmp_path / "default.spice"))
    explicit_none = run_extract(
        path, "sky130", output=str(tmp_path / "explicit_none.spice"), label_scope=None
    )
    assert _stable(explicit_none) == _stable(report)

    assert buf_pin_names(report) == [
        "A",
        "A|Y",
        "VGND",
        "VPB",
        "VPB",
        "VPWR",
        "Y",
        "vsubs",
    ]
    assert report["merged_net_labels"] == [{"net": "A|Y", "labels": ["A", "Y"]}]
    assert {entry["label"] for entry in report["split_net_labels"]} == {"A", "VPB", "Y"}
    assert "label_scope" not in report


def test_top_scope_keeps_the_child_pin_connection_internal(tmp_path):
    """``label_scope="top"``: the net between two differently labelled child
    pins is an anonymous internal node -- no ``A|Y`` pin, no joined name, no
    split-label finding -- and a parent net a child label touches keeps its
    top-cell name."""
    report = _extract(tmp_path, "scoped", scope={"label_scope": _TOP})

    assert report["label_scope"] == _TOP
    assert buf_pin_names(report) == ["A", "VGND", "VPWR", "Y", "vsubs"]
    assert report["merged_net_labels"] == []
    assert report["split_net_labels"] == []
    (internal,) = [net for net in report["nets"] if net["device_count"] == 4]
    assert internal["pin"] is False and internal["pin_index"] is None
    assert internal["name"].lstrip("\\").startswith("$")


def test_top_scope_matches_the_child_text_stripped_control(tmp_path):
    """Top pins, device connectivity and the written netlist are those of the
    same layout with the child text removed -- the acceptance bar for "use
    labelled source cells directly"."""
    scoped = _extract(tmp_path, "scoped", scope={"label_scope": _TOP})
    control = _control(tmp_path)

    assert buf_pin_names(scoped) == buf_pin_names(control)
    assert scoped["device_count"] == control["device_count"] == 4
    assert scoped["devices"] == control["devices"]
    assert _spice(scoped) == _spice(control)
    assert scoped["netlist_normalized_sha256"] == control["netlist_normalized_sha256"]


def test_top_scope_keeps_a_top_label_on_a_net_a_child_label_touches(tmp_path):
    """The curated Sky130 finding: a child label ``P`` on the ``VPWR`` pad
    renames the supply port ``P|VPWR`` even with ``--top-cell-pins``. Under
    the top scope the child text never reaches the graph, so the port keeps
    its top-cell name."""
    layouts = {"extra_child_labels": (("P", 250, 2550),)}

    leaked = _extract(tmp_path, "leaked", **layouts)
    demoted = _extract(
        tmp_path, "demoted", **layouts, scope={"top_cell_pins_only": True}
    )
    scoped = _extract(tmp_path, "scoped", **layouts, scope={"label_scope": _TOP})

    (supply,) = [net for net in leaked["nets"] if "VPWR" in net["name"]]
    assert supply["name"] == "P|VPWR"
    (supply,) = [net for net in demoted["nets"] if "VPWR" in net["name"]]
    assert supply["name"] == "P|VPWR"
    (supply,) = [net for net in scoped["nets"] if "VPWR" in net["name"]]
    assert supply["name"] == "VPWR" and supply["pin"]
    assert scoped["merged_net_labels"] == []


def test_top_scope_and_top_cell_pins_are_independent(tmp_path):
    """``--top-cell-pins`` demotes below-top labels after naming; under the
    top scope there are none left to demote, so the flag changes nothing."""
    scoped = _extract(tmp_path, "scoped", scope={"label_scope": _TOP})
    both = _extract(
        tmp_path, "both", scope={"label_scope": _TOP, "top_cell_pins_only": True}
    )

    assert buf_pin_names(both) == buf_pin_names(scoped)
    assert _spice(both) == _spice(scoped)
    assert not any("below the top cell" in w for w in both["warnings"])


# --------------------------------------------------------------------------- #
# Disclosure
# --------------------------------------------------------------------------- #


def test_top_scope_discloses_the_flat_extraction_and_the_ignored_labels(tmp_path):
    """The report states that extraction is flat, that the top cell's labels
    named the nets, and how many sub-cell labels were ignored -- the
    ``label_scope`` echo records the setting itself."""
    report = _extract(tmp_path, "scoped", scope={"label_scope": _TOP})

    notice = _warning(report, "extraction is flat", "issue #9298")
    assert "every cell under 'BUF' is inlined into the top circuit" in notice
    assert (
        "--label-scope top named nets from the 4 label text(s) drawn directly in 'BUF'"
        in notice
    )
    ignored = "12 label text(s) inside instanced sub-cells (A, VGND, VPB, VPWR, Y)"
    assert f"{ignored} were ignored" in notice
    assert "options.flatten_reference" in notice
    assert report["label_scope"] == _TOP
    assert "label_scope" not in _control(tmp_path)


def test_notice_summarises_many_distinct_ignored_labels(tmp_path):
    """Beyond eight distinct ignored strings the notice lists the first eight
    (sorted) and counts the rest, so a large standard-cell library cannot
    make the entry unbounded."""
    extra = tuple(f"L{i}" for i in range(9))
    report = _extract(
        tmp_path,
        "many",
        extra_child_labels=tuple(
            (text, 900 + index, 1500) for index, text in enumerate(extra)
        ),
        scope={"label_scope": _TOP},
    )

    notice = _warning(report, "extraction is flat")
    assert (
        "30 label text(s) inside instanced sub-cells (A, L0, L1, L2, L3, L4, L5, L6, "
        "... and 6 more distinct string(s)) were ignored"
    ) in notice
    assert buf_pin_names(report) == ["A", "VGND", "VPWR", "Y", "vsubs"]


def test_default_scope_reports_no_flat_disclosure(tmp_path):
    """A request without the setting keeps its exact ``warnings[]``."""
    control = _control(tmp_path)

    assert not any("issue #9298" in w for w in control["warnings"])


def test_top_scope_with_label_text_only_in_children_is_the_zero_label_case(tmp_path):
    """The issue #1385 diagnostic reads the scoped inventory: a top cell that
    labels nothing is reported as such (not as "labels exist somewhere"),
    the ignored sub-cell labels are counted, and the result equals the
    stripped control -- only the deck-synthesized substrate global is a pin."""
    scoped = _extract(tmp_path, "scoped", top_labels=False, scope={"label_scope": _TOP})
    control = _control(tmp_path, top_labels=False)

    zero = _warning(scoped, "found 0 pin-name label(s) drawn directly in 'BUF'")
    assert "--label-scope top" in zero
    assert (
        "12 label text(s) inside instanced sub-cells were ignored by this scope" in zero
    )
    assert _warning(scoped, "extraction is flat", "from the 0 label text(s)")
    assert scoped["pin_count"] == control["pin_count"] == 1
    assert buf_pin_names(scoped) == buf_pin_names(control) == ["vsubs"]
    recursive = _extract(tmp_path, "recursive", top_labels=False)
    assert buf_pin_names(recursive) == [
        "A",
        "A|Y",
        "VGND",
        "VPB",
        "VPB",
        "VPWR",
        "Y",
        "vsubs",
    ]


def test_default_zero_label_warning_is_the_whole_tree_message(tmp_path):
    """The recursive wording is untouched: no text anywhere in the tree."""
    control = _control(tmp_path, top_labels=False)

    zero = _warning(control, "found 0 pin-name label(s)")
    assert "anywhere in 'BUF'" in zero
    assert "label-scope" not in zero
    assert "--label-scope" not in zero


# --------------------------------------------------------------------------- #
# Genuine top-cell label conflicts still surface
# --------------------------------------------------------------------------- #


def test_top_scope_surfaces_genuine_top_cell_label_conflicts(tmp_path):
    """Two top-cell labels on one net still merge (``merged_net_labels[]``)
    and one top-cell label on two nets still splits (``split_net_labels[]``):
    the scope removes child text, not the top cell's own diagnostics."""
    report = _extract(
        tmp_path,
        "conflict",
        extra_top_labels=(("B", 1050, 1500), ("A", 1000, -500)),
        scope={"label_scope": _TOP},
    )

    assert {entry["net"] for entry in report["merged_net_labels"]} == {"A|B", "A|VGND"}
    assert report["split_net_labels"] == [{"label": "A", "nets": [1, 4], "count": 2}]
    assert any("net 'A|B' merges 2 distinct labels" in w for w in report["warnings"])


# --------------------------------------------------------------------------- #
# Explicit top selection and label-layer override
# --------------------------------------------------------------------------- #


def test_top_scope_follows_the_explicit_top_selection(tmp_path):
    """The scope is relative to the *resolved* top cell. With ``BUF`` inside
    ``CHIP`` (which labels the ``A`` net ``CHIPA``), the layout's own top
    ``CHIP`` names nothing but ``CHIPA`` and the supply global under the top
    scope, while an explicit ``--top BUF`` reads ``BUF``'s labels -- and the
    recursive policy joins ``CHIPA`` into ``BUF``'s names instead."""
    chip = _extract(tmp_path, "chip", chip_cell=True, scope={"label_scope": _TOP})
    assert buf_pin_names(chip) == ["CHIPA", "vsubs"]

    buf = _extract(
        tmp_path, "buf", chip_cell=True, scope={"label_scope": _TOP, "top": "BUF"}
    )
    assert buf["top"] == "BUF"
    assert buf_pin_names(buf) == ["A", "VGND", "VPWR", "Y", "vsubs"]

    recursive = _extract(tmp_path, "recursive", chip_cell=True)
    assert buf_pin_names(recursive) == [
        "A|CHIPA",
        "A|Y",
        "VGND",
        "VPB",
        "VPB",
        "VPWR",
        "Y",
        "vsubs",
    ]


def test_top_scope_honours_the_label_layer_override(tmp_path):
    """The scope reads the *resolved* deck label layers: with the ``metal0``
    role re-pointed at another li1 purpose, only the top cell's text on that
    purpose names a net -- under the recursive policy the child's text on the
    same purpose leaks as before."""
    layouts = {"top_label_layer": LI1_ALT_TEXT, "child_label_layers": (LI1_ALT_TEXT,)}
    scope = {"label_layers": {"metal0": LI1_ALT_TEXT}}

    scoped = _extract(
        tmp_path, "scoped", **layouts, scope={**scope, "label_scope": _TOP}
    )
    assert scoped["label_layers"] == {"metal0": list(LI1_ALT_TEXT)}
    assert buf_pin_names(scoped) == ["A", "VGND", "VPWR", "Y", "vsubs"]
    assert scoped["merged_net_labels"] == []

    recursive = _extract(tmp_path, "recursive", **layouts, scope=scope)
    assert "A|Y" in buf_pin_names(recursive)

    unscoped_layers = _extract(
        tmp_path, "default_layers", **layouts, scope={"label_scope": _TOP}
    )
    assert buf_pin_names(unscoped_layers) == ["vsubs"]


# --------------------------------------------------------------------------- #
# Request entry points, validation and refusal
# --------------------------------------------------------------------------- #


def _run_json(capsys, argv: list[str]) -> tuple[int, dict]:
    capsys.readouterr()
    code = main(["extract", *argv, "--format", "json"])
    captured = capsys.readouterr()
    return code, json.loads(captured.out if code == 0 else captured.err)


def test_label_scope_request_document_and_argv_agree(tmp_path, capsys):
    """Both request entry points -- ``--label-scope top`` and the request
    document's ``label_scope`` field -- produce the same report."""
    gds = write_buf_gds(tmp_path / "buf.gds")
    request = tmp_path / "extract.request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.extract.request/1",
                "file": gds,
                "deck": "sky130",
                "no_netlist": True,
                "label_scope": _TOP,
            }
        )
    )

    argv_code, argv_report = _run_json(
        capsys, [gds, "--deck", "sky130", "--no-netlist", "--label-scope", _TOP]
    )
    request_code, request_report = _run_json(capsys, [str(request)])

    assert argv_code == request_code == 0
    assert argv_report["label_scope"] == request_report["label_scope"] == _TOP
    assert argv_report["nets"] == request_report["nets"]
    assert argv_report["warnings"] == request_report["warnings"]


def test_label_scope_text_output_states_the_scope(tmp_path, capsys):
    gds = write_buf_gds(tmp_path / "buf.gds")

    capsys.readouterr()
    assert (
        main(
            ["extract", gds, "--deck", "sky130", "--no-netlist", "--label-scope", _TOP]
        )
        == 0
    )
    lines = capsys.readouterr().out.splitlines()

    assert "label_scope: top (extraction is flat; see warnings)" in lines
    assert any(
        line.startswith("  extraction is flat: every cell under 'BUF'")
        for line in lines
    )


def test_invalid_label_scope_is_an_error_on_every_entry_point(tmp_path, capsys):
    """The CLI's ``choices`` rejects a bad token as a usage error; the library
    and the request document reject it as an application error naming the
    one accepted value, instead of silently reading the default policy."""
    gds = write_buf_gds(tmp_path / "buf.gds")
    for bad in ("recursive", "all", True, 1):
        with pytest.raises(ExtractError, match="--label-scope must be 'top'"):
            run_extract(gds, "sky130", no_netlist=True, label_scope=bad)

    with pytest.raises(SystemExit) as usage:
        main(["extract", gds, "--deck", "sky130", "--label-scope", "recursive"])
    assert usage.value.code == 2

    for value in ("everything", True, ["top"]):
        request = tmp_path / "bad.json"
        request.write_text(
            json.dumps(
                {
                    "schema": "klt.extract.request/1",
                    "file": gds,
                    "deck": "sky130",
                    "label_scope": value,
                }
            )
        )
        code, envelope = _run_json(capsys, [str(request)])
        assert code == 1
        message = envelope["error"]["message"]
        if isinstance(value, str):
            assert message.startswith("--label-scope must be 'top'")
            assert message.endswith("(got 'everything')")
        else:
            assert "request field 'label_scope' must be a string" in message


def test_label_scope_is_refused_for_the_runset_engine_and_finfet_decks(tmp_path):
    """Modes that cannot apply the setting refuse it by name: the external
    runset owns its extraction, and a FinFET deck implements none of the
    planar label machinery."""
    assert refused_flags({"label_scope": _TOP}) == ["--label-scope"]
    assert refused_flags({"label_scope": None}) == []

    gds = write_buf_gds(tmp_path / "buf.gds")
    with pytest.raises(
        ExtractError, match="deck 'asap7' is a FinFET extraction deck; .*--label-scope"
    ):
        run_extract(gds, "asap7", label_scope=_TOP)
    with pytest.raises(
        ExtractError, match="engine 'klayout-runset' cannot honour --label-scope"
    ):
        run_extract(
            gds,
            None,
            engine="klayout-runset",
            deck_file=str(tmp_path / "pdk.lvs"),
            label_scope=_TOP,
        )


# --------------------------------------------------------------------------- #
# --check --rerun replay
# --------------------------------------------------------------------------- #


def test_rerun_replays_a_committed_label_scope(tmp_path):
    """A report produced under ``--label-scope top`` reruns under it -- the
    pin fields do not drift -- and a report without the field reruns with the
    recursive policy, still without the field."""
    scoped = _extract(tmp_path, "scoped", scope={"label_scope": _TOP})
    control = _control(tmp_path)

    result = rerun_extract_report(_commit(tmp_path, "scoped", scoped))
    assert result["status"] == "match", result["drift"]
    assert result["fresh"]["label_scope"] == _TOP
    assert buf_pin_names(result["fresh"]) == buf_pin_names(scoped)

    result = rerun_extract_report(_commit(tmp_path, "control", control))
    assert result["status"] == "match", result["drift"]
    assert "label_scope" not in result["fresh"]


def test_rerun_rejects_a_malformed_committed_label_scope(tmp_path):
    """A recorded value that is not ``top`` stays malformed on replay, so the
    parser rejects it rather than silently becoming the default policy."""
    report = _extract(tmp_path, "scoped", scope={"label_scope": _TOP})
    report["label_scope"] = "everything"

    with pytest.raises(ExtractError, match="--label-scope must be 'top'"):
        rerun_extract_report(_commit(tmp_path, "bad", report))


def _commit(tmp_path: Path, name: str, report: dict) -> str:
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(report))
    return str(path)
