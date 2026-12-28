"""Command-list unit ids that collide by letter case (issue #10401).

A unit's id is its directory name under the output directory. On a
case-insensitive filesystem (the macOS default; Windows and SMB shares) ``A``
and ``a`` are one directory, so the later unit's fresh-directory step removed
the earlier unit's outputs while the report listed both units as passed. The
planner refuses such a pair on every backend and every filesystem, before any
step runs or anything is uploaded, so a request's validity does not depend on
the host it is submitted from.

Hermetic like ``tests/test_sim_commands.py``, whose helpers and fake Spot
transport this file reuses: local units run a real ``sh`` and nothing touches
AWS. Every assertion here holds on a case-sensitive filesystem and on a
case-insensitive one: a refusal creates no directory at all, and the ids of
the requests that do run stay distinct under ``casefold()``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.sim import SimError, run_sim
from test_sim_commands import CLIENT_VERSION, _write
from test_sim_commands import fake as fake
from test_sim_commands import no_local_run as no_local_run

BACKENDS = ["local", "local-parallel", "batch"]


def _script(ident: str) -> str:
    return f"echo from-{ident} > out.txt"


def id_request(tmp_path: Path, *ids: str) -> tuple[str, str]:
    """``(request, approvals)``: one unit per id, in order, whose only step
    writes that id into the unit's declared ``out.txt`` -- so a unit
    directory's content says which unit it belongs to."""
    approvals = _write(
        tmp_path / "id-approvals.json",
        {
            "schema_version": 1,
            "approvals": [
                {
                    "id": "write-own-id",
                    "interpreter": "sh",
                    "allowed_arguments": [["-c", _script(ident)] for ident in ids],
                }
            ],
        },
    )
    request = _write(
        tmp_path / "ids.json",
        {
            "commands": [
                {
                    "id": ident,
                    "argv": ["sh", "-c", _script(ident)],
                    "outputs": ["out.txt"],
                }
                for ident in ids
            ]
        },
    )
    return request, approvals


def _refusal(tmp_path: Path, backend: str, *ids: str) -> tuple[SimError, Path]:
    request, approvals = id_request(tmp_path, *ids)
    outdir = tmp_path / "out"
    with pytest.raises(SimError) as caught:
        run_sim(
            request,
            backend=backend,
            command_approvals=approvals,
            artifacts_dir=str(outdir),
        )
    return caught.value, outdir


class TestCaseVariantUnitIds:
    @pytest.mark.parametrize("backend", BACKENDS)
    def test_refused_before_anything_runs_or_is_uploaded(
        self, tmp_path, fake, no_local_run, backend
    ):
        """Both entries and both spellings are named; no unit ran on this
        host, nothing went to the fake transport and ``--outdir`` was never
        created."""
        error, outdir = _refusal(tmp_path, backend, "A", "a")

        assert str(error) == (
            "request.commands[1].id ('a') differs only by letter case from "
            "request.commands[0].id ('A'): a unit id names the unit's "
            "directory under the output directory, and on a case-insensitive "
            "filesystem the two would be one directory -- give each unit a "
            "distinct id"
        )
        assert error.code is None
        assert no_local_run == []
        assert fake.calls == []
        assert not outdir.exists()

    def test_names_the_earlier_entry_across_unrelated_units(self, tmp_path):
        """The earlier spelling is found wherever it sits in the list, and
        the fold covers a whole mixed-case id, not one letter."""
        error, outdir = _refusal(tmp_path, "local", "Tb_Top", "other", "tb_top")

        assert "request.commands[2].id ('tb_top')" in str(error)
        assert "request.commands[0].id ('Tb_Top')" in str(error)
        assert "request.commands[1]" not in str(error)
        assert not outdir.exists()

    def test_exact_duplicate_keeps_its_own_message(self, tmp_path):
        """A byte-identical repeat is still the duplicate-id refusal it was
        before issue #10401, word for word."""
        error, outdir = _refusal(tmp_path, "local", "A", "A")

        assert (
            str(error) == "request.commands[1].id ('A') duplicates an earlier unit id"
        )
        assert not outdir.exists()


#: Pairwise distinct under ``casefold()``: a shared prefix, a digit suffix
#: and the three punctuation characters an id may carry.
DISTINCT_IDS = ("A", "a2", "a-b", "a_b", "a.b")


class TestIdsDifferingOtherwise:
    @pytest.mark.parametrize("backend", ["local", "local-parallel"])
    def test_run_locally_into_their_own_directories(self, tmp_path, backend):
        request, approvals = id_request(tmp_path, *DISTINCT_IDS)
        outdir = tmp_path / "out"

        report = run_sim(
            request,
            backend=backend,
            command_approvals=approvals,
            artifacts_dir=str(outdir),
        )

        assert report["status"] == "pass"
        assert [unit["id"] for unit in report["units"]] == list(DISTINCT_IDS)
        for ident in DISTINCT_IDS:
            assert (outdir / ident / "out.txt").read_text() == f"from-{ident}\n"

    def test_run_on_batch_into_their_own_directories(
        self, tmp_path, fake, no_local_run
    ):
        request, approvals = id_request(tmp_path, *DISTINCT_IDS)
        outdir = tmp_path / "out"
        fake.outputs = {
            "runner_identity.json": json.dumps(
                {
                    "runner_klt_version": CLIENT_VERSION,
                    "client_klt_version": CLIENT_VERSION,
                }
            )
        }
        for ident in DISTINCT_IDS:
            fake.outputs.update(
                {
                    f"units/{ident}/stdout.bin": "",
                    f"units/{ident}/stderr.bin": "",
                    f"units/{ident}/exit_code.txt": "0\n",
                    f"units/{ident}/out.txt": f"from-{ident}\n",
                }
            )

        report = run_sim(
            request,
            backend="batch",
            command_approvals=approvals,
            artifacts_dir=str(outdir),
        )

        assert report["status"] == "pass"
        assert [unit["id"] for unit in report["units"]] == list(DISTINCT_IDS)
        for ident in DISTINCT_IDS:
            assert (outdir / ident / "out.txt").read_text() == f"from-{ident}\n"


def _run_cli(tmp_path: Path, backend: str, fmt: str) -> tuple[int, Path]:
    """``klt sim <request> --backend <backend> --outdir <out> --format <fmt>``
    for a request whose two unit ids are ``A`` and ``a``."""
    request, approvals = id_request(tmp_path, "A", "a")
    outdir = tmp_path / "out"
    code = main(
        [
            "sim",
            request,
            "--backend",
            backend,
            "--outdir",
            str(outdir),
            "--format",
            fmt,
            "--command-approvals",
            approvals,
        ]
    )
    return code, outdir


class TestCliCaseVariantUnitIds:
    """Exit 1, empty stdout and the ``klt sim`` diagnostic on stderr -- the
    refusal an exact duplicate id already gets."""

    @pytest.mark.parametrize("backend", BACKENDS)
    def test_json_envelope_names_both_ids(
        self, tmp_path, capsys, fake, no_local_run, backend
    ):
        code, outdir = _run_cli(tmp_path, backend, "json")

        captured = capsys.readouterr()
        assert code == 1
        assert captured.out == ""
        envelope = json.loads(captured.err)
        assert envelope["schema_version"] == 1
        assert set(envelope["error"]) == {"command", "message"}
        assert envelope["error"]["command"] == "sim"
        message = envelope["error"]["message"]
        assert "request.commands[1].id ('a')" in message
        assert "request.commands[0].id ('A')" in message
        assert no_local_run == []
        assert fake.calls == []
        assert not outdir.exists()

    def test_text_mode_is_the_klt_sim_line(self, tmp_path, capsys, no_local_run):
        code, outdir = _run_cli(tmp_path, "local", "text")

        captured = capsys.readouterr()
        assert code == 1
        assert captured.out == ""
        assert "Traceback" not in captured.err
        assert captured.err.startswith("klt sim: request.commands[1].id ('a') ")
        assert "request.commands[0].id ('A')" in captured.err
        assert no_local_run == []
        assert not outdir.exists()
