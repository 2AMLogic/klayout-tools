"""Corners that find different files at one model include, measured on the
real engine: they share a staged copy only when it gives each corner its own
circuit (issue #10324). `test_sim_staging_models.py` pins the staged text.
"""

import pytest

from helpers.sim_include_search_fixtures import (
    _currents,
    _deck,
    _model_job,
    _op_current,
    _staged_deck,
    _write,
)
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim


def _load_tree(tmp_path, shared, inner):
    """``tt`` reads ``y/a.lib`` (2k) and ``ss`` reads ``x/a.lib`` (1k); both
    then select ``common`` of ``shared.lib``. ``inner`` holds the ``y/`` and
    ``x/`` texts of the ``inner.cir`` that ``shared.lib`` includes."""
    body = _write(tmp_path, "body.cir", "Vd d 0 1\nR0 d 0 1meg\n")
    _write(
        tmp_path,
        "models/top.lib",
        ".lib tt\n.lib y/a.lib tt\n.lib shared.lib common\n.endl tt\n"
        ".lib ss\n.lib x/a.lib ss\n.lib shared.lib common\n.endl ss\n",
    )
    _write(tmp_path, "models/y/a.lib", ".lib tt\nRa d 0 2k\n.endl tt\n")
    _write(tmp_path, "models/x/a.lib", ".lib ss\nRa d 0 1k\n.endl ss\n")
    _write(tmp_path, "models/shared.lib", shared)
    for directory, text in zip(("y", "x"), inner, strict=True):
        _write(tmp_path, f"models/{directory}/inner.cir", text)
    return body


_COMMON = ".lib common\nRs d 0 1k\n.endl common\n"
_OTHER_COMMON = ".lib common\nRs d 0 4k\n.endl common\n"
_ABOVE = "* include above the sections\n.include inner.cir\n" + _COMMON
_BELOW = "* include below the sections\n" + _COMMON + ".include inner.cir\n"
_INSIDE = ".lib common\n.include inner.cir\nRs d 0 1k\n.endl common\n"


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize("process", [["tt", "ss"], ["ss", "tt"]])
@pytest.mark.parametrize(
    "shared, inner",
    [
        (_ABOVE, ("Ri d 0 5k\n", "Ri d 0 7k\n")),
        (_ABOVE, ("* same\n", "* same\n")),
        (_INSIDE, ("* same\n", "* same\n")),
        (_BELOW, ("Ri d 0 5k\n", _OTHER_COMMON)),
    ],
    ids=["above-different", "above-identical", "inside-identical", "defined-above"],
)
def test_corners_share_a_copy_that_cannot_change_either_circuit(
    tmp_path, captured, process, shared, inner
):
    body = _load_tree(tmp_path, shared, inner)
    expected = [{"tt": -1.501e-3, "ss": -2.001e-3}[corner] for corner in process]
    raw = [
        _deck(tmp_path, f"raw{n}.cir", [corner], "models/top.lib")
        for n, corner in enumerate(process)
    ]
    assert _currents(tmp_path, raw, "raw") == pytest.approx(expected)
    root, job = _model_job(body, tmp_path / "job", captured=captured, process=process)
    staged = [
        _staged_deck(root, job, [corner], f"corner{n}.cir")
        for n, corner in enumerate(process)
    ]
    assert _currents(tmp_path, staged, "staged") == pytest.approx(expected)


def _one_sided_definition_tree(tmp_path):
    """Only ``x/inner.cir`` defines ``common`` ahead of the library's own, so
    a copy that suits ``ss`` would replace the section ``tt`` selects."""
    return _load_tree(tmp_path, _ABOVE, ("Ri d 0 5k\n", _OTHER_COMMON))


def _unused_section_definition_tree(tmp_path):
    """The same definition, reached from inside another section."""
    shared = ".lib unused\n.include inner.cir\n.endl unused\n" + _COMMON
    return _load_tree(tmp_path, shared, ("Ri d 0 5k\n", _OTHER_COMMON))


def _nested_definition_tree(tmp_path):
    """The same definition, one include further down."""
    _write(tmp_path, "models/x/deep.cir", _OTHER_COMMON)
    return _load_tree(tmp_path, _ABOVE, ("Ri d 0 5k\n", ".include deep.cir\n"))


def _section_opened_by_include_tree(tmp_path):
    """``open.inc`` starts ``common``, which runs on through ``inner.cir``."""
    _write(tmp_path, "models/open.inc", ".lib common\n")
    shared = ".include open.inc\n.include inner.cir\n.endl common\n"
    return _load_tree(tmp_path, shared, ("Rs d 0 1k\n", "Rs d 0 4k\n"))


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize(
    "tree",
    [
        _one_sided_definition_tree,
        _unused_section_definition_tree,
        _nested_definition_tree,
        _section_opened_by_include_tree,
    ],
)
def test_a_copy_that_would_change_a_circuit_is_refused(tmp_path, captured, tree):
    body = tree(tmp_path)
    raw = [
        _deck(tmp_path, f"raw_{corner}.cir", [corner], "models/top.lib")
        for corner in ("tt", "ss")
    ]
    assert _currents(tmp_path, raw, "raw") == pytest.approx([-1.501e-3, -1.251e-3])
    with pytest.raises(sim.SimError) as excinfo:
        _model_job(body, tmp_path / "job", captured=captured, process=("tt", "ss"))
    message = str(excinfo.value)
    assert "one staged copy of the file cannot read both" in message
    assert f"'{tmp_path / 'models/shared.lib'}' line 2 resolves to " in message
    assert f"'{tmp_path / 'models/x/inner.cir'}' when section 'ss'" in message
    assert f"staged it as '{tmp_path / 'models/y/inner.cir'}'" in message


def _assert_model_current(tmp_path, captured, expected):
    body = _write(tmp_path, "body.cir", "Vd d 0 1\nR0 d 0 1meg\n")
    raw = _deck(tmp_path, "raw.cir", ["tt"], "models/top.lib")
    assert _currents(tmp_path, [raw], "raw") == pytest.approx([expected])
    root, job = _model_job(body, tmp_path / "job", captured=captured)
    staged = _staged_deck(root, job, ["tt"])
    assert _currents(tmp_path, [staged], "staged") == pytest.approx([expected])


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize(
    "alias, expected",
    [
        ("bb", -1.001e-3),
        ("b b", -0.501e-3),
        ("b,b", -0.501e-3),
        ("b;b", -0.501e-3),
        ("b&b", -0.501e-3),
        ("b'b", -0.501e-3),
        ("b[b,c]", -1.001e-3),
    ],
)
def test_repeated_include_directory_search(tmp_path, captured, alias, expected):
    _write(
        tmp_path,
        "models/top.lib",
        f'.lib tt\n.include a/k.cir\n.include "{alias}/k.cir"\n'
        ".include c/b.cir\n.include p.cir\n.endl tt\n",
    )
    _write(tmp_path, "models/a/k.cir", "* shared include\n")
    _write(tmp_path, f"models/{alias}/p.cir", "R1 d 0 1k\n")
    (tmp_path / "models" / alias / "k.cir").symlink_to("../a/k.cir")
    _write(tmp_path, "models/c/b.cir", "* later include\n")
    _write(tmp_path, "models/c/p.cir", "R1 d 0 2k\n")
    _assert_model_current(tmp_path, captured, expected)


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize("right_directory", ["c", "real/sub"])
def test_repeated_include_in_symlinked_library(tmp_path, captured, right_directory):
    _write(
        tmp_path,
        "models/top.lib",
        ".lib tt\n.include a/k.cir\n.lib l/m.lib tt\n.endl tt\n",
    )
    later = ".include c/b.cir\n" if right_directory == "c" else ""
    _write(
        tmp_path,
        "models/real/m.lib",
        f".lib tt\n.include sub/k.cir\n{later}.include p.cir\n.endl tt\n",
    )
    _write(tmp_path, "models/a/k.cir", "* shared include\n")
    _write(tmp_path, "models/c/b.cir", "* later include\n")
    _write(tmp_path, f"models/{right_directory}/p.cir", "R1 d 0 1k\n")
    _write(tmp_path, "models/l/sub/p.cir", "R1 d 0 2k\n")
    (tmp_path / "models/l/m.lib").symlink_to("../real/m.lib")
    for directory in ("l/sub", "real/sub"):
        sub = tmp_path / "models" / directory
        sub.mkdir(exist_ok=True)
        (sub / "k.cir").symlink_to("../../a/k.cir")
    _assert_model_current(tmp_path, captured, -1.001e-3)


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("has_prefix_copy", [False, True])
def test_relative_include_after_return_from_split_alias(tmp_path, has_prefix_copy):
    # The prefix word is searched first. When it has no copy, the most recent
    # include's full directory is still a fallback, even through a symlink.
    _write(
        tmp_path,
        "models/top.lib",
        '.lib tt\n.include a/k.cir\n.include "b b/k.cir"\n.include p.cir\n.endl tt\n',
    )
    _write(tmp_path, "models/a/k.cir", "* shared\n")
    _write(tmp_path, "models/b b/p.cir", "R1 d 0 1k\n")
    (tmp_path / "models/b b/k.cir").symlink_to("../a/k.cir")
    if has_prefix_copy:
        _write(tmp_path, "models/b/p.cir", "R1 d 0 4k\n")
    _assert_model_current(tmp_path, False, -0.251e-3 if has_prefix_copy else -1.001e-3)


def test_unrepresentable_directory_names_the_model_card(tmp_path):
    body = _write(tmp_path, "body.cir", "Vd d 0 1\n")
    _write(
        tmp_path,
        "models/top.lib",
        '.lib tt\n.include "a {b}/k.cir"\n.include p.cir\n.endl tt\n',
    )
    _write(tmp_path, "models/a {b}/k.cir", "* alias\n")
    _write(tmp_path, "models/a {b}/p.cir", "R1 d 0 1k\n")
    with pytest.raises(sim.SimError) as excinfo:
        _model_job(body, tmp_path / "job", captured=False)
    assert "models.lib: `.include` 'p.cir'" in str(excinfo.value)
    assert f"'{tmp_path / 'models/top.lib'}' line 3" in str(excinfo.value)
    assert f"directory '{tmp_path / 'models/a {b}'}'" in str(excinfo.value)


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
def test_first_model_include_can_search_the_completed_netlist_directory(
    tmp_path, captured
):
    body = _write(tmp_path, "b b/body.cir", "Vd d 0 1\nR0 d 0 1meg\n")
    _write(tmp_path, "b b/p.cir", "R1 d 0 1k\n")
    library = _write(tmp_path, "models/top.lib", ".lib tt\n.include p.cir\n.endl tt\n")
    param = _write(tmp_path, "p f/param.cir", "* parameter file before the netlist\n")
    _write(tmp_path, "p f/p.cir", "R1 d 0 2k\n")
    # The directory of body.cir is split on the search path. The bare name
    # is found through the include that returned immediately before expansion.
    raw = _write(
        body.parent,
        "raw.cir",
        f'.include "{param}"\n.lib "{library}" tt\n.include "{body}"\n',
    )
    assert _op_current(f'"{raw}"', tmp_path / "raw-run", 1) == pytest.approx(-1.001e-3)
    root, job = _model_job(
        body,
        tmp_path / "job",
        captured=captured,
        models={"lib": str(library), "param_file": str(param)},
    )
    staged = _staged_deck(root, job, ["tt"])
    assert _currents(tmp_path, [staged], "staged") == pytest.approx([-1.001e-3])


@requires_ngspice(min_major=47)
@pytest.mark.parametrize("captured", [False, True])
def test_model_section_search_precedes_netlist_library_expansion(tmp_path, captured):
    body = _write(tmp_path, "body.cir", ".lib late/deck.lib tt\nVd d 0 1\n")
    _write(tmp_path, "late/deck.lib", ".lib tt\n* design library\n.endl tt\n")
    _write(tmp_path, "late/p.cir", "R1 d 0 2k\n")
    _write(tmp_path, "m m/top.lib", ".lib tt\n.include p.cir\n.endl tt\n")
    model_copy = _write(tmp_path, "m/p.cir", "R1 d 0 1k\n")
    raw = _deck(tmp_path, "raw.cir", ["tt"], '"m m/top.lib"')
    root, job = _model_job(
        body, tmp_path / "job", captured=captured, models={"lib": "m m/top.lib"}
    )
    assert str(model_copy) in {f.source_path for f in job.model_files}
    staged = _staged_deck(root, job, ["tt"])
    assert _currents(tmp_path, [raw, staged], "run") == pytest.approx([-1e-3, -1e-3])

    # With no selected model section, its closure is collected after the
    # netlist's libraries. This copy then comes before the model's split prefix.
    _, unused = _model_job(
        body,
        tmp_path / "unused",
        captured=captured,
        process=(),
        models={"lib": "m m/top.lib"},
    )
    assert str(tmp_path / "late/p.cir") in {f.source_path for f in unused.model_files}
