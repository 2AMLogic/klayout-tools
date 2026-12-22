"""An unquoted ``.include`` target is the first token after the keyword, as
ngspice reads it (issue #10343,
``src/klayout_tools/sim_staging_directives.py``).

The off-host stager used to take the whole rest of an unquoted ``.include``
line for the filename. ngspice loads only the first whitespace-delimited
token, so a trailing ``* c`` made it ship a decoy file of that name (or
refuse a deck that runs locally), a glued ``$c`` made it record a bogus
``env_var`` target for the runner, and ``.include sub dir/x.inc`` shipped a
file the local run never loads. A directive behind a UTF-8 BOM was not
matched at all, so its dependency went unshipped.

Like ``test_sim_staging_directives.py``, whose fixtures these reuse,
everything here is path resolution and line rewriting over files in
``tmp_path``; one live ``ngspice`` pin (skipped when ngspice is absent)
holds the premise the fix rests on.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools import sim_staging as st
from klayout_tools.sim_local_closure import local_closure
from test_sim_staging import _job, _materialize, _stage, _write

needs_ngspice = pytest.mark.skipif(
    shutil.which("ngspice") is None, reason="ngspice absent"
)

#: The issue's three deck lines: none of the suffixes is a comment under the
#: shared rule, and ngspice reads the one filename before each of them.
ISSUE_LINES = [".include x.inc * c", ".include x.inc // c", ".include x.inc $c"]

#: ``(deck line, staged netlist line)``: the first token is the target and
#: everything after it, whitespace included, is kept as written.
SUFFIXED = [
    (".include x.inc * c", '.include "x.inc" * c'),
    (".include x.inc // c", '.include "x.inc" // c'),
    (".include x.inc $c", '.include "x.inc" $c'),
    (".inc x.inc\t* c", '.inc "x.inc"\t* c'),
    (".Include x.inc   $c  ", '.Include "x.inc"   $c  '),
]

_ONE_KILOHM = "5.000000e-01"  # v(out) of the divider below with res = 1k
_TWO_KILOHMS = "6.666667e-01"  # ... with res = 2k


def _suffix(line: str) -> str:
    """The rest of ``line`` after its target: the name of the decoy the
    stager used to read the whole line as."""
    return line.split(None, 1)[1]


def _decoy_directory(tmp_path: Path, line: str) -> Path:
    """``x.inc`` at 1 kOhm and, where a file can carry the name, the decoy
    ``_suffix(line)`` at 2 kOhm. None can for ``x.inc // c``: the kernel
    folds ``//`` into one separator, so the old stager refused that line
    outright instead of shipping a decoy."""
    _write(tmp_path, "x.inc", ".param res=1k\n")
    decoy = _suffix(line)
    if "//" not in decoy:
        with open(os.path.join(str(tmp_path), decoy), "w") as handle:
            handle.write(".param res=2k\n")
    return tmp_path


def _deck(line: str, tail: str = "") -> str:
    return f"* tb\n{line}\nV1 in 0 1\nR1 in out 1k\nR2 out 0 {{res}}\n{tail}"


@pytest.mark.parametrize("line, rewritten", SUFFIXED)
def test_unquoted_target_is_the_first_token_and_the_suffix_stays(
    tmp_path, line, rewritten
):
    """The decoy is what the whole rest of the line names; ngspice loads
    ``x.inc``, so that is the file that ships, and nothing is left to the
    executing host."""
    _decoy_directory(tmp_path, line)
    netlist = _write(tmp_path, "tb.spice", _deck(line))

    staged = _stage(netlist)

    assert [item.local_path for item in staged.includes] == [str(tmp_path / "x.inc")]
    assert staged.host_resolved == ()
    assert staged.host_resolved_detail == ()
    assert staged.netlist.content == _deck(rewritten)


@pytest.mark.parametrize("backend", ["remote", "batch"])
@pytest.mark.parametrize("line", ISSUE_LINES)
def test_stage_sim_job_ships_the_first_token_for_either_backend(
    tmp_path, backend, line
):
    _decoy_directory(tmp_path, line)
    netlist = _write(tmp_path, "tb.spice", _deck(line))

    job = _job({"models": {"pdk": "sky130A"}}, netlist, tmp_path, backend=backend)

    assert [item.staged_name for item in job.netlist.includes] == ["x.inc"]
    assert job.netlist.host_resolved == ()
    assert job.netlist.host_resolved_detail == ()


def test_unquoted_target_with_a_space_names_the_token_ngspice_fails_on(tmp_path):
    """``.include sub dir/x.inc`` fails in ngspice on ``sub``, before it ever
    looks for a file with a space in its name. The stager used to ship that
    file, so the off-host run passed where the local one fails."""
    _write(tmp_path / "sub dir", "x.inc", ".param res=1k\n")
    netlist = _write(tmp_path, "tb.spice", _deck(".include sub dir/x.inc"))

    with pytest.raises(st.IncludeStagingError) as excinfo:
        _stage(netlist)

    message = str(excinfo.value)
    assert message.startswith(
        f"netlist '{netlist}' line 2: `.include` target 'sub' does not resolve"
    )
    assert f"looked for '{tmp_path / 'sub'}'" in message


def test_suffix_and_line_endings_are_preserved_byte_for_byte(tmp_path):
    """Only the target changes: a CRLF ending and a final line with no
    newline come back exactly as written, suffix included."""
    _write(tmp_path, "x.inc", ".param res=1k\n")
    _write(tmp_path, "y.inc", ".param cap=1f\n")
    netlist = tmp_path / "tb.spice"
    netlist.write_bytes(
        b"* tb\r\n.include x.inc * c\r\nR1 a 0 {res}\r\n"
        b".inc y.inc // last line, no newline"
    )

    staged = _stage(netlist)

    assert staged.netlist.content.encode() == (
        b'* tb\r\n.include "x.inc" * c\r\nR1 a 0 {res}\r\n'
        b'.inc "y.inc" // last line, no newline'
    )
    assert sorted(item.staged_name for item in staged.includes) == ["x.inc", "y.inc"]


def test_env_var_target_is_host_resolved_by_its_token_alone(tmp_path, monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    netlist = _write(
        tmp_path,
        "tb.spice",
        ".include $PDK_ROOT/models.spice * baked\n.inc ${INCDIR}/b.sp ; c\n",
    )

    staged = _stage(netlist)

    assert staged.includes == ()
    assert staged.netlist.local_path == str(netlist)
    assert staged.host_resolved_detail == (
        ("$PDK_ROOT/models.spice", "env_var"),
        ("${INCDIR}/b.sp", "env_var"),
    )


@pytest.mark.parametrize(
    "line, directory, name",
    [
        ('.include "weird dir/x y;c.inc" $ c', "weird dir", "x y;c.inc"),
        ('.include "weird dir/x y.inc" ; c', "weird dir", "x y.inc"),
        (".include 'weird dir/x y.inc' $ c", "weird dir", "x y.inc"),
        (".include O'Brien.inc * c", "", "O'Brien.inc"),
    ],
)
def test_quoted_and_apostrophe_targets_keep_their_reading(
    tmp_path, line, directory, name
):
    """Controls: a quoted filename keeps its own ``;``/space, and an
    apostrophe inside a bare one is part of the first token."""
    _write(tmp_path / directory, name, "* dut\n")
    netlist = _write(tmp_path, "tb.spice", f"{line}\n")

    staged = _stage(netlist)

    assert [item.local_path for item in staged.includes] == [
        str(tmp_path / directory / name)
    ]
    assert staged.host_resolved_detail == ()


def test_include_behind_a_utf8_bom_is_staged_and_the_bom_stays(tmp_path):
    """ngspice 47 skips a UTF-8 BOM at the start of an included file, so its
    first-line ``.include`` is a directive (46 fails on the line). The BOM
    is ignored for the match and written back unchanged."""
    _write(tmp_path, "leaf.spice", ".subckt leaf a b\n.ends\n")
    parent = tmp_path / "parent.inc"
    parent.write_bytes(
        b"\xef\xbb\xbf" + b".include leaf.spice $ the leaf\n.subckt mid a b\n"
    )
    netlist = _write(tmp_path, "tb.spice", ".include parent.inc\n")

    staged = _stage(netlist)

    assert sorted(item.staged_name for item in staged.includes) == [
        "leaf.spice",
        "parent.inc",
    ]
    mid = next(i for i in staged.includes if i.staged_name == "parent.inc")
    assert (
        mid.content.encode()
        == b'\xef\xbb\xbf.include "leaf.spice" $ the leaf\n.subckt mid a b\n'
    )
    assert staged.host_resolved_detail == ()


@pytest.mark.parametrize("line", ISSUE_LINES)
def test_local_closure_reads_the_same_first_token(tmp_path, line):
    """The local resume-key walker shares the rewrite, so it must pick the
    file a local ngspice reads and leave nothing for a host to resolve."""
    _decoy_directory(tmp_path, line)
    (tmp_path / "body.spice").write_text(f"{line}\n")

    staged = local_closure(str(tmp_path / "body.spice"))

    assert [item.local_path for item in staged.includes] == [str(tmp_path / "x.inc")]
    assert staged.host_resolved_detail == ()


def _ngspice_output(deck: Path) -> str:
    result = subprocess.run(
        ["ngspice", "-b", str(deck)],
        capture_output=True,
        text=True,
        timeout=120,
        env=dict(os.environ),
        cwd=str(deck.parent),
        check=False,
    )
    return result.stdout + result.stderr


@needs_ngspice
@pytest.mark.parametrize("line", ISSUE_LINES)
def test_ngspice_loads_the_same_file_from_the_deck_and_the_staged_tree(tmp_path, line):
    """Measured, on whatever ngspice is installed: the deck as written
    reads 1 kOhm from ``x.inc`` (not 2 kOhm from the decoy), and so does the
    staged tree run from its own directory, where the decoy is not."""
    source = _decoy_directory(tmp_path / "source", line)
    netlist = _write(source, "tb.spice", _deck(line, ".op\n.print v(out)\n.end\n"))
    staged = _stage(netlist)

    assert _ONE_KILOHM in _ngspice_output(netlist)
    assert [item.staged_name for item in staged.includes] == ["x.inc"]

    job = tmp_path / "job"
    _materialize(staged, job)
    output = _ngspice_output(job / "netlist.cir")

    assert _ONE_KILOHM in output
    assert _TWO_KILOHMS not in output
