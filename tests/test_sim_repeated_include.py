"""A file included twice below directory names ngspice splits (#10634)."""

import json

import pytest

from helpers.sim_include_search_fixtures import _materialize, _op_current, _write
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim, sim_staging
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_include_search import _sourcepath_words, _UnsupportedDirectory
from klayout_tools.sim_netlist_includes import (
    absolutize_closure,
    expand_netlist_includes,
)

_CIRCUIT = "Vd d 0 1\nR1 d 0 {res}\n"
_REQUEST = {
    "netlist": "body.cir",
    "corners": {"temperature_c": [25, 85]},
    "analysis": {"kind": "op"},
    "measurements": [{"name": "i", "expr": "i(vd)"}],
}


def _job(body, request=None):
    return sim_staging.stage_sim_job(
        request or {},
        str(body),
        request_dir=str(body.parent),
        netlist_staged_name="netlist.cir",
        backend="batch",
    )


def _local(body, tmp_path, name="copy"):
    """The deck copy a local corner runs when the body holds a ``$VAR`` include."""
    corner = tmp_path / name
    corner.mkdir()
    return expand_netlist_includes(str(body), str(corner))[0]


def _shared_tech_file(tmp_path, monkeypatch, project, first=""):
    """Two cells include ``common/tech.cir``, which includes the only par.cir."""
    _write(tmp_path, "pdk/models.spice", "* models\n")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdk"))
    root = tmp_path / project
    _write(root, "b b/k.cir", "* k\n")
    _write(root, "x/cell.cir", ".include ../common/tech.cir\n")
    _write(root, "y/cell.cir", ".include ../common/tech.cir\nR1 d 0 {res}\n")
    _write(root, "common/tech.cir", ".include par.cir\n")
    _write(root, "common/par.cir", ".param res=1000\n")
    return _write(
        root,
        "body.cir",
        ".include $PDK_ROOT/models.spice\n"
        + first
        + ".include x/cell.cir\n.include y/cell.cir\nVd d 0 1\n",
    )


_LAYOUTS = pytest.mark.parametrize(
    "project,first",
    [("src", ""), ("R&D", ""), ("src", '.include "b b/k.cir"\n')],
    ids=["ordinary", "parent", "sibling"],
)


@_LAYOUTS
def test_a_shared_tech_file_is_staged_once(tmp_path, monkeypatch, project, first):
    body = _shared_tech_file(tmp_path, monkeypatch, project, first)
    files = [f.source_path for f in _job(body).netlist.includes]
    root = tmp_path / project
    for name in ("common/tech.cir", "common/par.cir"):
        assert files.count(str(root / name)) == 1


@requires_ngspice(min_major=47)
@_LAYOUTS
def test_a_shared_tech_file_runs(tmp_path, monkeypatch, project, first):
    body = _shared_tech_file(tmp_path, monkeypatch, project, first)
    request = _write(body.parent, "request.json", json.dumps(_REQUEST))
    report = sim.run_sim(str(request), backend="local")
    assert report["status"] == "pass", report["corners"]
    assert [c["measurements"][0]["value"] for c in report["corners"]] == [
        pytest.approx(-0.001)
    ] * 2

    job = tmp_path / "job"
    job.mkdir()
    # The executing host expands the $PDK_ROOT card before ngspice reads it.
    text = body.read_text().replace("$PDK_ROOT", str(tmp_path / "pdk"))
    monkeypatch.delenv("PDK_ROOT")
    body.write_text(text)
    _materialize(_job(body).files, job)
    for name, deck in {"original": body, "staged": job / "netlist.cir"}.items():
        current = _op_current(str(deck), tmp_path / name, 1)
        assert current == pytest.approx(-0.001)


def _clash(root, first='.include "b b/tech.cir"\n'):
    """``b b/tech.cir`` links to ``a/tech.cir``. Each directory has a par.cir."""
    tech = _write(root, "a/tech.cir", ".include par.cir\n")
    _write(root, "a/par.cir", ".param res=1000\n")
    _write(root, "b b/par.cir", ".param res=2000\n")
    (root / "b b/tech.cir").symlink_to(tech)
    return _write(
        root, "body.cir", first + ".include $EMPTY\n.include a/tech.cir\n" + _CIRCUIT
    )


def test_two_different_files_are_refused_with_both_names(tmp_path, monkeypatch):
    monkeypatch.setenv("EMPTY", str(_write(tmp_path, "empty.cir", "* empty\n")))
    body = _clash(tmp_path)
    match = r"line 3: repeated include .*a/tech.cir.*a/par.cir' here but .*b b/par.cir'"
    with pytest.raises(SimError, match=match):
        _job(body)
    # The local copy ends in klt's own error, never in a traceback.
    with pytest.raises(SimError, match=match):
        _local(body, tmp_path)
    request = _write(tmp_path, "request.json", json.dumps(_REQUEST))
    with pytest.raises(SimError, match=match):
        sim.run_sim(str(request), backend="local")


def test_a_nested_repeat_is_compared_too(tmp_path, monkeypatch):
    """Only the file two levels down names another par.cir on the second read."""
    monkeypatch.setenv("EMPTY", str(_write(tmp_path, "empty.cir", "* empty\n")))
    body = _clash(tmp_path, first='.include "b b/top.cir"\n')
    _write(tmp_path, "a/top.cir", ".include tech.cir\n")
    (tmp_path / "b b/top.cir").symlink_to(tmp_path / "a/top.cir")
    body.write_text(body.read_text().replace("a/tech.cir", "a/top.cir"))
    with pytest.raises(SimError, match=r"line 3: repeated include .*a/top.cir"):
        _job(body)


@requires_ngspice(min_major=47)
def test_a_repeat_found_through_the_recent_include_is_copied(tmp_path, monkeypatch):
    """The second read has no par.cir beside ``c c/tech.cir``. ngspice finds it
    in the directory of the include before, which the copy must not lose."""
    monkeypatch.setenv("EMPTY", str(_write(tmp_path, "empty.cir", "* empty\n")))
    tech = _write(tmp_path, "b b/tech.cir", ".include par.cir\n")
    _write(tmp_path, "b b/par.cir", ".param res=1000\n")
    (tmp_path / "c c").mkdir()
    (tmp_path / "c c/tech.cir").symlink_to(tech)
    cards = '.include "b b/tech.cir"\n.include "c c/tech.cir"\n'
    plain = _write(tmp_path, "plain.cir", cards + _CIRCUIT)
    body = _write(tmp_path, "body.cir", ".include $EMPTY\n" + cards + _CIRCUIT)
    job = tmp_path / "job"
    job.mkdir()
    _materialize(_job(plain).files, job)
    decks = {
        "original": str(plain),
        "staged": str(job / "netlist.cir"),
        "local": _local(body, tmp_path),
    }
    for name, deck in decks.items():
        current = _op_current(deck, tmp_path / f"run-{name}", 1)
        assert current == pytest.approx(-0.001), name


def _two_libraries(root, copies):
    """``p p/one.lib`` and ``q q/two.lib`` include ``common.inc``, whose
    ``.lib m.lib`` card falls back to the library being expanded."""
    _write(root, "common.inc", ".lib m.lib tt\n")
    for name in ("p p/one.lib", "q q/two.lib"):
        _write(root, name, ".lib tt\n.include ../common.inc\n.endl tt\n")
    for directory in copies:
        _write(root, f"{directory}/m.lib", f".lib tt\n* {directory}\n.endl tt\n")
    cards = '.lib "p p/one.lib" tt\n.lib "q q/two.lib" tt\n'
    _write(root, "top.lib", f".lib tt\n{cards}.endl tt\n")
    _write(root, "bare.cir", _CIRCUIT)
    return _write(root, "body.cir", cards + _CIRCUIT)


@pytest.mark.parametrize("model", [False, True])
def test_a_repeated_library_card_is_compared_when_expanded(tmp_path, model):
    body = _two_libraries(tmp_path, ["p p", "q q"])
    request = {}
    if model:
        body = tmp_path / "bare.cir"
        request = {
            "options": {"stage_model_inputs": True},
            "models": {"lib": "top.lib"},
        }
    with pytest.raises(SimError) as exc:
        _job(body, request)
    message = str(exc.value)
    assert "common.inc' line 1" in message
    for directory in ("p p", "q q"):
        assert str(tmp_path / directory / "m.lib") in message
    # One m.lib that both libraries reach through the search list is not refused.
    for directory in ("p p", "q q"):
        (tmp_path / directory / "m.lib").unlink()
    only = _write(tmp_path, "m.lib", ".lib tt\n.endl tt\n")
    assert str(only) in [f.source_path for f in _job(body, request).files]


def test_a_repeated_library_card_is_compared_in_a_deck_copy(tmp_path):
    body = _two_libraries(tmp_path, ["p p", "q q"])
    copy = tmp_path / "copy"
    copy.mkdir()
    with pytest.raises(SimError, match=r"common.inc' line 1: 'm.lib' names .*q q/m"):
        absolutize_closure(
            str(body), body.read_text(), str(copy), top_name="g", strict=False
        )


def test_a_repeated_file_keeps_its_host_owned_includes(tmp_path, monkeypatch):
    """Neither a ``$PDK_ROOT`` card nor a path below it is compared or shipped."""
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdk"))
    pdk = _write(tmp_path, "pdk/m.spice", "* models\n")
    _write(
        tmp_path, "a/tech.cir", f".include $PDK_ROOT/m.spice\n.include {pdk}\n* tech\n"
    )
    body = _write(
        tmp_path,
        "body.cir",
        '.include "b b/k.cir"\n.include a/tech.cir\n.include a/tech.cir\n',
    )
    _write(tmp_path, "b b/k.cir", "* k\n")
    assert [f.staged_name for f in _job(body).netlist.includes] == ["k.cir", "tech.cir"]


def test_a_file_that_includes_itself_twice_terminates(tmp_path):
    body = _write(tmp_path, "body.cir", '.include "b b/loop.cir"\n' * 2)
    _write(tmp_path, "b b/loop.cir", ".include loop.cir\n.include other.cir\n")
    _write(tmp_path, "b b/other.cir", ".include loop.cir\n")
    names = [f.staged_name for f in _job(body).netlist.includes]
    assert names == ["loop.cir", "other.cir"]


def test_a_deep_ladder_of_repeats_is_not_walked_exponentially(tmp_path):
    for level in range(40):
        _write(tmp_path, f"b b/{level}.cir", f".include {level + 1}.cir\n" * 2)
    _write(tmp_path, "b b/40.cir", "* leaf\n")
    body = _write(tmp_path, "body.cir", '.include "b b/0.cir"\n' * 2)
    assert len(_job(body).netlist.includes) == 41


def test_a_local_copy_searches_an_unreadable_name_whole(tmp_path, monkeypatch):
    """Staging refuses this directory. A local run must still start, as before."""
    monkeypatch.setenv("EMPTY", str(_write(tmp_path, "empty.cir", "* empty\n")))
    _write(tmp_path, "b{x,y}/common.cir", "* common\n")
    params = _write(tmp_path, "b{x,y}/params.cir", "* params\n")
    body = _write(
        tmp_path,
        "body.cir",
        '.include $EMPTY\n.include "b{x,y}/common.cir"\n.include params.cir\n',
    )
    assert f".include {params}\n" in open(_local(body, tmp_path)).read()
    with pytest.raises(SimError, match=r"body.cir' line 3:.*sourcepath.*b\{x,y\}"):
        _job(body)


def test_a_local_copy_leaves_an_unsearched_library_to_the_engine(tmp_path, monkeypatch):
    monkeypatch.setenv("EMPTY", str(_write(tmp_path, "empty.cir", "* empty\n")))
    _write(tmp_path, "p p/n.cir", ".lib m.lib tt\n")
    _write(tmp_path, "p p/m.lib", ".lib tt\n.endl tt\n")
    body = _write(tmp_path, "body.cir", '.include $EMPTY\n.include "p p/n.cir"\n')
    copy = _local(body, tmp_path)
    assert str(tmp_path / "p p/n.cir") in open(copy).read()


def test_a_local_copy_never_pins_a_library_card_that_failed_once(tmp_path, monkeypatch):
    """ngspice stops at the first ``.lib m.lib``. The second one would find the
    file, because the card between them adds ``a/`` to the search."""
    monkeypatch.setenv("EMPTY", str(_write(tmp_path, "empty.cir", "* empty\n")))
    _write(tmp_path, "p p/n.cir", ".lib m.lib tt\n")
    library = _write(tmp_path, "a/m.lib", ".lib tt\n.endl tt\n")
    card = '.include "p p/n.cir"\n'
    body = _write(
        tmp_path, "body.cir", f".include $EMPTY\n{card}.lib a/m.lib tt\n{card}"
    )
    text = open(_local(body, tmp_path)).read()
    assert f".lib {library} tt\n" in text
    # n.cir is read where it lies, so its card is as written.
    assert text.count(f'.include "{tmp_path}/p p/n.cir"\n') == 2


_BRACKETS = [
    ("b[b,c]", "b[b,c]"),
    ("b(b;c)", "b(b;c)"),
    ("b(b c)", "b(b"),
    ("b(b&c)", "b(b"),
    ("b(b,c),d", "b(b,c)"),
    ("b)b,c", "b)b"),
]


@pytest.mark.parametrize("name,word", _BRACKETS)
def test_brackets_keep_a_comma_or_semicolon_in_the_word(name, word):
    assert _sourcepath_words(f"/r/{name}") == (f"/r/{word}",)


@pytest.mark.parametrize("name", ["b (", "b,( c", "b [ c", "b )"])
def test_a_word_that_is_only_a_bracket_is_unsupported(name):
    with pytest.raises(_UnsupportedDirectory):
        _sourcepath_words(f"/r/{name}")


@requires_ngspice(min_major=47)
@pytest.mark.parametrize("name,word", _BRACKETS)
def test_bracketed_names_match_ngspice(tmp_path, name, word):
    _write(tmp_path, f"{name}/common.cir", "* common\n")
    _write(tmp_path, "c/bias.cir", "* bias\n")
    _write(tmp_path, "c/params.cir", ".param res=4000\n")
    _write(tmp_path, f"{name}/params.cir", ".param res=2000\n")
    _write(tmp_path, f"{word}/params.cir", ".param res=1000\n")
    body = _write(
        tmp_path,
        "body.cir",
        f'.include "{name}/common.cir"\n.include c/bias.cir\n.include params.cir\n'
        + _CIRCUIT,
    )
    job = tmp_path / "job"
    job.mkdir()
    _materialize(_job(body).files, job)
    for run, deck in {"original": body, "staged": job / "netlist.cir"}.items():
        current = _op_current(str(deck), tmp_path / f"run-{run}", 1)
        assert current == pytest.approx(-0.001)
