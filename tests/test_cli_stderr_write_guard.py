"""Nothing in ``klayout_tools`` writes to stderr unguarded (issues #10342, #10414).

``print(..., file=sys.stderr)`` and ``sys.stderr.write(...)`` raise
``BrokenPipeError`` once whatever read stderr has gone, and the interpreter's
shutdown flush of the stream then fails as well: the command exits ``120``
in place of its documented code. The package reports through
``output.emit_error`` (errors), ``_broken_pipe.print_diagnostic`` (every other
line) and ``_broken_pipe.print_best_effort`` (progress that must never fail
or hold up the run), which drop an undeliverable line and keep the exit code.

Issues #10317, #10342 and #10414 each found the leftover direct writes by
reading the tree. This test walks the AST instead, so a re-introduced one
fails CI. Issue #10414 also found writers no search for a direct write shows:
``json.dump(..., sys.stderr)``, ``shutil.copyfileobj(capture, sys.stderr)``
and a timer that keeps ``sys.stderr`` as ``self._stream`` and prints to that.
So the walker reports every place ``sys.stderr`` is written to **or handed
on**, and each such place has to be in :data:`_GUARDED`.

What it cannot see: a new unguarded write through a stream an allowlisted
function already took (``print(..., file=self._stream)`` in a second method
of that timer), and stderr reached under another name (``sys.__stderr__``,
``from sys import stderr``, descriptor ``2``).
``tests/test_library_stderr_closed_reader.py`` runs the existing writers of
the first kind against a closed reader.
"""

from __future__ import annotations

import ast
from pathlib import Path

import klayout_tools

#: Where the package may write to ``sys.stderr`` or hand it on, by module and
#: enclosing function, and what keeps each safe once the reader has gone.
_GUARDED = {
    ("_bounded_call.py", "_flush_std_streams"): (
        "only flushes before fork; silences a broken pipe and drops other flush errors"
    ),
    ("_broken_pipe.py", "ensure_stderr"): "opens the null device for a missing stderr",
    ("_broken_pipe.py", "print_diagnostic"): "writes inside ignore_closed_stderr",
    ("_broken_pipe.py", "print_best_effort"): (
        "writes past the buffer without waiting; silences the stream on EPIPE"
    ),
    ("_process_output.py", "discard_process_output"): (
        "writes nothing of its own to it: its flushes drop OSError, and the one "
        "made while fd 2 is the null device drains what a gone reader left buffered"
    ),
    ("_c_stdout.py", "native_stdout_to_stderr"): "copies inside ignore_closed_stderr",
    # Stdlib-only so a chip repo can vendor the file: it inlines the remedy.
    ("artifact_verify.py", "_stderr_line"): "silences stderr on EPIPE",
    # Stdlib-only because the job command embeds the program's source.
    ("_deck_thread_pin_program.py", "_stderr_line"): "silences stderr on EPIPE",
    ("cli/_error_envelope.py", "write_error"): "writes inside ignore_closed_stderr",
    ("cli/_lvs_interrupt_cmd.py", "_write_stderr"): (
        "checks accepts_line, writes with print_best_effort and silences a full "
        "stream before the SIGINT traceback"
    ),
    ("cli/parser.py", "_no_subcommand_handler._handler"): (
        "DocArgumentParser._print_message prints inside ignore_closed_stderr"
    ),
    ("cli/power_cmd.py", "run"): (
        "hands it to run_power as the progress stream; SolveProgress._emit asks "
        "accepts_line, then writes it with print_best_effort"
    ),
    ("cli/pex_cmd.py", "_fail"): (
        "finish_progress_line drops EPIPE; emit_error, next, silences the stream"
    ),
    ("extract_progress.py", "StageTimer.__init__"): (
        "the default stream; StageTimer._emit writes it with print_best_effort"
    ),
    ("lvs_timeout.py", "_beat"): (
        "asks accepts_line about the stream, then writes it with print_best_effort"
    ),
    ("pex_measure_stderr.py", "StderrForwarder.__init__"): (
        "the forwarder's sink, which it silences on EPIPE"
    ),
}

#: ``sys.stderr.<one of these>`` is a write; any other attribute asks the
#: stream something (``isatty()``, ``fileno()``) or flushes it.
_WRITING_ATTRIBUTES = {"write", "writelines", "buffer"}


def _is_sys_stderr(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "stderr"
        and isinstance(node.value, ast.Name)
        and node.value.id == "sys"
    )


def _only_asks(parent: ast.AST) -> bool:
    """Whether ``parent`` uses the ``sys.stderr`` beneath it without writing
    to it or passing it on: ``sys.stderr.isatty()``, ``sys.stderr is None``."""
    if isinstance(parent, ast.Attribute):
        return parent.attr not in _WRITING_ATTRIBUTES
    return isinstance(parent, ast.Compare)


def stderr_uses(source: str) -> list[tuple[int, str]]:
    """``(line, enclosing function)`` for each place ``source`` writes to
    ``sys.stderr`` or hands the stream on: as an argument (``file=`` included),
    a default, or the value of an assignment."""
    uses = []

    def visit(node: ast.AST, scope: tuple[str, ...]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scope = (*scope, node.name)
        for child in ast.iter_child_nodes(node):
            if _is_sys_stderr(child) and not _only_asks(node):
                uses.append((child.lineno, ".".join(scope) or "<module>"))
            visit(child, scope)

    visit(ast.parse(source), ())
    return sorted(uses)


def test_the_walker_sees_each_way_of_reaching_stderr():
    source = (
        "import sys\n"
        "print('a', file=sys.stderr)\n"
        "sys.stderr.write('b')\n"
        "print(\n"
        "    'c',\n"
        "    file=sys.stderr,\n"
        ")\n"
        "sys.stderr.writelines(['d'])\n"
        "sys.stderr.buffer.write(b'e')\n"
        "def narrate(stream=None):\n"
        "    stream = stream if stream is not None else sys.stderr\n"
        "    print('f', file=stream)\n"
        "class Timer:\n"
        "    def report(self, sink=sys.stderr):\n"
        "        json.dump({}, sys.stderr)\n"
        "if sys.stderr is not None and sys.stderr.isatty():\n"
        "    sys.stderr.flush()\n"
        "print('to stdout')\n"
        "sys.stdout.write('to stdout')\n"
        "print_diagnostic('guarded')\n"
    )

    assert stderr_uses(source) == [
        (2, "<module>"),
        (3, "<module>"),
        (6, "<module>"),
        (8, "<module>"),
        (9, "<module>"),
        (11, "narrate"),
        (14, "Timer.report"),
        (15, "Timer.report"),
    ]


def test_the_package_reaches_stderr_only_through_the_guarded_writers():
    package = Path(klayout_tools.__file__).parent
    uses = [
        (path.relative_to(package).as_posix(), line, function)
        for path in sorted(package.rglob("*.py"))
        for line, function in stderr_uses(path.read_text(encoding="utf-8"))
    ]

    offenders = [
        f"{module}:{line} ({function})"
        for module, line, function in uses
        if (module, function) not in _GUARDED
    ]
    assert offenders == [], (
        "sys.stderr written to, or handed on, outside the guarded writers: "
        "report an error with output.emit_error, any other line with "
        "_broken_pipe.print_diagnostic and progress that must never fail the "
        "run with _broken_pipe.print_best_effort, so a closed stderr reader "
        "cannot replace the exit code with 120"
    )
    # An entry nothing uses would excuse the next function of that name.
    unused = set(_GUARDED) - {(module, function) for module, _, function in uses}
    assert unused == set()
