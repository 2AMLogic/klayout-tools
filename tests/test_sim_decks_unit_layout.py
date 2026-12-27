"""A deck-list unit must load what ngspice loads where the deck lies (#10464):
whatever runs beside it, however it reached a library, and wherever it runs."""

import json

import pytest

from helpers.tool_probes import requires_ngspice
from klayout_tools import sim
from klayout_tools import sim_decks as sd
from klayout_tools.sim import SimError
from test_sim_decks_include_search import (
    _DECK,
    LOAD_1K,
    LOAD_2K,
    _ngspice_in,
    _planned,
    _run,
    _staged,
    _vout,
    _write,
)


def _deck(root, cards):
    _write(root, "deck.spice", _DECK.format(includes=cards))


def _two_units(root, ids):
    """``ids[0]`` stages a 2k ``leaf.inc``. ``ids[1]`` reaches its own 1k file
    by ``../<ids[0]>/leaf.inc``, which in a unit names the other's copy."""
    first, second = ids
    _write(root, "one/deck.spice", _DECK.format(includes=".include leaf.inc\n"))
    _write(root, "one/leaf.inc", LOAD_2K)
    _deck(root / "two", ".include a/lib/warm.inc\n.include b/mid.inc\n")
    _write(root, "two/a/lib/warm.inc", "* warm\n")
    _write(root, "two/b/mid.inc", f".include ../{first}/leaf.inc\n")
    _write(root, f"two/a/{first}/leaf.inc", LOAD_1K)
    return {
        "backend": "local",
        "decks": [
            {"id": first, "deck": "one/deck.spice", "outputs": ["out.txt"]},
            {"id": second, "deck": "two/deck.spice", "outputs": ["out.txt"]},
        ],
    }


@pytest.mark.parametrize("order", [1, -1])
def test_lookup_into_a_sibling_unit_is_refused(tmp_path, order):
    request = _two_units(tmp_path, ("u0", "u1"))
    request["decks"] = request["decks"][::order]
    with pytest.raises(SimError, match=r"inside the directory of unit 'u0'"):
        sd.plan_deck_units(request, request_dir=str(tmp_path))


def _above(root):
    """An ordinary ``..`` include from a subdirectory."""
    _deck(root, ".include sub/a.inc\n")
    _write(root, "sub/a.inc", ".include ../x.inc\n")
    _write(root, "x.inc", LOAD_1K)


def test_lookup_above_the_unit_must_find_nothing_there(tmp_path):
    root = tmp_path / "deck"
    _above(root)
    assert _planned(root)["needs_absent"] == ["../x.inc"]
    _write(tmp_path / "out", "x.inc", LOAD_2K)
    with pytest.raises(SimError, match=r"would load '.*out/x.inc' instead"):
        _run(root, tmp_path / "out")
    assert not (tmp_path / "out/u0").exists()


@requires_ngspice(min_major=47)
def test_lookup_above_the_unit_that_finds_nothing_runs(tmp_path):
    root = tmp_path / "deck"
    _above(root)
    assert _ngspice_in(root) == pytest.approx(0.5)
    assert _run(root, tmp_path / "out")["status"] == "pass"
    assert _vout(tmp_path / "out/u0/out.txt") == pytest.approx(0.5)


def _linked_library(root):
    """ngspice searches the real file's directory, a unit its own copy's."""
    _write(root, "real/models.lib", ".lib tt\n.endl tt\n")
    (root / "p").mkdir(parents=True)
    (root / "p/models.lib").symlink_to("../real/models.lib")
    _write(root, "q/values.lib", ".lib tt\n.include leaf.inc\n.endl tt\n")
    _write(root, "p/leaf.inc", LOAD_2K)
    _write(root, "q/leaf.inc", LOAD_1K)
    _deck(root, ".lib p/models.lib tt\n.lib q/values.lib tt\n")
    return ["p/models.lib", "q/values.lib", "q/leaf.inc"]


def _linked_directory(root):
    """The library's real directory is outside the deck's, reached by a link."""
    _write(root.parent, "shared/x.lib", ".lib tt\n.include params.inc\n.endl tt\n")
    _write(root.parent, "shared/params.inc", LOAD_1K)
    root.mkdir(parents=True, exist_ok=True)
    (root / "models").symlink_to(root.parent / "shared")
    _deck(root, ".lib models/x.lib tt\n")
    return ["models/x.lib", ("../shared/params.inc", "models/params.inc")]


def _second_header(root):
    """ngspice takes the first section of a name and no later one."""
    _write(
        root,
        "index.lib",
        ".lib tt\n.endl tt\n.lib tt\n.lib p/unused.lib aa\n.endl tt\n",
    )
    _write(root, "p/unused.lib", ".lib aa\n.endl aa\n")
    _write(root, "p/leaf.inc", LOAD_2K)
    _write(root, "q/y.lib", ".lib ss\n.include leaf.inc\n.endl ss\n")
    _write(root, "q/leaf.inc", LOAD_1K)
    _deck(root, ".lib index.lib tt\n.lib q/y.lib ss\n")
    return ["index.lib", "q/y.lib", "q/leaf.inc"]


_SHAPES = [_linked_library, _linked_directory, _second_header]


@pytest.mark.parametrize("shape", _SHAPES)
def test_stages_what_the_unit_needs(tmp_path, shape):
    root = tmp_path / "deck"
    files = shape(root)
    expected = {f if isinstance(f, tuple) else (f, f) for f in files}
    assert _staged(_planned(root), root) == expected


@requires_ngspice(min_major=47)
@pytest.mark.parametrize("shape", _SHAPES)
def test_unit_matches_ngspice(tmp_path, shape):
    root = tmp_path / "deck"
    shape(root)
    assert _ngspice_in(root) == pytest.approx(0.5)
    report = _run(root, tmp_path / "out")
    assert report["status"] == "pass", report
    assert _vout(tmp_path / "out/u0/out.txt") == pytest.approx(0.5)


def test_dependency_only_beside_a_linked_library_is_refused(tmp_path):
    # ngspice finds it in the real directory, which a unit does not search.
    _write(tmp_path, "real/m.lib", ".lib tt\n.include leaf.inc\n.endl tt\n")
    _write(tmp_path, "real/leaf.inc", LOAD_1K)
    (tmp_path / "p").mkdir()
    (tmp_path / "p/m.lib").symlink_to("../real/m.lib")
    _deck(tmp_path, ".lib p/m.lib tt\n")
    with pytest.raises(SimError, match="which a unit does not search"):
        _planned(tmp_path)


def test_file_found_through_the_split_deck_location_is_refused(tmp_path):
    # ngspice splits `<tmp>/my proj/deck/p/`, so `proj/deck/p/` joins the search.
    root = tmp_path / "my proj" / "deck"
    _write(root, "p/x.lib", ".lib tt\n.include leaf.inc\n.endl tt\n")
    _write(root, "proj/deck/p/leaf.inc", LOAD_1K)
    _deck(root, ".lib p/x.lib tt\n")
    with pytest.raises(SimError, match="which a unit does not search"):
        _planned(root)


def _split_ids(root):
    """``run 1`` splits into ``<out>/run``, the directory of the unit ``run``."""
    _write(root, "one/deck.spice", _DECK.format(includes=".include leaf.inc\n"))
    _write(root, "one/leaf.inc", LOAD_2K)
    _deck(root / "two", ".lib p/models.lib tt\n")
    _write(root, "two/p/models.lib", ".lib tt\n.include leaf.inc\n.endl tt\n")
    _write(root, "two/p/leaf.inc", LOAD_1K)
    request = {
        "backend": "local",
        "decks": [
            {"id": "run", "deck": "one/deck.spice"},
            {"id": "run 1", "deck": "two/deck.spice"},
        ],
    }
    (root / "request.json").write_text(json.dumps(request), encoding="utf-8")
    return request


def test_split_unit_id_is_refused_before_a_local_launch(tmp_path):
    _split_ids(tmp_path)
    with pytest.raises(SimError, match=r"would run in .*run 1"):
        sim.run_sim(
            str(tmp_path / "request.json"),
            backend="local",
            artifacts_dir=str(tmp_path / "out"),
        )
    assert not (tmp_path / "out/run").exists()


def test_split_unit_id_is_refused_before_an_off_host_submit(tmp_path):
    request = _split_ids(tmp_path)
    with pytest.raises(SimError, match=r"unit id 'run 1' names its directory"):
        sd.stage_deck_job(request, request_dir=str(tmp_path))


def test_worker_request_keeps_the_placement_requirements(tmp_path):
    root = tmp_path / "deck"
    _above(root)
    _write(root, "lib/m.lib", ".lib tt\n.include leaf.inc\n.endl tt\n")
    _write(root, "lib/leaf.inc", "* leaf\n")
    _deck(root, ".include sub/a.inc\n.lib lib/m.lib tt\n")
    request = {"decks": [{"id": "u0", "deck": "deck.spice"}]}
    files, worker = sd.stage_deck_job(request, request_dir=str(root))
    sent = worker["decks"][0]
    assert sent["needs_absent"] == ["../x.inc"]
    assert "does not search" in sent["needs_unsplit_location"]

    job = tmp_path / "job"
    job.mkdir()
    for item in files:
        (job / item.staged_name).write_bytes(open(item.local_path, "rb").read())
    received = sd.plan_deck_units(worker, request_dir=str(job))[0]
    for key in ("needs_absent", "needs_unsplit_location"):
        assert received[key] == sent[key]
    (job / "request.json").write_text(json.dumps(worker), encoding="utf-8")
    with pytest.raises(SimError, match="would run in"):
        sim.run_sim(
            str(job / "request.json"),
            backend="local-parallel",
            artifacts_dir=str(tmp_path / "my out"),
        )


@pytest.mark.parametrize(
    "field, value", [("needs_absent", ["x.inc"]), ("needs_unsplit_location", 1)]
)
def test_malformed_worker_requirement_is_refused(tmp_path, field, value):
    _write(tmp_path, "deck.spice", "* deck\n")
    unit = {
        "id": "u0",
        "deck": {"staged": "deck.spice", "name": "deck.spice"},
        field: value,
    }
    with pytest.raises(SimError, match=field):
        sd.plan_deck_units({"decks": [unit]}, request_dir=str(tmp_path))
