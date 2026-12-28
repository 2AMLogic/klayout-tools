"""The STA runner exposes the I/O constraint protocol implemented by its leaf."""

import pytest

from klayout_tools import post_route_sta, post_route_sta_io_constraints


@pytest.mark.parametrize(
    "name",
    [
        "_PORT_CHECK_BEGIN",
        "_PORT_CHECK_END",
        "_PORT_CHECK_EXIT_CODE",
        "_boundary_lines",
        "_input_transition_lines",
        "_io_delay_lines",
        "_parse_port_check_errors",
        "_port_check_error_message",
        "_port_check_lines",
        "_port_io_delay_lines",
        "_request_io_delay_lines",
    ],
)
def test_runner_uses_io_constraint_leaf(name):
    assert getattr(post_route_sta, name) is getattr(post_route_sta_io_constraints, name)
