"""Where an output name lands, and the refusal of one that is the input
(issue #10764).

``klt cut`` and ``klt fill`` promise not to change their input. Their guard
compared ``os.path.realpath`` of the two names, which keeps the letter case
it is given and reads ``~/in.gds`` and ``file:in.gds`` as ordinary file
names, while the shared writer followed each of them to the input file.
``replaced_path`` names the file the writer replaces, and
``require_distinct_output`` refuses an output that is the input file.
"""

from __future__ import annotations

import errno
import os

import klayout.db as kdb
import pytest

from helpers.output_alias import ALIAS_KINDS, aliased_output, spelled, tree
from klayout_tools._c_stdout import replaced_path, require_distinct_output
from klayout_tools._layout import write_layout

MESSAGE = "--output must differ from the input"


class _Error(Exception):
    pass


def _layout():
    layout = kdb.Layout()
    layout.dbu = 0.001
    shapes = layout.create_cell("TOP").shapes(layout.layer(1, 0))
    shapes.insert(kdb.Box(0, 0, 10, 10))
    return layout


def _source(tmp_path):
    source = tmp_path / "in.gds"
    write_layout(_layout(), str(source), _Error)
    return source


def _spelling(tmp_path, kind, monkeypatch):
    """``out.gds`` in ``tmp_path``, spelled the way ``kind`` spells it."""
    if kind == "url_home":
        monkeypatch.setenv("HOME", str(tmp_path))
        return "file:~/out.gds"
    if kind == "url_dot":
        monkeypatch.chdir(tmp_path)
        return "file:./out.gds"
    if kind == "upper_scheme":
        monkeypatch.chdir(tmp_path)
        return "File:out.gds"
    return spelled(tmp_path, "out.gds", kind, monkeypatch)


@pytest.mark.parametrize(
    "kind",
    [
        "plain",
        "dot",
        "home",
        "url",
        "url_absolute",
        "url_home",
        "url_dot",
        "upper_scheme",
    ],
)
def test_the_path_is_where_the_writer_puts_the_stream(tmp_path, monkeypatch, kind):
    """KLayout and the staged write resolve a name the way the guard does.

    Only a lowercase ``file:`` is a URL: any other spelling is an ordinary
    file name, to the writer and to the guard alike.
    """
    spelling = _spelling(tmp_path, kind, monkeypatch)
    expected = tmp_path / ("File:out.gds" if kind == "upper_scheme" else "out.gds")

    write_layout(_layout(), spelling, _Error)

    written = tree(tmp_path)
    assert list(written) == [expected.name] and written[expected.name]
    assert replaced_path(spelling) == str(expected.resolve())


@pytest.mark.parametrize("kind", ALIAS_KINDS)
def test_the_input_is_refused_under_every_spelling(tmp_path, monkeypatch, kind):
    source = _source(tmp_path)
    output = aliased_output(source, kind, monkeypatch)

    with pytest.raises(_Error) as exc_info:
        require_distinct_output(str(source), output, _Error, MESSAGE)

    assert str(exc_info.value) == MESSAGE


def test_a_separate_output_passes(tmp_path):
    source = _source(tmp_path)
    taken = tmp_path / "taken.gds"
    taken.write_bytes(b"an earlier output")

    require_distinct_output(str(source), str(taken), _Error, MESSAGE)
    require_distinct_output(str(source), str(tmp_path / "new.gds"), _Error, MESSAGE)


def test_a_missing_input_still_cannot_be_its_own_output(tmp_path):
    """The refusal comes before the read, so it does not need the input."""
    missing = tmp_path / "missing.gds"

    with pytest.raises(_Error) as exc_info:
        require_distinct_output(str(missing), str(missing), _Error, MESSAGE)

    assert str(exc_info.value) == MESSAGE


def test_an_output_beneath_a_file_is_left_to_the_writer(tmp_path):
    """Nothing is there to compare and the names differ: the writer reports it."""
    source = _source(tmp_path)

    require_distinct_output(str(source), str(source / "out.gds"), _Error, MESSAGE)


def test_a_stat_failure_is_reported_as_the_verbs_own_error(tmp_path, monkeypatch):
    source = _source(tmp_path)

    def failing_samefile(a, b):
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(os.path, "samefile", failing_samefile)

    with pytest.raises(_Error, match="^could not compare input and output paths") as (
        exc_info
    ):
        require_distinct_output(str(source), str(tmp_path / "out.gds"), _Error, MESSAGE)

    assert isinstance(exc_info.value.__cause__, OSError)
