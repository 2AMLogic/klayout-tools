"""A staged model closure resolves each dependency in the corner whose deck
reads it (issue #10324). The real-engine measurements are in
`test_sim_include_review_regressions.py`; these pin the staged text, the
selection a corner contributes and the named refusal.
"""

from pathlib import Path

import pytest

from klayout_tools import sim
from klayout_tools import sim_staging as st
from klayout_tools.sim_batch_contract import BATCH_NETLIST_FILENAME
from klayout_tools.sim_batch_netlist import BatchNetlist
from klayout_tools.sim_staging_models import model_selections

LOAD = "Vd d 0 1\nXR1 d 0 load\n.subckt load a b\nR1 a b {RVAL}\n.ends\n"


def _write(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _tree(tmp_path, *, ss_includes=False, shared=False):
    """The issue's fixture: ``top.lib`` selects ``x/other.lib`` for ``ss``
    and ``y/active.lib`` for ``tt``; an ``inner.cir`` (1k in ``x/``, 2k in
    ``y/``) is named by ``active.lib`` and, with ``ss_includes``, by
    ``other.lib`` too. With ``shared``, both sections also select ``common``
    of ``shared.lib``, which names ``inner.cir`` once for both."""
    _write(tmp_path, "body.cir", LOAD)
    top = ".lib ss\n.lib x/other.lib ss\n"
    top += ".lib shared.lib common\n" if shared else ""
    top += ".endl ss\n.lib tt\n.lib y/active.lib tt\n"
    top += ".lib shared.lib common\n" if shared else ""
    _write(tmp_path, "models/top.lib", top + ".endl tt\n")
    _write(
        tmp_path,
        "models/x/other.lib",
        ".lib ss\n"
        + (".include inner.cir\n" if ss_includes else "* ss\n")
        + ".endl ss\n",
    )
    _write(tmp_path, "models/y/active.lib", ".lib tt\n.include inner.cir\n.endl tt\n")
    if shared:
        _write(
            tmp_path,
            "models/shared.lib",
            ".lib common\n.include inner.cir\n.endl common\n",
        )
    _write(tmp_path, "models/x/inner.cir", ".param RVAL=1k\n")
    _write(tmp_path, "models/y/inner.cir", ".param RVAL=2k\n")


def _request(process):
    return {
        "models": {"lib": "models/top.lib"},
        "corners": {"process": list(process)},
        "options": {"stage_model_inputs": True},
    }


def _stage(tmp_path, request, **overrides):
    fields = dict(
        request_dir=str(tmp_path),
        netlist_staged_name=BATCH_NETLIST_FILENAME,
        backend="batch",
    )
    fields.update(overrides)
    return st.stage_sim_job(request, str(tmp_path / "body.cir"), **fields)


def _texts(job):
    """Every staged model file's text, by staged name."""
    return {
        item.staged_name: item.content
        if item.content is not None
        else Path(item.local_path).read_text()
        for item in job.model_files
    }


def test_unused_sections_still_ship_without_moving_the_selection(tmp_path):
    """Only ``tt`` is selected. The ``ss`` section's library still ships,
    but reading it first no longer puts ``x/`` ahead of ``y/``."""
    _tree(tmp_path)

    texts = _texts(_stage(tmp_path, _request(["tt"])))

    assert set(texts) == {"top.lib", "other.lib", "active.lib", "inner.cir"}
    assert texts["top.lib"] == (
        '.lib ss\n.lib "other.lib" ss\n.endl ss\n'
        '.lib tt\n.lib "active.lib" tt\n.endl tt\n'
    )
    assert texts["active.lib"] == '.lib tt\n.include "inner.cir"\n.endl tt\n'
    assert texts["inner.cir"] == ".param RVAL=2k\n"


def test_separate_corners_each_read_their_own_inner(tmp_path):
    """Two corners name ``inner.cir`` from different files: each rewritten
    to the copy its own corner reads, the second under a collision-safe name."""
    _tree(tmp_path, ss_includes=True)

    texts = _texts(_stage(tmp_path, _request(["tt", "ss"])))

    assert texts["active.lib"] == '.lib tt\n.include "inner.cir"\n.endl tt\n'
    assert texts["other.lib"] == '.lib ss\n.include "inc1_inner.cir"\n.endl ss\n'
    assert texts["inner.cir"] == ".param RVAL=2k\n"
    assert texts["inc1_inner.cir"] == ".param RVAL=1k\n"


def test_a_dependency_two_corners_read_the_same_way_is_staged_once(tmp_path):
    """A corner and a bundle both select ``tt``. The bundle reads its ``ss``
    section after ``tt``, as the engine does, so it finds the ``inner.cir``
    ``tt`` already put on the search list; the one both corners read is
    rewritten once, and the ``x/`` copy never ships."""
    _tree(tmp_path, ss_includes=True)

    texts = _texts(
        _stage(tmp_path, _request(["tt", {"name": "tt_ss", "sections": ["tt", "ss"]}]))
    )

    assert texts["active.lib"] == '.lib tt\n.include "inner.cir"\n.endl tt\n'
    assert texts["other.lib"] == '.lib ss\n.include "inner.cir"\n.endl ss\n'
    assert texts["inner.cir"] == ".param RVAL=2k\n"
    assert "inc1_inner.cir" not in texts


def test_model_include_cycle_terminates(tmp_path):
    """Two model files that include each other inside a section are each
    staged once."""
    _write(tmp_path, "body.cir", LOAD)
    _write(tmp_path, "models/top.lib", ".lib tt\n.include a.inc\n.endl tt\n")
    _write(tmp_path, "models/a.inc", ".include b.inc\n.param a=1\n")
    _write(tmp_path, "models/b.inc", ".include a.inc\n.param b=2\n")

    texts = _texts(_stage(tmp_path, _request(["tt"])))

    assert texts["a.inc"] == '.include "b.inc"\n.param a=1\n'
    assert texts["b.inc"] == '.include "a.inc"\n.param b=2\n'


def test_captured_netlist_stages_the_same_model_closure(tmp_path):
    """A captured batch netlist and a freshly staged one ship the same
    rewritten references under the same names."""
    _tree(tmp_path, ss_includes=True)
    request = _request(["tt", "ss"])
    fresh = _stage(tmp_path, request)
    snapshot = BatchNetlist.capture(request, str(tmp_path / "body.cir"))
    captured = _stage(tmp_path, request, captured_netlist=snapshot.require_staged())

    def shape(job):
        return [
            (item.staged_name, item.content, item.local_path)
            for item in job.model_files
        ]

    assert shape(captured) == shape(fresh)
    assert [asset.to_json() for asset in captured.model_assets] == [
        asset.to_json() for asset in fresh.model_assets
    ]


def test_model_selections_follow_each_corner_deck():
    models = {"lib": "models/top.lib", "param_file": "models/params.spice"}
    bundle = {
        "name": "both",
        "sections": ["ss", {"lib": "fam/mos.lib", "section": "tt"}],
    }

    assert model_selections(
        {"models": models, "corners": {"process": ["tt", bundle, "tt"]}}
    ) == [
        [("models/params.spice", None), ("models/top.lib", "tt")],
        [
            ("models/params.spice", None),
            ("models/top.lib", "ss"),
            ("fam/mos.lib", "tt"),
        ],
    ]
    # A fleet shard's wire form names the same cards; no process axis selects nothing.
    wire = {
        "models": {"lib": "top.lib"},
        "_explicit_points": [
            {"process_sections": ["SS"], "process_section_libs": [None]},
            {"process": "tt"},
        ],
    }
    assert model_selections(wire) == [[("top.lib", "ss")], [("top.lib", "tt")]]
    assert model_selections({"models": models}) == []
    assert model_selections(
        {"models": {"lib": "top.lib"}, "corners": {"units": [{}, {"process": "tt"}]}}
    ) == [[("top.lib", "tt")]]


def test_dependency_two_corners_resolve_differently_is_refused_by_name(tmp_path):
    """Both corners select ``common`` of ``shared.lib``, whose one
    ``.include inner.cir`` names another file in each: one staged copy
    cannot stand for both, so the submit is refused before anything ships."""
    _tree(tmp_path, shared=True)

    with pytest.raises(sim.SimError) as excinfo:
        _stage(tmp_path, _request(["tt", "ss"]))

    message = str(excinfo.value)
    assert message.startswith(
        f"backend 'batch': models.lib: `.include` 'inner.cir' in "
        f"'{tmp_path / 'models/shared.lib'}' line 2 resolves to "
        f"'{tmp_path / 'models/x/inner.cir'}' when section 'ss' of library "
        f"'{tmp_path / 'models/top.lib'}' is selected, but an earlier "
        f"selection staged it as '{tmp_path / 'models/y/inner.cir'}'"
    )
    assert "one staged copy of the file cannot read both" in message


_COMMON = ".lib common\nRs d 0 1k\n.endl common\n"
_ABOVE = ".include inner.cir\n" + _COMMON
_INSIDE = ".lib common\n.include inner.cir\n.endl common\n"


def _shared_include(tmp_path, shared, y_inner, x_inner):
    """``tt`` finds ``y/inner.cir`` and ``ss`` finds ``x/inner.cir`` at the
    one include in ``shared``."""
    _tree(tmp_path, shared=True)
    _write(tmp_path, "models/y/active.lib", ".lib tt\n* tt\n.endl tt\n")
    _write(tmp_path, "models/shared.lib", shared)
    _write(tmp_path, "models/y/inner.cir", y_inner)
    _write(tmp_path, "models/x/inner.cir", x_inner)


@pytest.mark.parametrize(
    "shared, y_inner, x_inner",
    [
        (_ABOVE, "Ri d 0 5k\n", "Ri d 0 7k\n"),
        (_ABOVE, _COMMON, _COMMON),
        (_INSIDE, "* same\n", "* same\n"),
        (_ABOVE, ".lib other\n* y\n.endl\n", ".lib other\n* x\n.endl\n"),
        (_COMMON + ".include inner.cir\n", "Ri d 0 5k\n", _COMMON),
        (".include first.inc\n.include inner.cir\n", "Ri d 0 5k\n", _COMMON),
    ],
    ids=[
        "no-definition",
        "same-definition",
        "same-text",
        "other-definition",
        "defined-above",
        "defined-by-earlier-include",
    ],
)
def test_corners_share_the_first_copy_when_the_choice_is_immaterial(
    tmp_path, shared, y_inner, x_inner
):
    _shared_include(tmp_path, shared, y_inner, x_inner)
    _write(tmp_path, "models/first.inc", _COMMON)

    texts = _texts(_stage(tmp_path, _request(["tt", "ss"])))

    assert '.include "inner.cir"\n' in texts["shared.lib"]
    assert texts["inner.cir"] == y_inner


@pytest.mark.parametrize(
    "shared, y_inner, x_inner",
    [
        (_ABOVE, "Ri d 0 5k\n", _COMMON),
        (_ABOVE, _COMMON, "Ri d 0 5k\n"),
        (_ABOVE, "* y\n", ".include deep.cir\n"),
        (".lib unused\n.include inner.cir\n.endl\n" + _COMMON, "* y\n", _COMMON),
        (_INSIDE, "* y\n", "* x\n"),
        # One text, but each names the file beside it.
        (_INSIDE, ".include near.cir\n", ".include near.cir\n"),
        (".include open.inc\n.include inner.cir\n.endl\n", "* y\n", "* x\n"),
    ],
    ids=[
        "second-defines",
        "first-defines",
        "nested-definition",
        "unused-section-definition",
        "different-text",
        "same-text-with-includes",
        "section-opened-by-include",
    ],
)
def test_corners_that_need_different_copies_are_refused(
    tmp_path, shared, y_inner, x_inner
):
    _shared_include(tmp_path, shared, y_inner, x_inner)
    _write(tmp_path, "models/x/deep.cir", _COMMON)
    _write(tmp_path, "models/open.inc", ".lib common\n")
    _write(tmp_path, "models/x/near.cir", "* x\n")
    _write(tmp_path, "models/y/near.cir", "* y\n")

    with pytest.raises(sim.SimError, match="one staged copy of the file cannot"):
        _stage(tmp_path, _request(["tt", "ss"]))
