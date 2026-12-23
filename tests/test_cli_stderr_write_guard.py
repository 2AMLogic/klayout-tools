"""No ``klt`` command module writes a stderr diagnostic unguarded (issue #10342).

``print(..., file=sys.stderr)`` and ``sys.stderr.write(...)`` raise
``BrokenPipeError`` once whatever read stderr has gone, and the interpreter's
shutdown flush of the stream then fails as well: the command exits ``120``
in place of its documented code. The CLI layer reports through
``output.emit_error`` (errors) and ``_broken_pipe.print_diagnostic``
(everything else), which drop an undeliverable line and keep the exit code.

Issues #10317 and #10342 each found the leftover direct writes by reading the
tree. This test walks the AST instead, so a re-introduced one fails CI.
"""

from __future__ import annotations

import ast
from pathlib import Path

import klayout_tools.cli

#: The module that writes to ``sys.stderr`` itself: it delivers the error
#: envelope, inside ``ignore_closed_stderr``.
_GUARDED_WRITERS = {"_error_envelope.py"}


def direct_stderr_writes(source: str) -> list[int]:
    """Line numbers of the ``print(..., file=sys.stderr)`` and
    ``sys.stderr.write(...)`` calls in ``source``."""
    lines = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        streams = [keyword.value for keyword in node.keywords if keyword.arg == "file"]
        if isinstance(node.func, ast.Attribute) and node.func.attr in (
            "write",
            "writelines",
        ):
            streams.append(node.func.value)
        if any(ast.unparse(stream) == "sys.stderr" for stream in streams):
            lines.append(node.lineno)
    return sorted(lines)


def test_the_walker_sees_each_spelling_of_a_direct_write():
    source = (
        "import sys\n"
        "print('a', file=sys.stderr)\n"
        "sys.stderr.write('b')\n"
        "print(\n"
        "    'c',\n"
        "    file=sys.stderr,\n"
        ")\n"
        "sys.stderr.writelines(['d'])\n"
        "print('to stdout')\n"
        "sys.stdout.write('to stdout')\n"
        "print_diagnostic('guarded')\n"
    )

    assert direct_stderr_writes(source) == [2, 3, 4, 8]


def test_cli_modules_write_stderr_diagnostics_through_the_guarded_helpers():
    cli = Path(klayout_tools.cli.__file__).parent
    offenders = [
        f"{path.relative_to(cli).as_posix()}:{line}"
        for path in sorted(cli.rglob("*.py"))
        if path.name not in _GUARDED_WRITERS
        for line in direct_stderr_writes(path.read_text(encoding="utf-8"))
    ]

    assert offenders == [], (
        "direct stderr write(s) in klayout_tools/cli: report an error with "
        "output.emit_error and any other diagnostic with "
        "_broken_pipe.print_diagnostic, so a closed stderr reader cannot "
        "replace the exit code with 120"
    )
