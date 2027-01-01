"""Check the entry module imported inside each cocotb simulator (#12505).

The parent's search path is a preflight. Pytest configuration and startup
hooks can change the simulator's path before discovery. The XML records
where individual tests were defined, which can be an imported helper.
Observe the entry module itself when cocotb finishes discovery instead.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from ._digest import sha256_file_required
from .functional_verification_base import FunctionalVerificationError

_CONFIG = "_KLT_COCOTB_IMPORT"
_USERS = "PYGPI_USERS"


def _restore(key: str, value: str | None) -> None:
    if value is None:
        os.environ.pop(key, None)
    else:
        os.environ[key] = value


def observe_entry() -> None:
    """PyGPI entry point in the simulator. Delegate startup to cocotb 2.1."""
    output, users, previous = json.loads(os.environ[_CONFIG])
    _restore(_CONFIG, previous)
    _restore(_USERS, users)
    name = os.environ["COCOTB_TEST_MODULES"]
    # Use a fresh cache even if a same-size edit preserved the mtime and
    # the caller disabled pytest's assertion rewriting.
    prefix, no_write = sys.pycache_prefix, sys.dont_write_bytecode
    try:
        sys.pycache_prefix = output + ".pycache"
        sys.dont_write_bytecode = True
        importlib.import_module("pygpi.entry").load_entry()
    finally:
        sys.pycache_prefix, sys.dont_write_bytecode = prefix, no_write
    spec = sys.modules[name].__spec__
    if spec is None or not spec.origin or os.environ["COCOTB_TEST_MODULES"] != name:
        raise ImportError(f"Cannot verify cocotb testbench module {name!r}")
    path = os.path.realpath(spec.origin)
    observed = ModulePin(name, path, sha256_file_required(path))
    Path(output).write_text(json.dumps(observed._asdict()))


@contextmanager
def _install_observer(output: Path, env: dict[str, str]) -> Iterator[None]:
    """Runner.test overlays os.environ on extra_env. Preserve that precedence."""
    users = os.environ.get(_USERS)
    previous = os.environ.get(_CONFIG)
    config = (
        str(output),
        os.getenv(_USERS, env.get(_USERS)),
        os.getenv(_CONFIG, env.get(_CONFIG)),
    )
    try:
        os.environ[_CONFIG] = json.dumps(config)
        os.environ[_USERS] = f"{__name__}:observe_entry"
        yield
    finally:
        _restore(_USERS, users)
        _restore(_CONFIG, previous)


class ModulePin(NamedTuple):
    name: str
    path: str
    sha256: str

    @contextmanager
    def verify_import(
        self,
        env: dict[str, str],
        results_xml: str,
        index: int | None = None,
    ) -> Iterator[None]:
        """Require a fresh observation for each run that produced results."""
        results = Path(results_xml)
        try:
            # Keep both files on the run's writable filesystem. Stale XML
            # must never supply a verdict for a failed launch or build.
            results.unlink(missing_ok=True)
            with tempfile.NamedTemporaryFile(
                dir=results.parent, prefix=".klt-cocotb-import-", delete=False
            ) as handle:
                output = Path(handle.name)
        except OSError as exc:
            raise FunctionalVerificationError(
                f"Cannot prepare cocotb results for {self.name!r}: {exc}"
            ) from exc
        try:
            with _install_observer(output, env):
                yield
            # A timed-out mutant may leave just the import record. A failed
            # launch with neither file keeps the usual missing-XML diagnostics.
            if results.is_file() or (output.is_file() and output.stat().st_size):
                self._check(output, index)
        finally:
            try:
                output.unlink(missing_ok=True)
            except OSError as exc:
                raise FunctionalVerificationError(
                    f"Cannot remove cocotb import record {str(output)!r}: {exc}"
                ) from exc

    def _check(self, output: Path, index: int | None) -> None:
        where = "" if index is None else f"request.testbench.runs[{index}]: "
        try:
            observed = json.loads(output.read_text())
        except (OSError, ValueError) as exc:
            raise FunctionalVerificationError(
                f"{where}could not verify the simulator's import of testbench "
                f"module {self.name!r} from {self.path!r}: {exc}"
            ) from exc
        if observed != self._asdict():
            raise FunctionalVerificationError(
                f"{where}testbench module {self.name!r} import mismatch: expected "
                f"{self.path!r} (sha256 {self.sha256}), "
                f"simulator reported {observed!r}"
            )
