"""Issue #8935: one optional input-path renderer for every ``klt report``
section that names an input.

``render_optional_path_field`` (``env_provenance_render.py``) decides which
values of an optional ``{path, scope}`` field are worth naming at all and
leaves the rendering to ``render_path_field``, whose own output is pinned by
``test_render_path_field.py``. ``report.py`` and ``report_measurements.py``
each used to carry a private copy of that decision; both copies agreed on the
nine inputs in ``_CASES``, so these are the contract the shared renderer
keeps.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import env_provenance, report_measurements
from klayout_tools import env_provenance_render as render
from klayout_tools import report as report_module
from klayout_tools.report import build_report

_CASES = [
    pytest.param({"path": "design.gds", "scope": "repo"}, "design.gds", id="repo"),
    pytest.param({"path": None, "scope": "external"}, "<outside repo>", id="external"),
    pytest.param(
        {"path": "design.gds", "scope": "unknown"}, "<unresolved>", id="unknown-scope"
    ),
    pytest.param({}, "<unresolved>", id="empty-mapping"),
    pytest.param("design.gds", "design.gds", id="legacy-string"),
    pytest.param("", None, id="empty-string"),
    pytest.param(None, None, id="null"),
    pytest.param(7, None, id="integer"),
    pytest.param(["design.gds"], None, id="list"),
]

_ABSENT = object()

_FIELDS = {
    "drc": ("file",),
    "lvs": ("layout", "reference"),
    "measurements": ("netlist",),
}
_TITLES = {"drc": "DRC Report", "lvs": "LVS Report", "measurements": "Measurements"}
_INFO_LABELS = {"drc": "File", "lvs": None, "measurements": "Netlist"}


def _envelope(kind, value):
    """The smallest envelope classifying as ``kind``, its input-path
    field(s) carrying ``value`` -- or, for ``_ABSENT``, without the field.
    """
    base = {
        "drc": {"schema_version": 1, "status": "clean", "violations": []},
        "lvs": {"schema_version": 1, "status": "match", "mismatches": []},
        "measurements": {
            "schema_version": 3,
            "status": "pass",
            "corner_count": 0,
            "measurements": [],
        },
    }[kind]
    if value is _ABSENT:
        return base
    return {**base, **dict.fromkeys(_FIELDS[kind], value)}


@pytest.mark.parametrize(("value", "named"), _CASES)
def test_render_optional_path_field_names_only_what_is_worth_naming(value, named):
    assert render.render_optional_path_field(value) == named


def test_render_optional_path_field_renders_what_a_producer_emits(tmp_path):
    """Every ``repo_relative_path`` outcome, not only hand-built mappings."""
    root = tmp_path / "canary"
    (root / ".git").mkdir(parents=True)
    (root / "drc").mkdir()

    def emitted(path):
        return env_provenance.repo_relative_path(path, repo_root=str(root))

    assert render.render_optional_path_field(emitted(root / "drc" / "design.gds")) == (
        "drc/design.gds"
    )
    assert (
        render.render_optional_path_field(emitted(tmp_path / "elsewhere" / "ref.spice"))
        == "<outside repo>"
    )
    assert render.render_optional_path_field(emitted(None)) == "<unresolved>"


@pytest.mark.parametrize("kind", sorted(_FIELDS))
@pytest.mark.parametrize(
    ("value", "named"), _CASES + [pytest.param(_ABSENT, None, id="missing-field")]
)
def test_sections_name_an_input_only_when_it_is_worth_naming(
    tmp_path, kind, value, named
):
    path = tmp_path / f"{kind}.json"
    path.write_text(json.dumps(_envelope(kind, value)))

    report = build_report([str(path)])

    title = _TITLES[kind]
    if named is not None:
        title += f": {named} vs {named}" if kind == "lvs" else f": {named}"
    assert report["sections"][0]["title"] == title
    label = _INFO_LABELS[kind]
    if label is not None:
        named_by = [] if named is None else [f"{label}: {named}"]
        assert [
            line for line in report["text"].splitlines() if line.startswith(f"{label}:")
        ] == named_by


def test_every_section_goes_through_the_one_shared_renderer():
    """Neither report module keeps a private copy of the decision."""
    assert report_module.render_optional_path_field is render.render_optional_path_field
    assert (
        report_measurements.render_optional_path_field
        is render.render_optional_path_field
    )
