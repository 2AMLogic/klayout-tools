"""The envelope lint reads a report's single-path fields as whole paths
(issue #10968).

``../results (rev A)/plots/out.svg`` is relative, but the ``/plots/out.svg``
inside it looks rooted to a scan that knows nothing about the field. A field
the report defines as one path is judged by where its value *starts*; every
other string is scanned as before.
"""

from __future__ import annotations

from typing import Any

import pytest

from klayout_tools import env_provenance as ep

_RELATIVE = "../../results (rev A)/plots/tt_novdd_27C__v_out.svg"


def _report(value: str) -> dict[str, Any]:
    """``value`` in every single-path field of a ``klt sim`` envelope."""
    return {
        "netlist": value,
        "models_lib": value,
        "outdir": {"path": value, "scope": "repo"},
        "staged_files": [{"source_path": value}],
        "staged_includes": [{"source_path": value}],
        "plots": [{"path": value}],
        "measurements": [{"plot": value}],
        "requests": [{"report": value, "expected_report": value}],
        "corners": [
            {
                "artifacts": {"deck": value, "plots": [{"path": value}]},
                "passes": [{"raw": value}],
            }
        ],
    }


_FIELDS = [
    "netlist",
    "models_lib",
    "outdir.path",
    "staged_files.0.source_path",
    "staged_includes.0.source_path",
    "plots.0.path",
    "measurements.0.plot",
    "requests.0.report",
    "requests.0.expected_report",
    "corners.0.artifacts.deck",
    "corners.0.artifacts.plots.0.path",
    "corners.0.passes.0.raw",
]


@pytest.mark.parametrize(
    "value",
    [_RELATIVE, "results [v2]/plots/out.svg", "a & b, (c)/plots/out.svg"],
)
def test_a_relative_path_field_is_not_read_as_rooted_part_way(value):
    assert ep.find_absolute_path_fields(_report(value)) == []


@pytest.mark.parametrize(
    "value",
    [
        "/srv/run (rev A)/plots/out.svg",
        " /srv/run/plots/out.svg",
        "C:\\runs (a)\\out.svg",
        "D:/runs/out.svg",
    ],
)
def test_an_absolute_path_field_is_still_reported(value):
    findings = ep.find_absolute_path_fields(_report(value))

    assert {finding["field"] for finding in findings} == set(_FIELDS)


@pytest.mark.parametrize(
    "payload, field",
    [
        ({"warnings": ["see (the)/srv/run/out.svg"]}, "warnings.0"),
        ({"netlist": "* deck\n.include (x)/srv/models/a.lib"}, "netlist"),
        ({"output": {"path": "a (b)/srv/out", "scope": "external"}}, "output.path"),
        ({"sources": [{"path": "a (b)/srv/out"}]}, "sources.0.path"),
    ],
)
def test_text_outside_a_single_path_field_is_still_scanned(payload, field):
    assert [f["field"] for f in ep.find_absolute_path_fields(payload)] == [field]
