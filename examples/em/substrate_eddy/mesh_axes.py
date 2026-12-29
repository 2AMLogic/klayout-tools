"""Record the grid axes of every FEM preset in `mesh_axes.json`.

The driver prints its `x` and `z` axes to stderr when `SUBSTRATE_EDDY_AXES`
is set (the `y` axis is the `x` one), and with `--mesh-only` it reports the
mesh and exits without solving. Run it from the repository root with the
driver built at the recorded geode-fem revision (a scratch checkout with
`geode_driver/` staged in `examples/substrate_eddy`, as `compare.py --fem`
stages it):

    uv run --group mom python examples/em/substrate_eddy/mesh_axes.py \\
        <checkout>/target/release/substrate_eddy

The mesh statistics of each preset must equal the ones `results.json`
records for its solve (`tests/test_substrate_eddy_mesh_axes.py`).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from compare import FEM_RUNS

_DIR = Path(__file__).resolve().parent


def driver_axes(binary: Path, args: str) -> dict[str, Any]:
    """The `--mesh-only` run of one preset: its mesh statistics and axes."""
    run = subprocess.run(
        [str(binary), *args.split(), "--mesh-only"],
        env={**os.environ, "SUBSTRATE_EDDY_AXES": "1"},
        check=True,
        capture_output=True,
        text=True,
    )
    axes = {
        axis: [float(value) for value in points.split(",")]
        for axis, points in re.findall(r"^(x|z): \[(.*)\]$", run.stderr, re.MULTILINE)
    }
    assert sorted(axes) == ["x", "z"], run.stderr
    return {"mesh": json.loads(run.stdout), "axes": axes}


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    binary = Path(argv[1]).resolve()
    recorded = {name: driver_axes(binary, args) for name, args in FEM_RUNS.items()}
    out = _DIR / "mesh_axes.json"
    out.write_text(json.dumps(recorded, indent=1) + "\n")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
