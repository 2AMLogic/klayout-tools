"""Regression cases for include search-order consistency across sim paths."""

from pathlib import Path

import pytest

from helpers.sim_include_search_fixtures import _materialize, _op_current, _write
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim, sim_checkpoint
from klayout_tools import sim_netlist_includes as ni
from klayout_tools import sim_staging as st
from klayout_tools.sim_batch_contract import BATCH_NETLIST_FILENAME
from klayout_tools.sim_batch_netlist import BatchNetlist

LOAD = "Vd d 0 1\nXR1 d 0 load\n.subckt load a b\nR1 a b {RVAL}\n.ends\n"


def _key(body):
    return sim_checkpoint.netlist_closure_key({}, str(body), local=True)


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize("nested", [False, True], ids=["top", "include"])
def test_relative_library_under_forwarded_pdk_root(
    tmp_path, monkeypatch, backend, nested
):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    source = tmp_path / "source"
    root = source / "installed pdks"
    library = _write(root, "sky130A/x.lib", ".lib tt\n.param RVAL=1k\n.endl tt\n")
    card = '.lib "installed pdks/sky130A/x.lib" tt ; corner\n'
    if nested:
        _write(source, "sub/mid.inc", card)
    body = _write(
        source, "body.cir", (".include sub/mid.inc\n" if nested else card) + LOAD
    )
    assert _op_current(body.name, source, 1) == pytest.approx(-1e-3)

    job = st.stage_sim_job(
        {"models": {"pdk": "sky130A", "pdk_root": str(root)}},
        str(body),
        request_dir=str(source),
        netlist_staged_name="netlist.cir",
        backend=backend,
    )
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    _materialize(job.files, job_dir)
    assert {item.staged_name for item in job.files} == (
        {"netlist.cir", "mid.inc"} if nested else {"netlist.cir"}
    )
    assert _op_current("netlist.cir", job_dir, 1) == pytest.approx(-1e-3)
    carrier = job_dir / ("mid.inc" if nested else "netlist.cir")
    assert f'.lib "{library}" tt ; corner' in carrier.read_text().splitlines()


def test_host_resolved_include_keeps_the_netlist_search_context(tmp_path, monkeypatch):
    body = _write(tmp_path, "body.cir", '.include "$MODEL/parts.inc"\n')
    _write(tmp_path, "model/parts.inc", ".include load.inc\n")
    load = _write(tmp_path, "load.inc", "R1 d 0 1k\n")
    _write(tmp_path, "model/load.inc", "R1 d 0 2k\n")
    monkeypatch.setenv("MODEL", str(tmp_path / "model"))
    key = _key(body)
    assert len(key) == 2 and all(set(item) == {"sha256"} for item in key)
    assert _key(body) == key
    load.write_text("R1 d 0 900\n")
    assert _key(body) != key


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("expanded", [False, True])
def test_library_section_dependencies_survive_deck_copy(
    tmp_path, monkeypatch, expanded
):
    body = _write(tmp_path, "body.cir", ".lib lib/switch.lib tt\n" + LOAD)
    _write(tmp_path, "lib/switch.lib", ".lib tt\n.include inner.cir\n.endl tt\n")
    _write(tmp_path, "inner.cir", ".param RVAL=1k\n")
    _write(tmp_path, "lib/inner.cir", ".param RVAL=2k\n")
    original = _op_current(str(body), tmp_path / "raw", 1)
    if expanded:
        env = _write(tmp_path, "env.cir", "* unrelated include\n")
        monkeypatch.setenv("MODEL", str(env))
        body.write_text(body.read_text() + '.include "$MODEL"\n')
        dest = tmp_path / "copy"
        dest.mkdir()
        deck, diagnostics = ni.expand_netlist_includes(str(body), str(dest))
        assert not diagnostics
    else:
        deck = sim._maybe_gate_instances(
            str(body),
            {"instances": {"exclude": ["xr1"]}},
            {"vary": "mismatch"},
            "sky130A",
            backend="local",
            explicit_points=False,
            gate_context=([], None, lambda ref: None),
        )[0]
    assert original == pytest.approx(-1e-3)
    assert _op_current(deck, tmp_path / "relocated", 1) == original


def _model_job(body, root, *, captured):
    request = {
        "models": {"lib": "models/top.lib"},
        "corners": {"process": ["tt"]},
        "options": {"stage_model_inputs": True},
    }
    snapshot = (
        BatchNetlist.capture(request, str(body)).require_staged() if captured else None
    )
    job = st.stage_sim_job(
        request,
        str(body),
        request_dir=str(body.parent),
        netlist_staged_name=BATCH_NETLIST_FILENAME,
        backend="batch",
        captured_netlist=snapshot,
    )
    root.mkdir()
    _materialize(job.files, root)
    staged = root / job.netlist.netlist.staged_name
    # The generated corner references the request's model library. The library
    # is expanded after the complete body include has been read.
    staged.write_text(
        staged.read_text() + f'\n.lib "{root / job.request["models"]["lib"]}" tt\n'
    )
    return staged


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize("nested", [False, True])
def test_model_dependencies_keep_netlist_search_path(tmp_path, captured, nested):
    text = LOAD
    if nested:
        # The deeper directory precedes a later shallow sibling in read order,
        # although the report lists the sibling first.
        text += ".include a/top.cir\n.include z/sibling.cir\n"
        _write(tmp_path, "a/top.cir", ".include x/sibling.cir\n")
        _write(tmp_path, "x/sibling.cir", "* earlier sibling\n")
        _write(tmp_path, "x/common.cir", ".param RVAL=1k\n")
        _write(tmp_path, "z/sibling.cir", "* later sibling\n")
        _write(tmp_path, "z/common.cir", ".param RVAL=3k\n")
    else:
        _write(tmp_path, "common.cir", ".param RVAL=1k\n")
    body = _write(tmp_path, "body.cir", text)
    _write(tmp_path, "models/top.lib", ".lib tt\n.include common.cir\n.endl tt\n")
    _write(tmp_path, "models/common.cir", ".param RVAL=2k\n")
    raw = _write(tmp_path, "raw.cir", text + ".lib models/top.lib tt\n")
    staged = _model_job(body, tmp_path / "job", captured=captured)
    assert _op_current(str(raw), tmp_path / "raw", 1) == pytest.approx(-1e-3)
    assert _op_current(str(staged), tmp_path / "staged", 1) == pytest.approx(-1e-3)


@requires_ngspice(min_major=46)
def test_model_library_expansion_follows_inline_includes(tmp_path):
    body = _write(tmp_path, "body.cir", LOAD)
    _write(
        tmp_path,
        "models/top.lib",
        ".lib tt\n.lib x/other.lib ss\n.include a/frag.cir\n.endl tt\n",
    )
    _write(tmp_path, "models/x/other.lib", ".lib ss\n* nested library\n.endl ss\n")
    _write(tmp_path, "models/a/frag.cir", ".include inner.cir\n")
    _write(tmp_path, "models/x/inner.cir", ".param RVAL=1k\n")
    _write(tmp_path, "models/a/inner.cir", ".param RVAL=2k\n")
    raw = _write(tmp_path, "raw.cir", LOAD + ".lib models/top.lib tt\n")
    staged = _model_job(body, tmp_path / "job", captured=False)
    assert _op_current(str(raw), tmp_path / "raw", 1) == pytest.approx(-0.5e-3)
    assert _op_current(str(staged), tmp_path / "staged", 1) == pytest.approx(-0.5e-3)
    relocated_dir = tmp_path / "relocated"
    relocated_dir.mkdir()
    relocated = ni.absolutize_closure(
        str(raw), raw.read_text(), str(relocated_dir), top_name="deck.cir"
    )
    assert _op_current(relocated, tmp_path / "relocated-op", 1) == pytest.approx(
        -0.5e-3
    )


def test_deep_include_chain_can_resume_and_relocate(tmp_path):
    body = _write(tmp_path, "body.cir", ".include chain/0.inc\n" + LOAD)
    for index in range(550):
        _write(tmp_path, f"chain/{index}.inc", f".include {index + 1}.inc\n")
    leaf = _write(tmp_path, "chain/550.inc", ".param RVAL=1k\n")
    key = _key(body)
    assert len(key) == 551 and all(set(item) == {"sha256"} for item in key)
    destination = tmp_path / "dest"
    destination.mkdir()
    deck = ni.absolutize_closure(
        str(body), body.read_text(), str(destination), top_name="deck.cir"
    )
    assert str(tmp_path / "chain/0.inc") in Path(deck).read_text()
    leaf.write_text(".param RVAL=900\n")
    assert _key(body) != key


@pytest.mark.parametrize("sections", [["tt"], ["ss", "tt"], ["tt", "ss"]])
def test_selected_library_sections_replay_shared_include_calls(tmp_path, sections):
    # Both sections include the same file. Only the section selected on the
    # calling card expands its nested library after the inline reads.
    calls = "".join(f".lib models.lib {section}\n" for section in sections)
    body = _write(tmp_path, "body.cir", calls)
    _write(
        tmp_path,
        "models.lib",
        ".lib ss\n.include shared.inc\n.endl\n.lib tt\n.include shared.inc\n.endl\n"
        ".lib unused\n.lib absent.lib bad\n.endl\n",
    )
    _write(tmp_path, "shared.inc", ".lib\n+ nested.lib selected\n")
    leaf = _write(tmp_path, "nested.lib", ".lib selected\n.param RVAL=1k\n.endl\n")
    key = _key(body)
    job = st.stage_netlist(str(body), netlist_staged_name="netlist.cir")
    assert [Path(f.source_path).name for f in job.includes] == [
        "models.lib",
        "shared.inc",
        "nested.lib",
    ]
    assert len(key) == 3 and all(set(entry) == {"sha256"} for entry in key)
    leaf.write_text(leaf.read_text().replace("1k", "2k"))
    assert _key(body) != key


_QUOTES = ["", '"', "'"]


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("selected", ["tt", "ss"])
@pytest.mark.parametrize("header_quote", _QUOTES, ids=["plain", "double", "single"])
@pytest.mark.parametrize("card_quote", _QUOTES, ids=["plain", "double", "single"])
def test_quoted_library_sections_ship_their_nested_libraries(
    tmp_path, selected, card_quote, header_quote
):
    _write(
        tmp_path,
        "m.lib",
        f".lib {header_quote}tt{header_quote}\n.lib n.lib tt\n.endl tt\n"
        f".lib {header_quote}ss{header_quote}\n.param RVAL=2k\n.endl ss\n",
    )
    _write(tmp_path, "n.lib", ".lib tt\n.param RVAL=1k\n.endl tt\n")
    body = _write(
        tmp_path, "body.cir", f".lib m.lib {card_quote}{selected}{card_quote}\n" + LOAD
    )
    expected = -1e-3 if selected == "tt" else -0.5e-3
    assert _op_current(body.name, tmp_path, 1) == pytest.approx(expected)
    job = st.stage_netlist(str(body), netlist_staged_name="netlist.cir")
    assert [Path(f.source_path).name for f in job.includes] == (
        ["m.lib", "n.lib"] if selected == "tt" else ["m.lib"]
    )
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    _materialize(job.files, job_dir)
    assert _op_current("netlist.cir", job_dir, 1) == pytest.approx(expected)
