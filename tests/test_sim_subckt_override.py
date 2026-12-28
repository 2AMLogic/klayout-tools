"""``netlist_overrides.subckt`` -- replace a named ``.subckt`` of the include
closure (issue #3919), and what the rewritten copies load (issue #10288).
Deck-text assertions, except the tests marked ``requires_ngspice``."""

import json
import re
import subprocess

import pytest

from helpers import mismatch_sensitivity_fixture
from helpers import sim_override_layouts as layouts
from helpers.sim_include_search_fixtures import _loaded_closure, _op_current, _write
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim
from klayout_tools import sim_netlist_includes as ni
from klayout_tools import sim_subckt_override as ovr

LIB = (
    "* heavy array\n"
    ".param w=1\n"
    ".SUBCKT Big in out\n"
    "+ vdd\n"
    ".subckt inner a b\n"
    "R1 a b 1k\n"
    ".ends inner\n"
    "Xi in out inner\n"
    ".ENDS Big\n"
    ".subckt other a b\n"
    "R2 a b 2k\n"
    ".ends\n"
)
REPLACEMENT = ".subckt big in out vdd\nR9 in out 9k\n.ends big\n"
TOP = '.include "lib/heavy.sp"\nXb a b vdd Big\nXo a b other\n.end\n'


def _bench(tmp_path, top=TOP, lib=LIB):
    (tmp_path / "lib").mkdir(exist_ok=True)
    (tmp_path / "lib" / "heavy.sp").write_text(lib)
    (tmp_path / "reduced.sp").write_text(REPLACEMENT)
    (tmp_path / "top.sp").write_text(top)
    return str(tmp_path / "top.sp")


def _apply(tmp_path, name="BIG", top=TOP, lib=LIB):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    netlist = _bench(tmp_path, top, lib)
    specs = ovr.parse_spec(
        {"subckt": [{"name": name, "replacement": "reduced.sp"}]}, str(tmp_path)
    )
    return ovr.apply_overrides(netlist, specs, work_dir=str(work))


def test_strips_only_the_target_block_and_repoints_include(tmp_path):
    path, report = _apply(tmp_path)

    top = open(path).read()
    copy = re.search(r'\.include "([^"]+heavy\.sp)"', top).group(1)
    assert copy.startswith(str(tmp_path / "work"))
    stripped = open(copy).read()
    # nested .subckt/.ends and `+` continuation went with the block ...
    assert "Big" not in stripped.replace("heavy array", "")
    assert "inner" not in stripped and "R1" not in stripped
    # ... the rest is untouched, and the replacement is included in place
    assert ".param w=1" in stripped and ".subckt other a b" in stripped
    assert f'.include "{tmp_path / "reduced.sp"}"' in stripped
    assert "Xb a b vdd Big" in top
    # the caller's file is unchanged
    assert (tmp_path / "lib" / "heavy.sp").read_text() == LIB
    (entry,) = report
    assert entry["name"] == "BIG"
    assert entry["original_sha256"] != entry["stripped_sha256"]
    assert len(entry["replacement_sha256"]) == 64


def test_target_in_top_level_netlist(tmp_path):
    top = ".subckt big a b\nR1 a b 1\n.ends\nXb a b big\n.end\n"
    path, _ = _apply(tmp_path, top=top)

    text = open(path).read()
    assert "R1 a b 1" not in text and "Xb a b big" in text
    assert "reduced.sp" in text


def test_relative_includes_of_copy_are_absolutized(tmp_path):
    lib = '.include "sub/leaf.sp"\n' + LIB
    (tmp_path / "lib" / "sub").mkdir(parents=True)
    (tmp_path / "lib" / "sub" / "leaf.sp").write_text(".param z=1\n")
    path, _ = _apply(tmp_path, lib=lib)

    copy = re.search(r'\.include "([^"]+heavy\.sp)"', open(path).read()).group(1)
    assert f'.include "{tmp_path / "lib" / "sub" / "leaf.sp"}"' in open(copy).read()


#: One reference to a library by absolute path, on one line and split.
ABSOLUTE_LIB = [".lib {lib} tt\n", ".lib {lib}\n+ tt\n", ".lib\n+ {lib} tt\n"]


@pytest.mark.parametrize("card", ABSOLUTE_LIB)
def test_absolute_lib_outside_the_pdk_root_is_kept_as_written(
    tmp_path, monkeypatch, card
):
    """Nothing here is uploaded, so the off-host staging refusals do not apply
    (issue #10617)."""
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdks"))
    lib = tmp_path / "models" / "m.lib"
    lib.parent.mkdir()
    lib.write_text(".lib tt\n.param r=1k\n.endl tt\n")
    card = card.format(lib=lib)

    path, (entry,) = _apply(tmp_path, top=card + TOP)

    top = open(path).read()
    assert top.startswith(card)
    copy = re.search(r'\.include "([^"]+heavy\.sp)"', top).group(1)
    assert "reduced.sp" in open(copy).read()
    assert entry["name"] == "BIG"


@requires_ngspice(min_major=47)
@pytest.mark.parametrize("card", ABSOLUTE_LIB)
def test_ngspice_runs_the_override_with_an_absolute_lib(tmp_path, monkeypatch, card):
    """The library's 1k resistor becomes the replacement's 4k one."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    lib = tmp_path / "models" / "m.lib"
    lib.parent.mkdir()
    lib.write_text(".lib tt\n.param RVAL=1k\n.endl tt\n")
    (tmp_path / "body.cir").write_text(
        "* body\n" + card.format(lib=lib) + ".subckt dut a b\nR1 a b {RVAL}\n.ends\n"
        "V1 d 0 1\nXR d 0 dut\n"
    )
    (tmp_path / "repl.cir").write_text(".subckt dut a b\nR9 a b {4*RVAL}\n.ends\n")
    plain = {
        "netlist": "body.cir",
        "analysis": {"kind": "op", "args": ""},
        "measurements": [{"name": "i", "expr": "i(v1)"}],
    }
    override = {"subckt": [{"name": "dut", "replacement": "repl.cir"}]}
    request = tmp_path / "request.json"

    for doc, current in (
        (plain, -1e-3),
        ({**plain, "netlist_overrides": override}, -0.25e-3),
    ):
        request.write_text(json.dumps(doc))
        report = sim.run_sim(str(request), backend="local")
        assert report["status"] == "pass", report["corners"][0]["diagnostics"]
        (measured,) = report["corners"][0]["measurements"]
        assert measured["value"] == pytest.approx(current)


def test_unknown_name_is_refused(tmp_path):
    with pytest.raises(ovr.OverrideError, match="not defined"):
        _apply(tmp_path, name="nope")


def test_ambiguous_name_is_refused(tmp_path):
    top = ".subckt big a b\n.ends\n" + TOP
    with pytest.raises(ovr.OverrideError, match="ambiguous"):
        _apply(tmp_path, top=top)


def test_name_only_in_instance_lines_is_not_a_definition(tmp_path):
    with pytest.raises(ovr.OverrideError, match="not defined"):
        _apply(tmp_path, name="inner2", top=TOP + "Xq a b inner2\n")


def test_replacement_must_define_the_subckt(tmp_path):
    netlist = _bench(tmp_path)
    (tmp_path / "reduced.sp").write_text(".subckt else a b\n.ends\n")
    specs = ovr.parse_spec(
        {"subckt": [{"name": "big", "replacement": "reduced.sp"}]}, str(tmp_path)
    )
    with pytest.raises(ovr.OverrideError, match="does not define"):
        ovr.apply_overrides(netlist, specs, work_dir=str(tmp_path))


@pytest.mark.parametrize(
    "spec, match",
    [
        ([], "must be an object"),
        ({}, "non-empty list"),
        ({"subckt": [{"name": "a"}]}, "exactly"),
        ({"subckt": [{"name": "a b", "replacement": "x"}]}, "single subcircuit"),
        ({"subckt": [{"name": "a", "replacement": "missing.sp"}]}, "not found"),
        ({"model": []}, "unsupported key"),
    ],
)
def test_invalid_specs_are_rejected(tmp_path, spec, match):
    with pytest.raises(ovr.OverrideError, match=match):
        ovr.parse_spec(spec, str(tmp_path))


def _request(tmp_path, **extra):
    netlist = _bench(tmp_path)
    doc = {
        "netlist": "top.sp",
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "netlist_overrides": {"subckt": [{"name": "big", "replacement": "reduced.sp"}]},
        **extra,
    }
    assert netlist
    path = tmp_path / "request.json"
    path.write_text(json.dumps(doc))
    return str(path)


def test_run_sim_refuses_offhost_backend(tmp_path):
    with pytest.raises(sim.SimError, match="only supported on local backends"):
        sim.run_sim(_request(tmp_path), backend="batch")


def test_run_sim_unknown_name_is_a_sim_error(tmp_path):
    request = _request(tmp_path)
    doc = json.loads(open(request).read())
    doc["netlist_overrides"]["subckt"][0]["name"] = "nope"
    open(request, "w").write(json.dumps(doc))
    with pytest.raises(sim.SimError, match="not defined"):
        sim.run_sim(request, backend="local")


def _fake_ngspice(monkeypatch, decks, read=lambda path: open(path).read()):
    real_run = subprocess.run

    def fake_run(cmd, capture_output, text, timeout, cwd=None, **_kw):
        if "-o" not in cmd:
            return real_run(
                cmd,
                capture_output=capture_output,
                text=text,
                timeout=timeout,
                cwd=cwd,
                **_kw,
            )
        with open(cmd[cmd.index("-o") + 1], "w", encoding="utf-8") as handle:
            handle.write("")
        decks.append(read(next(c for c in cmd if str(c).endswith(".cir"))))
        return subprocess.CompletedProcess(cmd, 0, "** ngspice-99\n", "")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)


def test_run_sim_runs_overridden_deck_and_records_it(tmp_path, monkeypatch):
    decks: list[str] = []
    _fake_ngspice(monkeypatch, decks)

    report = sim.run_sim(_request(tmp_path), backend="local")

    (entry,) = report["environment"]["netlist_overrides"]["subckt"]
    assert entry["name"] == "big"
    assert entry["original_sha256"] != entry["stripped_sha256"]
    include = re.search(r"^\.include (\S+)", decks[0], re.MULTILINE).group(1)
    assert "klt-sim-" in include  # the stripped copy, not the caller's file
    assert (tmp_path / "lib" / "heavy.sp").read_text() == LIB


def test_without_the_field_the_report_is_unchanged(tmp_path, monkeypatch):
    request = _request(tmp_path)
    doc = json.loads(open(request).read())
    del doc["netlist_overrides"]
    open(request, "w").write(json.dumps(doc))
    decks: list[str] = []
    _fake_ngspice(monkeypatch, decks)

    report = sim.run_sim(request, backend="local")

    assert "netlist_overrides" not in report["environment"]
    assert str(tmp_path / "top.sp") in decks[0] and "klt-sim-" not in decks[0]


# --------------------------------------------------------------------------- #
# What the copies load (issue #10288)
# --------------------------------------------------------------------------- #


def _override(root, netlist, *, name="dut", work="scratch", **kwargs):
    """``dut`` replaced by a resistor four times the original's."""
    scratch = root.parent / work
    scratch.mkdir()
    item = ovr.SubcktOverride(name, str(layouts.replacement(root)))
    return ovr.apply_overrides(str(netlist), [item], work_dir=str(scratch), **kwargs)


def _layout(tmp_path, key, monkeypatch):
    build, current = layouts.OVERRIDE_LAYOUTS[key]
    root = tmp_path / "design"
    for name, value in layouts.variables(root).items():
        monkeypatch.setenv(name, value)
    return root, build(root), current * 1e-3


@pytest.mark.parametrize("key", layouts.OVERRIDE_LAYOUTS)
def test_the_copies_load_the_files_the_original_loads(tmp_path, monkeypatch, key):
    root, netlist, _ = _layout(tmp_path, key, monkeypatch)
    before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    original = "".join(_loaded_closure(str(netlist)))

    deck, (entry,) = _override(root, netlist)
    loaded = "".join(_loaded_closure(deck))

    assert deck != str(netlist) and entry["name"] == "dut"
    assert "{4*RVAL}" in loaded and "R1 a b {RVAL}" not in loaded
    params = [line for line in original.splitlines() if ".param" in line]
    assert len(params) == 1
    assert [line for line in loaded.splitlines() if ".param" in line] == params
    assert {path: path.read_bytes() for path in before} == before


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("key", layouts.OVERRIDE_LAYOUTS)
def test_the_engine_reads_the_override_and_the_original_parameters(
    tmp_path, monkeypatch, key
):
    root, netlist, current = _layout(tmp_path, key, monkeypatch)
    deck, _ = _override(root, netlist)

    plain = _op_current(str(netlist), tmp_path / "plain", 1, source="v1")
    assert plain == pytest.approx(current)
    overridden = _op_current(deck, tmp_path / "override", 1, source="v1")
    assert overridden == pytest.approx(current / 4)


@pytest.mark.parametrize("shadow", ["replacement", "netlist"])
def test_a_pdk_root_include_loads_the_same_files(tmp_path, shadow):
    """The body names the PDK file by ``$PDK_ROOT``; its own ``nested.cir``
    is beside it, with another beside the replacement or the netlist."""
    root, pdk = tmp_path / "design", tmp_path / "pdk"
    _write(pdk, "frag.cir", ".include nested.cir\n")
    _write(pdk, "nested.cir", layouts.NEAR)
    where = "models/reduced" if shadow == "replacement" else "."
    _write(root, f"{where}/nested.cir", layouts.FAR)
    _write(root, "sub/frag.cir", layouts.DUT)
    netlist = layouts.body(
        root, ".include sub/frag.cir", '.include "$PDK_ROOT/frag.cir"'
    )
    wanted = "RVAL=1k" if shadow == "replacement" else "RVAL=2k"

    deck, _ = _override(root, netlist, roots=(str(pdk),), pdk_root=str(pdk))

    for name, path in (("plain", str(netlist)), ("override", deck)):
        corner = tmp_path / name
        corner.mkdir()
        expanded, _ = ni.expand_netlist_includes(path, str(corner), str(pdk))
        loaded = "".join(_loaded_closure(expanded))
        assert re.findall(r"RVAL=\dk", loaded) == [wanted], name


@pytest.mark.parametrize("override", [True, False])
def test_a_nested_pdk_root_include_loads_the_same_files(
    tmp_path, monkeypatch, override
):
    """A file below the netlist names the PDK file. The corner runs with the
    request's root as ``$PDK_ROOT``, whatever this process has. Without the
    override, the ``~`` include makes the corner run a copy as well."""
    root, pdk, home = (tmp_path / name for name in ("design", "pdk", "home"))
    _write(pdk, "frag.cir", ".include nested.cir\n")
    _write(pdk, "nested.cir", layouts.FAR)
    _write(tmp_path, "other/frag.cir", ".param RVAL=3k\n")
    _write(home, "bias.cir", "* bias\n")
    _write(root, "nested.cir", layouts.NEAR)
    _write(root, "sub/frag.cir", f".include $PDK_ROOT/frag.cir\n{layouts.DUT}")
    deck = str(layouts.body(root, ".include sub/frag.cir", ".include ~/bias.cir"))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "other"))

    if override:
        deck, _ = _override(root, deck, roots=(str(pdk),), pdk_root=str(pdk))
    corner = tmp_path / "corner"
    corner.mkdir()
    expanded, _ = ni.expand_netlist_includes(deck, str(corner), str(pdk))

    monkeypatch.setenv("PDK_ROOT", str(pdk))  # as the engine is started
    loaded = "".join(_loaded_closure(expanded))
    assert expanded != deck and ("{4*RVAL}" in loaded) is override
    assert re.findall(r"RVAL=\dk", loaded) == ["RVAL=1k"]


@pytest.mark.parametrize("source", ["request", "environment"])
@pytest.mark.parametrize("name", ["pdk", "p\\1dk"])
def test_run_sim_reads_pdk_root_includes_from_the_corners_pdk(
    tmp_path, monkeypatch, source, name
):
    """A corner expands the body's ``$PDK_ROOT`` with ``models.pdk_root``, or
    with this host's ``$PDK_ROOT`` when the request names no root."""
    mismatch_sensitivity_fixture.build(tmp_path)
    pdk = (tmp_path / "pdk").rename(tmp_path / name)
    if source == "request":
        monkeypatch.delenv("PDK_ROOT", raising=False)
    else:
        monkeypatch.setenv("PDK_ROOT", str(pdk))
    _write(pdk, "frag.cir", ".include nested.cir\n")
    _write(pdk, "nested.cir", layouts.NEAR)
    _write(tmp_path, "models/reduced/nested.cir", layouts.FAR)
    layouts.replacement(tmp_path)
    layouts.body(tmp_path, layouts.DUT.rstrip(), ".include $PDK_ROOT/frag.cir")
    override = {"name": "dut", "replacement": "models/reduced/repl.cir"}
    request = {
        "netlist": "body.cir",
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "netlist_overrides": {"subckt": [override]},
    }
    if source == "request":
        request["models"] = {"pdk": "gf180mcuD", "pdk_root": str(pdk)}
    (tmp_path / "request.json").write_text(json.dumps(request))
    decks: list[str] = []
    _fake_ngspice(monkeypatch, decks, lambda deck: "".join(_loaded_closure(deck)))

    sim.run_sim(str(tmp_path / "request.json"), backend="local")

    assert "{4*RVAL}" in decks[0]
    assert re.findall(r"RVAL=\dk", decks[0]) == ["RVAL=1k"]


def test_a_definition_ngspice_does_not_load_is_refused(tmp_path):
    """The definition search skips PDK-root files, so it does not see that one
    puts another ``dut.cir`` first; editing the file it found changes nothing."""
    root, pdk = tmp_path / "design", tmp_path / "pdk"
    _write(pdk, "models.cir", "* models\n")
    _write(pdk, "dut.cir", layouts.NEAR + layouts.DUT)
    _write(root, "sub/frag.cir", ".include dut.cir\n")
    _write(root, "sub/dut.cir", layouts.FAR + layouts.DUT)
    netlist = layouts.body(
        root, f'.include "{pdk / "models.cir"}"', ".include sub/frag.cir"
    )

    with pytest.raises(ovr.OverrideError, match="would not read it") as excinfo:
        _override(root, netlist, roots=(str(pdk),))

    assert str(root / "sub" / "dut.cir") in str(excinfo.value)
    assert list((tmp_path / "scratch").iterdir()) == []


def test_a_definition_included_only_by_a_replaced_block_is_refused(tmp_path):
    root = tmp_path / "design"
    _write(root, "inner.cir", layouts.DUT)
    netlist = layouts.body(
        root, ".subckt outer a b", ".include inner.cir", "Xi a b dut", ".ends"
    )
    outer = _write(root, "outer.cir", ".subckt outer a b\nR1 a b 1\n.ends\n")
    items = [
        ovr.SubcktOverride("dut", str(layouts.replacement(root))),
        ovr.SubcktOverride("outer", str(outer)),
    ]

    with pytest.raises(ovr.OverrideError, match="inside another replaced .subckt"):
        ovr.apply_overrides(str(netlist), items, work_dir=str(tmp_path))


def test_an_edited_copy_keeps_line_endings_quotes_comments_and_sections(tmp_path):
    root = tmp_path / "design"
    netlist = layouts.body(root, ".include sub/frag.cir")
    _write(root, "deep/a.cir", "* a\n")
    _write(root, "deep/m.lib", layouts.SECTION.format(layouts.NEAR))
    (root / "sub").mkdir()
    (root / "sub" / "frag.cir").write_bytes(
        b".subckt dut a b\r\nR1 a b {RVAL}\r\n.ends\r\n"
        b".INC 'deep/a.cir' ; keep\r\n"
        b".lib\r\n+ deep/m.lib tt\r\n"
        b".lib unused\r\n.param u=1\r\n.endl\r\n"
    )

    deck, _ = _override(root, netlist)

    copy = re.search(r"\.include (\S+frag\.cir)", open(deck).read()).group(1)
    assert (
        open(copy, "rb").read()
        == (
            f'.include "{root / "models/reduced/repl.cir"}"\r\n'
            f".INC '{root / 'deep/a.cir'}' ; keep\r\n"
            f'.lib\r\n+ "{root / "deep/m.lib"}" tt\r\n'
            ".lib unused\r\n.param u=1\r\n.endl\r\n"
        ).encode()
    )


def test_an_include_cycle_is_copied_once(tmp_path):
    root = tmp_path / "design"
    netlist = layouts.body(root, ".include sub/a.cir")
    _write(root, "sub/a.cir", ".include b.cir\n")
    _write(root, "sub/b.cir", ".include a.cir\n" + layouts.DUT)

    deck, _ = _override(root, netlist)

    names = sorted(path.name for path in (tmp_path / "scratch").iterdir())
    stem = "netlist.subckt-override"
    assert names == [f"{stem}.1_a.cir", f"{stem}.2_b.cir", f"{stem}.cir"]
    first, second = (tmp_path / "scratch" / name for name in names[:2])
    assert f".include {first}\n" in open(deck).read()
    assert first.read_text() == f".include {second}\n"
    assert f'.include "{first}"\n' in second.read_text()
