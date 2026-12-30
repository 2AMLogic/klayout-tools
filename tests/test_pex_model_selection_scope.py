"""Where ``klt pex``'s fixed-width resistor selection applies (issue #12224):
which schematic calls count, which top they belong to, and which files are
rewritten and published. Layouts and helpers come from
``test_pex_model_selection``.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from klayout_tools import pex_model_selection
from klayout_tools.pex import PexError
from klayout_tools.pex_model_selection import _rewrite_cards, run_owned_output
from test_pex_model_selection import (
    _card,
    _dut,
    _extract_only,
    _generic,
    _layout,
    _pex,
    _request,
    _wrapper,
    _x_cards,
    content_hash,
    needs_ngspice,
)

XHIGH = _wrapper("xhigh", 1.41)


def _models(path: Path) -> set[str]:
    """The model each ``X`` card of an extracted netlist calls."""
    return {[t for t in card if "=" not in t][-1] for card in _x_cards(path)}


@pytest.mark.parametrize(
    ("params", "selected"),
    [
        ("l=6 w=1.41", True),
        ("l=6 w={1.41}", True),
        ("l=6 w=2.85", False),
        ("l=6 W={wres}", False),
        ("l=6 w=1.41 w=2.85", False),
    ],
)
def test_wrapper_call_must_keep_the_nominal_width(tmp_path, params, selected):
    dut = _dut(tmp_path, _card(XHIGH, params))

    report = _extract_only(tmp_path, _layout(tmp_path), dut)

    assert _models(tmp_path / "out.spice") == {XHIGH if selected else _generic("xhigh")}
    assert ("model_selections" in report) is selected
    assert (report["model_mismatch"] is None) is selected


def test_one_overriding_call_leaves_the_width_unresolved(tmp_path):
    dut = _dut(tmp_path, _card(XHIGH), _card(XHIGH, "l=6 w=2.85", name="XR2"))

    report = _extract_only(tmp_path, _layout(tmp_path), dut)

    assert "model_selections" not in report


def _two_tops(tmp_path: Path, a: str, b: str) -> str:
    path = tmp_path / "dut.spice"
    path.write_text(
        "".join(
            f".SUBCKT {top} RA RB vsubs\n{_card(model)}\n.ENDS\n"
            for top, model in (("RES_A", a), ("RES_B", b))
        )
    )
    return str(path)


@needs_ngspice
@pytest.mark.parametrize("exchanged", [False, True], ids=["own", "exchanged"])
def test_multi_top_selects_from_each_tops_own_calls(tmp_path, exchanged):
    tops = ("RES_A", "RES_B")
    layout = _layout(tmp_path, ("RES_A", "xhigh", 1.41), ("RES_B", "high", 1.41))
    calls = [XHIGH, _wrapper("high", 1.41)]
    dut = _two_tops(tmp_path, *(reversed(calls) if exchanged else calls))

    report = _pex(
        tmp_path,
        layout,
        [_request(tmp_path, dut, tops)],
        top=list(tops),
        output=str(tmp_path / "out.spice"),
    )

    models = _models(tmp_path / "out.spice")
    if exchanged:
        assert report["status"] == "not_checked"
        assert report["model_mismatch"]["kind"] == "model_set"
        assert "model_selections" not in report
        assert models == {_generic("xhigh"), _generic("high")}
    else:
        assert report["status"] == "pass", report
        assert report["model_mismatch"] is None
        assert [s["cards"] for s in report["model_selections"]] == [1, 1]
        assert models == set(calls)


@pytest.mark.parametrize(
    "tops",
    [("RES",), pytest.param(("RES_A", "RES_B"), marks=needs_ngspice)],
    ids=["one", "two"],
)
def test_shared_output_is_published_whole_and_never_read_back(
    tmp_path, monkeypatch, tops
):
    """Another run rewriting ``-o`` mid-run changes nothing this run reports."""
    layout = _layout(tmp_path, *((top, "xhigh", 1.41) for top in tops))
    dut = _dut(tmp_path, _card(XHIGH), tops=tops)
    shared = tmp_path / "out.spice"
    shared.write_text("another run\n")
    reader = tmp_path / "reader.spice"
    os.link(shared, reader)
    rewrite = pex_model_selection._rewrite_file

    def interleaved(path, selected):
        assert Path(path) != shared
        shared.write_text("another run, again\n")
        return rewrite(path, selected)

    monkeypatch.setattr(pex_model_selection, "_rewrite_file", interleaved)
    if len(tops) == 1:
        report = _extract_only(tmp_path, layout, dut, output=str(shared))
    else:
        report = _pex(
            tmp_path,
            layout,
            [_request(tmp_path, dut, tops)],
            top=list(tops),
            output=str(shared),
        )

    assert _models(shared) == {XHIGH}
    assert report["model_selections"][0]["cards"] == len(tops)
    assert report["extraction"]["netlist_sha256"] == content_hash(shared)
    # Replaced, not written through: a reader of the old file is undisturbed.
    assert reader.read_text() == "another run, again\n"
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("target", ["file/out.spice", "pipe"])
def test_unpublishable_output_is_reported(tmp_path, target):
    (tmp_path / "file").write_text("")
    os.mkfifo(tmp_path / "pipe")
    dut = _dut(tmp_path, _card(XHIGH))

    with pytest.raises(PexError, match="cannot publish the extracted netlist"):
        _extract_only(tmp_path, _layout(tmp_path), dut, output=str(tmp_path / target))

    # A target that is not a regular file is never replaced.
    assert (tmp_path / "pipe").is_fifo()


@needs_ngspice
def test_device_only_netlist_is_published_beside_the_output(tmp_path):
    layout = _layout(tmp_path)
    request = _request(tmp_path, _dut(tmp_path, _card(XHIGH)))

    report = _pex(tmp_path, layout, [request], device_only_leg=True)

    sibling = tmp_path / "res.device-only.spice"
    private = tmp_path / ".klt" / "pex" / "extracted-dut.device-only.spice"
    assert report["device_only_netlist_sha256"].endswith(content_hash(private))
    assert sibling.read_bytes() == private.read_bytes()
    assert _models(sibling) == _models(tmp_path / "res.spice") == {XHIGH}


def test_only_the_model_token_changes():
    selected = {(_generic("xhigh"), 1.41): (_generic("xhigh"), XHIGH)}
    generic = _generic("xhigh")
    # A net may carry the generic model's name.
    text = f"X$1 RA {generic} vsubs {generic} L=6 W=1.41\n"

    rewritten, _ = _rewrite_cards(text, selected)

    assert rewritten == f"X$1 RA {generic} vsubs {XHIGH} L=6\n"


@needs_ngspice
def test_flattened_local_wrapper_stays_on_the_generic_model(tmp_path):
    """The solver sees the flattened DUT: its own wrapper definition inlines
    to the generic model, so the extracted card must not call the wrapper."""
    dut = tmp_path / "dut.spice"
    dut.write_text(
        f".SUBCKT {XHIGH} r0 r1 sub mult=1 l=1\n"
        f"x0 r0 r1 sub {_generic('xhigh')} l=6 w=1.41\n.ENDS\n"
        f".SUBCKT RES RA RB vsubs\n{_card(XHIGH)}\n.ENDS\n"
    )
    request = _request(tmp_path, str(dut))
    bench = tmp_path / "testbench.spice"
    text = bench.read_text()
    start = text.index(f".subckt {XHIGH} ")
    end = text.index(".ends\n", start) + len(".ends\n")
    bench.write_text(text[:start] + text[end:])

    report = _pex(tmp_path, _layout(tmp_path), [request], flatten_schematic=True)

    assert report["status"] == "pass", report
    assert report["model_mismatch"] is None
    assert "model_selections" not in report
    assert _models(tmp_path / "res.spice") == {_generic("xhigh")}


def test_wrapper_the_dut_file_defines_is_not_selected(tmp_path):
    """The extracted leg does not include the DUT file, nor its definitions."""
    dut = tmp_path / "dut.spice"
    dut.write_text(
        f".SUBCKT {XHIGH} r0 r1 sub l=1\nR1 r0 r1 1k\n.ENDS\n"
        f".SUBCKT RES RA RB vsubs\n{_card(XHIGH)}\n.ENDS\n"
    )

    report = _extract_only(tmp_path, _layout(tmp_path), str(dut))

    assert "model_selections" not in report
    assert _models(tmp_path / "out.spice") == {_generic("xhigh")}


def test_runs_without_a_wrapper_extract_where_they_always_did(tmp_path):
    def unresolved(path, request):
        raise PexError("not found")

    def planned(deck, reference):
        return run_owned_output(
            "out.spice",
            deck=deck,
            tops=["RES"],
            work_dir=str(tmp_path / "work"),
            layout_path="res.gds",
            reference_netlist=reference,
            testbenches=[("tb.json", {})],
            resolve=unresolved,
        )

    wrapper = _dut(tmp_path, _card(XHIGH))
    assert planned(None, wrapper) == ("out.spice", {})
    assert planned("sky130", None) == ("out.spice", {})
    assert planned("sky130", str(tmp_path / "missing.spice")) == ("out.spice", {})
    assert not (tmp_path / "work").exists()
    assert planned("sky130", wrapper) == (
        str(tmp_path / "work" / "extracted-dut.spice"),
        {"published_netlist_path": os.path.abspath("out.spice")},
    )
