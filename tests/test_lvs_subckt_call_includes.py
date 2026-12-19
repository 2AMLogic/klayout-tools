"""Issue #9542: a ``subckt-call`` reference's ``.include`` closure is converted
with its top-level file.

``reference.form: "subckt-call"`` used to convert only the text of the file
``reference.netlist`` names, while KLayout's reader reads that file *and*
every file its ``.include``/``.inc`` lines reach. A device ``X`` card in an
included file stayed a call to an undefined subcircuit: the reader satisfied
it with an empty placeholder circuit, so a hierarchical netlist (a top file
plus the block netlists beside it -- what a hierarchical xschem flow
produces) compared with no reference devices and one
``reference.unresolved_subckt_call`` error per included card.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

import pytest

from klayout_tools.lvs import LvsError, read_reference_netlist, run_lvs
from klayout_tools.netlist_normalize_includes import convert_subckt_call_closure

NFET = "sky130_fd_pr__nfet_01v8"
SCRATCH_PREFIX = "klt-lvs-reference-"

#: The issue's minimal shape, with the leaf's pin list completed (the call
#: passes ``vss``, so the definition needs that port).
LEAF = f".subckt leaf a b c vss\nX1 a b c vss {NFET} L=0.15 W=1.0\n.ends\n"
LEAF_DEVICE = ("LEAF", "1", "NFET", 0.15, 1.0)
TOP_DEVICE = ("TOP", "3", "NFET", 0.15, 2.0)
TOP = (
    ".include leaf.spice\n"
    ".subckt top a b c vss\n"
    f"X2 a b c vss leaf\nX3 a b c vss {NFET} L=0.15 W=2.0\n.ends\n"
)
#: The layout the converted closure must compare against: both devices.
LAYOUT = (
    ".subckt top a b c vss\n"
    "M$1 a b c vss nfet L=0.15U W=1U\n"
    "M$2 a b c vss nfet L=0.15U W=2U\n"
    ".ends\n"
)
#: A device-like call to a subcircuit no table knows, beside a curated one.
UNCONVERTIBLE = (
    ".subckt bad a b c vss\n"
    f"X1 a b c vss {NFET} L=0.15 W=4.0\n"
    "X9 a b c vss my_param_cell L=1 W=2\n"
    ".ends\n"
)
TOP_WITH_BAD = (
    ".include bad.spice\n"
    ".subckt top a b c vss\n"
    f"X2 a b c vss bad\nX3 a b c vss {NFET} L=0.15 W=2.0\n.ends\n"
)


@pytest.fixture
def tmp_path(tmp_path: Path, monkeypatch) -> Path:
    """A ``.git`` marker, so ``run_lvs`` records repo-scoped paths, and a
    private temp directory, so the scratch-directory assertions cannot see
    another process's."""
    (tmp_path / ".git").mkdir()
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    return tmp_path


def _write(path: Path, text: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return str(path)


def _devices(netlist) -> list[tuple[str, str, str, float, float]]:
    """``(circuit, instance, class, L_um, W_um)`` per device, sorted."""
    return sorted(
        (
            circuit.name,
            device.name,
            device.device_class().name,
            device.parameter("L"),
            device.parameter("W"),
        )
        for circuit in netlist.each_circuit()
        for device in circuit.each_device()
    )


def _read(top: str, **kwargs):
    return read_reference_netlist(top, form="subckt-call", deck="sky130", **kwargs)


def _scratch_dirs() -> set[str]:
    return {
        name
        for name in os.listdir(tempfile.gettempdir())
        if name.startswith(SCRATCH_PREFIX)
    }


def _run(tmp_path: Path, top: str) -> dict:
    request = {
        "layout": {"netlist": _write(tmp_path / "layout.spice", LAYOUT), "top": "top"},
        "reference": {
            "netlist": _write(tmp_path / "top.spice", top),
            "top": "top",
            "form": "subckt-call",
            "deck": "sky130",
        },
        "options": {"flatten_reference": True},
    }
    _write(tmp_path / "leaf.spice", LEAF)
    _write(tmp_path / "bad.spice", UNCONVERTIBLE)
    return run_lvs(json.dumps(request))


def _unresolved(report: dict) -> list[tuple[str, str]]:
    """``(circuit, instance)`` of each unresolved-call entry, sorted."""
    return sorted(
        (
            entry["circuit"]["reference"],
            entry["instance"]["reference"],
        )
        for entry in report["mismatches"]
        if entry["category"] == "reference.unresolved_subckt_call"
    )


# --------------------------------------------------------------------------- #
# Acceptance: the issue's shape converts, and compares like the flat reference
# --------------------------------------------------------------------------- #


def test_issue_shape_converts_the_included_device_card(tmp_path):
    top = _write(tmp_path / "top.spice", TOP)
    _write(tmp_path / "leaf.spice", LEAF)

    netlist = _read(top)

    # Pre-fix: LEAF held no device -- X1 was a placeholder subcircuit call.
    assert _devices(netlist) == [LEAF_DEVICE, TOP_DEVICE]


def test_issue_shape_compares_as_the_flat_reference_would(tmp_path):
    """``flatten_reference: true``: both devices on the reference side, no
    ``reference.unresolved_subckt_call``, and the verdict the caller-side
    workaround (one flat file) gets on the same layout."""
    report = _run(tmp_path, TOP)
    workaround = _run(tmp_path, LEAF + TOP.replace(".include leaf.spice\n", ""))

    assert _unresolved(report) == []
    assert report["counts"]["devices"]["reference"] == 2
    assert report["status"] == "match"
    assert (report["status"], report["counts"]) == (
        workaround["status"],
        workaround["counts"],
    )


# --------------------------------------------------------------------------- #
# The closure: nested includes, every spelling, real directories
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "line",
    [
        ".include ../pdk/x-y/leaf.spice",
        ".include '../pdk/x-y/leaf.spice'",
        '.include "../pdk/x-y/leaf.spice"',
        ".INC ./../pdk/x-y/leaf.spice",
        ".inc '{leaf}'",
        '.include "{leaf}"',
    ],
)
def test_unquoted_and_quoted_relative_includes_are_converted(tmp_path, line):
    """A relative target resolves against the reference's directory (unquoted,
    single- or double-quoted); an absolute quoted one is read as written."""
    leaf = _write(tmp_path / "pdk" / "x-y" / "leaf.spice", LEAF)
    top = _write(
        tmp_path / "blocks" / "top.spice",
        line.format(leaf=leaf) + "\n" + TOP.replace(".include leaf.spice\n", ""),
    )

    assert _devices(_read(top)) == [LEAF_DEVICE, TOP_DEVICE]


def test_an_include_of_an_include_is_converted_too(tmp_path):
    """Three levels, each naming the next its own way: an unquoted relative
    path, a quoted relative one through a ``..`` and a hyphenated directory,
    and a double-quoted one."""
    pdk = tmp_path / "pdk" / "x-y"
    _write(
        pdk / "leaf.spice",
        f'.include "deep.spice"\n.subckt leaf a b c vss\n'
        f"X1 a b c vss {NFET} L=0.15 W=1.0\n.ends\n",
    )
    _write(
        pdk / "deep.spice",
        f".subckt deep p q r s\nX7 p q r s {NFET} L=0.15 W=7.0\n.ends\n",
    )
    _write(
        tmp_path / "blocks" / "mid.spice",
        ".inc '../pdk/x-y/leaf.spice'\n.subckt mid a b c vss\n"
        f"X5 a b c vss {NFET} L=0.15 W=5.0\nX6 a b c vss leaf\n.ends\n",
    )
    top = _write(
        tmp_path / "top.spice",
        ".include blocks/mid.spice\n.subckt top a b c vss\n"
        f"X2 a b c vss mid\nX3 a b c vss {NFET} L=0.15 W=2.0\n.ends\n",
    )

    assert _devices(_read(top)) == [
        ("DEEP", "7", "NFET", 0.15, 7.0),
        LEAF_DEVICE,
        ("MID", "5", "NFET", 0.15, 5.0),
        TOP_DEVICE,
    ]


def test_an_include_inside_a_subcircuit_body_is_converted(tmp_path):
    """The body of a subcircuit kept in its own file: its card lands in the
    circuit that includes it, as a device."""
    _write(
        tmp_path / "body.inc",
        f"X1 a b c vss {NFET} L=0.15 W=1.0\n",
    )
    top = _write(
        tmp_path / "top.spice",
        ".subckt top a b c vss\n.include body.inc\n.ends\n",
    )

    assert _devices(_read(top)) == [("TOP", "1", "NFET", 0.15, 1.0)]


def test_a_symlinked_included_file_resolves_its_own_includes_from_its_real_dir(
    tmp_path,
):
    """KLayout anchors a nested path at the real file; so does the conversion.
    ``blocks/mid.spice`` is a symlink into ``lib/``, whose own ``leaf.spice``
    is the one read -- not the decoy beside the symlink."""
    lib = tmp_path / "lib"
    _write(lib / "mid.spice", ".include leaf.spice\n.subckt mid p q r s\n.ends\n")
    _write(
        lib / "leaf.spice",
        f".subckt leaf a b c vss\nX1 a b c vss {NFET} L=0.15 W=1.0\n.ends\n",
    )
    _write(
        tmp_path / "blocks" / "leaf.spice",
        f".subckt leaf a b c vss\nX1 a b c vss {NFET} L=0.15 W=9.0\n.ends\n",
    )
    mid = tmp_path / "blocks" / "mid.spice"
    mid.symlink_to(lib / "mid.spice")
    top = _write(
        tmp_path / "top.spice",
        ".include blocks/mid.spice\n.subckt top a b c vss\nX2 a b c vss mid\n.ends\n",
    )

    assert _devices(_read(top)) == [LEAF_DEVICE]


def test_files_on_disk_are_never_modified_and_no_scratch_is_left_behind(tmp_path):
    top = _write(tmp_path / "top.spice", TOP)
    leaf = _write(tmp_path / "leaf.spice", LEAF)
    before = {path: Path(path).read_bytes() for path in (top, leaf)}
    scratch = _scratch_dirs()

    _read(top)

    assert {path: Path(path).read_bytes() for path in (top, leaf)} == before
    assert _scratch_dirs() == scratch


def test_an_unchanged_included_file_is_read_in_place(tmp_path, capsys):
    """Only a file whose text the conversion changes gets a scratch copy. The
    reader's own ``Control statement ignored`` line names the file each
    ``.temp`` card was read from."""
    util = _write(
        tmp_path / "util.spice",
        ".temp 27\n.subckt util a b c vss\nR1 a b 1k\n.ends\n",
    )
    _write(tmp_path / "leaf.spice", ".temp 27\n" + LEAF)
    top = _write(
        tmp_path / "top.spice",
        ".include leaf.spice\n.include util.spice\n.subckt top a b c vss\n"
        f"X2 a b c vss leaf\nX3 a b c vss {NFET} L=0.15 W=2.0\n"
        "X4 a b c vss util\n.ends\n",
    )

    _read(top)

    ignored = [
        line
        for line in capsys.readouterr().err.splitlines()
        if "Control statement ignored" in line
    ]
    assert f"Warning: Control statement ignored: temp in {util}, line 1" in ignored, (
        ignored
    )
    assert any(
        re.fullmatch(
            rf"Warning: Control statement ignored: temp in .*/{SCRATCH_PREFIX}[^/]*"
            r"/leaf\.spice, line 1",
            line,
        )
        for line in ignored
    ), ignored


def test_a_relative_lib_in_a_copied_file_still_resolves(tmp_path):
    """A converted copy lives elsewhere, so a relative ``.lib '<file>'
    <section>`` it carries is made absolute for it."""
    _write(
        tmp_path / "lib" / "corner.lib",
        ".lib tt\n.subckt libcell_tt a b\nR1 a b 1k\n.ends\n.endl\n",
    )
    _write(
        tmp_path / "leaf.spice",
        ".lib 'lib/corner.lib' tt\n.subckt leaf a b c vss\n"
        f"X1 a b c vss {NFET} L=0.15 W=1.0\nX5 a b libcell_tt\n.ends\n",
    )
    top = _write(tmp_path / "top.spice", TOP)

    netlist = _read(top)

    assert {circuit.name for circuit in netlist.each_circuit()} >= {
        "LEAF",
        "LIBCELL_TT",
        "TOP",
    }
    assert LEAF_DEVICE in _devices(netlist)


def test_placeholder_classes_of_included_cards_are_collected(tmp_path):
    _write(
        tmp_path / "leaf.spice",
        ".subckt leaf a b\nXR1 a b sky130_fd_pr__res_high_po_0p35 l=1u w=0.35u\n"
        ".ends\n",
    )
    top = _write(
        tmp_path / "top.spice",
        ".include leaf.spice\n.subckt top a b\nX2 a b leaf\n.ends\n",
    )
    classes: dict[str, str] = {}

    _read(top, placeholder_value_classes=classes)

    assert classes == {"res_high_po": "resistor"}


# --------------------------------------------------------------------------- #
# ``.option scale``: one scale for the whole closure
# --------------------------------------------------------------------------- #


SI_LEAF = f".subckt leaf a b c vss\nX1 a b c vss {NFET} L=150000u W=1000000u\n.ends\n"
SI_TOP = (
    ".include leaf.spice\n.subckt top a b c vss\nX2 a b c vss leaf\n"
    f"X3 a b c vss {NFET} L=150000u W=2000000u\n.ends\n"
)


def test_a_scale_declared_in_the_top_file_applies_to_included_cards(tmp_path):
    """SPICE's ``.option scale`` is netlist-wide and KLayout's reader applies
    it to every file, so the conversion bakes it into the included cards too
    and drops it from their copies (a second scaling would be 1e6 off)."""
    _write(tmp_path / "leaf.spice", SI_LEAF)
    top = _write(tmp_path / "top.spice", ".option scale=1u\n" + SI_TOP)

    assert _devices(_read(top)) == [LEAF_DEVICE, TOP_DEVICE]


def test_a_scale_declared_in_an_included_file_is_the_closure_s_scale(tmp_path):
    _write(tmp_path / "leaf.spice", ".option scale=1u\n" + LEAF)
    top = _write(tmp_path / "top.spice", SI_TOP)

    assert _devices(_read(top)) == [LEAF_DEVICE, TOP_DEVICE]


@pytest.mark.parametrize("scale", ["{s}", "0", "-1u", "abc"])
def test_an_unusable_scale_in_an_included_file_fails_the_conversion(tmp_path, scale):
    _write(tmp_path / "leaf.spice", f".option scale={scale}\n" + LEAF)
    top = _write(tmp_path / "top.spice", ".option scale=1u\n" + TOP)

    with pytest.raises(LvsError, match="is not a positive SPICE number"):
        _read(top)
    assert _scratch_dirs() == set()


def test_scales_that_disagree_across_the_closure_fail_the_conversion(tmp_path):
    _write(tmp_path / "leaf.spice", ".option scale=2u\n" + LEAF)
    top = _write(tmp_path / "top.spice", ".option scale=1u\n" + TOP)

    with pytest.raises(LvsError, match="conflicting '.option scale' values"):
        _read(top)


def test_an_include_that_cannot_be_made_absolute_keeps_its_file_as_written(
    tmp_path, capsys
):
    """A copy of the file lives elsewhere, so a file naming a path that
    cannot be quoted for it is not copied at all -- the include that reached
    it still names the original -- and the warning says why."""
    mid = _write(
        tmp_path / "mid.spice",
        f".include it's.spice\n.subckt mid a b c vss\n"
        f"X5 a b c vss {NFET} L=0.15 W=5.0\n.ends\n",
    )
    top = _write(
        tmp_path / "top.spice",
        ".include mid.spice\n.subckt top a b c vss\nX2 a b c vss mid\n.ends\n",
    )

    closure = convert_subckt_call_closure(Path(top).read_text(), top, deck="sky130")
    # The top-level text itself is unchanged: its include still names the file.
    assert closure.text == Path(top).read_text()
    assert closure.scratch_dir is None
    assert (
        f"klt: warning: reference include '{mid}' is read as written -- "
        'its .include of "it\'s.spice" cannot be made absolute; its device '
        "cards are not converted"
    ) in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# An included file the converter cannot convert
# --------------------------------------------------------------------------- #


def test_an_unconvertible_included_file_is_left_as_written_with_a_warning(
    tmp_path, capsys
):
    """The converter refuses the whole file (its rule for any one card), so
    that file is read exactly as before the issue and named on stderr -- a
    netlist that compared before is not broken -- while the other included
    files are still converted."""
    _write(tmp_path / "leaf.spice", LEAF)
    _write(tmp_path / "bad.spice", UNCONVERTIBLE)
    top = _write(tmp_path / "top.spice", ".include leaf.spice\n" + TOP_WITH_BAD)

    netlist = _read(top)

    assert [row[:2] for row in _devices(netlist)] == [("LEAF", "1"), ("TOP", "3")]
    warning = capsys.readouterr().err
    assert (
        f"klt: warning: reference include '{tmp_path / 'bad.spice'}' is read as "
        "written -- its conversion to plain-element form failed: subcircuit "
        "'my_param_cell' is not a known device for the requested deck"
    ) in warning
    assert warning.rstrip().endswith("; its device cards are not converted")
    assert warning.count("klt: warning:") == 1


def test_an_unconverted_included_file_still_reports_its_unresolved_calls(
    tmp_path,
):
    """Loud, never a silent pass: its device cards keep the reader's
    placeholder circuits and the ``reference.unresolved_subckt_call`` errors
    they always produced, and the verdict stays a mismatch."""
    report = _run(tmp_path, TOP_WITH_BAD)

    assert report["status"] == "mismatch"
    assert _unresolved(report) == [("BAD", "1"), ("BAD", "9")]


# --------------------------------------------------------------------------- #
# What the closure conversion leaves alone
# --------------------------------------------------------------------------- #


def test_a_plain_element_reference_is_not_converted(tmp_path):
    """Only ``subckt-call`` converts: under the default form an included
    device call is the reader's placeholder, as before the issue."""
    top = _write(
        tmp_path / "top.spice",
        ".include leaf.spice\n.subckt top a b c vss\nX2 a b c vss leaf\n.ends\n",
    )
    _write(tmp_path / "leaf.spice", LEAF)

    assert _devices(read_reference_netlist(top)) == []


def test_a_missing_include_still_fails_the_read_as_before(tmp_path):
    top = _write(tmp_path / "top.spice", TOP)

    with pytest.raises(LvsError, match="could not parse reference netlist") as exc:
        _read(top)

    assert "Unable to open file" in str(exc.value)
    assert _scratch_dirs() == set()
