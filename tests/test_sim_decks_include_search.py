"""Deck-list staging resolves a nested relative include in ngspice's search
order (issue #10464).

Each fixture is a divider whose ``v(out)`` tells which file the engine
loaded: the right one reads 0.5 and the wrong one 0.6667. The planning
tests need no ngspice; the ones that read the voltage are gated on it and
compare the unit with the same deck run where it lies.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from functools import partial
from pathlib import Path

import pytest

from helpers.tool_probes import NGSPICE_BINARY, requires_ngspice
from klayout_tools import sim
from klayout_tools import sim_decks as sd
from klayout_tools.sim import SimError

LOAD_1K = "R2 out 0 1000\n"
LOAD_2K = "R2 out 0 2000\n"

_DECK = (
    "* divider\n"
    "Vdd power 0 DC 1\n"
    "R1 power out 1k\n"
    "{includes}"
    ".control\n"
    "op\n"
    "print v(out) > out.txt\n"
    ".endc\n"
    ".end\n"
)


def _write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())


def _fixture_a(root: Path, *, both: bool = True) -> str:
    _write(root, "sub/parts.inc", ".include deep/load.inc $ beside the deck wins\n")
    _write(root, "deep/load.inc", LOAD_1K)
    if both:
        _write(root, "sub/deep/load.inc", LOAD_2K)
    return ".include sub/parts.inc $ the parts\n"


def _fixture_b(root: Path) -> str:
    return _fixture_a(root, both=False)


def _fixture_c(root: Path, *, both: bool = True) -> str:
    _write(root, "sub/parts.inc", ".lib deep/load.lib tt\n")
    _write(root, "deep/load.lib", f".lib tt\n{LOAD_1K}.endl tt\n")
    if both:
        _write(root, "sub/deep/load.lib", f".lib tt\n{LOAD_2K}.endl tt\n")
    return ".include sub/parts.inc\n"


def _fixture_d(root: Path) -> str:
    return _fixture_c(root, both=False)


def _fixture_e(root: Path) -> str:
    _write(root, "one/a.inc", "* one\n")
    _write(root, "two/b.inc", ".include deep/load.inc\n")
    _write(root, "one/deep/load.inc", LOAD_1K)
    return ".include one/a.inc\n.include two/b.inc\n"


def _fixture_f(root: Path) -> str:
    _write(root, "l/x.lib", ".lib tt\n.include leaf.inc\n.endl tt\n")
    _write(root, "q/b.inc", "* q\n")
    _write(root, "q/leaf.inc", LOAD_1K)
    _write(root, "l/leaf.inc", LOAD_2K)
    return ".lib l/x.lib tt\n.include q/b.inc\n"


def _fixture_g(root: Path) -> str:
    _write(root, "a/mid.inc", ".include ../b/leaf.inc\n")
    _write(root.parent, "b/leaf.inc", LOAD_1K)
    _write(root, "b/leaf.inc", LOAD_2K)
    return ".include a/mid.inc\n"


def _fixture_h(root: Path) -> str:
    _write(root, "p/a.inc", ".include ../r/c.inc\n")
    _write(root, "q/b.inc", "* q\n")
    _write(root, "r/c.inc", ".include leaf.inc\n")
    _write(root, "r/leaf.inc", LOAD_1K)
    _write(root, "q/leaf.inc", LOAD_2K)
    return ".include p/a.inc\n.include q/b.inc\n"


def _two_spellings(root: Path) -> str:
    """``b/common.inc`` is ``a/common.inc`` by a second path. Only the second
    path brings ``b/``, which holds the right ``leaf.inc``, ahead of ``c/``."""
    _write(root, "a/common.inc", "* common\n")
    _write(root, "b/leaf.inc", LOAD_1K)
    (root / "b/common.inc").symlink_to("../a/common.inc")
    _write(root, "c/bias.inc", "* bias\n")
    _write(root, "c/leaf.inc", LOAD_2K)
    return ".include b/common.inc\n.include c/bias.inc\n.include leaf.inc\n"


def _fixture_i(root: Path) -> str:
    return ".include a/common.inc\n" + _two_spellings(root)


def _fixture_j(root: Path) -> str:
    _write(root, "x.lib", f".lib tt\n{_two_spellings(root)}.endl tt\n")
    return ".include a/common.inc\n.lib x.lib tt\n"


def _fixture_k(root: Path) -> str:
    _write(root, "p/x.lib", ".lib tt\n* x\n.endl tt\n")
    _write(root, "q/y.lib", ".lib tt\n.include leaf.inc\n.endl tt\n")
    _write(root, "p/leaf.inc", LOAD_1K)
    _write(root, "q/leaf.inc", LOAD_2K)
    return ".lib p/x.lib tt\n.lib q/y.lib tt\n"


def _fixture_l(root: Path) -> str:
    _write(root, "top.lib", ".lib tt\n.lib p/m.lib tt\n.lib q/n.lib tt\n.endl tt\n")
    _write(root, "p/m.lib", ".lib tt\n* m\n.endl tt\n")
    _write(root, "q/n.lib", ".lib tt\n* n\n.endl tt\n")
    _write(root, "r/z.lib", ".lib tt\n.include leaf.inc\n.endl tt\n")
    _write(root, "p/leaf.inc", LOAD_1K)
    _write(root, "q/leaf.inc", LOAD_2K)
    _write(root, "r/leaf.inc", LOAD_2K)
    return ".lib top.lib tt\n.lib r/z.lib tt\n"


def _split_directory(root: Path, name: str) -> str:
    """ngspice does not search ``name/`` whole, so the ``params.inc`` there
    loses to the one beside ``c/x.inc``."""
    _write(root, f"{name}/common.inc", "* common\n")
    _write(root, f"{name}/params.inc", LOAD_2K)
    _write(root, "c/x.inc", ".include params.inc\n")
    _write(root, "c/params.inc", LOAD_1K)
    return f'.include "{name}/common.inc"\n.include c/x.inc\n'


def _split_prefix(root: Path) -> str:
    """ngspice searches the words of ``x y/z/``: ``x/`` and ``y/z/``."""
    _write(root, "x y/z/common.inc", "* common\n")
    _write(root, "x y/z/params.inc", LOAD_2K)
    _write(root, "y/z/params.inc", LOAD_1K)
    return '.include "x y/z/common.inc"\n.include params.inc\n'


def _split_back_out(root: Path) -> str:
    """A path that leaves ``b b/`` by ``..`` still brings ``a/``."""
    _write(root, "b b/n.inc", ".include ../a/x.inc\n.include params.inc\n")
    _write(root, "a/x.inc", "* x\n")
    _write(root, "b b/params.inc", LOAD_1K)
    _write(root, "a/params.inc", LOAD_2K)
    return '.include "b b/n.inc"\n'


_PARTS = "sub/parts.inc"
_TWO_SPELLINGS = ("a/common.inc", "b/common.inc", "c/bias.inc", "b/leaf.inc")
_FIXTURES: dict[str, tuple] = {
    "A": (_fixture_a, (_PARTS, "deep/load.inc")),
    "B": (_fixture_b, (_PARTS, "deep/load.inc")),
    "C": (_fixture_c, (_PARTS, "deep/load.lib")),
    "D": (_fixture_d, (_PARTS, "deep/load.lib")),
    "E": (_fixture_e, ("one/a.inc", "two/b.inc", "one/deep/load.inc")),
    "F": (_fixture_f, ("l/x.lib", "q/b.inc", "q/leaf.inc")),
    "G": (_fixture_g, ()),
    "H": (_fixture_h, ("p/a.inc", "q/b.inc", "r/c.inc", "r/leaf.inc")),
    "I": (_fixture_i, _TWO_SPELLINGS),
    "J": (_fixture_j, ("x.lib", *_TWO_SPELLINGS)),
    "K": (_fixture_k, ("p/x.lib", "q/y.lib", "p/leaf.inc")),
    "L": (_fixture_l, ("top.lib", "p/m.lib", "q/n.lib", "r/z.lib", "p/leaf.inc")),
}
# Directories below the deck whose names ngspice splits.
for _name in ("b b", "b;b", "b,b", "b&b", "b'b"):
    _FIXTURES[_name] = (
        partial(_split_directory, name=_name),
        (f"{_name}/common.inc", "c/x.inc", "c/params.inc"),
    )
_FIXTURES["x y/z"] = (_split_prefix, ("x y/z/common.inc", "y/z/params.inc"))
_FIXTURES["b b/.."] = (_split_back_out, ("b b/n.inc", "a/x.inc", "b b/params.inc"))
_RUNNABLE = sorted(set(_FIXTURES) - {"G"})
_SPLIT_NAMES = ["my proj", "R&D"]


def _tree(tmp_path: Path, fixture: str) -> Path:
    root = tmp_path / "deck"
    root.mkdir()
    _write(root, "deck.spice", _DECK.format(includes=_FIXTURES[fixture][0](root)))
    return root


def _request(root: Path) -> dict:
    return {
        "backend": "local",
        "decks": [{"id": "u0", "deck": "deck.spice", "outputs": ["out.txt"]}],
    }


def _planned(root: Path):
    return sd.plan_deck_units(_request(root), request_dir=str(root))[0]


def _staged(unit, root: Path) -> set[tuple[str, str]]:
    """``(source relative to the deck's directory, staged name)`` per file."""
    return {
        (os.path.relpath(item["staged"], root), item["name"])
        for item in unit["includes"]
    }


def _expected(*names: str) -> set[tuple[str, str]]:
    return {(name, name) for name in names}


def _vout(path: Path) -> float:
    text = path.read_text()
    match = re.search(r"v\(out\)\s*=\s*([-+0-9.eE]+)", text)
    assert match is not None, text
    return float(match.group(1))


def _run(root: Path, outdir: Path) -> dict:
    request_path = root / "request.json"
    request_path.write_text(json.dumps(_request(root)), encoding="utf-8")
    return sim.run_sim(str(request_path), backend="local", artifacts_dir=str(outdir))


def _ngspice_in(root: Path) -> float:
    """``v(out)`` of the deck run by ngspice where it lies."""
    oracle = subprocess.run(
        [NGSPICE_BINARY, "-b", "deck.spice"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert oracle.returncode == 0, oracle.stdout + oracle.stderr
    return _vout(root / "out.txt")


@pytest.mark.parametrize("fixture", _RUNNABLE)
def test_closure_stages_the_files_ngspice_loads_where_the_deck_lies(tmp_path, fixture):
    root = _tree(tmp_path, fixture)
    unit = _planned(root)
    assert _staged(unit, root) == _expected(*_FIXTURES[fixture][1])
    assert unit["host_resolved"] == []


@pytest.mark.parametrize("above", _SPLIT_NAMES)
@pytest.mark.parametrize("fixture", ["A", "E", "I"])
def test_directory_name_above_the_deck_does_not_change_the_search(
    tmp_path, fixture, above
):
    # ngspice splits such a name when it searches it, but include directories
    # are relative ones: the name is never searched. A library's is absolute;
    # test_sim_decks_include_context.py covers that.
    (tmp_path / above).mkdir()
    root = _tree(tmp_path / above, fixture)
    assert _staged(_planned(root), root) == _expected(*_FIXTURES[fixture][1])


def test_staged_files_keep_the_decks_own_order(tmp_path):
    # ngspice reads the library after the deck; its files are still listed
    # where the deck references it.
    root = _tree(tmp_path, "F")
    assert [item["name"] for item in _planned(root)["includes"]] == [
        "l/x.lib",
        "q/leaf.inc",
        "q/b.inc",
    ]


def test_host_resolved_targets_keep_the_decks_own_order(tmp_path, monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    _write(tmp_path, _PARTS, "pre_osdi $PDK_ROOT/x.osdi\n")
    _write(
        tmp_path,
        "deck.spice",
        _DECK.format(
            includes=".lib $PDK_ROOT/a.lib tt\n.include sub/parts.inc\n"
            ".include $PDK_ROOT/z.inc\n"
        ),
    )
    assert _planned(tmp_path)["host_resolved"] == [
        "$PDK_ROOT/a.lib",
        "$PDK_ROOT/x.osdi",
        "$PDK_ROOT/z.inc",
    ]


def test_host_resolved_target_is_listed_once_when_its_file_is_read_twice(
    tmp_path, monkeypatch
):
    # The deck reaches x.lib by `.include` and again through its section.
    monkeypatch.delenv("PDK_ROOT", raising=False)
    _write(tmp_path, "x.lib", ".lib tt\n.include $PDK_ROOT/models.inc\n.endl tt\n")
    _write(
        tmp_path,
        "deck.spice",
        _DECK.format(includes=".lib x.lib tt\n.include x.lib\n"),
    )
    unit = _planned(tmp_path)
    assert _staged(unit, tmp_path) == _expected("x.lib")
    assert unit["host_resolved"] == ["$PDK_ROOT/models.inc"]


def test_deck_that_includes_itself_is_listed_once(tmp_path):
    _write(tmp_path, "a.inc", ".include deck.spice\n.include b.inc\n")
    _write(tmp_path, "b.inc", "* b\n")
    _write(tmp_path, "deck.spice", _DECK.format(includes=".include a.inc\n"))
    unit = _planned(tmp_path)
    assert _staged(unit, tmp_path) == _expected("a.inc", "b.inc")


def test_file_reached_twice_is_staged_once(tmp_path):
    _write(tmp_path, "a.inc", ".include shared.inc\n")
    _write(tmp_path, "shared.inc", "* shared\n")
    _write(
        tmp_path,
        "deck.spice",
        _DECK.format(includes=".include shared.inc\n.include a.inc\n"),
    )
    assert [item["name"] for item in _planned(tmp_path)["includes"]] == [
        "shared.inc",
        "a.inc",
    ]


def test_closure_byte_cap_is_kept(tmp_path, monkeypatch):
    _write(tmp_path, "x.inc", "* " + "x" * 200 + "\n")
    _write(tmp_path, "deck.spice", _DECK.format(includes=".include x.inc\n"))
    monkeypatch.setattr(sd.sim_staging, "MAX_STAGED_BYTES", 150)
    with pytest.raises(SimError, match=r"include closure exceeds 0 MiB"):
        _planned(tmp_path)


def test_target_found_above_the_deck_directory_is_refused_by_name(tmp_path):
    root = _tree(tmp_path, "G")
    with pytest.raises(SimError) as caught:
        _planned(root)
    message = str(caught.value)
    assert "`.include` target '../b/leaf.inc'" in message
    assert "above the deck's directory" in message


def test_missing_target_names_the_carrier_and_every_directory_searched(tmp_path):
    _write(tmp_path, "deck.spice", _DECK.format(includes=".include sub/parts.inc\n"))
    _write(tmp_path, _PARTS, ".include deep/missing.inc\n")
    with pytest.raises(SimError) as caught:
        _planned(tmp_path)
    message = str(caught.value)
    assert "`.include` target 'deep/missing.inc' does not resolve" in message
    assert _PARTS in message
    assert str(tmp_path) in message and str(tmp_path / "sub") in message


_TWO_SECTIONS = (
    ".lib ss\n.include q/first.inc\n.endl ss\n.lib tt\n.include leaf.inc\n.endl tt\n"
)


def _library_with_an_unselected_section(tmp_path: Path) -> None:
    _write(tmp_path, "l/x.lib", _TWO_SECTIONS)
    _write(tmp_path, "q/first.inc", "* first\n")
    _write(tmp_path, "q/leaf.inc", LOAD_2K)
    _write(tmp_path, "l/leaf.inc", LOAD_1K)
    _write(tmp_path, "deck.spice", _DECK.format(includes=".lib l/x.lib tt\n"))


def test_library_file_is_read_whole_like_ngspice_reads_it(tmp_path):
    # ngspice reads every section of a library file, so an include in a
    # section the deck never selects has to ship too.
    _library_with_an_unselected_section(tmp_path)
    assert _staged(_planned(tmp_path), tmp_path) == _expected(
        "l/x.lib", "q/first.inc", "l/leaf.inc"
    )


def test_library_reference_in_an_unselected_section_is_not_expanded(tmp_path):
    _write(
        tmp_path,
        "l/x.lib",
        ".lib ss\n.lib absent.lib ss\n.endl ss\n"
        ".lib tt\n.lib nested.lib ss\n.include leaf.inc\n.endl tt\n",
    )
    _write(tmp_path, "l/nested.lib", ".lib ss\n.include inner.inc\n.endl ss\n")
    _write(tmp_path, "l/inner.inc", "* inner\n")
    _write(tmp_path, "l/leaf.inc", LOAD_1K)
    _write(tmp_path, "deck.spice", _DECK.format(includes=".lib l/x.lib tt\n"))
    assert _staged(_planned(tmp_path), tmp_path) == _expected(
        "l/x.lib", "l/nested.lib", "l/inner.inc", "l/leaf.inc"
    )


def test_library_section_defined_in_an_included_file_is_followed_whole(tmp_path):
    _write(tmp_path, "l/x.lib", ".include sub.inc\n")
    _write(tmp_path, "l/sub.inc", ".lib tt\n.include leaf.inc\n.endl tt\n")
    _write(tmp_path, "l/leaf.inc", LOAD_1K)
    _write(tmp_path, "deck.spice", _DECK.format(includes=".lib l/x.lib tt\n"))
    assert _staged(_planned(tmp_path), tmp_path) == _expected(
        "l/x.lib", "l/sub.inc", "l/leaf.inc"
    )


def test_pre_osdi_in_an_include_resolves_beside_the_deck(tmp_path):
    _write(tmp_path, _PARTS, "pre_osdi deep/x.osdi\n")
    _write(tmp_path, "deep/x.osdi", "\x7fELF placeholder")
    _write(tmp_path, "deck.spice", _DECK.format(includes=".include sub/parts.inc\n"))
    assert _staged(_planned(tmp_path), tmp_path) == _expected(_PARTS, "deep/x.osdi")


def test_pre_osdi_beside_the_carrier_only_is_refused(tmp_path):
    _write(tmp_path, _PARTS, "pre_osdi deep/x.osdi\n")
    _write(tmp_path, "sub/deep/x.osdi", "\x7fELF placeholder")
    _write(tmp_path, "deck.spice", _DECK.format(includes=".include sub/parts.inc\n"))
    with pytest.raises(
        SimError, match="`pre_osdi` target 'deep/x.osdi' does not resolve"
    ):
        _planned(tmp_path)


def test_shipped_deck_and_staged_files_are_byte_for_byte(tmp_path):
    root = _tree(tmp_path, "A")
    request = _request(root)
    request["backend"] = "batch"
    files, worker = sd.stage_deck_job(request, request_dir=str(root))
    unit = worker["decks"][0]
    shipped = {
        item["name"]: item["staged"] for item in (unit["deck"], *unit["includes"])
    }
    assert set(shipped) == {"deck.spice", *_FIXTURES["A"][1]}
    flat = {item.staged_name: item.local_path for item in files}
    for name, staged in shipped.items():
        with open(flat[staged], "rb") as handle:
            assert handle.read() == (root / name).read_bytes()


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("fixture", _RUNNABLE)
def test_unit_reads_the_voltage_ngspice_reads_in_the_deck_directory(tmp_path, fixture):
    root = _tree(tmp_path, fixture)
    assert _ngspice_in(root) == pytest.approx(0.5)
    report = _run(root, tmp_path / "out")
    assert report["status"] == "pass", report
    unit_dir = tmp_path / "out" / "u0"
    assert _vout(unit_dir / "out.txt") == pytest.approx(0.5)
    for name in ("deck.spice", *_FIXTURES[fixture][1]):
        assert (unit_dir / name).read_bytes() == (root / name).read_bytes()


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("above", _SPLIT_NAMES)
def test_unit_below_a_split_directory_name_reads_the_same_voltage(tmp_path, above):
    (tmp_path / above).mkdir()
    root = _tree(tmp_path / above, "A")
    assert _ngspice_in(root) == pytest.approx(0.5)
    assert _run(root, tmp_path / "out")["status"] == "pass"
    assert _vout(tmp_path / "out" / "u0" / "out.txt") == pytest.approx(0.5)


@requires_ngspice(min_major=46)
def test_unit_ships_every_section_of_a_library_file(tmp_path):
    _library_with_an_unselected_section(tmp_path)
    report = _run(tmp_path, tmp_path / "out")
    assert report["status"] == "pass", report
    assert _vout(tmp_path / "out" / "u0" / "out.txt") == pytest.approx(0.5)


@requires_ngspice(min_major=46)
def test_ngspice_loads_the_file_above_the_deck_that_the_request_refuses(tmp_path):
    root = _tree(tmp_path, "G")
    assert _ngspice_in(root) == pytest.approx(0.5)
    with pytest.raises(SimError, match="above the deck's directory"):
        _run(root, tmp_path / "out")
    assert not (tmp_path / "out" / "u0").exists()
