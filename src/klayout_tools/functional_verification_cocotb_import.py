"""Check the entry module imported inside each cocotb simulator (#12505).

The parent's search path is a preflight. Pytest configuration and startup
hooks can change the simulator's path before discovery. The XML records
where individual tests were defined, which can be an imported helper.
Observe the entry module itself after discovery and before the first test,
so a wrong bench never runs and a hung one has already been verified.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, NamedTuple

from ._digest import sha256_file_required
from .functional_verification_base import FunctionalVerificationError

_CONFIG = "_KLT_COCOTB_IMPORT"
_USERS = "PYGPI_USERS"


def _restore(key: str, value: str | None) -> None:
    if value is None:
        os.environ.pop(key, None)
    else:
        os.environ[key] = value


def _observe_module(name: str) -> dict[str, str]:
    """Describe the imported entry, or explain why it cannot be identified."""
    spec = getattr(sys.modules.get(name), "__spec__", None)
    if spec is None or not spec.origin or os.environ["COCOTB_TEST_MODULES"] != name:
        return {"error": "cocotb did not import it from a file"}
    path = os.path.realpath(spec.origin)
    return ModulePin(name, path, sha256_file_required(path))._asdict()


def observe_entry() -> None:
    """PyGPI entry point in the simulator. Delegate startup to cocotb 2.1."""
    output, users, previous, expected = json.loads(os.environ[_CONFIG])
    _restore(_CONFIG, previous)
    _restore(_USERS, users)
    name = os.environ["COCOTB_TEST_MODULES"]

    def record(observed: dict[str, str]) -> None:
        Path(output).write_text(json.dumps(observed))
        if observed != expected:
            raise ImportError(f"Cannot verify cocotb testbench module {name!r}")

    if name in sys.modules:
        # Python startup may have used stale bytecode, so the file on disk
        # does not establish which code this module contains.
        record({"error": "it was already imported during Python startup"})

    entry: Any = importlib.import_module("pygpi.entry")
    guarded = False

    def import_module(module_name: str) -> ModuleType:
        """Guard the regression once a PyGPI user has imported cocotb's.

        Importing it any earlier would read cocotb's environment settings
        before the caller's own startup hooks had run.
        """
        nonlocal guarded
        module = importlib.import_module(module_name)
        regression: Any = sys.modules.get("cocotb.regression")
        if regression is not None and not guarded:
            guarded = True
            start = regression.RegressionManager.start_regression

            def start_verified(manager: Any) -> None:
                record(_observe_module(name))
                start(manager)

            regression.RegressionManager.start_regression = start_verified
        return module

    entry.importlib = SimpleNamespace(import_module=import_module)
    # Use a fresh cache even if a same-size edit preserved the mtime and
    # the caller disabled pytest's assertion rewriting.
    prefix, no_write = sys.pycache_prefix, sys.dont_write_bytecode
    try:
        sys.pycache_prefix = output + ".pycache"
        sys.dont_write_bytecode = True
        entry.load_entry()
    finally:
        sys.pycache_prefix, sys.dont_write_bytecode = prefix, no_write


@contextmanager
def _install_observer(
    output: Path, env: dict[str, str], pin: ModulePin
) -> Iterator[None]:
    """Runner.test overlays os.environ on extra_env. Preserve that precedence."""
    users = os.environ.get(_USERS)
    previous = os.environ.get(_CONFIG)
    config = (
        str(output),
        os.getenv(_USERS, env.get(_USERS)),
        os.getenv(_CONFIG, env.get(_CONFIG)),
        pin._asdict(),
    )
    try:
        os.environ[_CONFIG] = json.dumps(config)
        os.environ[_USERS] = f"{__name__}:observe_entry"
        yield
    finally:
        _restore(_USERS, users)
        _restore(_CONFIG, previous)


@dataclass
class ImportCheck:
    """Whether the simulator proved, before any test ran, that it had the pin."""

    verified: bool = False

    def settle(
        self, timed_out: bool, status: str, detail: str | None
    ) -> tuple[bool, str, str | None]:
        """Turn a timeout into an error unless the requested bench was running."""
        if not timed_out or self.verified:
            return timed_out, status, detail
        reason = f"{detail} before the simulator verified the testbench import"
        return False, "error", reason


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
    ) -> Iterator[ImportCheck]:
        """Require a fresh observation for each run that produced results.

        The yielded check is settled on exit. A run that left neither results
        nor an observation stays unverified, so a caller that stopped it
        early has no evidence of which bench was running, if any.
        """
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
        check = ImportCheck()
        try:
            with _install_observer(output, env, self):
                yield check
            # A timed-out mutant may leave just the import record. A failed
            # launch with neither file keeps the usual missing-XML diagnostics.
            if results.is_file() or (output.is_file() and output.stat().st_size):
                self._check(output, index)
                check.verified = True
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
            if "error" in observed:
                raise ValueError(observed["error"])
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
