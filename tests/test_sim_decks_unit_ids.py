"""Deck-list unit ids that would share one unit directory (issue #10418,
``src/klayout_tools/sim_decks_unit_ids.py``).

A deck unit's id is its directory name under the output directory. On a
case-insensitive filesystem (the macOS default; Windows and SMB shares) ``A``
and ``a`` are one directory, so the later unit's run removed the earlier
unit's outputs while the report listed both units as passed. The planner
refuses such a pair on every backend and every filesystem, before any deck
runs or anything is uploaded, so a request's validity does not depend on the
host it is submitted from.

Hermetic like ``tests/test_sim_decks.py``, whose stub engine and in-memory
fleet this file reuses: nothing here touches AWS, SSH or S3. Every assertion
holds on a case-sensitive filesystem and on a case-insensitive one: a refusal
creates no directory at all, and the ids of the requests that do run are
distinct names on both.
"""

from __future__ import annotations

import json
import os
import unicodedata
from pathlib import Path

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks as sd
from klayout_tools.cli import main
from klayout_tools.sim import SimError
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    deck_request,
    install_fake_batch,
    write_request,
)

BACKENDS = ["local", "local-parallel", "batch"]

#: Every name the deck batch path reaches the fleet through, in ``sim_batch``.
_TRANSPORT = (
    "_run_subprocess",
    "submit_job",
    "launch_job",
    "poll_status",
    "collect_outputs",
)

#: The refusal's explanation, after the two entries it names.
_WHY = (
    ": a unit id names the unit's directory under the output directory, and "
    "on a case-insensitive filesystem the two can be one directory -- give "
    "each deck a distinct id"
)


@pytest.fixture
def transport(monkeypatch) -> list[str]:
    """The in-memory fleet of ``tests/test_sim_decks.py``, with every call
    into it recorded by name -- the admission and EC2 reads included, so an
    empty log means nothing reached the fleet at all."""
    calls: list[str] = []
    install_fake_batch(monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"}))

    def recorded(name: str):
        real = getattr(sb, name)

        def call(*args, **kwargs):
            calls.append(name)
            return real(*args, **kwargs)

        return call

    for name in _TRANSPORT:
        monkeypatch.setattr(sb, name, recorded(name))
    return calls


@pytest.fixture
def engine_runs(monkeypatch) -> list[str]:
    """The unit directory name of every engine process the deck runner starts
    in this process (the fake fleet runs its worker here too)."""
    runs: list[str] = []
    real = sd.spawn_engine_process

    def spawn(argv, *, cwd, **kwargs):
        runs.append(os.path.basename(cwd))
        return real(argv, cwd=cwd, **kwargs)

    monkeypatch.setattr(sd, "spawn_engine_process", spawn)
    return runs


def id_request(tmp_path: Path, backend: str, *ids: str) -> Path:
    """Write a request with one unit per id, in order. Every unit declares
    the same output name, ``out.txt`` (the issue's reproduction), and unit
    ``k``'s own deck writes ``k + 1`` bytes to it -- so a unit directory's
    content says which unit ran there."""
    if backend == "batch":
        request = batch_deck_request(tmp_path)
    else:
        request = deck_request(tmp_path)
    request["backend"] = backend
    request["decks"] = []
    for index, ident in enumerate(ids):
        deck = f"deck-{index}.spice"
        (tmp_path / deck).write_text(
            f"* stub-output: out.txt {index + 1}\n", encoding="utf-8"
        )
        request["decks"].append({"id": ident, "deck": deck, "outputs": ["out.txt"]})
    return write_request(tmp_path, request)


def _run(tmp_path: Path, backend: str, *ids: str) -> dict:
    return sim.run_sim(
        str(id_request(tmp_path, backend, *ids)),
        backend=backend,
        artifacts_dir=str(tmp_path / "out"),
    )


def _refusal(tmp_path: Path, backend: str, *ids: str) -> str:
    with pytest.raises(SimError) as caught:
        _run(tmp_path, backend, *ids)
    assert caught.value.code is None
    return str(caught.value)


class TestCaseVariantDeckIds:
    @pytest.mark.parametrize("backend", BACKENDS)
    def test_refused_before_anything_runs_or_is_uploaded(
        self, tmp_path, transport, engine_runs, backend
    ):
        """Both entries and both spellings are named; no engine started on
        this host, nothing reached the fleet and the output directory was
        never created."""
        message = _refusal(tmp_path, backend, "A", "a")

        assert message == (
            "request.decks[1].id ('a') differs only by letter case from "
            "request.decks[0].id ('A')" + _WHY
        )
        assert engine_runs == []
        assert transport == []
        assert not (tmp_path / "out").exists()

    def test_names_the_earlier_entry_across_unrelated_units(self, tmp_path):
        """The earlier spelling is found wherever it sits in the list, and
        the fold covers a whole mixed-case id, not one letter."""
        message = _refusal(tmp_path, "local", "Tb_Top", "other", "tb_top")

        assert message == (
            "request.decks[2].id ('tb_top') differs only by letter case from "
            "request.decks[0].id ('Tb_Top')" + _WHY
        )
        assert not (tmp_path / "out").exists()

    def test_exact_duplicate_keeps_its_own_message(self, tmp_path):
        """A byte-identical repeat is still the duplicate-id refusal it was
        before issue #10418, word for word."""
        message = _refusal(tmp_path, "local", "A", "A")

        assert message == (
            "request.decks[1].id ('A') duplicates an earlier deck id -- "
            "unit ids must be unique"
        )
        assert not (tmp_path / "out").exists()


class TestNonAsciiDeckIds:
    """Unicode assignment, plain casefolding and canonical caseless matches."""

    def test_two_spellings_of_one_accented_letter_are_refused(self, tmp_path):
        """The precomposed and the decomposed ``é`` are one name to a
        filesystem that ignores normalization, and ``casefold()`` alone keeps
        them apart. The message escapes both ids: they look the same on
        screen."""
        precomposed, decomposed = "\u00e9", "e\u0301"
        assert precomposed.casefold() != decomposed.casefold()

        message = _refusal(tmp_path, "local", precomposed, decomposed)

        assert message == (
            "request.decks[1].id ('e\\u0301') differs only by letter case or "
            "Unicode normalization from request.decks[0].id ('\\xe9')" + _WHY
        )
        assert not (tmp_path / "out").exists()

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            # Case alone, beyond ASCII.
            ("\u00c9tude", "\u00e9tude"),
            # A fold that changes the length: sharp s and SS.
            ("stra\u00dfe", "STRASSE"),
            # Case and normalization at once.
            ("\u00c9", "e\u0301"),
            # A length-changing fold and decomposition are both necessary.
            ("\u00df\u00e9", "SSe\u0301"),
            # Canonical ordering before the fold moves the cedilla before
            # the combining ypogegrammeni, which folds to a spacing iota.
            ("\u1e5e\u0345\u0327", "\u0156\u0331\u0345"),
        ],
    )
    def test_caseless_matches_beyond_ascii_are_refused(self, tmp_path, first, second):
        message = _refusal(tmp_path, "local", first, second)

        assert message == (
            f"request.decks[1].id ({second!a}) differs only by letter case or "
            f"Unicode normalization from request.decks[0].id ({first!a})" + _WHY
        )

    def test_unassigned_character_inside_a_single_id(self, tmp_path):
        message = _refusal(tmp_path, "local", "unit\ufdd0x")

        assert "request.decks[0].id ('unit\\ufdd0x')" in message
        assert "U+FDD0" in message
        assert "unassigned" in message

    def test_dotless_i_stays_a_distinct_id(self, tmp_path):
        """Uppercasing maps ``i`` and
        dotless ``ı`` to the same ``I``, a canonical caseless match does not
        join them, and the planner accepts the pair. Planned only -- on a
        filesystem that folds names through an uppercase table the two could
        be one directory."""
        assert "i".upper() == "\u0131".upper()
        request = json.loads(id_request(tmp_path, "local", "i", "\u0131").read_text())

        units = sd.plan_deck_units(request, request_dir=str(tmp_path))

        assert [unit["id"] for unit in units] == ["i", "\u0131"]


#: Distinct names on a case-sensitive and on a case-insensitive filesystem: a
#: shared prefix, a digit suffix, punctuation, and an accented letter beside
#: its bare one, and a fullwidth A beside ASCII A (compatibility variants).
DISTINCT_IDS = ("A", "a2", "a-b", "a_b", "a.b", "\u00e9", "e", "\uff21")


class TestIdsDifferingOtherwise:
    @pytest.mark.parametrize("backend", BACKENDS)
    def test_run_into_their_own_directories(
        self, tmp_path, transport, engine_runs, backend
    ):
        """Accepted as before, on every backend: one engine run per unit, and
        each unit directory holds that unit's own ``out.txt``."""
        report = _run(tmp_path, backend, *DISTINCT_IDS)

        assert report["status"] == "pass"
        assert [unit["id"] for unit in report["units"]] == list(DISTINCT_IDS)
        assert all(unit["outputs"] == ["out.txt"] for unit in report["units"])
        assert sorted(engine_runs) == sorted(DISTINCT_IDS)
        assert ("submit_job" in transport) == (backend == "batch")
        for index, ident in enumerate(DISTINCT_IDS):
            written = (tmp_path / "out" / ident / "out.txt").read_bytes()
            assert len(written) == index + 1


def _run_cli(tmp_path: Path, backend: str, fmt: str, *ids: str) -> int:
    return main(
        [
            "sim",
            str(id_request(tmp_path, backend, *ids)),
            "--backend",
            backend,
            "--outdir",
            str(tmp_path / "out"),
            "--format",
            fmt,
        ]
    )


class TestCliCaseVariantDeckIds:
    """Exit 1, empty stdout and the ``klt sim`` diagnostic on stderr -- the
    refusal an exact duplicate id already gets."""

    @pytest.mark.parametrize("backend", BACKENDS)
    def test_rams_horn_pair_refused_before_execution(
        self, tmp_path, capsys, transport, engine_runs, backend
    ):
        # The capital was introduced in Unicode 16. Older interpreters
        # cannot identify the pair, but must still reject the request.
        small, capital = "\u0264", "\ua7cb"
        assert _run_cli(tmp_path, backend, "json", small, capital) == 1

        captured = capsys.readouterr()
        assert captured.out == ""
        message = json.loads(captured.err)["error"]["message"]
        assert f"request.decks[1].id ({capital!a})" in message
        if unicodedata.category(capital) == "Cn":
            assert "U+A7CB" in message
            assert "unassigned" in message
        else:
            assert f"request.decks[0].id ({small!a})" in message
        assert engine_runs == []
        assert transport == []
        assert not (tmp_path / "out").exists()

    @pytest.mark.parametrize("backend", BACKENDS)
    @pytest.mark.parametrize(
        ("first", "second"),
        [
            ("A", "a"),
            # Plain casefold matches. Decomposing before the fold moves the
            # acute accent onto the alpha in the first id, away from the iota.
            pytest.param("\u1fb3\u0301", "\u03b1\u03b9\u0301", id="plain-casefold"),
        ],
    )
    def test_json_envelope_names_both_entries(
        self, tmp_path, capsys, transport, engine_runs, backend, first, second
    ):
        assert _run_cli(tmp_path, backend, "json", first, second) == 1

        captured = capsys.readouterr()
        assert captured.out == ""
        # The whole of stderr is the one envelope.
        envelope = json.loads(captured.err)
        assert envelope["schema_version"] == 1
        assert set(envelope["error"]) == {"command", "message"}
        assert envelope["error"]["command"] == "sim"
        message = envelope["error"]["message"]
        assert f"request.decks[1].id ({second!a})" in message
        assert f"request.decks[0].id ({first!a})" in message
        assert engine_runs == []
        assert transport == []
        assert not (tmp_path / "out").exists()

    def test_text_mode_is_the_klt_sim_line(self, tmp_path, capsys, engine_runs):
        assert _run_cli(tmp_path, "local", "text", "A", "a") == 1

        captured = capsys.readouterr()
        assert captured.out == ""
        assert "Traceback" not in captured.err
        assert captured.err.startswith("klt sim: request.decks[1].id ('a') ")
        assert "request.decks[0].id ('A')" in captured.err
        assert engine_runs == []
        assert not (tmp_path / "out").exists()
