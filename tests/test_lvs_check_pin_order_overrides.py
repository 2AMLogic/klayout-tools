"""``klt lvs --check`` of a portable report whose pin-order file is external
(issue #9886).

``portable_paths: true`` records a pin-order file outside the checkout as
``{"path": null, "scope": "external"}`` beside its digest, and a digest whose
path resolves nowhere is ``unverifiable`` (exit 4) -- a fresh report could
never be verified where the external library is absent. ``--pin-order-file
INDEX=PATH`` supplies the file for one recorded digest and
``--skip-external-pin-order`` waives the redacted ones; plain ``--check``
stays strict. Companion of ``test_lvs_pin_order_portability.py``, split for
the file-size ceiling.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

import test_lvs as base
from klayout_tools import lvs_pin_order_check
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, check_lvs_report, run_lvs
from klayout_tools.lvs_pin_order_check import parse_pin_order_file_overrides

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

REDACTED = {"path": None, "scope": "external"}
SOURCES = "provenance.pin_order_sources"
DIGEST = f"{SOURCES}[0].sha256"
PDK_LIBRARY = "sky130A/libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice"
EXTERNAL_REASON = (
    'recorded path is {"path": null, "scope": "external"}: the report names '
    "no location for this pin-order source, so its digest is waived by "
    "--skip-external-pin-order"
)


def _checkout(tmp_path, monkeypatch) -> Path:
    repo = tmp_path / "checkout"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.chdir(repo)
    return repo


def _external_report(
    repo: Path, unpack: Path, *, portable: bool = True
) -> tuple[str, Path]:
    """Commit a report (no PDK, no deck) whose one pin-order source is
    ``unpack/pin.spice``, a library outside the checkout: ``portable`` records
    it redacted, the default keeps its absolute path."""
    request = json.loads(base._gate_level_replay_request(repo, with_library=False))
    unpack.mkdir()
    library = unpack / "pin.spice"
    Path(request["reference"]["pin_order_files"][0]).rename(library)
    request["reference"]["pin_order_files"] = [str(library)]
    request["portable_paths"] = portable
    report = run_lvs(json.dumps(request))
    (entry,) = report["provenance"]["pin_order_sources"]
    assert entry["path"] == (REDACTED if portable else str(library))
    assert len(entry["sha256"]) == 64
    return base._commit_report(repo, report), library


def _mixed_report(repo: Path, unpack: Path, monkeypatch) -> tuple[str, Path]:
    """The same with every other input kind beside the external file: a PDK
    library resolved through ``$PDK_ROOT`` (index 0), a repo-local pin-order
    file (1), the external one (2), and a deck-qualified layout."""
    request = json.loads(base._gate_level_replay_request(repo, with_library=True))
    macro = Path(request["reference"]["pin_order_files"][0])
    unpack.mkdir()
    external = unpack / "pin.spice"
    external.write_text(macro.read_text(encoding="utf-8"), encoding="utf-8")
    reference = request["reference"]
    monkeypatch.setenv("PDK_ROOT", reference["pdk_root"])
    reference["pin_order_files"] = [str(macro), str(external)]
    request["layout"]["deck"] = "sky130"
    request["portable_paths"] = True
    report = run_lvs(json.dumps(request))
    assert [entry["path"] for entry in report["provenance"]["pin_order_sources"]] == [
        f"$PDK_ROOT/{PDK_LIBRARY}",
        {"path": "macro.spice", "scope": "repo"},
        REDACTED,
    ]
    return base._commit_report(repo, report), external


def _check(capsys, report: str, *flags: str) -> tuple[int, dict]:
    code = main(["lvs", "--check", report, *flags, "--format", "json"])
    return code, json.loads(capsys.readouterr().out)


def _failing(result: dict) -> list[str]:
    return [check["field"] for check in result["checks"] if not check["match"]]


def _error(capsys) -> str:
    return json.loads(capsys.readouterr().err)["error"]["message"]


def _rewrite(report: str, edit) -> None:
    data = json.loads(Path(report).read_text(encoding="utf-8"))
    edit(data)
    Path(report).write_text(json.dumps(data), encoding="utf-8")


def test_plain_check_stays_unverifiable_for_a_redacted_pin_order_digest(
    tmp_path, monkeypatch, capsys
):
    """The strict default is unchanged: only the pin-order digest fails."""
    repo = _checkout(tmp_path, monkeypatch)
    report, _ = _external_report(repo, tmp_path / "pdk_unpack")
    code, result = _check(capsys, report)
    assert code == 4 and result["status"] == "unverifiable"
    assert _failing(result) == [DIGEST] and "skipped" not in result
    assert result["checks"][2]["actual"] is None
    assert result["checks"][2]["status"] == "unverifiable"


def _deny_read(path):
    raise PermissionError(path)


def test_pin_order_file_override_verifies_a_redacted_digest(
    tmp_path, monkeypatch, capsys
):
    """Identical bytes exit 0, changed bytes exit 3, and a missing or
    unreadable override exits 4."""
    repo = _checkout(tmp_path, monkeypatch)
    report, library = _external_report(repo, tmp_path / "pdk_unpack")
    override = ("--pin-order-file", f"0={library}")
    code, result = _check(capsys, report, *override)
    assert code == 0 and result["status"] == "match"
    assert [check["field"] for check in result["checks"]] == [
        "environment.layout_sha256",
        "environment.reference_sha256",
        DIGEST,
    ]
    assert "skipped" not in result

    original = library.read_bytes()
    library.write_bytes(original + b"\n* edited\n")
    code, result = _check(capsys, report, *override)
    assert code == 3 and result["status"] == "drifted"
    assert _failing(result) == [DIGEST]

    library.unlink()
    code, result = _check(capsys, report, *override)
    assert code == 4 and result["status"] == "unverifiable"
    (missing,) = [check for check in result["checks"] if not check["match"]]
    assert missing["actual"] is None and missing["status"] == "unverifiable"
    assert missing["file"] == str(library)
    assert missing["input_not_found"]["resolved"] == str(library)

    library.mkdir()
    assert _check(capsys, report, *override)[0] == 4
    library.rmdir()
    library.write_bytes(original)
    monkeypatch.setattr(lvs_pin_order_check, "sha256_file", _deny_read)
    code, result = _check(capsys, report, *override)
    assert code == 4 and "could not read" in result["checks"][2]["reason"]


def test_pin_order_file_override_selects_its_index_and_reads_the_given_path(
    tmp_path, monkeypatch, capsys
):
    """``INDEX`` picks one source among several; the path follows the
    ``--layout`` spelling (relative to the current directory, ``=`` allowed)."""
    repo = _checkout(tmp_path, monkeypatch)
    report, external = _mixed_report(repo, tmp_path / "pdk_unpack", monkeypatch)
    code, result = _check(capsys, report, "--pin-order-file", f"2={external}")
    assert code == 0 and result["status"] == "match"

    equal = external.with_name("pin=order.spice")
    equal.write_bytes(external.read_bytes())
    monkeypatch.chdir(external.parent)
    assert _check(capsys, report, "--pin-order-file", "2=pin=order.spice")[0] == 0

    changed = tmp_path / "changed.spice"
    changed.write_bytes((repo / "macro.spice").read_bytes() + b"\n* edited\n")
    code, result = _check(
        capsys,
        report,
        "--pin-order-file",
        f"1={changed}",
        "--pin-order-file",
        "2=pin.spice",
    )
    assert code == 3 and _failing(result) == [f"{SOURCES}[1].sha256"]


def test_pin_order_file_override_verifies_a_report_with_an_absolute_recorded_path(
    tmp_path, monkeypatch, capsys
):
    """A default-mode report keeps the absolute path; once that file is gone
    the override verifies its digest just the same."""
    repo = _checkout(tmp_path, monkeypatch)
    committed, library = _external_report(repo, tmp_path / "pdk_unpack", portable=False)
    moved = library.with_name("moved.spice")
    library.rename(moved)
    assert _check(capsys, committed)[0] == 4
    assert _check(capsys, committed, "--pin-order-file", f"0={moved}")[0] == 0


@pytest.mark.parametrize(
    "selector",
    ["pin.spice", "0", "0=", "0=  ", " 0=/tmp/pin.spice", "-1=/tmp/pin.spice", "1.0=x"],
)
def test_check_rejects_a_malformed_pin_order_file_selector(
    tmp_path, monkeypatch, capsys, selector
):
    repo = _checkout(tmp_path, monkeypatch)
    report, _ = _external_report(repo, tmp_path / "pdk_unpack")
    args = [
        "lvs",
        "--check",
        report,
        f"--pin-order-file={selector}",
        "--format",
        "json",
    ]
    assert main(args) == 1
    assert f"--pin-order-file entry {selector!r} is not INDEX=PATH" in _error(capsys)


def test_check_rejects_duplicate_and_unrecorded_pin_order_file_selectors(
    tmp_path, monkeypatch
):
    repo = _checkout(tmp_path, monkeypatch)
    report, library = _external_report(repo, tmp_path / "pdk_unpack")
    with pytest.raises(LvsError, match=r"--pin-order-file names index 0 twice"):
        parse_pin_order_file_overrides([f"0={library}", "0=other.spice"])
    for index in (1, 99):
        with pytest.raises(LvsError, match=rf"--pin-order-file {index}=.* records 1 "):
            check_lvs_report(report, pin_order_files={index: str(library)})
    _rewrite(
        report, lambda data: data["provenance"]["pin_order_sources"][0].pop("sha256")
    )
    with pytest.raises(LvsError, match=r"--pin-order-file 0=.*records no sha256"):
        check_lvs_report(report, pin_order_files={0: str(library)})
    assert check_lvs_report(report)["status"] == "match"


def test_skip_external_pin_order_waives_each_redacted_digest(
    tmp_path, monkeypatch, capsys
):
    """Only the redacted digest is waived: it moves to ``skipped`` with its
    field and reason, and the exit code reflects the checks that ran."""
    repo = _checkout(tmp_path, monkeypatch)
    report, _ = _mixed_report(repo, tmp_path / "pdk_unpack", monkeypatch)
    code, result = _check(capsys, report, "--skip-external-pin-order")
    assert code == 0 and result["status"] == "match"
    assert result["skipped"] == [
        {"field": f"{SOURCES}[2].sha256", "reason": EXTERNAL_REASON}
    ]
    assert [check["field"] for check in result["checks"]] == [
        "environment.layout_sha256",
        "environment.reference_sha256",
        f"{SOURCES}[0].sha256",
        f"{SOURCES}[1].sha256",
        "provenance.deck.content_hash",
    ]
    assert all(check["match"] for check in result["checks"])

    assert main(["lvs", "--check", report, "--skip-external-pin-order"]) == 0
    text = capsys.readouterr().out
    assert f"  [SKIPPED] {SOURCES}[2].sha256: {EXTERNAL_REASON}" in text
    assert "status: match" in text


def test_skipping_external_digests_keeps_every_other_input_checked(
    tmp_path, monkeypatch, capsys
):
    """A drift in a resolvable PDK input, a repo-local input, the layout, the
    reference or the deck still exits 3 under the waiver."""
    repo = _checkout(tmp_path, monkeypatch)
    report, external = _mixed_report(repo, tmp_path / "pdk_unpack", monkeypatch)
    flag = ("--skip-external-pin-order",)
    waived = f"{SOURCES}[2].sha256"
    for path, field in (
        (Path(os.environ["PDK_ROOT"]) / PDK_LIBRARY, f"{SOURCES}[0].sha256"),
        (repo / "macro.spice", f"{SOURCES}[1].sha256"),
        (repo / "layout.spice", "environment.layout_sha256"),
        (repo / "ref.v", "environment.reference_sha256"),
    ):
        saved = path.read_bytes()
        path.write_bytes(saved + b"\n* edited\n")
        code, result = _check(capsys, report, *flag)
        assert code == 3 and result["status"] == "drifted"
        assert _failing(result) == [field]
        assert [entry["field"] for entry in result["skipped"]] == [waived]
        path.write_bytes(saved)
    assert _check(capsys, report, *flag)[0] == 0

    def stale_deck(data):
        data["provenance"]["deck"]["content_hash"] = "sha256:" + "0" * 64

    external.write_bytes(external.read_bytes() + b"\n* edited\n")
    _rewrite(report, stale_deck)
    code, result = _check(capsys, report, *flag)
    assert code == 3 and _failing(result) == ["provenance.deck.content_hash"]
    assert result["deck_only_drift"] is True
    assert [entry["field"] for entry in result["skipped"]] == [waived]


def test_skip_external_pin_order_waives_only_the_redacted_recorded_shape(
    tmp_path, monkeypatch, capsys
):
    """A token no root places, an ``absent`` envelope and a missing absolute
    path each stay ``unverifiable``: none is the redacted external shape."""
    repo = _checkout(tmp_path, monkeypatch)
    report, library = _external_report(repo, tmp_path / "pdk_unpack")
    library.unlink()
    monkeypatch.delenv("PDK_ROOT", raising=False)
    gone = str(library)
    for path in (
        "$PDK_ROOT/nowhere/pin.spice",
        {"path": None, "scope": "absent"},
        gone,
    ):

        def redigest(data, path=path):
            data["provenance"]["pin_order_sources"][0]["path"] = path

        _rewrite(report, redigest)
        code, result = _check(capsys, report, "--skip-external-pin-order")
        assert code == 4 and result["status"] == "unverifiable"
        assert _failing(result) == [DIGEST] and "skipped" not in result


def test_an_explicit_override_is_still_checked_beside_the_waiver(
    tmp_path, monkeypatch, capsys
):
    repo = _checkout(tmp_path, monkeypatch)
    report, library = _external_report(repo, tmp_path / "pdk_unpack")
    library.write_bytes(library.read_bytes() + b"\n* edited\n")
    code, result = _check(
        capsys, report, "--skip-external-pin-order", "--pin-order-file", f"0={library}"
    )
    assert code == 3 and result["status"] == "drifted"
    assert _failing(result) == [DIGEST] and "skipped" not in result


def test_an_external_included_file_is_waived_or_blocks_the_check(
    tmp_path, monkeypatch, capsys
):
    """A redacted include of an overridden source is its own unverifiable
    digest; the waiver lists it while the supplied source is still checked."""
    repo = _checkout(tmp_path, monkeypatch)
    unpack = tmp_path / "pdk_unpack"
    request = json.loads(base._gate_level_replay_request(repo, with_library=False))
    source = Path(request["reference"]["pin_order_files"][0])
    unpack.mkdir()
    library = unpack / "pin.spice"
    library.write_text(source.read_text(encoding="utf-8") + "\n.include models.spice\n")
    (unpack / "models.spice").write_text("* models\n")
    source.unlink()
    request["reference"]["pin_order_files"] = [str(library)]
    request["portable_paths"] = True
    committed = base._commit_report(repo, run_lvs(json.dumps(request)))
    include = f"{SOURCES}[0].includes[0].sha256"
    override = ("--pin-order-file", f"0={library}")

    code, result = _check(capsys, committed, *override)
    assert code == 4 and _failing(result) == [include]

    code, result = _check(capsys, committed, *override, "--skip-external-pin-order")
    assert code == 0 and result["status"] == "match"
    assert [entry["field"] for entry in result["skipped"]] == [include]
    assert "include" in result["skipped"][0]["reason"]
    assert "--skip-external-pin-order" in result["skipped"][0]["reason"]


def test_pin_order_check_flags_require_a_cheap_check(tmp_path, monkeypatch, capsys):
    repo = _checkout(tmp_path, monkeypatch)
    request = base._gate_level_replay_request(repo, with_library=False)
    report, library = _external_report(repo, tmp_path / "pdk_unpack")
    for flags in (["--pin-order-file", f"0={library}"], ["--skip-external-pin-order"]):
        assert main(["lvs", request, *flags, "--format", "json"]) == 1
        assert "require --check <report>" in _error(capsys)
        args = ["lvs", "--check", report, "--rerun", *flags, "--format", "json"]
        assert main(args) == 1
        assert "not replayed under --rerun" in _error(capsys)
    # The older --check-only flags keep their refusals beside the new ones.
    for flags, message in (
        (["--rerun"], "--rerun requires --check <report>"),
        (["--layout", "x.spice"], "--layout requires --check <report>"),
        (["--reference", "x.spice"], "--reference requires --check <report>"),
    ):
        assert main(["lvs", request, *flags, "--format", "json"]) == 1
        assert message in _error(capsys)
