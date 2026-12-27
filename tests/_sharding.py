"""Run one shard of the suite: ``KLT_TEST_SHARD=k/N`` (issues #9369, #11405).

CI splits a Python version across runners by test *file*, so ``--dist=loadfile``
and module-scoped fixtures keep working. Unset, empty or ``1/1`` runs
everything. ``tests/conftest.py`` activates this module only when the variable
is set.

A file's shard depends on nothing but its own path, ``N`` and the committed
``tests/shard-weights.txt``, never on what else is in the checkout. Every file
therefore lands in exactly one shard, and no shard can disagree about which:

* a file listed in the weights goes to the least loaded shard, heaviest first;
* any other file, a new one included, goes to ``sha256(path) mod N``.

The weights only balance the shards. A missing, stale or wrong entry makes a
shard slower; it cannot drop or repeat a test. To refresh them, replace the
file with the ``shard-weights`` lines a sharded CI run prints after pytest.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections import defaultdict
from functools import cache
from pathlib import Path

import pytest

ENV = "KLT_TEST_SHARD"
TESTS_DIR = Path(__file__).resolve().parent
WEIGHTS_FILE = TESTS_DIR / "shard-weights.txt"
# Files cheaper than this are left to the hash.
REPORT_FLOOR_S = 5.0


def parse_shard(value: str) -> tuple[int, int]:
    """``"k/N"`` as ``(k, N)`` with ``1 <= k <= N``."""
    match = re.fullmatch(r"([1-9]\d*)/([1-9]\d*)", value)
    if match is None or int(match[1]) > int(match[2]):
        raise pytest.UsageError(f"{ENV}={value!r}: expected k/N with 1 <= k <= N")
    return int(match[1]), int(match[2])


def load_weights(path: Path = WEIGHTS_FILE) -> dict[str, float]:
    """``<seconds> <path relative to tests/>`` per line; ``#`` starts a comment."""
    weights = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            seconds, name = line.split()
            weights[name] = float(seconds)
    return weights


@cache
def _weighted_shards(count: int) -> dict[str, int]:
    load = [0.0] * count
    shards = {}
    for name, seconds in sorted(load_weights().items(), key=lambda i: (-i[1], i[0])):
        lightest = load.index(min(load))
        load[lightest] += seconds
        shards[name] = lightest + 1
    return shards


def shard_of(name: str, count: int) -> int:
    """The 1-based shard that runs ``name``, a posix path relative to tests/."""
    listed = _weighted_shards(count).get(name)
    if listed is not None:
        return listed
    return int(hashlib.sha256(name.encode()).hexdigest(), 16) % count + 1


class ShardPlugin:
    def __init__(self, index: int, count: int) -> None:
        self.index, self.count = index, count
        self.seconds: dict[str, float] = defaultdict(float)

    def _owns_file(self, path: Path) -> bool:
        name = Path(os.path.relpath(path, TESTS_DIR)).as_posix()
        return shard_of(name, self.count) == self.index

    def pytest_ignore_collect(self, collection_path: Path) -> bool | None:
        # Avoid importing another shard's modules. Leave packages traversable.
        if (
            collection_path.suffix == ".py"
            and collection_path.name != "__init__.py"
            and collection_path.is_file()
            and not self._owns_file(collection_path)
        ):
            return True
        return None

    def pytest_collection_modifyitems(
        self, config: pytest.Config, items: list[pytest.Item]
    ) -> None:
        # Explicit paths bypass pytest_ignore_collect. Other collectors (e.g.
        # text doctests) can also produce items the early pruning never saw.
        selected, deselected = [], []
        for item in items:
            if self._owns_file(item.path):
                selected.append(item)
            else:
                deselected.append(item)
        if deselected:
            items[:] = selected
            config.hook.pytest_deselected(items=deselected)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        self.seconds[report.nodeid.split("::")[0]] += report.duration

    def pytest_terminal_summary(self, terminalreporter) -> None:
        if not self.seconds:
            return
        total = sum(self.seconds.values())
        terminalreporter.section(f"shard-weights {self.index}/{self.count}")
        terminalreporter.write_line(
            f"# {len(self.seconds)} files, {total:.0f} test-seconds; "
            f"files over {REPORT_FLOOR_S:.0f} s:"
        )
        for name, seconds in sorted(self.seconds.items(), key=lambda i: -i[1]):
            if seconds >= REPORT_FLOOR_S:
                terminalreporter.write_line(
                    f"{seconds:.0f} {name.removeprefix('tests/')}"
                )


def activate(config: pytest.Config) -> None:
    """Shard this session as ``KLT_TEST_SHARD`` asks.

    The variable is dropped from the environment of the process that runs the
    tests, so a pytest that a test starts collects everything it is given. The
    xdist controller keeps it: that is how its workers get theirs.
    """
    index, count = parse_shard(os.environ[ENV])
    if hasattr(config, "workerinput") or not config.getoption("numprocesses", None):
        del os.environ[ENV]
    if count > 1:
        config.pluginmanager.register(ShardPlugin(index, count), "klt-shard")
