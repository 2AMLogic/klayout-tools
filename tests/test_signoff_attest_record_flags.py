"""``--records`` flag discipline and refresh behaviour (issue #5945).

The format itself and its gate are in ``test_signoff_attest_record_format.py``."""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from signoff_attest_candidate_helpers import (
    _check,
    _inventory_10,
    _trace,
    _tracer,
)
from signoff_attest_candidate_helpers import (
    _repo as _candidate_repo,
)
from test_signoff import _OK, _attest_repo, _hash_of, _write_inventory
from test_signoff_attest_record_format import (
    RECORDS,
    _attest,
    _committed,
    _item1_inventory,
    _records_path,
)

#: The audit's probe of the candidate it was handed: the format it declares
#: and how many per-file ``present`` checks it still carries.
_CANDIDATE_PROBE = (
    "import json\n"
    "doc = json.load(open(os.environ['KLT_ATTEST_CANDIDATE']))\n"
    "with open('trace.txt', 'a') as handle:\n"
    "    n = sum(c['check'] == 'present' for c in doc['attestation']['checks'])\n"
    "    handle.write('cand record_format=%s present=%d\\n' % (\n"
    "        doc['attestation'].get('record_format'), n))\n"
)


def _message(capsys) -> str:
    return json.loads(capsys.readouterr().err)["error"]["message"]


def test_skip_local_only_refresh_keeps_the_carried_judgment_check(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    local_only = {"name": "needs-toolchain", "argv": _OK, "local_only": True}
    inventory = _write_inventory(
        repo, 10, checks=[{"name": "ci-run", "argv": _OK}, local_only]
    )
    code, envelope = _attest(repo, 10, inventory, capsys)
    assert code == 0
    before = {
        check["id"]: check for check in _committed(envelope)["attestation"]["checks"]
    }
    assert set(before) == {
        "command:audit:name=ci-run",
        "command:audit:name=needs-toolchain",
    }

    code = main(
        [
            "signoff",
            "--attest",
            "10",
            "--inventory",
            inventory,
            "--records",
            str(_records_path(repo, 10)),
            "-o",
            str(envelope),
            "--skip-local-only",
        ]
    )
    capsys.readouterr()

    assert code == 0
    after = {
        check["id"]: check for check in _committed(envelope)["attestation"]["checks"]
    }
    assert after == before


def test_a_candidate_audit_is_handed_the_envelope_that_gets_committed(tmp_path, capsys):
    """A ``takes_candidate`` command audits ``$KLT_ATTEST_CANDIDATE`` as the
    committed baseline, so under ``--records`` it must see the judgment
    envelope -- not the live one, which carries what was moved out."""
    repo = _candidate_repo(tmp_path)
    (repo / "hygiene.md").write_text("# hygiene v1\n")
    inventory = _inventory_10(
        repo,
        [_check("audit", _tracer("audit", _CANDIDATE_PROBE), takes_candidate=True)],
    )
    envelope = repo / "evidence" / "item10.json"

    code = main(
        [
            "signoff",
            "--format",
            "json",
            "--attest",
            "10",
            "--inventory",
            inventory,
            "--records",
            str(repo / "attest" / "item10.records"),
            "-o",
            str(envelope),
        ]
    )
    capsys.readouterr()

    assert code == 0
    handed, probe = _trace(repo)
    assert handed.startswith("audit ") and not handed.endswith("<unset>")
    assert probe == "cand record_format=2 present=0"
    assert _committed(envelope)["attestation"]["record_format"] == 2


# --- flag discipline -------------------------------------------------------- #


def test_records_flag_refusals(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 9)
    output = repo / "evidence" / "item9.json"
    records = str(_records_path(repo, 9))
    attest = ["signoff", "--attest", "9", "--inventory", inventory]
    cases = [
        (["signoff", "--records", "r.ndjson", "--manifest", "m.json"], "--records"),
        ([*attest, "--records", records, "--check", str(output)], "--check"),
        ([*attest, "--records", str(output), "-o", str(output)], "--output"),
        ([*attest, "--records", inventory, "-o", str(output)], "inventory"),
        (
            [*attest, "--records", str(tmp_path / "r.ndjson"), "-o", str(output)],
            "outside",
        ),
        (
            [*attest, "--records", records, "-o", str(output), "--update-tool-pin"],
            "--update-tool-pin",
        ),
        (
            [
                "signoff",
                "--attest",
                "2",
                "--input",
                "x.gds",
                "--records",
                "r.ndjson",
                "-o",
                str(output),
            ],
            "not item 2",
        ),
        (
            ["signoff", "--record-run", "--records", "r.ndjson", "--", "true"],
            "record-run",
        ),
        (["signoff", "--bound-by", "a.sch", "--records", "r.ndjson"], "--records"),
        (
            ["signoff", "--diff-reports", "a.json", "b.json", "--records", "r.ndjson"],
            "--records",
        ),
        (
            ["signoff", "--repin", "--manifest", "m.json", "--records", "r.ndjson"],
            "--records",
        ),
    ]
    for argv, needle in cases:
        argv = [*argv[:1], "--format", "json", *argv[1:]]
        assert main(argv) != 0, argv
        assert needle in _message(capsys), argv


def test_records_without_output_writes_nothing(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 10)

    code = main(
        [
            "signoff",
            "--format",
            "json",
            "--attest",
            "10",
            "--inventory",
            inventory,
            "--records",
            "r.ndjson",
        ]
    )

    assert code != 0
    assert "requires --output" in _message(capsys)
    assert not (repo / "r.ndjson").exists()


def test_text_output_names_the_records_file(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 10)
    output = repo / "evidence" / "item10.json"

    code = main(
        [
            "signoff",
            "--attest",
            "10",
            "--inventory",
            inventory,
            "--records",
            str(_records_path(repo, 10)),
            "-o",
            str(output),
            "--format",
            "text",
        ]
    )

    assert code == 0
    out = capsys.readouterr().out
    assert f"records: {RECORDS.format(item=10)} (3 files)" in out
    assert (
        f"manifest entry: {{file: {output}, content_hash: {_hash_of(inventory)}}}"
        in out
    )


def test_a_records_file_that_cannot_be_written_is_named_in_the_error(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 10)
    output = repo / "evidence" / "item10.json"

    code = main(
        [
            "signoff",
            "--format",
            "json",
            "--attest",
            "10",
            "--inventory",
            inventory,
            "--records",
            str(repo / "attest"),
            "-o",
            str(output),
        ]
    )

    assert code == 1
    assert _message(capsys).startswith(f"could not write '{repo / 'attest'}'")
    assert not output.exists()


@pytest.mark.parametrize(
    "damage", ["unknown-format", "no-records-file"], ids=["unknown-format", "unbound"]
)
def test_a_record_format_envelope_this_build_cannot_read_is_refused(
    tmp_path, capsys, damage
):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 1, _item1_inventory())
    code, envelope = _attest(repo, 1, inventory, capsys)
    assert code == 0
    doc = _committed(envelope)
    if damage == "unknown-format":
        doc["attestation"]["record_format"] = 99
    else:
        del doc["provenance"]["input"]["records"]
    envelope.write_text(json.dumps(doc))

    code = main(
        [
            "signoff",
            "--format",
            "json",
            "--attest",
            "1",
            "--inventory",
            inventory,
            "--check",
            str(envelope),
        ]
    )

    assert code == 1
    assert (
        _message(capsys)
        == {
            "unknown-format": (
                f"committed envelope '{envelope}' declares record_format 99; this "
                "build reads 2 -- upgrade klt or check the path"
            ),
            "no-records-file": (
                f"committed envelope '{envelope}' names no records file "
                "(provenance.input.records) -- check the path"
            ),
        }[damage]
    )
