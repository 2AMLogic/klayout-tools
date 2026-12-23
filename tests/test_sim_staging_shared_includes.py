"""Corners that find different files at one model include, measured on the
real engine: they share a staged copy only when it gives each corner its own
circuit (issue #10324). `test_sim_staging_models.py` pins the staged text.
"""

import pytest

from helpers.sim_include_search_fixtures import (
    _currents,
    _deck,
    _model_job,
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
