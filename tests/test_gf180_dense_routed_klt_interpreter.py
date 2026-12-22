"""The GF180 fixture generator starts only a Python behind ``klt`` (issue #10363).

``benchmarks/drc/generate_gf180_dense_routed.py`` runs on batch images whose
system ``python3`` cannot import ``klayout``. It then runs itself again under
the interpreter named by the ``#!`` line of the ``klt`` on ``PATH``. Before
#10363 it took the last word of that line and started it unchecked: a
``#!/bin/echo`` launcher made the run exit 0 with no GDS and no record, and a
compiled ``klt`` ended in a ``UnicodeDecodeError`` traceback.

The subprocess tests launch the generator with ``python -S``, which has no
site-packages and so no ``klayout``, against a scratch ``klt`` on a scratch
``PATH``. The in-process tests load ``klt_interpreter.py`` and record each
process it asks for instead of starting it.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "benchmarks" / "drc"
GENERATOR = BENCH / "generate_gf180_dense_routed.py"
ARGUMENTS = ["generate", "--rows", "1", "--columns", "1"]
#: The start of a compiled launcher: an ELF header, then bytes that are not UTF-8.
BINARY = b"\x7fELF\x02\x01\x01\x00" + bytes(range(256)) * 4
#: Launchers whose ``#!`` line names no Python interpreter, or that have none.
NOT_PYTHON = [
    pytest.param(BINARY, "no '#!' line", id="compiled-binary"),
    pytest.param("", "no '#!' line", id="empty-file"),
    pytest.param("#!\n", "names no interpreter", id="empty-shebang"),
    pytest.param("#!/bin/echo\n", "'/bin/echo', not a Python", id="echo"),
    pytest.param(
        '#!/bin/sh\nexec python3 -m klayout_tools "$@"\n',
        "'/bin/sh', not a Python",
        id="shell-wrapper",
    ),
    pytest.param("#!/usr/bin/env bash\n", "'bash', not a Python", id="env-bash"),
    pytest.param("#!/usr/bin/env -S sh -e\n", "'sh', not a Python", id="env-S-sh"),
    pytest.param(
        "#!/usr/bin/python3-config\n",
        "'/usr/bin/python3-config', not a Python",
        id="python-prefixed-tool",
    ),
]


def _script(path: Path, content: str | bytes, mode: int = 0o755) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content)
    path.chmod(mode)
    return path


def _generate(
    tmp_path: Path, path: list[Path], name: str = "out.gds", site: bool = False
) -> subprocess.CompletedProcess[str]:
    """Run ``generate`` with ``path`` as the whole ``PATH``. Unless ``site`` is
    set the launching interpreter is ``python -S``, which cannot import
    ``klayout``."""
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PYTHONPATH", "PYTHONHOME", "KLT_BENCH_REEXEC"}
    }
    environment["PATH"] = os.pathsep.join(str(entry) for entry in path)
    command = [sys.executable, *([] if site else ["-S"]), str(GENERATOR), *ARGUMENTS]
    return subprocess.run(
        [*command, "--output", str(tmp_path / name)],
        env=environment,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _logging_python(directory: Path, log: Path, *flags: str) -> Path:
    """A ``python3`` that appends ``arguments|PYTHONPATH|KLT_BENCH_REEXEC`` to
    ``log`` and then becomes this interpreter, with ``flags`` ahead."""
    return _script(
        directory / "python3",
        "#!/bin/sh\n"
        "printf '%s\\n' \"$*|$PYTHONPATH|$KLT_BENCH_REEXEC\" >> "
        f"{shlex.quote(str(log))}\n"
        f'exec {shlex.quote(sys.executable)} {" ".join(flags)} "$@"\n',
    )


def _assert_refused(
    result: subprocess.CompletedProcess[str], tmp_path: Path, klt: Path, reason: str
) -> None:
    """One diagnostic line naming ``klt`` and ``reason``, exit 1, no output."""
    assert result.returncode == 1, result
    assert result.stdout == ""
    assert "Traceback" not in result.stderr
    lines = result.stderr.splitlines()
    assert len(lines) == 1, result.stderr
    assert str(klt) in lines[0]
    assert reason in lines[0]
    assert "Run this script with a Python that can import klayout.db" in lines[0]
    assert not (tmp_path / "out.gds").exists()


@pytest.mark.parametrize(("launcher", "reason"), NOT_PYTHON)
def test_launcher_without_a_python_fails_with_one_diagnostic_line(
    tmp_path: Path, launcher: str | bytes, reason: str
) -> None:
    klt = _script(tmp_path / "bin" / "klt", launcher)
    result = _generate(tmp_path, [tmp_path / "bin"])
    _assert_refused(result, tmp_path, klt, reason)


@pytest.mark.parametrize(
    ("launcher", "reason"),
    [
        pytest.param(
            "#!/usr/bin/env python3\n", "'python3' is not on PATH", id="env-python3"
        ),
        pytest.param(
            "#!/nonexistent/bin/python3\n",
            "'/nonexistent/bin/python3' is not an executable file",
            id="absolute-python",
        ),
    ],
)
def test_missing_python_fails_with_one_diagnostic_line(
    tmp_path: Path, launcher: str, reason: str
) -> None:
    klt = _script(tmp_path / "bin" / "klt", launcher)
    result = _generate(tmp_path, [tmp_path / "bin"])
    _assert_refused(result, tmp_path, klt, reason)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file of any mode")
def test_unreadable_launcher_fails_with_one_diagnostic_line(tmp_path: Path) -> None:
    klt = _script(tmp_path / "bin" / "klt", "#!/bin/echo\n", mode=0o111)
    result = _generate(tmp_path, [tmp_path / "bin"])
    _assert_refused(result, tmp_path, klt, "it cannot be read (Permission denied)")


@pytest.mark.parametrize("name", ["launcher", "pythontex", "python3-config"])
def test_non_python_target_is_not_started(tmp_path: Path, name: str) -> None:
    """The target of the ``#!`` line would leave a marker if anything ran it,
    whether or not its name begins with ``python``."""
    marker = tmp_path / "started"
    target = _script(
        tmp_path / "tools" / name,
        f"#!/bin/sh\n: > {shlex.quote(str(marker))}\n",
    )
    klt = _script(tmp_path / "bin" / "klt", f"#!{target}\n")
    result = _generate(tmp_path, [tmp_path / "bin"])
    _assert_refused(result, tmp_path, klt, "not a Python interpreter")
    assert not marker.exists()


@pytest.mark.parametrize(
    ("launcher", "reason"),
    [
        pytest.param("#!/missing/env python3\n", "'/missing/env', not a", id="no-env"),
        pytest.param(
            "#!/usr/bin/env -S -u python3\n", "gives env '-S -u python3'", id="unset"
        ),
    ],
)
def test_env_line_without_a_command_starts_no_python_on_path(
    tmp_path: Path, launcher: str, reason: str
) -> None:
    """The first line names an ``env`` that does not exist; in the second
    ``python3`` is the variable ``-u`` unsets and there is no command. The
    ``python3`` on ``PATH`` would leave a marker if either line reached it."""
    marker = tmp_path / "started"
    _script(
        tmp_path / "pybin" / "python3", f"#!/bin/sh\n: > {shlex.quote(str(marker))}\n"
    )
    klt = _script(tmp_path / "bin" / "klt", launcher)
    result = _generate(tmp_path, [tmp_path / "bin", tmp_path / "pybin"])
    _assert_refused(result, tmp_path, klt, reason)
    assert not marker.exists()


def test_python_name_that_is_not_python_cannot_report_success(tmp_path: Path) -> None:
    """A ``python3`` that echoes its arguments and exits 0 passes the name
    check, so the import probe has to tell it from an interpreter."""
    fake = _script(tmp_path / "pybin" / "python3", '#!/bin/sh\necho "$@"\n')
    klt = _script(tmp_path / "bin" / "klt", f"#!{fake}\n")
    result = _generate(tmp_path, [tmp_path / "bin"])
    _assert_refused(result, tmp_path, klt, f"{fake} cannot import klayout.db")


def test_python_without_klayout_stops_at_the_probe(tmp_path: Path) -> None:
    log = tmp_path / "launches.log"
    python = _logging_python(tmp_path / "pybin", log, "-S")
    klt = _script(tmp_path / "bin" / "klt", f"#!{python}\n")
    result = _generate(tmp_path, [tmp_path / "bin"])
    _assert_refused(result, tmp_path, klt, "No module named 'klayout'")
    [probe] = log.read_text().splitlines()
    assert probe.startswith("-c import klayout.db")


@pytest.mark.parametrize("shebang", ["absolute", "env"])
def test_python_launcher_gives_the_direct_invocation_result(
    tmp_path: Path, shebang: str
) -> None:
    """Through ``klt`` the generator runs once more, under the launcher's
    Python, with the same arguments and the checkout's ``src`` first; the
    record and the stream match a run that could import ``klayout`` itself."""
    log = tmp_path / "launches.log"
    python = _logging_python(tmp_path / "pybin", log)
    line = f"#!{python}" if shebang == "absolute" else "#!/usr/bin/env python3"
    _script(tmp_path / "bin" / "klt", f"{line}\nraise SystemExit('never run')\n")
    path = [tmp_path / "bin", *([tmp_path / "pybin"] if shebang == "env" else [])]

    through_klt = _generate(tmp_path, path, name="through_klt.gds")
    direct = _generate(tmp_path, [tmp_path / "bin"], name="direct.gds", site=True)

    assert through_klt.returncode == 0, through_klt.stderr
    assert direct.returncode == 0, direct.stderr
    record, reference = json.loads(through_klt.stdout), json.loads(direct.stdout)
    assert record["output"].pop("path") == str(tmp_path / "through_klt.gds")
    assert reference["output"].pop("path") == str(tmp_path / "direct.gds")
    assert record == reference
    assert (tmp_path / "through_klt.gds").read_bytes() == (
        tmp_path / "direct.gds"
    ).read_bytes()
    probe, rerun = log.read_text().splitlines()
    assert probe.startswith("-c import klayout.db")
    assert rerun == (
        f"{GENERATOR} {' '.join(ARGUMENTS)} --output {tmp_path / 'through_klt.gds'}"
        f"|{ROOT / 'src'}|1"
    )


class _Launched(Exception):
    """Raised by the recording ``os.execve`` in place of replacing the process."""


@dataclass
class _Launches:
    """The processes ``klt_interpreter`` asked for, recorded and not started."""

    probe_stdout: str
    probe_returncode: int = 0
    probe_stderr: str = ""
    probe_times_out: bool = False
    probes: list[list[str]] = field(default_factory=list)
    execs: list[tuple[str, list[str], dict[str, str]]] = field(default_factory=list)

    def run(self, command: list[str], **options: object) -> object:
        self.probes.append(list(command))
        if self.probe_times_out:
            raise subprocess.TimeoutExpired(command, 1.0)
        return subprocess.CompletedProcess(
            command, self.probe_returncode, self.probe_stdout, self.probe_stderr
        )

    def execve(
        self, path: str, arguments: list[str], environment: dict[str, str]
    ) -> None:
        self.execs.append((path, list(arguments), dict(environment)))
        raise _Launched


@pytest.fixture
def interpreter() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "klt_interpreter", BENCH / "klt_interpreter.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def launches(
    monkeypatch: pytest.MonkeyPatch, interpreter: ModuleType, tmp_path: Path
) -> _Launches:
    """Record process starts; ``PATH`` holds only the test's scratch ``bin``."""
    recorded = _Launches(probe_stdout=interpreter.PROBE_ANSWER + "\n")
    monkeypatch.setattr(subprocess, "run", recorded.run)
    monkeypatch.setattr(os, "execve", recorded.execve)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.delenv("KLT_BENCH_REEXEC", raising=False)
    return recorded


@pytest.fixture
def no_klayout(monkeypatch: pytest.MonkeyPatch) -> None:
    """``import klayout.db`` raises ``ImportError`` in this process."""
    monkeypatch.setitem(sys.modules, "klayout.db", None)


@pytest.mark.usefixtures("no_klayout")
@pytest.mark.parametrize(("launcher", "reason"), NOT_PYTHON)
def test_nothing_is_started_for_a_launcher_without_a_python(
    tmp_path: Path,
    interpreter: ModuleType,
    launches: _Launches,
    launcher: str | bytes,
    reason: str,
) -> None:
    """Not the import probe either: ``/bin/echo`` and ``/bin/sh`` exist here."""
    klt = _script(tmp_path / "bin" / "klt", launcher)
    with pytest.raises(SystemExit) as refusal:
        interpreter.ensure_klayout(str(GENERATOR))
    assert str(klt) in str(refusal.value.code)
    assert reason in str(refusal.value.code)
    assert launches.probes == []
    assert launches.execs == []


#: Names that only begin with ``python``.
NOT_PYTHON_NAMES = ["pythontex", "pythonw", "python-config", "python3-config"]
NOT_PYTHON_NAMES += ["python3.13-config", "python3x", "python3.", "python3.13.1"]
#: ``#!`` lines whose command is not read, and the reason given. ``{bin}`` is
#: the scratch ``PATH``; ``{bin}/gone-env`` stands for an ``env`` that is missing.
UNREAD_LINES = [
    *[("#!{bin}/" + name, name + "', not a Python") for name in NOT_PYTHON_NAMES],
    *[("#!/usr/bin/env " + name, name + "', not a") for name in NOT_PYTHON_NAMES],
    ("#!/missing/env python3", "'/missing/env', not a Python interpreter"),
    ("#!{bin}/gone-env python3", "gone-env', which is not an executable file"),
    ("#!env python3", "'env', not a Python interpreter"),
    ("#!/usr/bin/env -S -u python3", "gives env '-S -u python3'"),
    ("#!/usr/bin/env -u python3", "gives env '-u python3'"),
    ("#!/usr/bin/env -i python3", "gives env '-i python3'"),
    ("#!/usr/bin/env -- python3", "gives env '-- python3'"),
    ("#!/usr/bin/env A=1 python3", "gives env 'A=1 python3'"),
    ("#!/usr/bin/env -S A=1 python3", "gives env '-S A=1 python3'"),
    ("#!/usr/bin/env python3 -E", "gives env 'python3 -E'"),
    ("#!/usr/bin/env -S 'python3'", "which is not 'COMMAND'"),
    ("#!/usr/bin/env -S $P/python3", "which is not 'COMMAND'"),
    ("#!/usr/bin/env", "names no interpreter"),
    ("#!/usr/bin/env -S", "names no interpreter"),
    ("#!python3", "'python3' by a relative path"),
    ("#!bin/python3", "'bin/python3' by a relative path"),
    ("#!/usr/bin/env ./python3", "'./python3' by a relative path"),
]


@pytest.mark.usefixtures("no_klayout")
@pytest.mark.parametrize(
    ("line", "reason"), UNREAD_LINES, ids=[line for line, _ in UNREAD_LINES]
)
def test_nothing_is_started_for_a_line_whose_command_is_not_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interpreter: ModuleType,
    launches: _Launches,
    line: str,
    reason: str,
) -> None:
    """A looser reading of each line ends at an executable file: the utility
    of that name, or the ``python3`` on ``PATH`` (``./python3`` from here)."""
    scratch = tmp_path / "bin"
    for name in ["python3", *NOT_PYTHON_NAMES]:
        _script(scratch / name, "#!/bin/sh\n")
    klt = _script(scratch / "klt", line.format(bin=scratch) + "\n")
    monkeypatch.chdir(scratch)
    launchers = ("/usr/bin/env", str(scratch / "gone-env"))
    monkeypatch.setattr(interpreter, "ENV_LAUNCHERS", launchers, raising=False)
    with pytest.raises(SystemExit) as refusal:
        interpreter.ensure_klayout(str(GENERATOR))
    assert str(klt) in str(refusal.value.code)
    assert reason in str(refusal.value.code)
    assert launches.probes == []
    assert launches.execs == []


@pytest.mark.parametrize(
    "name", ["python", "python3", "python3.13", "python3.13t", "python3d", "python2.7m"]
)
def test_python_executable_names_are_read_without_a_launch(
    tmp_path: Path, interpreter: ModuleType, launches: _Launches, name: str
) -> None:
    python = _script(tmp_path / "bin" / name, "#!/bin/sh\n")
    lines = [f"#!{python}", f"#!{python} -E", f"#!/usr/bin/env {name}"]
    for line in [*lines, f"#!/usr/bin/env -S {name} -E"]:
        klt = _script(tmp_path / "bin" / "klt", line + "\n")
        assert interpreter.klt_python(str(klt)) == str(python), line
    assert launches.probes == []


@pytest.mark.usefixtures("no_klayout")
def test_rerun_keeps_the_arguments_and_puts_the_checkout_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interpreter: ModuleType,
    launches: _Launches,
) -> None:
    _script(tmp_path / "bin" / "klt", f"#!{sys.executable}\n")
    monkeypatch.setattr(sys, "argv", ["generate_gf180_dense_routed.py", *ARGUMENTS])
    monkeypatch.setenv("PYTHONPATH", "/an/earlier/entry")
    with pytest.raises(_Launched):
        interpreter.ensure_klayout(str(GENERATOR))
    assert launches.probes == [[sys.executable, "-c", interpreter.PROBE]]
    [(path, arguments, environment)] = launches.execs
    assert path == sys.executable
    assert arguments == [sys.executable, str(GENERATOR), *ARGUMENTS]
    assert environment["PYTHONPATH"] == os.pathsep.join(
        [str(ROOT / "src"), "/an/earlier/entry"]
    )
    assert environment["KLT_BENCH_REEXEC"] == "1"


@pytest.mark.usefixtures("no_klayout")
@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        pytest.param(
            {
                "probe_returncode": 1,
                "probe_stderr": "Traceback (most recent call last):\n"
                "ModuleNotFoundError: No module named 'klayout'\n",
            },
            "cannot import klayout.db (ModuleNotFoundError: No module named 'klayout')",
            id="import-error",
        ),
        pytest.param(
            {"probe_stdout": "-c import klayout.db\n"},
            "cannot import klayout.db (no error output)",
            id="echo-named-python",
        ),
        pytest.param(
            {"probe_times_out": True},
            "did not import klayout.db within",
            id="timeout",
        ),
    ],
)
def test_failed_probe_stops_before_the_rerun(
    tmp_path: Path,
    interpreter: ModuleType,
    launches: _Launches,
    answer: dict[str, object],
    reason: str,
) -> None:
    klt = _script(tmp_path / "bin" / "klt", f"#!{sys.executable}\n")
    for name, value in answer.items():
        setattr(launches, name, value)
    with pytest.raises(SystemExit) as refusal:
        interpreter.ensure_klayout(str(GENERATOR))
    assert str(klt) in str(refusal.value.code)
    assert reason in str(refusal.value.code)
    assert len(launches.probes) == 1
    assert launches.execs == []


@pytest.mark.usefixtures("no_klayout")
def test_second_import_failure_is_not_retried(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interpreter: ModuleType,
    launches: _Launches,
) -> None:
    """The guard of #10267: the rerun itself never looks for ``klt`` again."""
    _script(tmp_path / "bin" / "klt", f"#!{sys.executable}\n")
    monkeypatch.setenv("KLT_BENCH_REEXEC", "1")
    with pytest.raises(SystemExit) as refusal:
        interpreter.ensure_klayout(str(GENERATOR))
    assert str(refusal.value.code) == (
        f"klt interpreter {sys.executable} cannot import klayout.db"
    )
    assert launches.probes == []
    assert launches.execs == []


@pytest.mark.usefixtures("no_klayout")
def test_no_klt_on_path_is_diagnosed(
    interpreter: ModuleType, launches: _Launches
) -> None:
    with pytest.raises(SystemExit) as refusal:
        interpreter.ensure_klayout(str(GENERATOR))
    assert str(refusal.value.code) == (
        "klayout is not importable and no klt is on PATH"
    )
    assert launches.probes == []
    assert launches.execs == []


def test_importable_klayout_does_not_consult_klt(
    tmp_path: Path, interpreter: ModuleType, launches: _Launches
) -> None:
    _script(tmp_path / "bin" / "klt", "#!/bin/echo\n")
    assert interpreter.ensure_klayout(str(GENERATOR)) is None
    assert launches.probes == []
    assert launches.execs == []
