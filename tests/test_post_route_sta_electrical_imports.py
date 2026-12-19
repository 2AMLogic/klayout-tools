"""The electrical module owns both ends of the ``klt sta`` marker protocol
(issue #8709): the ``report_check_types`` Tcl emitter and the per-corner
``electrical_checks`` report builder live beside the markers and parsers they
share, and ``post_route_sta``'s spellings are those same objects."""

import pytest

from klayout_tools import post_route_sta, post_route_sta_electrical


def test_sta_session_calls_the_electrical_modules_emitter_and_report_builder():
    assert (
        post_route_sta._electrical_check_lines
        is post_route_sta_electrical._electrical_check_lines
    )
    assert (
        post_route_sta._electrical_checks_block
        is post_route_sta_electrical._electrical_checks_block
    )


@pytest.mark.parametrize(
    "name",
    [
        "_ELECTRICAL_UNSUPPORTED",
        "_MAX_CAP_BEGIN",
        "_MAX_CAP_END",
        "_MAX_SLEW_BEGIN",
        "_MAX_SLEW_END",
        "_parse_electrical_check",
    ],
)
def test_sta_module_keeps_the_electrical_compatibility_spellings(name):
    """The issue #3005 spellings that tests and callers reach through
    ``post_route_sta`` stay bound to the electrical module's objects."""
    assert getattr(post_route_sta, name) is getattr(post_route_sta_electrical, name)
