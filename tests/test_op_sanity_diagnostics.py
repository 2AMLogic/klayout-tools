"""The op-sanity finding checks live in the ``op_sanity_diagnostics`` leaf
(issue #8238): importable without ``op_sanity``, and reached from
``op_sanity`` as the very same objects -- so the existing test accesses
(``op_sanity._triode_margin_v`` and friends) need no compatibility shims."""

import subprocess
import sys

#: Every check helper ``op_sanity`` calls on its own path, which is also
#: how the tests reach them; each must be the diagnostics module's object.
MOVED_CHECKS = (
    "_MEAS_NODE_RE",
    "_classify_region",
    "_declared_nodes",
    "_hygiene_findings",
    "_operating_point_findings",
    "_triode_margin_v",
    "_wiring_findings",
)


def test_diagnostics_leaf_imports_without_op_sanity():
    script = (
        "import sys, klayout_tools.op_sanity_diagnostics\n"
        "assert 'klayout_tools.op_sanity' not in sys.modules"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr


def test_op_sanity_reaches_the_moved_checks_as_the_same_objects():
    from klayout_tools import op_sanity, op_sanity_diagnostics

    for name in MOVED_CHECKS:
        assert getattr(op_sanity, name) is getattr(op_sanity_diagnostics, name), name
