"""The suite's shards run every test exactly once (issues #9369, #11405).

`tests/_sharding.py` picks a shard's files; ci.yml's `test` matrix decides
which shards run. A test is lost if either is incomplete, so both are pinned.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest
import yaml

import _sharding

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
FILES = sorted(p.relative_to(TESTS).as_posix() for p in TESTS.rglob("test_*.py"))
VERSIONS = ["3.10", "3.11", "3.12", "3.13", "3.14"]


# --------------------------------------------------------------------------
# Which shard runs a file
# --------------------------------------------------------------------------


@pytest.mark.parametrize("count", [1, 2, 3, 4, 7])
def test_the_shards_are_disjoint_and_together_are_the_whole_suite(count):
    shards = {
        index: {name for name in FILES if _sharding.shard_of(name, count) == index}
        for index in range(1, count + 1)
    }
    assert all(shards.values())
    assert sorted(name for shard in shards.values() for name in shard) == FILES


def test_a_files_shard_does_not_depend_on_other_files_or_on_the_process():
    names = ["test_not_written_yet.py", "sub/test_new.py", FILES[0]]
    here = [_sharding.shard_of(name, 4) for name in names]
    code = (
        "import sys, _sharding;"
        "print([_sharding.shard_of(n, 4) for n in reversed(sys.argv[1:])][::-1])"
    )
    for seed in ("1", "2"):
        there = subprocess.run(
            [sys.executable, "-c", code, *names],
            env={**os.environ, "PYTHONPATH": str(TESTS), "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(there.stdout) == here


def test_the_weights_balance_the_shards():
    weights = _sharding.load_weights()
    for count in (2, 4):
        load = Counter()
        for name, seconds in weights.items():
            load[_sharding.shard_of(name, count)] += seconds
        assert max(load.values()) <= 1.05 * sum(load.values()) / count


@pytest.mark.parametrize("value", ["0/2", "3/2", "1", "1/0", "a/b", "1/2/3", "-1/2"])
def test_a_malformed_shard_is_an_error_not_a_full_or_empty_run(value):
    with pytest.raises(pytest.UsageError, match=re.escape(repr(value))):
        _sharding.parse_shard(value)


# --------------------------------------------------------------------------
# The hook, on a scratch suite that uses the real conftest
# --------------------------------------------------------------------------


@pytest.fixture
def suite(tmp_path):
    """Runs pytest over a scratch checkout; returns the process and its tests."""
    tests = tmp_path / "tests"
    (tests / "sub").mkdir(parents=True)
    for name in ("conftest.py", "_sharding.py", "shard-weights.txt"):
        shutil.copy(TESTS / name, tests / name)
    for index in range(8):
        # The value alone: asserting on os.environ would print all of it.
        body = "import os\n\ndef test_a(): pass\n\ndef test_b():\n"
        body += "    inherited = os.environ.get('KLT_TEST_SHARD')\n"
        body += "    assert not inherited\n"
        (tests / f"test_m{index}.py").write_text(body)
    (tests / "sub" / "test_nested.py").write_text("def test_a(): pass\n")
    (tests / "test_usage.txt").write_text(">>> 1 + 1\n2\n")
    examples = tmp_path / "examples"
    examples.mkdir()
    (examples / "test_external.py").write_text("def test_external(): pass\n")

    def run(shard, *args, paths=("tests",)):
        env = {k: v for k, v in os.environ.items() if k != "KLT_TEST_SHARD"}
        if shard is not None:
            env["KLT_TEST_SHARD"] = shard
        command = [sys.executable, "-m", "pytest", "-v", "-p", "no:cacheprovider"]
        proc = subprocess.run(
            [*command, *args, *paths],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
        )
        ran = re.findall(
            r"^(?:\[gw.*PASSED )?((?:tests|examples)/\S+::\S+)", proc.stdout, re.M
        )
        return proc, sorted(set(ran))

    return run


@pytest.mark.parametrize("args", [[], ["-n", "2", "--dist=loadfile"]])
@pytest.mark.parametrize(
    ("paths", "count"),
    [
        (["tests"], 18),
        (["tests/test_m0.py", "tests/test_m2.py", "examples/test_external.py"], 5),
    ],
    ids=["discovery", "explicit-files"],
)
def test_sharded_runs_add_up_to_the_unsharded_run(suite, args, paths, count):
    whole, expected = suite(None, *args, paths=paths)
    assert whole.returncode == 0, whole.stdout + whole.stderr
    assert len(expected) == count
    assert "shard-weights" not in whole.stdout

    ran = []
    for shard in ("1/2", "2/2"):
        proc, tests = suite(shard, *args, paths=paths)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert f"{len(tests)} passed" in proc.stdout
        assert f"shard-weights {shard}" in proc.stdout
        for nodeid in tests:
            path = nodeid.split("::", 1)[0]
            name = Path(os.path.relpath(path, "tests")).as_posix()
            assert shard == f"{_sharding.shard_of(name, 2)}/2"
        ran += tests
    assert sorted(ran) == expected


@pytest.mark.parametrize("shard", ["", "1/1"])
def test_an_empty_or_single_shard_runs_everything(suite, shard):
    proc, tests = suite(shard)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(tests) == 18


def test_a_malformed_shard_fails_the_run(suite):
    proc, tests = suite("5/4")
    assert proc.returncode != 0
    assert tests == []
    assert "KLT_TEST_SHARD='5/4'" in proc.stdout + proc.stderr


# --------------------------------------------------------------------------
# Workflow wiring
# --------------------------------------------------------------------------


def _test_job():
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    return yaml.safe_load(text)["jobs"]["test"]


def _legs():
    """The matrix per event; "" is every other event."""
    include = _test_job()["strategy"]["matrix"]["include"]
    expression = re.sub(r"\s+", " ", include)
    match = re.fullmatch(
        r"\$\{\{ fromJSON\(github\.event_name == 'pull_request' && '(\[.*?\])' "
        r"\|\| github\.event_name == 'merge_group' && '(\[.*?\])' "
        r"\|\| '(\[.*?\])'\) \}\}",
        expression.strip(),
    )
    assert match, expression
    events = ("pull_request", "merge_group", "")
    return dict(zip(events, map(json.loads, match.groups()), strict=True))


@pytest.mark.parametrize(
    ("event", "shards"),
    [
        ("pull_request", {"3.10": 2, "3.12": 2}),
        ("merge_group", {**dict.fromkeys(VERSIONS, 2), "3.12": 4}),
        ("", dict.fromkeys(VERSIONS, 1)),
    ],
)
def test_every_event_runs_every_shard_of_its_versions_once(event, shards):
    legs = [
        (leg["python-version"], leg["shard"], leg["shards"]) for leg in _legs()[event]
    ]
    assert sorted(legs) == sorted(
        (version, index, count)
        for version, count in shards.items()
        for index in range(1, count + 1)
    )


def test_each_leg_runs_its_own_shard_under_its_own_name():
    job = _test_job()
    assert job["strategy"]["fail-fast"] is False
    assert job["name"] == (
        "Tests (Python ${{ matrix.python-version }}${{ matrix.shards > 1 && "
        "format(', shard {0}/{1}', matrix.shard, matrix.shards) || '' }})"
    )
    (step,) = [s for s in job["steps"] if s.get("name") == "pytest"]
    assert step["env"]["KLT_TEST_SHARD"] == "${{ matrix.shard }}/${{ matrix.shards }}"


def test_the_sv2v_assertion_runs_on_exactly_one_leg_of_every_event():
    (step,) = [
        s for s in _test_job()["steps"] if "real sv2v synthesis" in s.get("name", "")
    ]
    assert step["if"] == "matrix.python-version == '3.12' && matrix.shard == 1"
    assert "KLT_TEST_SHARD" not in step["env"]
    for legs in _legs().values():
        assert [(leg["python-version"], leg["shard"]) for leg in legs].count(
            ("3.12", 1)
        ) == 1


def test_every_leg_has_its_own_wall_clock_budget_row():
    names = {
        f"Tests (Python {leg['python-version']}"
        + (f", shard {leg['shard']}/{leg['shards']})" if leg["shards"] > 1 else ")")
        for legs in _legs().values()
        for leg in legs
    }
    budget = json.loads((ROOT / ".github/ci-wall-clock-budget.json").read_text())
    assert {n for n in budget["jobs"] if n.startswith("Tests (Python ")} == names
