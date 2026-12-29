"""``klt liberty merge`` keeps what it was given (issue #11916): quoted names
and values, the permissions of a replaced output, ordinary names that look like
directives, and a digest of the bytes it actually wrote.
"""

from __future__ import annotations

import builtins
import json
import os
import stat
from pathlib import Path

import pytest

from helpers.liberty_check_fixtures import go_offline
from helpers.liberty_merge_fixtures import (
    INV,
    NAND,
    cells,
    edit,
    merge,
    sha,
    write,
)
from klayout_tools import liberty_merge, liberty_merge_files
from klayout_tools.liberty_parse import parse_liberty


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    go_offline(monkeypatch, tmp_path)
    monkeypatch.setenv(liberty_merge.CACHE_ENV, str(tmp_path / "cache"))


@pytest.fixture
def libs(tmp_path):
    """Writable copies of the two characterization outputs."""
    return write(tmp_path, "inv_demo.lib", INV), write(tmp_path, "nand2_demo.lib", NAND)


def _renamed_template(text: str, name: str) -> str:
    """``text`` with its timing template, and every reference, called ``name``."""
    return edit(text, "(klt_char_template)", f'("{name}")', count=-1)


@pytest.mark.parametrize(
    "names",
    [
        ("library(inv)", "library(nand)"),
        ("a library (inv)", "a library (nand)"),
        ("a  b", "a b"),
        ("a b", "a \\\nb"),
    ],
)
def test_quoted_template_names_stay_distinct(tmp_path, capsys, names):
    inv = write(tmp_path, "inv_demo.lib", _renamed_template(INV, names[0]))
    nand = write(tmp_path, "nand2_demo.lib", _renamed_template(NAND, names[1]))
    output = tmp_path / "c.lib"

    code, _, err = merge(capsys, inv, nand, output=output)

    assert (code, err) == (0, "")
    library = parse_liberty(str(output), strict=True)
    templates = [g.args[0] for g in library.children("lu_table_template")]
    assert templates == [name.replace("\\\n", " ") for name in names]
    for name, cell in zip(names, cells(output).values(), strict=True):
        timing = cell.children("pin")[-1].children("timing")[0]
        assert timing.children("cell_rise")[0].args == [name.replace("\\\n", " ")]


def test_a_template_the_output_would_not_define_is_refused(tmp_path, capsys, libs):
    """The reader has no ``//`` comments, so it reads a longer name than the
    shared text scan, which would keep only the first input's template."""
    inv, nand = libs
    nand.write_text(
        edit(NAND, "(klt_char_template)", "(klt_char_template // by load\n)"),
        encoding="utf-8",
    )
    output = tmp_path / "c.lib"

    code, out, err = merge(capsys, inv, nand, output=output)

    assert (code, out) == (1, "")
    message = json.loads(err)["error"]["message"]
    assert "would not define template 'klt_char_template // by load'" in message
    assert str(nand) in message
    assert not output.exists()


def _with_wire_loads(text: str, default: str) -> str:
    groups = "".join(
        f'  wire_load ("library({name})") {{ resistance : {value}; }}\n'
        for name, value in (("light", 1), ("heavy", 2))
    )
    selection = f'  default_wire_load : "library({default})";\n'
    return edit(text, "  cell (", groups + selection + "  cell (")


@pytest.mark.parametrize("existing", [False, True])
def test_quoted_values_that_differ_are_a_conflict(tmp_path, capsys, existing):
    inv = write(tmp_path, "inv_demo.lib", _with_wire_loads(INV, "light"))
    nand = write(tmp_path, "nand2_demo.lib", _with_wire_loads(NAND, "heavy"))
    output = tmp_path / "combined.lib"
    if existing:
        output.write_text("keep me\n", encoding="utf-8")

    code, out, err = merge(capsys, inv, nand, output=output)

    assert (code, out) == (1, "")
    assert "'default_wire_load' differs" in json.loads(err)["error"]["message"]
    if existing:
        assert output.read_text(encoding="utf-8") == "keep me\n"
    else:
        assert not output.exists()
    with pytest.raises(liberty_merge.LibertyMergeError, match="default_wire_load"):
        liberty_merge.merge_liberty([str(inv), str(nand)])


@pytest.fixture
def umask_022():
    previous = os.umask(0o022)
    yield
    os.umask(previous)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
@pytest.mark.parametrize("mode", [None, 0o600, 0o640, 0o664])
def test_a_replaced_output_keeps_its_permissions(
    tmp_path, capsys, monkeypatch, libs, umask_022, mode
):
    output = tmp_path / "combined.lib"
    if mode is not None:
        output.write_text("stale\n", encoding="utf-8")
        output.chmod(mode)
    staged: list[tuple[int, int]] = []
    real_replace = os.replace

    def replace(source, target):
        info = os.stat(source)
        staged.append((stat.S_IMODE(info.st_mode), info.st_size))
        real_replace(source, target)

    monkeypatch.setattr(liberty_merge_files.os, "replace", replace)

    assert merge(capsys, *libs, output=output)[0] == 0

    expected = 0o644 if mode is None else mode
    assert stat.S_IMODE(output.stat().st_mode) == expected
    assert [entry[0] for entry in staged] == [expected]


def test_a_cell_called_include_file_is_no_directive(tmp_path, capsys, libs):
    inv = write(
        tmp_path,
        "include_file.lib",
        edit(INV, "cell (inv_demo)", "cell (include_file)"),
    )
    output = tmp_path / "c.lib"

    code, _, err = merge(capsys, inv, libs[1], output=output)

    assert (code, err) == (0, "")
    assert list(cells(output)) == ["include_file", "nand2_demo"]


def test_the_digest_is_of_the_published_bytes(tmp_path, capsys, monkeypatch, libs):
    """A platform that translates newlines in text mode, simulated here."""

    def translating(real):
        def opener(file, mode="r", *args, **kwargs):
            if "b" not in mode:
                kwargs["newline"] = "\r\n"
            return real(file, mode, *args, **kwargs)

        return opener

    monkeypatch.setattr(
        liberty_merge_files, "open", translating(builtins.open), raising=False
    )
    monkeypatch.setattr(liberty_merge_files.os, "fdopen", translating(os.fdopen))
    output = Path(tmp_path / "c.lib")

    code, out, _ = merge(capsys, *libs, output=output)

    assert code == 0
    assert json.loads(out)["output_sha256"] == sha(output)
    assert b"\r" not in output.read_bytes()
