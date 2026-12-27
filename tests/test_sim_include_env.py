"""ngspice's own variable expansion in an include target (issue #10288)."""

import pytest

from klayout_tools.sim_include_env import engine_env, expand_leading_variable

ENV = {"MODELS": "/m", "SUB": "models", "FILE.cir": "/f.cir"}


@pytest.mark.parametrize(
    ("target", "read"),
    [
        ("$MODELS/p.cir", "/m/p.cir"),
        ("$SUB/p.cir", "models/p.cir"),
        ("$FILE.cir", "/f.cir"),  # the name runs to the first slash
        ("$MODELS/$SUB/p.cir", "/m/$SUB/p.cir"),
        ("my/$SUB/p.cir", "my/$SUB/p.cir"),
        ("${MODELS}/p.cir", "${MODELS}/p.cir"),
        ("$UNSET/p.cir", "$UNSET/p.cir"),
        ("p.cir", "p.cir"),
    ],
)
def test_only_a_leading_variable_is_expanded(target, read):
    assert expand_leading_variable(target, ENV) == read


def test_the_engine_sees_the_requests_pdk_root(monkeypatch):
    monkeypatch.setenv("PDK_ROOT", "/ambient")
    assert engine_env(None)["PDK_ROOT"] == "/ambient"
    assert engine_env("/request")["PDK_ROOT"] == "/request"
