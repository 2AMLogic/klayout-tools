"""``klt drc --repeat``'s CLI surface (issue #8141): refusals, the request
document, and the library wrapper -- the ``test_drc_klayout_repeat.py``
behaviour tests split at that file's 500-line ceiling. Helpers (the fake
``klayout`` executable, ``_drc``) are imported from it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import klayout_tools.drc_klayout_repeat as repeat_module
from klayout_tools.drc import DrcError
from klayout_tools.drc_klayout_repeat import (
    REPEAT_MAX,
    marker_set_digest,
    run_drc_klayout_engine_repeated,
)
from test_drc_klayout_engine import _write_deck_file
from test_drc_klayout_repeat import (
    _constant_klayout,
    _drc,
    _inputs,
    _klayout_argv,
    _launches,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _error(result: tuple[int, dict | None, str]) -> str:
    """The error envelope's message of an exit-1 ``klt drc`` run."""
    code, stdout, stderr = result
    assert code == 1
    assert stdout is None
    return json.loads(stderr)["error"]["message"]


# --------------------------------------------------------------------------- #
# Refusals
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("engine", ["curated", "both"])
def test_repeat_is_refused_for_other_engines_before_any_launch(
    tmp_path, capsys, engine
):
    gds, _ = _inputs(tmp_path)
    exe = _constant_klayout(tmp_path)

    message = _error(
        _drc(
            capsys,
            [
                "drc",
                gds,
                "--engine",
                engine,
                "--deck",
                "sky130",
                "--klayout-binary",
                exe,
                "--repeat",
                "2",
            ],
        )
    )

    assert f"--repeat is not supported with --engine {engine}" in message
    assert "docs/cli/drc.md" in message
    assert _launches(tmp_path) == 0


@pytest.mark.parametrize("count", ["0", "-1", str(REPEAT_MAX + 1), "abc", "2.5"])
def test_repeat_out_of_range_or_non_integer_is_an_application_error(
    tmp_path, capsys, count
):
    """Both input forms fail alike: ``--repeat abc`` is the same exit-1
    ``DrcError`` as a request document's ``"repeat": "abc"``, never an
    argparse usage error (exit 2)."""
    exe = _constant_klayout(tmp_path)

    message = _error(_drc(capsys, _klayout_argv(tmp_path, exe, "--repeat", count)))

    assert f"--repeat must be an integer from 1 to {REPEAT_MAX}" in message
    assert f"(got {count!r})" in message
    assert _launches(tmp_path) == 0


def test_repeat_at_the_limit_is_accepted(tmp_path, capsys):
    exe = _constant_klayout(tmp_path)

    _, report, _ = _drc(
        capsys, _klayout_argv(tmp_path, exe, "--repeat", str(REPEAT_MAX))
    )

    assert report["repeat"]["requested"] == REPEAT_MAX
    assert _launches(tmp_path) == REPEAT_MAX


def test_repeat_with_listing_modes_is_refused_as_an_extra_flag(tmp_path, capsys):
    """Neither listing runs a deck, so ``--repeat`` is an extra input flag
    there -- refused by the listing's own accepted-flag check."""
    deck = _write_deck_file(tmp_path / "deck.lydrc")
    exe = _constant_klayout(tmp_path)

    message = _error(
        _drc(
            capsys,
            [
                "drc",
                "--deck-file",
                deck,
                "--engine",
                "klayout",
                "--klayout-binary",
                exe,
                "--list-rule-categories",
                "--repeat",
                "2",
            ],
        )
    )
    assert "--repeat" in message

    message = _error(
        _drc(capsys, ["drc", "--deck", "sky130", "--list-rules", "--repeat", "2"])
    )
    assert "--repeat" in message
    assert _launches(tmp_path) == 0


# --------------------------------------------------------------------------- #
# Request document
# --------------------------------------------------------------------------- #


def test_request_document_may_set_repeat(tmp_path, capsys):
    _inputs(tmp_path)
    exe = _constant_klayout(tmp_path)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.drc.request/1",
                "file": "test.gds",
                "engine": "klayout",
                "deck_file": "deck.lydrc",
                # A path field: resolved against the document's directory.
                "klayout_binary": Path(exe).name,
                "repeat": 3,
            }
        ),
        encoding="utf-8",
    )

    code, report, stderr = _drc(capsys, ["drc", str(request)])

    assert code == 3
    assert report["repeat"] == {
        "requested": 3,
        "stable": True,
        "distinct_marker_sets": 1,
        "runs": [{"violation_count": 1, "marker_set_sha256": marker_set_digest(report)}]
        * 3,
    }
    assert "klt: warning" not in stderr
    assert _launches(tmp_path) == 3


@pytest.mark.parametrize("repeat", ["3", 2.5, True, 0, REPEAT_MAX + 1])
def test_request_document_rejects_a_bad_repeat(tmp_path, capsys, repeat):
    """A non-integer is the request field's own type error; an in-range
    failure is the flag's range error -- both exit 1, both name the value."""
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.drc.request/1",
                "file": "test.gds",
                "engine": "klayout",
                "deck_file": "deck.lydrc",
                "repeat": repeat,
            }
        ),
        encoding="utf-8",
    )

    message = _error(_drc(capsys, ["drc", str(request)]))

    assert "repeat" in message and str(repeat) in message


# --------------------------------------------------------------------------- #
# Library wrapper
# --------------------------------------------------------------------------- #


def test_library_wrapper_validates_and_reruns(tmp_path, monkeypatch):
    """The wrapper is the library surface too: it re-invokes the engine with
    identical arguments and returns run 1's envelope plus ``repeat``."""
    seen: list[dict] = []
    reports = [
        {"violation_count": 0, "rule_counts": {}, "violations": []},
        {"violation_count": 0, "rule_counts": {}, "violations": []},
    ]

    def fake_engine(*args, **kwargs):
        seen.append(kwargs)
        return reports[len(seen) - 1]

    monkeypatch.setattr(repeat_module, "run_drc_klayout_engine", fake_engine)

    first = run_drc_klayout_engine_repeated("a.gds", "d.lydrc", top="T")
    assert first is reports[0]
    assert seen == [{"top": "T"}]

    seen.clear()
    repeated = run_drc_klayout_engine_repeated("a.gds", "d.lydrc", repeat=2, top="T")
    assert seen == [{"top": "T"}, {"top": "T"}]
    assert repeated == {
        **reports[0],
        "repeat": {
            "requested": 2,
            "stable": True,
            "distinct_marker_sets": 1,
            "runs": [
                {
                    "violation_count": 0,
                    "marker_set_sha256": marker_set_digest(reports[0]),
                }
            ]
            * 2,
        },
    }

    seen.clear()
    with pytest.raises(DrcError, match="--repeat must be an integer"):
        run_drc_klayout_engine_repeated("a.gds", "d.lydrc", repeat=0)
    assert seen == []
