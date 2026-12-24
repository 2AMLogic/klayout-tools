"""The GF180 fixture generator follows the uv and pip ``/bin/sh`` trampoline.

A ``klt`` installed under a venv path too long for a ``#!`` line or holding a
space is a ``/bin/sh`` script whose second line, ``'''exec' PYTHON "$0"
"$@"``, the shell runs and Python reads as a string. Before #10440
``klt_python`` read line 1 alone and refused such a ``klt`` as a shell
wrapper (#10363), though its ``PYTHON`` had ``klayout``.

The subprocess tests launch the generator with ``python -S``, which cannot
import ``klayout``, against a scratch trampoline on a scratch ``PATH`` whose
interpreter logs each launch. The in-process tests load
``klt_interpreter.py`` and record each process it asks for instead of
starting it. Helpers and fixtures come from the sibling module.
"""

# ruff: noqa: F811  (fixtures imported from the sibling test module)

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path
from types import ModuleType

import pytest

from test_gf180_dense_routed_klt_interpreter import (  # noqa: F401  (fixtures)
    ARGUMENTS,
    GENERATOR,
    ROOT,
    _assert_refused,
    _generate,
    _Launched,
    _Launches,
    _logging_python,
    _script,
    interpreter,
    launches,
    no_klayout,
)

#: The reason given for a launcher whose first line names the shell, which is
#: followed only when its second line is a trampoline to a literal path.
NOT_A_PYTHON = "'/bin/sh', not a Python interpreter"
#: Where the interpreter behind ``klt`` lives and how line 2 quotes its path,
#: as uv and pip write it: uv always quotes with ``'``; pip with ``"`` under a
#: path holding a space and not at all under a long one.
LAYOUTS = [
    pytest.param("long", "'", id="uv-long"),
    pytest.param("space", "'", id="uv-space"),
    pytest.param("long", "", id="pip-long"),
    pytest.param("space", '"', id="pip-space"),
]


def _trampoline(line_2: str, shell: str = "/bin/sh") -> str:
    """A ``klt`` launcher with ``line_2`` behind ``#!shell``. A shell would
    run ``exec`` on that line; as Python the file exits ``never run``."""
    return f"#!{shell}\n{line_2}\n' '''\nraise SystemExit('never run')\n"


def _exec_line(python: Path | str, quote: str = "'") -> str:
    """Line 2 of a trampoline to ``python``, its path quoted as ``quote``."""
    return f"'''exec' {quote}{python}{quote} \"$0\" \"$@\""


#: Launchers whose first line names a shell and whose second line is not
#: followed, each with the reason given: none is ``'''exec' PYTHON "$0" "$@"``
#: behind ``#!/bin/sh`` with ``PYTHON`` a literal path.
NOT_FOLLOWED = [
    pytest.param("#!/bin/sh\n", NOT_A_PYTHON, id="no-line-2"),
    pytest.param(
        _trampoline(_exec_line("/venv/bin/python"), "/bin/bash"),
        "'/bin/bash', not a Python interpreter",
        id="another-shell",
    ),
    pytest.param(
        _trampoline(_exec_line("/venv/bin/python"), "/bin/sh -e"),
        NOT_A_PYTHON,
        id="shell-with-an-option",
    ),
    pytest.param(
        _trampoline("'''exec' '/venv/bin/python \"$0\" \"$@\""),
        NOT_A_PYTHON,
        id="unclosed-quote",
    ),
    pytest.param(
        _trampoline("'''exec' /venv/bin/python"), NOT_A_PYTHON, id="no-arguments"
    ),
    pytest.param(
        _trampoline("'''exec' /venv/bin/python \"$@\""),
        NOT_A_PYTHON,
        id="no-script-argument",
    ),
    pytest.param(
        _trampoline("'''exec' /venv/bin/python -E \"$0\" \"$@\""),
        NOT_A_PYTHON,
        id="interpreter-option",
    ),
    pytest.param(
        _trampoline('exec /venv/bin/python "$0" "$@"'),
        NOT_A_PYTHON,
        id="wrapper-without-quotes",
    ),
    pytest.param(
        _trampoline("'''exec' python3 \"$0\" \"$@\""),
        "'python3' by a relative path",
        id="bare-name",
    ),
    pytest.param(
        _trampoline('\'\'\'exec\' "$VENV/bin/python" "$0" "$@"'),
        "'$VENV/bin/python' by a relative path",
        id="variable-path",
    ),
    pytest.param(
        _trampoline(
            '\'\'\'exec\' "$(dirname -- "$(realpath -- "$0")")"/\'python\' "$0" "$@"'
        ),
        NOT_A_PYTHON,
        id="relocatable",
    ),
]


def _python_directory(tmp_path: Path, layout: str) -> Path:
    """Where the interpreter behind ``klt`` lives: a directory whose path is
    180 characters, too long for a ``#!`` line, or one holding a space."""
    if layout == "long":
        return tmp_path / ("l" * max(180 - len(str(tmp_path)) - 1, 1))
    return tmp_path / "a venv dir"


def _beyond_the_cap(tmp_path: Path) -> Path:
    """A directory so deep that line 2 of a trampoline to its ``python3`` is
    longer than ``SHEBANG_BYTES`` leaves after line 1."""
    return tmp_path.joinpath(*["d" * 200] * 5)


@pytest.mark.parametrize(("layout", "quote"), LAYOUTS)
def test_trampoline_launcher_gives_the_direct_invocation_result(
    tmp_path: Path, layout: str, quote: str
) -> None:
    """Through the trampoline the generator runs once more, under the Python
    of line 2; the record and the stream match a run that could import
    ``klayout`` itself, and the launch log holds the probe and the rerun
    alone. A third entry would be the launcher itself, started by a shell."""
    log = tmp_path / "launches.log"
    python = _logging_python(_python_directory(tmp_path, layout), log)
    if layout == "long":
        assert len(f"#!{python}\n") > 127, "this path would fit a '#!' line"
    _script(tmp_path / "bin" / "klt", _trampoline(_exec_line(python, quote)))

    through_klt = _generate(tmp_path, [tmp_path / "bin"], name="through_klt.gds")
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


@pytest.mark.parametrize(("launcher", "reason"), NOT_FOLLOWED)
def test_trampoline_without_a_literal_python_fails_with_one_diagnostic_line(
    tmp_path: Path, launcher: str, reason: str
) -> None:
    klt = _script(tmp_path / "bin" / "klt", launcher)
    result = _generate(tmp_path, [tmp_path / "bin"])
    _assert_refused(result, tmp_path, klt, reason)


@pytest.mark.parametrize("quote", ["'", ""], ids=["quoted", "unquoted"])
def test_second_line_beyond_the_cap_is_refused(tmp_path: Path, quote: str) -> None:
    """The trampoline is well formed, but its line 2 is cut off at the cap
    before ``"$0" "$@"``: unquoted, what is read still splits into ``exec``
    and a shorter path. Either way it is refused and nothing is started."""
    log = tmp_path / "launches.log"
    python = _logging_python(_beyond_the_cap(tmp_path), log)
    klt = _script(tmp_path / "bin" / "klt", _trampoline(_exec_line(python, quote)))
    result = _generate(tmp_path, [tmp_path / "bin"])
    _assert_refused(result, tmp_path, klt, NOT_A_PYTHON)
    assert not log.exists()


@pytest.mark.parametrize("name", ["pythontex", "python3-config"])
def test_non_python_target_of_a_trampoline_is_not_started(
    tmp_path: Path, name: str
) -> None:
    """The target would leave a marker if anything ran it."""
    marker = tmp_path / "started"
    target = _script(
        tmp_path / "venv bin" / name, f"#!/bin/sh\n: > {shlex.quote(str(marker))}\n"
    )
    klt = _script(tmp_path / "bin" / "klt", _trampoline(_exec_line(target)))
    result = _generate(tmp_path, [tmp_path / "bin"])
    _assert_refused(result, tmp_path, klt, f"{target}', not a Python interpreter")
    assert not marker.exists()


def test_missing_python_of_a_trampoline_is_diagnosed(tmp_path: Path) -> None:
    klt = _script(
        tmp_path / "bin" / "klt",
        _trampoline(_exec_line("/nonexistent/bin/python3")),
    )
    result = _generate(tmp_path, [tmp_path / "bin"])
    _assert_refused(
        result, tmp_path, klt, "'/nonexistent/bin/python3' is not an executable file"
    )


def test_trampoline_python_without_klayout_stops_at_the_probe(tmp_path: Path) -> None:
    log = tmp_path / "launches.log"
    python = _logging_python(tmp_path / "a venv" / "bin", log, "-S")
    klt = _script(tmp_path / "bin" / "klt", _trampoline(_exec_line(python)))
    result = _generate(tmp_path, [tmp_path / "bin"])
    _assert_refused(result, tmp_path, klt, "No module named 'klayout'")
    [probe] = log.read_text().splitlines()
    assert probe.startswith("-c import klayout.db")


@pytest.mark.parametrize(("layout", "quote"), LAYOUTS)
def test_trampoline_interpreter_is_read_without_a_launch(
    tmp_path: Path,
    interpreter: ModuleType,
    launches: _Launches,
    layout: str,
    quote: str,
) -> None:
    python = _script(_python_directory(tmp_path, layout) / "python3", "#!/bin/sh\n")
    klt = _script(tmp_path / "bin" / "klt", _trampoline(_exec_line(python, quote)))
    assert interpreter.klt_python(str(klt)) == str(python)
    assert launches.probes == []
    assert launches.execs == []


@pytest.mark.usefixtures("no_klayout")
def test_rerun_comes_from_the_interpreter_of_line_2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interpreter: ModuleType,
    launches: _Launches,
) -> None:
    """The probe and the rerun are the interpreter of line 2, by its literal
    path; the shell that would resolve a relocatable line is never started."""
    python = _script(tmp_path / "a venv" / "python3", "#!/bin/sh\n")
    _script(tmp_path / "bin" / "klt", _trampoline(_exec_line(python)))
    monkeypatch.setattr(sys, "argv", ["generate_gf180_dense_routed.py", *ARGUMENTS])
    with pytest.raises(_Launched):
        interpreter.ensure_klayout(str(GENERATOR))
    assert launches.probes == [[str(python), "-c", interpreter.PROBE]]
    [(path, arguments, _environment)] = launches.execs
    assert path == str(python)
    assert arguments == [str(python), str(GENERATOR), *ARGUMENTS]


@pytest.mark.usefixtures("no_klayout")
@pytest.mark.parametrize(("launcher", "reason"), NOT_FOLLOWED)
def test_nothing_is_started_for_a_trampoline_without_a_literal_python(
    tmp_path: Path,
    interpreter: ModuleType,
    launches: _Launches,
    launcher: str,
    reason: str,
) -> None:
    """Not the shell either, nor a Python on ``PATH``: the ``python`` a
    relocatable line names next to the launcher and a bare ``python3`` both
    exist here."""
    for name in ["python", "python3"]:
        _script(tmp_path / "bin" / name, "#!/bin/sh\n")
    klt = _script(tmp_path / "bin" / "klt", launcher)
    with pytest.raises(SystemExit) as refusal:
        interpreter.ensure_klayout(str(GENERATOR))
    assert str(klt) in str(refusal.value.code)
    assert reason in str(refusal.value.code)
    assert launches.probes == []
    assert launches.execs == []


@pytest.mark.usefixtures("no_klayout")
@pytest.mark.parametrize("quote", ["'", ""], ids=["quoted", "unquoted"])
def test_nothing_is_started_for_a_second_line_beyond_the_cap(
    tmp_path: Path, interpreter: ModuleType, launches: _Launches, quote: str
) -> None:
    python = _script(_beyond_the_cap(tmp_path) / "python3", "#!/bin/sh\n")
    line_2 = _exec_line(python, quote)
    assert len(line_2.encode()) > interpreter.SHEBANG_BYTES - len(b"#!/bin/sh\n")
    klt = _script(tmp_path / "bin" / "klt", _trampoline(line_2))
    with pytest.raises(SystemExit) as refusal:
        interpreter.ensure_klayout(str(GENERATOR))
    assert str(klt) in str(refusal.value.code)
    assert NOT_A_PYTHON in str(refusal.value.code)
    assert launches.probes == []
    assert launches.execs == []
