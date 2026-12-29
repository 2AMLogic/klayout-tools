"""One process, one ``cni`` and one caller: what IHP PCell loading leaves alone.

``cni`` and the caller's ``logging`` are process-global, so a refused install
must not change what an accepted one draws, and klt's output capture must not
change where the caller's records go (issue #11790).
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from helpers.ihp_pcell_fixtures import (
    PYTHON_DIR,
    clean_env,
    ihp_tree,
    listing_report,
)
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation

pytestmark = pytest.mark.usefixtures("pdk_isolation")


def _script(code, *args):
    """Run ``code`` as an embedded caller would; returns the completed process."""
    result = subprocess.run(
        [sys.executable, "-c", code, *map(str, args)],
        capture_output=True,
        text=True,
        env=clean_env(),
        cwd=args[0],
    )
    assert result.returncode == 0, result.stderr
    return result


def _shim_dir(root):
    return root / "ihp-sg13g2" / PYTHON_DIR / "pycell4klayout-api/source/python"


#: Draws from the accepted install after another install has been refused.
_DRAW_AFTER_REFUSAL = """\
import json
import sys

from klayout_tools import pdk_pcell

first, second, output = sys.argv[1:]
pdk_pcell.list_pdk_pcells("ihp-sg13g2", first)
path = sys.path.copy()
refused = pdk_pcell.list_pdk_pcells("ihp-sg13cmos5l", second)
added = [entry for entry in sys.path if entry not in path]
drawn = pdk_pcell.generate_pdk_pcell(
    {
        "pdk_pcell": "SG13_dev/Box",
        "pdk": {"variant": "ihp-sg13g2", "root": first},
        "options": {"output": output},
    }
)
print(json.dumps({"refused": refused, "added": added, "bbox_um": drawn["bbox_um"]}))
"""


def test_refused_install_does_not_change_the_accepted_shim(tmp_path):
    first, _package = ihp_tree(tmp_path, "ihp-sg13g2", "sg13g2", side=2.0, name="first")
    second, _package = ihp_tree(
        tmp_path, "ihp-sg13cmos5l", "sg13cmos5l", side=7.0, name="second"
    )

    result = _script(_DRAW_AFTER_REFUSAL, first, second, tmp_path / "box.gds")

    report = json.loads(result.stdout)
    assert report["refused"]["libraries"] == []
    assert str(_shim_dir(second)) not in report["added"]
    assert report["bbox_um"]["x1"] == 2.0


def test_selected_shim_takes_no_module_from_a_later_path(tmp_path):
    root, package = ihp_tree(tmp_path, "ihp-sg13cmos5l", "sg13cmos5l")
    other, _package = ihp_tree(tmp_path, "ihp-sg13g2", "sg13g2", name="other")
    (_shim_dir(root) / "cni" / "tech.py").unlink()
    env = {**clean_env(), "PYTHONPATH": str(_shim_dir(other))}

    report, _stderr = listing_report(root, "ihp-sg13cmos5l", env=env)

    assert report["libraries"] == []
    [entry] = report["unavailable"]
    assert (entry["package"], entry["missing_dependency"]) == (package, "cni.tech")


#: Registers the selected package, as an autoload macro does, after another
#: install's ``cni`` was imported; then lists and draws through klt.
_AUTOLOADED_WITH_A_FOREIGN_SHIM = """\
import json
import sys

root, foreign_shim, python_dir, package, output = sys.argv[1:]
sys.path[:0] = [foreign_shim, python_dir]
import cni.tech

__import__(package)

from klayout_tools import pdk_pcell

report = pdk_pcell.list_pdk_pcells("ihp-sg13cmos5l", root)
try:
    pdk_pcell.generate_pdk_pcell(
        {
            "pdk_pcell": "SG13_dev/Box",
            "pdk": {"variant": "ihp-sg13cmos5l", "root": root},
            "options": {"output": output},
        }
    )
    error = None
except pdk_pcell.PdkPCellError as exc:
    error = str(exc)
print(json.dumps({"report": report, "error": error}))
"""


def test_autoloaded_library_with_a_refused_shim_is_not_selectable(tmp_path):
    root, package = ihp_tree(tmp_path, "ihp-sg13cmos5l", "sg13cmos5l")
    other, _package = ihp_tree(tmp_path, "ihp-sg13g2", "sg13g2", side=7.0, name="other")
    output = tmp_path / "box.gds"

    result = _script(
        _AUTOLOADED_WITH_A_FOREIGN_SHIM,
        root,
        _shim_dir(other),
        root / "ihp-sg13cmos5l" / PYTHON_DIR,
        package,
        output,
    )

    # The caller's own import of the vendor package printed to stdout first.
    report = json.loads(result.stdout.splitlines()[-1])
    assert report["report"]["libraries"] == []
    [entry] = report["report"]["unavailable"]
    assert entry["package"] == package
    assert "compat shim 'cni' resolves to" in entry["reason"]
    assert "compat shim 'cni' resolves to" in report["error"]
    assert not output.exists()


#: A caller that configured no logging logs an error after klt returns.
_LOGS_AFTER_KLT = """\
import logging
import sys

from klayout_tools import pdk_pcell

pdk_pcell.list_pdk_pcells("ihp-sg13cmos5l", sys.argv[1])
logging.error("caller error after klt")
print(len(logging.root.handlers))
"""


def test_vendor_logging_leaves_the_callers_destination_alone(tmp_path):
    root, _package = ihp_tree(tmp_path, "ihp-sg13cmos5l", "sg13cmos5l")

    result = _script(_LOGS_AFTER_KLT, root)

    assert "vendor logging on import" in result.stderr
    assert "caller error after klt" in result.stderr
