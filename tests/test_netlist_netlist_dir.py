"""`klt netlist` refuses a deck that names its temporary netlist directory.

A symbol's ``spice_sym_def`` may include a file through ``$netlist_dir``, the
directory xschem writes into. ``klt netlist`` points that at a private
temporary directory and removes it before returning, so such a deck names a
directory that does not exist, on a path that is new on every run (issue
#10777). xschem also reads the include from that directory while netlisting,
to take the pin order from its ``.subckt`` line; the directory is empty, so
the pin order comes from the symbol instead.

The stubs are the ones the issue asks for: a stub ``xschem`` that writes its
output directory's path into the deck, as xschem expands ``$netlist_dir``.
The stub contract and helpers are shared with ``test_netlist.py``.
"""

from __future__ import annotations

import json
import os
import tempfile

import pytest

from helpers.netlist_batch_fakes import _make_fake, _make_repo
from klayout_tools import netlist_diagnostics
from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError, run_netlist
from test_netlist import _STUB_PREAMBLE, _write_schematic, _write_stub
from test_netlist_batch import _argv, _status

CODE = "netlist_dir_leak"

#: The issue's case: the top deck includes a file through the netlist
#: directory, in the form ``-o`` gave it.
_LEAKING_DECK = r"""
printf '** sch_path: block.sch\n.include %s/amp.txt\n.end\n' "$out_dir" \
  > "$out_dir/$stem.spice"
exit 1
"""

#: The same deck with the directory in its resolved form: what xschem writes
#: when the temporary directory is reached through a symbolic link.
_RESOLVED_LEAKING_DECK = r"""
dir=$(cd "$out_dir" && pwd -P)
printf '** sch_path: block.sch\n.include %s/amp.txt\n.end\n' "$dir" \
  > "$out_dir/$stem.spice"
exit 1
"""

#: A split export whose top deck is clean and whose sibling names the
#: directory. With ``-o`` the sibling is omitted from the delivery.
_SPLIT_LEAKING_SIBLING = r"""
printf '.subckt block a\n.ends\n' > "$out_dir/$stem.spice"
printf '.include %s/amp.txt\n' "$out_dir" > "$out_dir/amp.spice"
exit 1
"""

#: What xschem prints on stdout when it cannot open a symbol's include.
_INCLUDE_REPORT = (
    'echo "has_included_subcircuit: error opening file $out_dir/amp.txt: '
    'couldn\'t open \\"$out_dir/amp.txt\\": no such file or directory"'
)


def _with_report(stub: str) -> str:
    """Add the stdout line xschem prints for an include it could not open."""
    return stub.replace("exit 1", _INCLUDE_REPORT + "\nexit 1")


@pytest.fixture
def schematic(tmp_path, monkeypatch) -> str:
    monkeypatch.setenv("ARGV_LOG", str(tmp_path / "argv"))
    return _write_schematic(tmp_path)


def _error(capsys) -> dict:
    captured = capsys.readouterr()
    assert captured.out == ""
    return json.loads(captured.err)["error"]


def test_generate_refuses_the_deck_before_writing(tmp_path, schematic, capsys):
    output = tmp_path / "out" / "block.spice"

    assert (
        main(
            [
                "netlist",
                schematic,
                "-o",
                str(output),
                "--xschem-binary",
                _write_stub(tmp_path, _STUB_PREAMBLE + _LEAKING_DECK),
                "--format",
                "json",
            ]
        )
        == 1
    )

    error = _error(capsys)
    assert error["code"] == CODE
    message = error["message"]
    assert "line 2" in message
    assert "/klt-netlist-" in message and "/amp.txt" in message
    assert "$netlist_dir" in message
    assert "pin order" in message and "Nothing was written" in message
    assert not output.exists()


def test_the_deck_is_reported_when_xschem_reports_the_include_too(
    tmp_path, schematic, capsys
):
    """The issue's run: the deck names the directory and xschem's stdout
    says it could not open the include. The deck is what the message names."""
    assert (
        main(
            [
                "netlist",
                schematic,
                "-o",
                str(tmp_path / "block.spice"),
                "--xschem-binary",
                _write_stub(tmp_path, _with_report(_STUB_PREAMBLE + _LEAKING_DECK)),
                "--format",
                "json",
            ]
        )
        == 1
    )

    message = _error(capsys)["message"]
    assert "the netlist names" in message and "line 2" in message


def test_check_fails_with_the_cause_instead_of_drifting(tmp_path, schematic, capsys):
    output = tmp_path / "block.spice"
    committed = ".include old/klt-netlist-old/amp.txt\n.end\n"
    output.write_text(committed)

    assert (
        main(
            [
                "netlist",
                schematic,
                "-o",
                str(output),
                "--check",
                "--xschem-binary",
                _write_stub(tmp_path, _STUB_PREAMBLE + _LEAKING_DECK),
                "--format",
                "json",
            ]
        )
        == 1
    )

    assert _error(capsys)["code"] == CODE
    assert output.read_text() == committed


def test_resolved_directory_is_refused_too(tmp_path, schematic, monkeypatch):
    """xschem may name the directory in its resolved form when the temporary
    directory is reached through a symbolic link; it is the same directory,
    and no report names the given form here."""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(link))

    with pytest.raises(NetlistError) as err:
        run_netlist(
            schematic,
            str(tmp_path / "block.spice"),
            xschem_binary=_write_stub(
                tmp_path, _STUB_PREAMBLE + _RESOLVED_LEAKING_DECK
            ),
        )

    assert err.value.code == CODE
    message = str(err.value)
    assert f"{os.path.realpath(real)}/klt-netlist-" in message
    assert f"{link}/klt-netlist-" not in message


def test_given_directory_is_refused_behind_a_link_too(tmp_path, schematic, monkeypatch):
    """The other side of the case above: the deck holds the directory as
    ``-o`` gave it, which its resolved form does not match."""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(link))

    with pytest.raises(NetlistError) as err:
        run_netlist(
            schematic,
            str(tmp_path / "block.spice"),
            xschem_binary=_write_stub(tmp_path, _STUB_PREAMBLE + _LEAKING_DECK),
        )

    assert err.value.code == CODE
    assert f"{link}/klt-netlist-" in str(err.value)


@pytest.mark.parametrize(
    "line",
    ["cd $out_dir", ".param d='$out_dir'", "* written to $out_dir"],
    ids=["control-cd", "quoted-param", "comment-end"],
)
def test_directory_without_a_file_name_is_refused(tmp_path, schematic, line):
    """A bare ``$netlist_dir`` puts the same deleted path in the deck."""
    stub = f"""
printf '%s\\n' "{line}" .end > "$out_dir/$stem.spice"
exit 1
"""
    output = tmp_path / "block.spice"

    with pytest.raises(NetlistError) as err:
        run_netlist(
            schematic,
            str(output),
            xschem_binary=_write_stub(tmp_path, _STUB_PREAMBLE + stub),
        )

    assert err.value.code == CODE
    assert "line 1" in str(err.value)
    assert not output.exists()


def test_output_dir_refuses_the_top_deck_and_keeps_the_destination(
    tmp_path, schematic, capsys
):
    destination = tmp_path / "decks"
    destination.mkdir()
    (destination / "block.spice").write_bytes(b"previous")

    assert (
        main(
            [
                "netlist",
                schematic,
                "--output-dir",
                str(destination),
                "--xschem-binary",
                _write_stub(tmp_path, _STUB_PREAMBLE + _LEAKING_DECK),
                "--format",
                "json",
            ]
        )
        == 1
    )

    assert _error(capsys)["code"] == CODE
    assert {p.name: p.read_bytes() for p in destination.iterdir()} == {
        "block.spice": b"previous"
    }


def test_output_dir_refuses_a_leaking_sibling_and_names_it(tmp_path, schematic, capsys):
    destination = tmp_path / "decks"
    destination.mkdir()
    (destination / "amp.spice").write_bytes(b"previous")

    assert (
        main(
            [
                "netlist",
                schematic,
                "--output-dir",
                str(destination),
                "--xschem-binary",
                _write_stub(tmp_path, _STUB_PREAMBLE + _SPLIT_LEAKING_SIBLING),
                "--format",
                "json",
            ]
        )
        == 1
    )

    error = _error(capsys)
    assert error["code"] == CODE
    assert "amp.spice: " in error["message"] and "line 1" in error["message"]
    assert {p.name: p.read_bytes() for p in destination.iterdir()} == {
        "amp.spice": b"previous"
    }


def test_reported_include_refuses_an_export_whose_delivered_deck_is_clean(
    tmp_path, schematic, capsys
):
    """With ``-o`` a split sibling is omitted, so only xschem's report shows
    that a symbol's include was looked for in the netlist directory, and that
    the instance line took the symbol's pin order."""
    output = tmp_path / "block.spice"

    assert (
        main(
            [
                "netlist",
                schematic,
                "-o",
                str(output),
                "--xschem-binary",
                _write_stub(
                    tmp_path,
                    _with_report(_STUB_PREAMBLE + _SPLIT_LEAKING_SIBLING),
                ),
                "--format",
                "json",
            ]
        )
        == 1
    )

    error = _error(capsys)
    assert error["code"] == CODE
    assert "/klt-netlist-" in error["message"] and "/amp.txt" in error["message"]
    assert "pin order" in error["message"]
    assert not output.exists()


def test_no_other_path_is_a_leak(tmp_path, schematic, capsys):
    """An include elsewhere is untouched, and what succeeds also matches
    its own ``--check`` straight after."""
    stub = (
        _STUB_PREAMBLE
        + """
printf '.include /models/amp.txt\\n.end\\n' > "$out_dir/$stem.spice"
exit 1
"""
    )
    output = tmp_path / "block.spice"
    args = [
        "netlist",
        schematic,
        "-o",
        str(output),
        "--no-provenance-header",
        "--xschem-binary",
        _write_stub(tmp_path, stub),
        "--format",
        "json",
    ]

    assert main(args) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "generated"
    delivered = output.read_bytes()

    assert main([*args, "--check"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "match"
    assert output.read_bytes() == delivered


def test_batch_reports_the_runner_s_refusal(tmp_path, monkeypatch, capsys):
    """The batch job runs ``klt netlist --backend local`` on the runner, whose
    klt applies the same gates; its ``netlist_dir_leak`` is the code the
    client reports, and no netlist reaches ``-o``."""
    repo = _make_repo(tmp_path)
    fake = _make_fake(tmp_path, monkeypatch)
    fake.statuses = [_status("failed", exit_code="1")]
    fake.outputs = {
        "stderr.log": "progress\n"
        + json.dumps(
            {
                "schema_version": 1,
                "error": {
                    "command": "netlist",
                    "message": "the netlist names the temporary netlist "
                    "directory at line 8: '.include /tmp/klt-netlist-run/amp.txt'.",
                    "code": CODE,
                },
            },
            indent=2,
        )
        + "\n",
    }
    output = tmp_path / "out" / "block.spice"

    assert main(_argv(repo, output, "--backend", "batch")) == 1

    error = _error(capsys)
    assert error["code"] == CODE
    assert "the runner's klt reported" in error["message"]
    assert not output.exists()


def test_gates_read_the_deck_and_the_report(tmp_path):
    """The two gates on their own inputs: a deck that names the directory
    gives its line, a report naming it is refused, and neither fires on
    another path, a path that only starts with the directory's name
    included."""
    work_dir = str(tmp_path / "klt-netlist-unit")
    clean = b".include /models/amp.txt\n.end\n"
    other_report = "has_included_subcircuit: error opening file /models/amp.txt: x"

    assert netlist_diagnostics._netlist_dir_leak(clean, work_dir) is None
    netlist_diagnostics._check_no_netlist_dir_lookup(other_report, work_dir)

    for longer in (b"x", b"_1", b"-old"):
        beside = b".include " + work_dir.encode() + longer + b"/amp.txt\n"
        assert netlist_diagnostics._netlist_dir_leak(beside, work_dir) is None
        netlist_diagnostics._check_no_netlist_dir_lookup(
            "has_included_subcircuit: error opening file "
            f"{work_dir}{longer.decode()}/amp.txt: x",
            work_dir,
        )
    leaking = b"* header\n.include %s/amp.txt\n.end\n" % work_dir.encode()
    assert netlist_diagnostics._netlist_dir_leak(leaking, work_dir) == (
        2,
        f".include {work_dir}/amp.txt",
    )
    with pytest.raises(NetlistError) as err:
        netlist_diagnostics._check_no_netlist_dir_lookup(
            f"has_included_subcircuit: error opening file {work_dir}/amp.txt: x",
            work_dir,
        )
    assert err.value.code == CODE
    assert f"{work_dir}/amp.txt" in str(err.value)
