"""What runs when a located ``ngspice`` is a launcher script (issue #11664).

``_ngspice_launcher.what_runs`` is the one reader behind the local
``engine_build`` probe and the batch worker capture (which inlines this
module's source). Every case here is a stub file pair -- a launcher script
and a separate target whose hashes are computed independently -- and nothing
executes: the question is which file the reader says runs, and when it
declines to say.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from klayout_tools._ngspice_launcher import LAUNCHER_SOURCE_MAX, what_runs

# Stand-in for a simulator: not a ``#!`` script, so the kernel runs it itself.
BINARY = b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 8 + b"ngspice build A"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file(directory: Path, name: str, data: bytes, *, mode: int = 0o755) -> Path:
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)
    return path


def _launcher(directory: Path, body: str, name: str = "ngspice") -> Path:
    return _file(directory, name, body.encode())


@pytest.fixture
def target(tmp_path) -> Path:
    return _file(tmp_path, "real/bin/ngspice", BINARY)


# --------------------------------------------------------------------------- #
# A binary, a launcher: which file runs
# --------------------------------------------------------------------------- #


def test_a_direct_binary_runs_itself(tmp_path):
    binary = _file(tmp_path, "ngspice", BINARY)

    assert what_runs(str(binary)) == ("binary", ())
    assert what_runs(str(tmp_path / "missing")) == (None, None)


def test_a_symlink_to_a_binary_is_the_binary(tmp_path, target):
    link = tmp_path / "ngspice"
    link.symlink_to(target)

    assert what_runs(str(link)) == ("binary", ())


def test_the_reported_launcher_names_its_target(tmp_path, target):
    launcher = _launcher(
        tmp_path,
        f"#!/bin/sh\nSPICE_LIB_DIR=/opt/spice\nexport SPICE_LIB_DIR\n"
        f'exec "{target}" "$@"\n',
    )

    assert what_runs(str(launcher)) == ("launcher", (str(target),))
    assert _digest(launcher.read_bytes()) != _digest(target.read_bytes())


def test_a_symlink_to_a_launcher_is_the_launcher(tmp_path, target):
    launcher = _launcher(
        tmp_path, f'#!/bin/sh\nexec "{target}"\n', name="real/bin/wrapper"
    )
    link = tmp_path / "bin/ngspice"
    link.parent.mkdir(parents=True)
    link.symlink_to(launcher)

    assert what_runs(str(link)) == ("launcher", (str(target),))


@pytest.mark.parametrize(
    "shebang",
    [
        "#!/bin/sh",
        "#!/bin/sh -x",
        "#!/bin/bash",
        "#!/usr/bin/env sh",
        "#!/usr/bin/env -S bash -x",
        "#!/usr/bin/env -i PATH=/usr/bin:/bin /bin/dash",
        "#!/bin/dash\n",
    ],
)
def test_posix_shell_interpreters_are_read(tmp_path, target, shebang):
    launcher = _launcher(tmp_path, f'{shebang}\nexec "{target}" "$@"\n')

    assert what_runs(str(launcher)) == ("launcher", (str(target),))


@pytest.mark.parametrize(
    "shebang",
    [
        "#!/usr/bin/env python3",
        "#!/usr/bin/python3",
        "#!/bin/zsh",
        "#!/usr/bin/env zsh -f",
        "#!/bin/csh",
        "#!/bin/fish",
        "#!/usr/bin/env -u X",
        "#!/usr/bin/env",
        "#!/usr/bin/env -i",
        "#!",
        "#!/ 'unbalanced",
        "#!/bin/sh script-name",
    ],
)
def test_any_other_interpreter_leaves_the_target_unknown(tmp_path, target, shebang):
    """A script klt's reader does not model is a launcher whose target it
    must not guess, however plainly the exec is written."""
    launcher = _launcher(tmp_path, f'{shebang}\nexec "{target}" "$@"\n')

    assert what_runs(str(launcher)) == ("launcher", None)


@pytest.mark.parametrize(
    "shebang",
    [
        "#!/bin/sh -e",
        "#!/bin/sh -eu",
        "#!/bin/bash -n",
        "#!/bin/bash -t",
        "#!/bin/bash -o pipefail",
        "#!/usr/bin/env -S bash -eu",
        "#!/usr/bin/env -S sh -e",
    ],
)
def test_an_interpreter_option_that_can_end_the_shell_leaves_the_target_unknown(
    tmp_path, target, shebang
):
    """``errexit`` and ``nounset`` make a line this reader calls harmless
    into the shell's exit before the exec; ``noexec`` and ``onecmd`` skip
    or stop it outright. A ``#!`` line carries them like a ``set``."""
    launcher = _launcher(
        tmp_path,
        f'{shebang}\nexport HOME=/nowhere\nexec "{target}" "$1"\n',
    )

    assert what_runs(str(launcher)) == ("launcher", None)


# --------------------------------------------------------------------------- #
# What the reader declines to vouch for
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("lines", "why"),
    [
        (["R=/opt/ngspice-47p1/bin", 'exec "$R/ngspice" "$@"'], "a variable"),
        (['exec "${REAL:-/opt/ngspice}" "$@"'], "a parameter expansion"),
        (['exec `which ngspice` "$@"'], "a command substitution"),
        (["if [ -x /opt/a ]; then exec /opt/a; fi", "exec /opt/b"], "a conditional"),
        (['case "$1" in -v) exec /opt/a ;; esac', "exec /opt/b"], "a case"),
        (['for d in /opt/a /opt/b; do exec "$d"; done'], "a loop"),
        (["exec /opt/a", "exec /opt/b"], "two execs"),
        (["exec /opt/a; exec /opt/b"], "two execs on one line"),
        (["[ -x /opt/a ] && exec /opt/a"], "a conditional list"),
        (["exec /opt/a || exec /opt/b"], "an or-list"),
        (['exec ngspice-47p1 "$@"'], "a PATH lookup"),
        (['exec ./ngspice "$@"'], "a relative path"),
        (['exec ~/ngspice "$@"'], "a tilde"),
        (['exec /opt/*/bin/ngspice "$@"'], "a glob"),
        (['exec /opt/ngspice "$@" 2>/dev/null'], "a redirection"),
        (["exec 2>/dev/null"], "a redirection"),
        (['exec /opt/ngspice "$@" | cat'], "a pipeline"),
        (['exec /opt/ngspice "$@" &'], "a background job"),
        (["(exec /opt/a)"], "a subshell"),
        (["{ exec /opt/a; }"], "a group"),
        (["run() { exec /opt/a; }", "exec /opt/b"], "a function"),
        (["exec /opt/ngspice \\", '  "$@"'], "a continuation"),
        ([". /etc/ngspice-env", "exec /opt/ngspice"], "a sourced file"),
        (["source /etc/ngspice-env", "exec /opt/ngspice"], "a sourced file"),
        (["exit 0", "exec /opt/ngspice"], "an exit before the exec"),
        (["cd /opt && exec /opt/ngspice"], "a command before the exec"),
        (["echo starting; exec /opt/ngspice"], "a command before the exec"),
        (["exec /opt/ngspice; exit 0"], "a command after the exec"),
        (['trap "exec /opt/a" EXIT', "exec /opt/b"], "a trap"),
        (["eval exec /opt/ngspice"], "an eval"),
        (["FOO=bar /opt/helper", "exec /opt/ngspice"], "an env-prefixed command"),
        (['exec "$@"'], "a positional"),
        (["exec env", "exec /opt/ngspice"], "bare env replaces the process"),
        (["exec env FOO=bar", "exec /opt/ngspice"], "env naming no command"),
        (['exec env -u PATH /opt/ngspice "$@"'], "an env option's argument"),
        (
            ['exec env -S "/opt/ngspice --flag" "$@"'],
            "env -S splits the one word after it",
        ),
        (['exec env -C /opt /opt/ngspice "$@"'], "env -C takes the word after it"),
        (['exec env -0 /opt/ngspice "$@"'], "an env option klt does not model"),
        (['exec /opt/ngspice "${HOME:?}"'], "an expansion that can end the shell"),
        (
            ["HOME=${HOME:?} # moved", "exec /opt/ngspice"],
            "an assignment that can end the shell",
        ),
        (["HOME=$REAL_HOME", "exec /opt/ngspice"], "an assignment with a variable"),
        (
            ["export HOME=`echo /x`", "exec /opt/ngspice"],
            "an export with a substitution",
        ),
        (["set -e", "export HOME=/nowhere", "exec /opt/ngspice"], "errexit"),
        (["set -u", 'exec /opt/ngspice "$1"'], "nounset"),
        (["set -n", "exec /opt/ngspice"], "noexec"),
        (["set -t", "export A=b", "exec /opt/ngspice"], "onecmd"),
        (["set -o errexit", "exec /opt/ngspice"], "errexit, spelled out"),
        (["set -o nounset", "exec /opt/ngspice"], "nounset, spelled out"),
        (["set -o pipefail", "exec /opt/ngspice"], "a set option klt does not model"),
        (['exec /opt/ngspice "unbalanced'], "an unbalanced quote"),
        (["export PATH=/x:$PATH FOO"], "an export with an operator in it"),
    ],
)
def test_what_cannot_be_read_with_certainty_is_unknown(tmp_path, lines, why):
    launcher = _launcher(tmp_path, "#!/bin/sh\n" + "\n".join(lines) + "\n")

    assert what_runs(str(launcher)) == ("launcher", None), why


@pytest.mark.parametrize(
    "body",
    [
        "# nothing but a comment",
        "export SPICE_LIB_DIR=/opt/spice/share/ngspice",
        "SPICE_LIB_DIR=/opt/spice/share/ngspice\nexport SPICE_LIB_DIR",
        "export SPICE_LIB_DIR PATH",
        "set +euo pipefail",
        "set -f; set -- a b",
        "unset SPICE_LIB_DIR",
        "# comment\n\n   \n",
        "",
    ],
)
def test_a_launcher_that_runs_nothing_has_no_target(tmp_path, body):
    launcher = _launcher(tmp_path, "#!/bin/sh\n" + body + "\n")

    assert what_runs(str(launcher)) == ("launcher", None)


# --------------------------------------------------------------------------- #
# What the reader accepts around the exec
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "body",
    [
        'export A=b; exec "{target}" "$@"',
        'A=b B=c exec "{target}" "$@"',
        'set -f\nA=b\nexec "{target}" "$@"',
        'set +e +u\nA=b\nexec "{target}" "$1"',
        'exec   "{target}"   --flag  -o out.raw',
        'exec "{target}" "$@";',
        'exec "{target}" "$@" # trailing comment',
        'exec env "{target}" "$@"',
        'exec env -i "{target}" "$@"',
        'exec env -i SPICE_LIB_DIR=/x "{target}" "$@"',
        'exec env -- FOO=bar "{target}" "$@"',
        'exec env --ignore-environment "{target}"',
        "# a comment\n\nexport A=b\nexec {target}\n# after\n",
        'exec "{target}" $@ --option="quoted value"',
        'export A=b C=d\nexec "{target}" "$@"\n\n\n',
        'export A="b;c"\nexec "{target}"',
        'A="x#y" B="#z"; exec "{target}"',
        'exec "{target}" "# not a comment" a#b',
        'export A=b # ends here ; rm -rf /\nexec "{target}"',
    ],
)
def test_harmless_lines_around_the_exec_keep_it_readable(tmp_path, target, body):
    launcher = _launcher(tmp_path, "#!/bin/sh\n" + body.format(target=target) + "\n")

    assert what_runs(str(launcher)) == ("launcher", (str(target),))


def test_a_hash_inside_the_program_word_is_a_literal(tmp_path):
    """A tokenizer left to itself starts a comment at any ``#``; the shell
    only at one that begins a word, so the file named is ``ngspice#47``."""
    target = _file(tmp_path, "real/bin/ngspice#47", BINARY)
    launcher = _launcher(tmp_path, f'#!/bin/sh\nexec "{target}" "$@" # and here\n')

    assert what_runs(str(launcher)) == ("launcher", (str(target),))


@pytest.mark.parametrize(
    "lines",
    [
        ['exec "#not-a-comment" "{target}"'],
        [r"exec \#x {target}"],
        ['exec "{target}" # a comment \\', "exec /opt/other"],
    ],
)
def test_a_quoted_or_escaped_hash_is_a_word_not_a_comment(tmp_path, target, lines):
    """The shell runs no ``{target}`` here, so the reader must not say it does:
    the first two name a program that is not an absolute path, and the third
    ends its comment at the newline, leaving two execs."""
    launcher = _launcher(
        tmp_path, "#!/bin/sh\n" + "\n".join(lines).format(target=target) + "\n"
    )

    assert what_runs(str(launcher)) == ("launcher", None)


def test_a_backslash_inside_a_comment_does_not_continue_the_line(tmp_path, target):
    """A comment ends at its newline whatever precedes that, so the next
    line is a command of its own -- here the exec, not part of the comment."""
    launcher = _launcher(
        tmp_path, f'#!/bin/sh\nexport A=b # not a continuation \\\nexec "{target}"\n'
    )

    assert what_runs(str(launcher)) == ("launcher", (str(target),))


# --------------------------------------------------------------------------- #
# Chains, limits, unreadable files
# --------------------------------------------------------------------------- #


def test_the_chain_is_followed_through_further_launchers(tmp_path, target):
    inner = _launcher(
        tmp_path, f'#!/bin/sh\nexec "{target}" "$@"\n', name="real/bin/wrapper"
    )
    outer = _launcher(tmp_path, f'#!/bin/sh\nexec "{inner}" "$@"\n')

    assert what_runs(str(outer)) == ("launcher", (str(inner), str(target)))


@pytest.mark.parametrize("launchers", [1, 2, 3, 6, 7])
def test_a_chain_up_to_the_limit_is_read(tmp_path, target, launchers):
    """``launchers`` scripts deep (the resolved one included) is read whole:
    each hop is one read, and the file it ends at one more."""
    chain = [str(target)]
    previous = target
    for index in range(launchers):
        previous = _launcher(
            tmp_path, f'#!/bin/sh\nexec "{previous}"\n', name=f"l{index}/ngspice"
        )
        chain.insert(0, str(previous))

    assert what_runs(str(previous)) == ("launcher", tuple(chain[1:]))


def test_a_chain_longer_than_the_limit_is_unknown(tmp_path, target):
    previous = target
    for index in range(8):
        previous = _launcher(
            tmp_path, f'#!/bin/sh\nexec "{previous}"\n', name=f"l{index}/ngspice"
        )

    assert what_runs(str(previous)) == ("launcher", None)


def test_a_chain_that_ends_unknown_is_unknown(tmp_path, target):
    unknown = _launcher(
        tmp_path, '#!/bin/sh\nexec "$(dirname "$0")/ngspice"\n', name="shim"
    )
    outer = _launcher(tmp_path, f'#!/bin/sh\nexec "{unknown}"\n')

    assert what_runs(str(outer)) == ("launcher", None)


def test_a_cycle_is_unknown(tmp_path):
    a = tmp_path / "a"
    b = _launcher(tmp_path, f'#!/bin/sh\nexec "{a}"\n', name="b")
    _launcher(tmp_path, f'#!/bin/sh\nexec "{b}"\n', name="a")

    assert what_runs(str(a)) == ("launcher", None)


def test_a_determinable_target_need_not_exist(tmp_path):
    gone = tmp_path / "removed" / "bin" / "ngspice"
    launcher = _launcher(tmp_path, f'#!/bin/sh\nexec "{gone}" "$@"\n')

    assert what_runs(str(launcher)) == ("launcher", (str(gone),))


def test_an_oversized_script_is_not_read(tmp_path, target):
    launcher = _launcher(
        tmp_path,
        "#!/bin/sh\n# " + "x" * LAUNCHER_SOURCE_MAX + f'\nexec "{target}"\n',
    )

    assert what_runs(str(launcher)) == ("launcher", None)


def test_a_script_exactly_at_the_limit_is_read(tmp_path, target):
    head, tail = "#!/bin/sh\n# ", f'\nexec "{target}"\n'
    launcher = _launcher(
        tmp_path, head + "x" * (LAUNCHER_SOURCE_MAX - len(head) - len(tail)) + tail
    )
    assert os.path.getsize(launcher) == LAUNCHER_SOURCE_MAX

    assert what_runs(str(launcher)) == ("launcher", (str(target),))


def test_an_unreadable_file_has_no_kind(tmp_path):
    launcher = _file(tmp_path, "ngspice", b"#!/bin/sh\nexec /opt/ngspice\n", mode=0o000)
    if os.access(launcher, os.R_OK):
        pytest.skip("this user reads anything")

    assert what_runs(str(launcher)) == (None, None)


def test_crlf_and_non_utf8_bytes_do_not_hide_an_exec(tmp_path, target):
    launcher = _file(
        tmp_path,
        "ngspice",
        f'#!/bin/sh\r\n# caf\xe9\r\nexport A=b\r\nexec "{target}" "$@"\r\n'.encode(
            "latin-1"
        ),
    )

    assert what_runs(str(launcher)) == ("launcher", (str(target),))
