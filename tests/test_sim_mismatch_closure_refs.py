"""File references a spliced fragment carries into the gated copy (review of
PR #10215, issue #10175).

:func:`klayout_tools.sim_mismatch_closure.flatten` moves a fragment's text into
a gated copy written to a temporary directory. ngspice resolves a relative
file reference against the directories of the files that include the
carrying file and then beside the carrying file itself, so every reference
that named a file beside its carrying file is pinned to that file, and every
form that ngspice resolves elsewhere is left as written. The enumeration is at
:func:`~klayout_tools.sim_mismatch_closure.pin_file_references`.
"""

from __future__ import annotations

import json
import shutil

import pytest

from klayout_tools import sim
from klayout_tools import sim_mismatch_closure as closure

needs_ngspice = pytest.mark.skipif(
    shutil.which("ngspice") is None, reason="ngspice absent"
)

PARAMS_LIB = ".lib loads\n.param rload=250\n.endl loads\n"


def _write(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _flat_fragment(tmp_path, fragment: str, **extra: str) -> str:
    """``flatten`` of a body that includes ``sub/frag.cir`` holding
    ``fragment``, with ``extra`` files written beside the fragment."""
    _write(tmp_path, "body.cir", "I1 0 d1 1m\n.include sub/frag.cir\n")
    _write(tmp_path, "sub/frag.cir", fragment)
    for name, text in extra.items():
        _write(tmp_path / "sub", name, text)
    text, _ = closure.flatten(str(tmp_path / "body.cir"))
    return text


# -- `.lib <file> <section>` ------------------------------------------------ #


@pytest.mark.parametrize(
    ("written", "pinned"),
    [
        (".lib params.lib loads", ".lib {path} loads"),
        ('.LIB "params.lib" loads', '.LIB "{path}" loads'),
        (".Lib 'params.lib'  loads ; corner", ".Lib '{path}'  loads ; corner"),
        ("  .lib params.lib loads $ trailing", "  .lib {path} loads $ trailing"),
        (".lib params.lib\n+ loads", ".lib {path}\n+ loads"),
        (".lib\n+ params.lib loads", ".lib\n+ {path} loads"),
    ],
)
def test_a_spliced_two_argument_lib_is_pinned(tmp_path, written, pinned):
    """Quoted or bare, any case, with a trailing comment, and with the file or
    the section on a ``+`` continuation (ngspice-46 joins it first)."""
    text = _flat_fragment(
        tmp_path, f"R2 d2 0 {{rload}}\n{written}\n", **{"params.lib": PARAMS_LIB}
    )

    path = tmp_path / "sub" / "params.lib"
    assert pinned.format(path=path) in text
    assert text.startswith("I1 0 d1 1m\nR2 d2 0 {rload}\n")


def test_a_body_level_relative_lib_is_pinned_too(tmp_path):
    """The body's own text moves into the gated copy as well."""
    _write(tmp_path, "body.cir", "R2 d2 0 {rload}\n.lib lib/params.lib loads\n")
    _write(tmp_path, "lib/params.lib", PARAMS_LIB)

    text, _ = closure.flatten(str(tmp_path / "body.cir"))

    assert text == f"R2 d2 0 {{rload}}\n.lib {tmp_path / 'lib' / 'params.lib'} loads\n"


@pytest.mark.parametrize(
    "written",
    [
        ".lib loads",  # a section definition: names no file
        ".LIB params.lib",  # one argument even though a file of that name exists
        ".endl loads",
        ".lib params.lib loads extra",  # not a form the stager reads either
        ".lib $DESIGN/params.lib loads",
        ".lib $PDK_ROOT/sky130A/libs.tech/ngspice/sky130.lib.spice tt",
        ".lib ~/params.lib loads",
        ".lib nowhere.lib loads",
        ".library params.lib loads",
    ],
)
def test_other_lib_shapes_are_left_as_written(tmp_path, written):
    # Literal look-alikes beside the fragment: an environment-variable or `~`
    # target is the executing host's to expand, never this directory's file.
    look_alikes = {"$DESIGN/params.lib": PARAMS_LIB, "~/params.lib": PARAMS_LIB}
    text = _flat_fragment(
        tmp_path, f"{written}\n", **{"params.lib": PARAMS_LIB, **look_alikes}
    )

    assert text == f"I1 0 d1 1m\n{written}\n\n"


def test_a_section_definition_with_a_continuation_is_left_as_written(tmp_path):
    """``.lib`` followed by one argument across a continuation is still one
    argument: the section definition form."""
    text = _flat_fragment(tmp_path, ".lib\n+ params.lib\n", **{"params.lib": ""})

    assert text == "I1 0 d1 1m\n.lib\n+ params.lib\n\n"


def test_an_absolute_lib_is_left_as_written(tmp_path):
    lib = _write(tmp_path, "abs/params.lib", PARAMS_LIB)

    text = _flat_fragment(tmp_path, f".lib {lib} loads\n")

    assert f"\n.lib {lib} loads\n" in text


def test_a_lib_path_with_whitespace_is_left_as_written(tmp_path):
    """ngspice-46 reads no ``.lib`` path containing whitespace, quoted or
    not, gated or not, so there is no pin it would read."""
    _write(tmp_path, "body.cir", '.include "sp ace/frag.cir"\n')
    _write(tmp_path, "sp ace/frag.cir", ".lib params.lib loads\n")
    _write(tmp_path, "sp ace/params.lib", PARAMS_LIB)

    text, _ = closure.flatten(str(tmp_path / "body.cir"))

    assert text == ".lib params.lib loads\n\n"


def test_a_lib_under_the_forwarded_pdk_root_is_pinned_where_it_lies(tmp_path):
    """Written relative, it names nothing in the gated copy's directory; as
    an absolute path under ``models.pdk_root`` the stager classifies it as
    host-resolved, exactly like a kept include there."""
    root = tmp_path / "sub" / "pdk"
    _write(root, "m.lib", ".lib tt\n.endl tt\n")

    _write(tmp_path, "body.cir", ".include sub/frag.cir\n")
    _write(tmp_path, "sub/frag.cir", ".lib pdk/m.lib tt\n")
    text, _ = closure.flatten(str(tmp_path / "body.cir"), roots=(str(root),))

    assert text == f".lib {root / 'm.lib'} tt\n\n"


# -- `.control` ------------------------------------------------------------- #


def test_a_control_source_is_pinned(tmp_path):
    text = _flat_fragment(
        tmp_path,
        ".control\nsource script.sp ; startup\n.endc\n",
        **{"script.sp": "* s\n"},
    )

    path = tmp_path / "sub" / "script.sp"
    assert f".control\nsource {path} ; startup\n.endc" in text


@pytest.mark.parametrize(
    "written",
    [
        'source "script.sp"',  # ngspice-46 reads no quoted source path
        "source script.sp other.sp",
        "pre_osdi model.osdi",  # working directory, then the deck's
        "osdi model.osdi",
        "load run.raw",  # working directory only
    ],
)
def test_other_control_file_commands_are_left_as_written(tmp_path, written):
    text = _flat_fragment(
        tmp_path,
        f".control\n{written}\n.endc\n",
        **{"script.sp": "", "model.osdi": "", "run.raw": ""},
    )

    assert f".control\n{written}\n.endc" in text


def test_source_outside_a_control_block_is_not_a_command(tmp_path):
    text = _flat_fragment(tmp_path, "source script.sp\n", **{"script.sp": ""})

    assert text == "I1 0 d1 1m\nsource script.sp\n\n"


def test_xspice_file_parameters_are_left_as_written(tmp_path):
    """``filesource``/``d_source``/``table2D`` resolve their file in the
    working directory and the deck's directory, never beside the carrying
    file, so the splice does not change what they name."""
    model = (
        '.model fs filesource (file="data.txt" amploffset=[0] amplscale=[1])\n'
        ".model ds d_source(input_file=data.txt)\n"
    )

    text = _flat_fragment(tmp_path, model, **{"data.txt": "0 1\n"})

    assert text == f"I1 0 d1 1m\n{model}\n"


# -- the reviewed reproduction, through `klt sim` with real ngspice ---------- #

FAKE_MODELS = """* a sky130-shaped mismatch library
.lib tt_mm
.param mc_mm_switch=1
.subckt fakefet d s
.param mm={mc_mm_switch*agauss(0,1,1)}
R1 d s {1k*(1+0.1*mm)}
.ends fakefet
.endl tt_mm
"""


def _lib_request(tmp_path, monkeypatch, instances, *, relative_lib: bool) -> str:
    pdk = tmp_path / "pdk"
    _write(pdk, "sky130A/libs.tech/ngspice/fake.lib.spice", FAKE_MODELS)
    monkeypatch.setenv("PDK_ROOT", str(pdk))
    design = tmp_path / "design"
    _write(design, "body.cir", "I1 0 d1 1m\nXM1 d1 0 fakefet\n.include sub/frag.cir\n")
    library = _write(design, "sub/params.lib", PARAMS_LIB)
    lib_target = library.name if relative_lib else f'"{library}"'
    _write(
        design,
        "sub/frag.cir",
        f"I2 0 d2 1m\nR2 d2 0 {{rload}}\n.lib {lib_target} loads\n",
    )
    mc = {"n": 3, "seed": 11, "vary": "mismatch"}
    if instances is not None:
        mc["instances"] = instances
    request = {
        "netlist": "body.cir",
        "models": {"pdk": "sky130A", "lib": "libs.tech/ngspice/fake.lib.spice"},
        "corners": {"process": ["tt_mm"]},
        "monte_carlo": mc,
        "analysis": {"kind": "tran", "args": "1n 10n"},
        "measurements": [
            {"name": f"vd{k}", "spice": f".meas tran vd{k} FIND v(d{k}) AT=5n"}
            for k in (1, 2)
        ],
    }
    return str(_write(design, "request.json", json.dumps(request)))


def _values(report) -> list[dict[str, float]]:
    return [
        {m["name"]: m["value"] for m in corner["measurements"]}
        for corner in report["corners"]
    ]


@needs_ngspice
def test_a_fragment_relative_lib_runs_under_a_selection(tmp_path, monkeypatch):
    """The reviewed reproduction: a fragment ``.lib``s a parameter library
    beside it and the selection names an instance of the body. Before the
    pin every sample failed with ``Could not find library file params.lib``;
    now each sample matches an ungated reference using an absolute library
    path. Both circuits randomise only XM1."""
    selected = sim.run_sim(
        _lib_request(
            tmp_path / "selected", monkeypatch, {"include": ["xm1"]}, relative_lib=True
        )
    )
    reference = sim.run_sim(
        _lib_request(tmp_path / "reference", monkeypatch, None, relative_lib=False)
    )

    assert selected["status"] == "pass", [
        c.get("diagnostics") for c in selected["corners"]
    ]
    assert reference["status"] == "pass", [
        c.get("diagnostics") for c in reference["corners"]
    ]
    assert [v["vd2"] for v in _values(selected)] == [0.25, 0.25, 0.25]
    assert _values(selected) == _values(reference)
    gating = selected["environment"]["monte_carlo"]["instance_mismatch"]
    assert [(r["instance"], r["randomised"]) for r in gating["instances"]] == [
        ("XM1", True)
    ]


# -- `models.pdk_root` reaches the gate (the `roots=` wiring in sim.py) ------- #


def test_a_forwarded_pdk_root_library_is_never_spliced(tmp_path):
    """An include under ``models.pdk_root`` is the executing host's to
    resolve: its ``X`` cards are not instances of the circuit, so they get no
    row and cannot be selected. Pins ``sim._prepare_sim_request`` handing the
    request's roots to the gate."""
    root = tmp_path / "forwarded"
    _write(root, "cells.spice", "XM9 a 0 fakefet\n")
    _write(tmp_path, "body.spice", f'XM1 a 0 fakefet\n.include "{root}/cells.spice"\n')
    request = {
        "netlist": "body.spice",
        "models": {"pdk": "sky130A", "pdk_root": str(root)},
        "monte_carlo": {"n": 2, "seed": 1, "vary": "mismatch"},
        "analysis": {"kind": "tran", "args": "1n 1u"},
    }

    def run(instances):
        request["monte_carlo"]["instances"] = instances
        path = _write(tmp_path, "request.json", json.dumps(request))
        return sim.run_sim(str(path), backend="remote", dry_run=True)

    rows = run({"include": ["xm1"]})["monte_carlo"]["instance_mismatch"]["instances"]
    assert [(r["instance"], r["randomised"]) for r in rows] == [("XM1", True)]
    with pytest.raises(sim.SimError, match="matches no top-level X instance"):
        run({"include": ["xm9"]})
