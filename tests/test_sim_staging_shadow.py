"""A netlist library's relative target that the corner's models shadow
(issue #10642): staging refuses a job that would load another circuit than the
deck, and only such a job."""

from pathlib import Path

import pytest

from helpers.sim_include_search_fixtures import _materialize, _op_current, _write
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim
from klayout_tools import sim_staging as st
from klayout_tools.sim_batch_contract import BATCH_NETLIST_FILENAME
from klayout_tools.sim_batch_netlist import BatchNetlist

DIVIDER = "Vd d 0 1\nR0 d 0 1meg\n"
NO_MODELS = ".lib tt\n* none\n.endl tt\n"


def R(value):
    return f"R1 d 0 {value}\n"


def section(text, name="tt"):
    return f".lib {name}\n{text}.endl {name}\n"


STAGED = -1.001e-3  # the 1 kOhm copy beside the netlist's library
MODELS = -2.001e-3  # the 500 Ohm copy beside the models


def _tree(tmp_path, files):
    """The issue's tree: a netlist library whose `.include` names a file that
    can also sit beside the model library. A `Path` value is a link target."""
    tree = {
        "body.cir": DIVIDER + ".lib x/l.lib tt\n",
        "x/l.lib": section(".include i.cir\n"),
        "models/top.lib": NO_MODELS,
        **files,
    }
    src = tmp_path / "src"
    for name, text in tree.items():
        if isinstance(text, Path):
            (src / name).parent.mkdir(parents=True, exist_ok=True)
            (src / name).symlink_to(src / text)
        else:
            _write(src, name, text)
    return src / "body.cir"


def _stage(body, *, captured=False, models=None, corners=None, **request):
    request = {
        "models": models or {"lib": "models/top.lib"},
        "corners": corners or {"process": ["tt"]},
        "options": {"stage_model_inputs": True},
        **request,
    }
    snapshot = (
        BatchNetlist.capture(request, str(body)).require_staged() if captured else None
    )
    return lambda: st.stage_sim_job(
        request,
        str(body),
        request_dir=str(body.parent),
        netlist_staged_name=BATCH_NETLIST_FILENAME,
        backend="batch",
        captured_netlist=snapshot,
    )


def _current(tmp_path, name, models, base, body):
    """The deck's cards as `_write_corner_deck` orders them: the parameter
    file, the corner's model sections, then the netlist."""
    point = sim.CornerPoint("tt", {}, 27)
    if "param_file" in models:
        point.param_file = str(base / models["param_file"])
    cards = sim.corner_lib_lines(point, str(base / models["lib"]))
    deck = _write(
        tmp_path, f"{name}/deck.cir", "\n".join([*cards, f".include {body}"]) + "\n"
    )
    return _op_current(str(deck), tmp_path / f"{name}-op", 1)


SHADOWED = {
    "library_include": (
        {"x/i.cir": R("1k"), "models/i.cir": R(500)},
        ("i.cir", "x/i.cir", "models/i.cir"),
    ),
    "nested_library": (
        {
            "x/l.lib": section(".lib m.lib tt\n"),
            "x/m.lib": section(R("1k")),
            "models/m.lib": section(R(500)),
        },
        ("m.lib", "x/m.lib", "models/m.lib"),
    ),
    "include_in_a_library_included_file": (
        {
            "x/i.cir": ".include j.cir\n",
            "x/j.cir": R("1k"),
            "models/j.cir": R(500),
        },
        ("j.cir", "x/j.cir", "models/j.cir"),
    ),
    "directory_of_a_model_include": (
        {
            "x/i.cir": R("1k"),
            "models/sub/i.cir": R(500),
            "models/sub/keep.cir": "* keep\n",
            "models/top.lib": section(".include sub/keep.cir\n"),
        },
        ("i.cir", "x/i.cir", "models/sub/i.cir"),
    ),
    # ngspice inlines the includes of every section when it reads a library.
    "include_of_an_unrequested_section": (
        {
            "x/i.cir": R("1k"),
            "models/ss/i.cir": R(500),
            "models/ss/keep.cir": "* keep\n",
            "models/top.lib": NO_MODELS + section(".include ss/keep.cir\n", "ss"),
        },
        ("i.cir", "x/i.cir", "models/ss/i.cir"),
    ),
    "identical_copies_whose_includes_differ": (
        {
            "x/l.lib": section(".include sub/i.cir\n"),
            "x/sub/i.cir": ".include j.cir\n",
            "models/sub/i.cir": ".include j.cir\n",
            "x/sub/j.cir": R("1k"),
            "models/sub/j.cir": R(500),
        },
        ("j.cir", "x/sub/j.cir", "models/sub/j.cir"),
    ),
    "directory_an_identical_copy_adds": (
        {
            "x/l.lib": section(".include sub/i.cir\n.include j.cir\n"),
            "x/sub/i.cir": "* same\n",
            "models/sub/i.cir": "* same\n",
            "x/sub/j.cir": R("1k"),
            "models/sub/j.cir": R(500),
        },
        ("j.cir", "x/sub/j.cir", "models/sub/j.cir"),
    ),
    "beside_the_file_a_linked_library_names": (
        {
            "x/i.cir": R("1k"),
            "real/top.lib": NO_MODELS,
            "real/i.cir": R(500),
            "models/top.lib": Path("real/top.lib"),
        },
        ("i.cir", "x/i.cir", "real/i.cir"),
    ),
    "section_defined_by_an_included_file": (
        {
            "x/l.lib": ".include s.inc\n",
            "x/s.inc": section(".include i.cir\n"),
            "x/i.cir": R("1k"),
            "models/i.cir": R(500),
        },
        ("i.cir", "x/i.cir", "models/i.cir"),
    ),
    "file_that_defines_the_section": (
        {
            "x/l.lib": ".include s.inc\n",
            "x/s.inc": section(R("1k")),
            "models/s.inc": section(R(500)),
        },
        ("s.inc", "x/s.inc", "models/s.inc"),
    ),
    "beside_the_file_a_nested_linked_library_names": (
        {
            "x/i.cir": R("1k"),
            "real/n.lib": NO_MODELS,
            "real/i.cir": R(500),
            "models/n.lib": Path("real/n.lib"),
            "models/top.lib": section(".lib n.lib tt\n"),
        },
        ("i.cir", "x/i.cir", "real/i.cir"),
    ),
    "directory_of_the_parameter_file": (
        {"x/i.cir": R("1k"), "p/i.cir": R(500), "p/p.inc": ".param a=1\n"},
        ("i.cir", "x/i.cir", "p/i.cir"),
    ),
}


def _models(layout):
    models = {"lib": "models/top.lib"}
    if layout == "directory_of_the_parameter_file":
        models["param_file"] = "p/p.inc"
    return models


@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize("layout", sorted(SHADOWED))
def test_shadowed_target_is_refused(tmp_path, layout, captured):
    """The job would ship the copy the netlist's own library finds, while the
    deck loads the one beside the models."""
    files, (target, staged, loaded) = SHADOWED[layout]
    body = _tree(tmp_path, files)
    with pytest.raises(
        sim.SimError, match=rf"relative target '{target}' is ambiguous"
    ) as excinfo:
        _stage(body, captured=captured, models=_models(layout))()
    message = str(excinfo.value)
    field = "param_file" if "param_file" in _models(layout) else "lib"
    assert message.startswith(f"backend 'batch': models.{field}: ")
    loads = f"load '{body.parent / loaded}' instead of '{body.parent / staged}'"
    assert loads in message


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("layout", sorted(SHADOWED))
def test_deck_loads_the_models_copy_of_a_shadowed_target(tmp_path, layout):
    body = _tree(tmp_path, SHADOWED[layout][0])
    raw = _current(tmp_path, "raw", _models(layout), body.parent, body)
    assert raw == pytest.approx(MODELS)


UNSHADOWED = {
    "netlist_copy_only": ({"x/i.cir": R("1k")}, STAGED),
    "deck_read_directory_first": (
        {
            "body.cir": DIVIDER + ".include nb/n.cir\n.lib x/l.lib tt\n",
            "nb/n.cir": "* read with the deck\n",
            "nb/i.cir": R("3k"),
            "x/i.cir": R("1k"),
            "models/i.cir": R(500),
        },
        -0.334333e-3,
    ),
    "one_file_in_two_directories": (
        {"x/i.cir": R("1k"), "models/i.cir": Path("x/i.cir")},
        STAGED,
    ),
    "identical_copies": ({"x/i.cir": R("1k"), "models/i.cir": R("1k")}, STAGED),
    "identical_copies_of_a_nested_library": (
        {
            "x/l.lib": section(".lib m.lib tt\n"),
            "x/m.lib": section(R("1k")),
            "models/m.lib": section(R("1k")),
        },
        STAGED,
    ),
    "identical_copies_and_includes": (
        {
            "x/i.cir": ".include p.inc\n" + R("{rv}"),
            "x/p.inc": ".param rv=1k\n",
            "models/i.cir": ".include p.inc\n" + R("{rv}"),
            "models/p.inc": ".param rv=1k\n",
            "models/top.lib": section(".include p.inc\n"),
        },
        STAGED,
    ),
    "copies_that_differ_in_a_comment": (
        {"x/i.cir": "* mine\n" + R("1k"), "models/i.cir": R("1k") + "\n* theirs\n"},
        STAGED,
    ),
    "difference_in_a_section_the_deck_does_not_use": (
        {
            "x/l.lib": section(".lib m.lib tt\n"),
            "x/m.lib": section(R("1k")) + section(R("7k"), "ss"),
            "models/m.lib": section(R(500), "ss") + section(R("1k")),
        },
        STAGED,
    ),
    "directory_of_an_unrequested_corner": (
        {
            "x/i.cir": R("1k"),
            "models/ss/i.cir": R(500),
            "models/ss/a.lib": section("* none\n", "ss"),
            "models/top.lib": NO_MODELS + section(".lib ss/a.lib ss\n", "ss"),
        },
        STAGED,
    ),
    "target_of_an_unused_netlist_section": (
        {
            "x/l.lib": section(R("1k")) + section(".include i.cir\n", "ss"),
            "x/i.cir": R("7k"),
            "models/i.cir": R(500),
        },
        STAGED,
    ),
    "beside_the_link_to_a_library": (
        {
            "x/i.cir": R("1k"),
            "models/i.cir": R(500),
            "real/top.lib": NO_MODELS,
            "models/top.lib": Path("real/top.lib"),
        },
        STAGED,
    ),
}


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize("layout", sorted(UNSHADOWED))
def test_unshadowed_target_runs_like_the_deck(tmp_path, layout, captured):
    files, expected = UNSHADOWED[layout]
    body = _tree(tmp_path, files)
    job = _stage(body, captured=captured)()
    root = tmp_path / "job"
    root.mkdir()
    _materialize(job.files, root)
    raw = _current(tmp_path, "raw", _models(layout), body.parent, body)
    netlist = root / job.netlist.netlist.staged_name
    staged = _current(tmp_path, "staged", job.request["models"], root, netlist)
    assert raw == pytest.approx(expected)
    assert staged == pytest.approx(expected)


PER_CORNER = {
    "x/i.cir": R("1k"),
    "models/ss/i.cir": R(500),
    "models/ss/a.lib": section("* none\n", "ss"),
    "models/top.lib": NO_MODELS + section(".lib ss/a.lib ss\n", "ss"),
}
SS_BUNDLE = {"name": "slow", "sections": [{"lib": "models/ss/a.lib", "section": "ss"}]}


@pytest.mark.parametrize(
    "request_fields, field",
    [
        ({"corners": {"process": ["tt"]}}, None),
        ({"corners": {"temperature_c": [27]}}, None),
        ({"corners": {"process": ["tt", "ss"]}}, "models.lib"),
        (
            {
                "corners": {"process": ["tt", "ss"]},
                "exclude": [{"process": "ss"}],
            },
            None,
        ),
        (
            {"corners": {"process": ["tt", SS_BUNDLE]}},
            "corners.process[1].sections[0].lib",
        ),
        ({"corners": {"units": [{"process": "tt"}]}}, None),
        ({"corners": {"units": [{"process": "ss"}]}}, "models.lib"),
        # A fleet shard's points replace the axes they were expanded from.
        (
            {
                "corners": {"process": ["tt", "ss"]},
                "_explicit_points": [{"process": "tt", "temperature_c": 27}],
            },
            None,
        ),
        (
            {"_explicit_points": [{"process": "ss", "temperature_c": 27}]},
            "models.lib",
        ),
    ],
)
def test_only_the_sections_a_corner_selects_are_searched(
    tmp_path, request_fields, field
):
    stage = _stage(_tree(tmp_path, PER_CORNER), **request_fields)
    if field is None:
        assert len(stage().netlist.includes) == 2
    else:
        with pytest.raises(sim.SimError, match="'i.cir' is ambiguous") as excinfo:
            stage()
        assert f": {field}: " in str(excinfo.value)


def test_library_the_executing_host_resolves_is_not_compared(tmp_path, monkeypatch):
    """A library under `$PDK_ROOT` is not shipped. The one read after it is
    still compared."""
    pdk = tmp_path / "pdk"
    _write(pdk, "l.lib", section(".include i.cir\n"))
    _write(pdk, "i.cir", R("1k"))
    monkeypatch.setenv("PDK_ROOT", str(pdk))
    files = {
        "body.cir": DIVIDER + f'.lib "{pdk}/l.lib" tt\n',
        "models/i.cir": R(500),
    }
    body = _tree(tmp_path, files)
    assert not _stage(body)().netlist.includes
    _write(body.parent, "x/i.cir", R("1k"))
    body.write_text(body.read_text() + ".lib x/l.lib tt\n")
    with pytest.raises(sim.SimError, match="'i.cir' is ambiguous"):
        _stage(body)()


def test_library_that_selects_itself_terminates(tmp_path):
    files = {
        "x/l.lib": section(".lib l.lib tt\n.include i.cir\n"),
        "x/i.cir": ".include i.cir\n" + R("1k"),
    }
    assert len(_stage(_tree(tmp_path, files))().netlist.includes) == 2


def test_deep_model_include_chain_is_read(tmp_path):
    files = {f"models/{n}.inc": f".include {n + 1}.inc\n" for n in range(490)}
    files["models/490.inc"] = ".include deep/end.inc\n"
    files["models/deep/end.inc"] = "* end\n"
    files["models/deep/i.cir"] = R(500)
    files["models/top.lib"] = section(".include 0.inc\n")
    files["x/i.cir"] = R("1k")
    with pytest.raises(sim.SimError, match="'i.cir' is ambiguous"):
        _stage(_tree(tmp_path, files))()


def test_captured_bytes_are_compared(tmp_path):
    """A capture ships the bytes it read, so an edit made since is neither a
    conflict nor a way out of one."""
    files = {"x/i.cir": R("1k"), "models/i.cir": R("1k")}
    body = _tree(tmp_path, files)
    stage = _stage(body, captured=True)
    _write(body.parent, "x/i.cir", R(500))
    stage()
    _write(body.parent, "models/i.cir", R(500))
    with pytest.raises(sim.SimError, match="'i.cir' is ambiguous"):
        stage()


def test_vanished_captured_source_is_not_a_shadow(tmp_path):
    """A source file gone since the capture no longer shows which copy the
    deck would have loaded, and is not a refusal."""
    body = _tree(tmp_path, {"x/i.cir": R("1k"), "models/i.cir": R(500)})
    stage = _stage(body, captured=True)
    (body.parent / "x/i.cir").unlink()
    assert [Path(f.source_path).name for f in stage().netlist.includes] == [
        "l.lib",
        "i.cir",
    ]


@pytest.mark.parametrize("captured", [False, True])
def test_model_folder_klt_cannot_split_is_a_klt_error(tmp_path, captured):
    """klt cannot tell what ngspice searches for a folder named ``it's m``, so
    the copy check refuses the job instead of ending in a traceback."""
    body = _tree(tmp_path, {"x/i.cir": R("1k"), "it's m/top.lib": NO_MODELS})
    with pytest.raises(sim.SimError) as excinfo:
        _stage(body, captured=captured, models={"lib": "it's m/top.lib"})()
    message = str(excinfo.value)
    assert message.startswith("backend 'batch': models: cannot reproduce ")
    assert str(body.parent / "it's m") in message


@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize("card", [".include x/i.cir\n", ".lib x/l.lib tt\n"])
def test_param_file_folder_klt_cannot_split_still_stages(tmp_path, card, captured):
    """ngspice stops searching the parameter file's folder once it has read the
    next file, so it changes nothing the netlist or the models read."""
    files = {
        "body.cir": DIVIDER + card,
        "x/i.cir": R("1k"),
        "it's m/p.inc": ".param a=1\n",
        "models/top.lib": section(".include keep.cir\n"),
        "models/keep.cir": "* keep\n",
    }
    body = _tree(tmp_path, files)
    models = {"lib": "models/top.lib", "param_file": "it's m/p.inc"}
    job = _stage(body, captured=captured, models=models)()
    staged = (*job.netlist.includes, *job.model_files)
    shipped = {Path(item.source_path) for item in staged}
    assert {body.parent / "x/i.cir", body.parent / "models/keep.cir"} <= shipped
