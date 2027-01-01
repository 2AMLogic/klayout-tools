"""The fixed header ``DATE`` of every SDF ``klt`` delivers (issue #12499).

OpenSTA's ``write_sdf`` stamps the wall clock into the header, so two exports
of one design never shared a digest. The producer tests below run each export
twice against an engine whose clock moves between files -- a same-second run
cannot pass by accident -- and compare with the engine's own file under the
same conversion: only the ``DATE`` value may differ.
"""

from __future__ import annotations

import errno
import json
import os
import stat
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_ICARUS
from klayout_tools import extract_spef, post_route_sta, sdf_date
from klayout_tools.cli import main
from klayout_tools.place_and_route import (
    rerun_place_and_route_report,
    run_place_and_route,
)
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from klayout_tools.sdf_time_unit import convert_sdf_text
from test_sdf_time_unit import _OPENSTA_SDF, _par_env, _sha256, _sta_env

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: Written out here, not read from the module: the value is the contract.
_FIXED = "Thu Jan 01 00:00:00 1970"
_ENGINE = "Mon Nov 30 22:49:40 2026"  # the fixture's own OpenSTA timestamp
_UNDATED = _OPENSTA_SDF.replace(f' (DATE "{_ENGINE}")\n', "")
_SLOWER = _OPENSTA_SDF.replace("44.373:44.373:44.373", "44.374:44.374:44.374", 1)
assert _OPENSTA_SDF.count(_ENGINE) == 1 and "DATE" not in _UNDATED
assert _SLOWER != _OPENSTA_SDF

UNITS = pytest.mark.parametrize("unit", [None, "1ns"])


def _fixed(path: Path, data: bytes | str, mode: int | None = None) -> bytes:
    """``data`` written to ``path`` and delivered; the bytes then on disk."""
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    if mode is not None:
        path.chmod(mode)
    sdf_date.deliver(str(path), "request.sdf", ValueError)
    return path.read_bytes()


def _changed_lines(before: str, after: str) -> list[tuple[str, str]]:
    old, new = before.split("\n"), after.split("\n")
    assert len(old) == len(new)
    return [(a, b) for a, b in zip(old, new, strict=True) if a != b]


def _sdf(header: str, body: str = "") -> str:
    return f'(DELAYFILE (SDFVERSION "3.0") {header} (TIMESCALE 1ps)\n{body})\n'


# --------------------------------------------------------------------------- #
# The rewrite itself
# --------------------------------------------------------------------------- #


def test_the_fixed_date_is_the_spef_writers():
    assert sdf_date.SDF_DATE_PLACEHOLDER == _FIXED
    assert extract_spef._SPEF_DATE_PLACEHOLDER == _FIXED


def test_only_the_date_value_of_real_opensta_output_changes(tmp_path):
    delivered = _fixed(tmp_path / "top.sdf", _OPENSTA_SDF, 0o640).decode()

    assert _changed_lines(_OPENSTA_SDF, delivered) == [
        (f' (DATE "{_ENGINE}")', f' (DATE "{_FIXED}")')
    ]
    # The engine's mode, not a scratch file's, and nothing left beside it.
    assert stat.S_IMODE((tmp_path / "top.sdf").stat().st_mode) == 0o640
    assert [entry.name for entry in tmp_path.iterdir()] == ["top.sdf"]


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(_UNDATED, id="undated"),
        pytest.param(_OPENSTA_SDF.replace(_ENGINE, _FIXED), id="already-fixed"),
        pytest.param(_sdf('// (DATE "now")\n'), id="line-comment"),
        pytest.param(_sdf('/* (DATE "now") */'), id="block-comment"),
        pytest.param(_sdf('(DESIGN "(DATE \\"now\\")")'), id="quoted-string"),
        pytest.param(_sdf("(DATE)"), id="no-value"),
        pytest.param(_sdf("(DATE 2027)"), id="unquoted-value"),
        pytest.param(_sdf('(DATE "now" "then")'), id="two-values"),
        pytest.param(_sdf('(DATED "now")'), id="other-keyword"),
        pytest.param(
            _sdf("", '(CELL (CELLTYPE "c") (INSTANCE u) (DATE "now"))\n'),
            id="inside-a-cell",
        ),
        pytest.param(
            _sdf("", '(CELL (CELLTYPE "c") (INSTANCE u))\n(DATE "now")\n'),
            id="after-the-cells",
        ),
        pytest.param('(DATE "now")\n', id="not-a-delayfile"),
    ],
)
def test_a_file_without_a_header_timestamp_is_not_rewritten(tmp_path, text):
    path = tmp_path / "top.sdf"
    path.write_text(text, encoding="utf-8")
    engine_file = path.stat()

    sdf_date.deliver(str(path), "request.sdf", ValueError)

    # Not written at all: the engine's own file is still the one on disk.
    assert path.read_text(encoding="utf-8") == text
    delivered = path.stat()
    assert (delivered.st_ino, delivered.st_mtime_ns) == (
        engine_file.st_ino,
        engine_file.st_mtime_ns,
    )


@pytest.mark.parametrize(
    ("clause", "expected"),
    [
        ('(DATE "Fri Jan  1 13:58:51 2027")', f'(DATE "{_FIXED}")'),
        ('(  date\t/* when */ "now"  )', f'(  date\t/* when */ "{_FIXED}"  )'),
        ('(DATE\r\n "a \\" quote) (CELL")', f'(DATE\r\n "{_FIXED}")'),
        ('(DATE "")', f'(DATE "{_FIXED}")'),
    ],
)
def test_the_clause_keeps_its_own_formatting(tmp_path, clause, expected):
    # Bytes no UTF-8 reader accepts, CRLF line ends and a ``(CELL`` inside a
    # header comment and string: none may move, and none ends the header early.
    before = b'(DELAYFILE\r\n (DESIGN "caf\xe9 (CELL") // (CELL\r\n '
    after = b'\r\n (CELL (CELLTYPE "c") (INSTANCE \xff) (DATE "kept"))\r\n)\r\n'

    delivered = _fixed(tmp_path / "top.sdf", before + clause.encode() + after)

    assert delivered == before + expected.encode() + after


def test_a_file_that_cannot_be_read_is_left_to_its_reader(tmp_path):
    # Both producers read the file next and report it as they always have.
    sdf_date.deliver(str(tmp_path / "gone.sdf"), "request.sdf", ValueError)

    assert list(tmp_path.iterdir()) == []


def test_a_failed_replace_keeps_the_engine_file_and_no_scratch(tmp_path, monkeypatch):
    path = tmp_path / "top.sdf"
    path.write_text(_OPENSTA_SDF, encoding="utf-8")

    def full_disk(source, target):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), target)

    monkeypatch.setattr(sdf_date.os, "replace", full_disk)
    with pytest.raises(ValueError) as caught:
        sdf_date.deliver(str(path), "request.post_route_sdf", ValueError)

    assert str(caught.value) == (
        "request.post_route_sdf: cannot replace the header DATE of the written "
        "SDF 'top.sdf': No space left on device"
    )  # the file's name, never a host path
    assert path.read_text(encoding="utf-8") == _OPENSTA_SDF
    assert [entry.name for entry in tmp_path.iterdir()] == ["top.sdf"]


# --------------------------------------------------------------------------- #
# Both producers, stubbed engine
# --------------------------------------------------------------------------- #


class _Engine:
    """OpenSTA's ``write_sdf`` for a stubbed session: the fixture -- or the
    text registered for the corner in the file's name -- stamped by a clock
    that moves one second per file, as the real one stamps the wall clock."""

    def __init__(self, text: str = _OPENSTA_SDF, **by_corner: str) -> None:
        self.text, self.by_corner = text, by_corner
        self.written: list[str] = []

    def __call__(self, sdf_path: str) -> str:
        corner = next((name for name in self.by_corner if name in sdf_path), None)
        text = self.text if corner is None else self.by_corner[corner]
        stamp = f"Mon Nov 30 22:49:{41 + len(self.written)} 2026"
        self.written.append(text.replace(_ENGINE, stamp))
        return self.written[-1]


def _same_export(engine_text: str, unit: str | None) -> str:
    """The engine's own file under the conversion the request asked for."""
    return engine_text if unit is None else convert_sdf_text(engine_text, unit)[0]


def _unit_fields(prefix: str, unit: str | None) -> dict[str, str]:
    return {} if unit is None else {f"{prefix}time_unit": unit}


def _sta_run(request_path: str, tmp_path: Path) -> tuple[str, dict]:
    report = run_sta(request_path)
    sdf_file = tmp_path / ".klt" / "sta" / "top.tt_025C_1v80.sdf"
    assert report["sdf"]["content_hash"] == _sha256(sdf_file)
    return sdf_file.read_text(encoding="utf-8"), report["sdf"]


@UNITS
def test_sta_exports_agree_across_engine_timestamps(tmp_path, monkeypatch, unit):
    engine = _Engine()
    request_path = _sta_env(
        tmp_path, monkeypatch, engine, sdf=True, **_unit_fields("sdf_", unit)
    )

    first, first_record = _sta_run(request_path, tmp_path)
    second, second_record = _sta_run(request_path, tmp_path)

    assert len(set(engine.written)) == 2  # the engine's two files differed
    assert first == second
    assert first_record == second_record
    for written in engine.written:
        before = _same_export(written, unit)
        assert _changed_lines(before, first) == [
            (line, f' (DATE "{_FIXED}")')
            for line in before.split("\n")
            if line.startswith(" (DATE ")
        ]


@UNITS
def test_sta_leaves_undated_output_undated(tmp_path, monkeypatch, unit):
    request_path = _sta_env(
        tmp_path, monkeypatch, _UNDATED, sdf=True, **_unit_fields("sdf_", unit)
    )

    delivered, _ = _sta_run(request_path, tmp_path)

    assert delivered == _same_export(_UNDATED, unit)
    assert "DATE" not in delivered


@UNITS
def test_sta_a_changed_delay_changes_bytes_and_digest(tmp_path, monkeypatch, unit):
    engine = _Engine()
    request_path = _sta_env(
        tmp_path, monkeypatch, engine, sdf=True, **_unit_fields("sdf_", unit)
    )
    delivered, record = _sta_run(request_path, tmp_path)

    engine.text = _SLOWER
    slower, slower_record = _sta_run(request_path, tmp_path)

    assert len(_changed_lines(delivered, slower)) == 1
    assert slower_record["content_hash"] != record["content_hash"]
    assert {**slower_record, "content_hash": None} == {**record, "content_hash": None}


def test_sta_sweep_corners_agree_across_runs_and_stay_distinct(tmp_path, monkeypatch):
    from test_post_route_sta import (
        _setup_multi_corner_env,
        _stub_openroad_multi_corner,
    )
    from test_sdf_time_unit import _write_fixture_sdf_after

    (tmp_path / "top.spef").write_text("*D_NET clk 0.01\n*END\n", encoding="utf-8")
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, spef="top.spef", sdf=True
    )
    _stub_openroad_multi_corner(monkeypatch)
    engine = _Engine(ss_100C_1v60=_SLOWER)
    _write_fixture_sdf_after(post_route_sta, monkeypatch, engine)
    out_dir = tmp_path / ".klt" / "sta"

    runs = []
    for _ in range(2):
        report = run_sta(request_path)
        corners = {entry["corner"]: entry["sdf"] for entry in report["corners"]}
        assert sorted(corners) == ["ss_100C_1v60", "tt_025C_1v80"]
        files = {name: out_dir / f"top.{name}.sdf" for name in corners}
        for name, record in corners.items():
            assert record["content_hash"] == _sha256(files[name])
        runs.append(({n: f.read_bytes() for n, f in files.items()}, corners))

    assert len(set(engine.written)) == 4  # four files, four timestamps
    assert runs[0] == runs[1]
    delivered, records = runs[0]
    assert delivered["tt_025C_1v80"] != delivered["ss_100C_1v60"]
    assert (
        records["tt_025C_1v80"]["content_hash"]
        != records["ss_100C_1v60"]["content_hash"]
    )


def test_sta_reports_a_file_it_cannot_rewrite_as_an_error(tmp_path, monkeypatch):
    request_path = _sta_env(tmp_path, monkeypatch, sdf=True)

    def read_only(source, target):
        raise OSError(errno.EROFS, os.strerror(errno.EROFS), target)

    monkeypatch.setattr(sdf_date.os, "replace", read_only)
    with pytest.raises(
        PostRouteStaError,
        match=r"request\.sdf: cannot replace the header DATE .*Read-only file system",
    ):
        run_sta(request_path)


def _par_run(request_path: str, unit: str | None) -> tuple[str, dict]:
    spef_sta = run_place_and_route(request_path)["spef_sta"]
    sdf_file = Path(spef_sta["sdf_path"])
    if unit is None:  # the default report still carries no digest
        assert "sdf_content_hash" not in spef_sta
    else:
        assert spef_sta["sdf_content_hash"] == _sha256(sdf_file)
    return sdf_file.read_text(encoding="utf-8"), spef_sta


def _par(tmp_path, monkeypatch, engine, unit: str | None) -> str:
    return _par_env(
        tmp_path,
        monkeypatch,
        engine,
        post_route_sdf=True,
        **_unit_fields("post_route_sdf_", unit),
    )


@UNITS
def test_par_exports_agree_across_engine_timestamps(tmp_path, monkeypatch, unit):
    engine = _Engine()
    request_path = _par(tmp_path, monkeypatch, engine, unit)

    first, first_fields = _par_run(request_path, unit)
    second, second_fields = _par_run(request_path, unit)

    assert len(set(engine.written)) == 2
    assert first == second
    assert first_fields == second_fields
    for written in engine.written:
        before = _same_export(written, unit)
        assert _changed_lines(before, first) == [
            (line, f' (DATE "{_FIXED}")')
            for line in before.split("\n")
            if line.startswith(" (DATE ")
        ]


@UNITS
def test_par_leaves_undated_output_undated(tmp_path, monkeypatch, unit):
    request_path = _par(tmp_path, monkeypatch, _UNDATED, unit)

    delivered, _ = _par_run(request_path, unit)

    assert delivered == _same_export(_UNDATED, unit)
    assert "DATE" not in delivered


@UNITS
def test_par_rerun_drifts_on_a_changed_delay_but_not_on_the_timestamp(
    tmp_path, monkeypatch, unit
):
    engine = _Engine()
    request_path = _par(tmp_path, monkeypatch, engine, unit)
    committed = run_place_and_route(request_path)
    delivered = Path(committed["spef_sta"]["sdf_path"]).read_text(encoding="utf-8")
    report_path = tmp_path / "committed.json"
    report_path.write_text(json.dumps(committed), encoding="utf-8")

    same = rerun_place_and_route_report(str(report_path), request_path)

    assert len(set(engine.written)) == 2
    assert (same["status"], same["drift"]) == ("match", [])

    engine.text = _SLOWER
    changed = rerun_place_and_route_report(str(report_path), request_path)

    fresh = changed["fresh"]["spef_sta"]
    slower = Path(fresh["sdf_path"]).read_text(encoding="utf-8")
    assert len(_changed_lines(delivered, slower)) == 1
    if unit is None:  # no digest to drift: the bytes are the only record
        assert (changed["status"], changed["drift"]) == ("match", [])
        return
    assert fresh["sdf_content_hash"] == _sha256(Path(fresh["sdf_path"]))
    assert changed["status"] == "drifted"
    assert [entry["field"] for entry in changed["drift"]] == [
        "spef_sta.sdf_content_hash"
    ]


# --------------------------------------------------------------------------- #
# The consumer: `klt functional-verification` under Icarus
# --------------------------------------------------------------------------- #

_BENCH = """`timescale 1ps/1ps
module probe(input a, output y);
  specify (a => y) = 0; endspecify
  buf(y, a);
endmodule
module top(input a, output y); probe u(a,y); endmodule
module tb;
  reg a; wire y; top dut(a,y);
  initial begin a=0; #20; a=1; #20; $finish; end
  always @(posedge y) begin
    if ($time == 27) $display("PASS"); else $display("FAIL");
  end
endmodule
"""

#: OpenSTA's header, clause for clause, over one 7 ps arc the bench times.
_ANNOTATED_SDF = """(DELAYFILE
 (SDFVERSION "3.0")
 (DESIGN "top")
 (DATE "Fri Jan  1 13:58:51 2027")
 (VENDOR "Parallax")
 (PROGRAM "STA")
 (VERSION "3.2.0")
 (DIVIDER .)
 (VOLTAGE 1.800::1.800)
 (PROCESS "1.000::1.000")
 (TEMPERATURE 25.000::25.000)
 (TIMESCALE 1ps)
 (CELL
  (CELLTYPE "probe")
  (INSTANCE u)
  (DELAY
   (ABSOLUTE
    (IOPATH a y (7.000:7.000:7.000) (7.000:7.000:7.000))
   )
  )
 )
)
"""


@SKIP_NO_ICARUS
def test_icarus_annotates_the_delivered_file_as_it_does_the_engines(tmp_path, capsys):
    (tmp_path / "bench.v").write_text(_BENCH, encoding="utf-8")
    sdf = tmp_path / "route.sdf"
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.functional_verification.request/1",
                "engine": "icarus",
                "sources": ["bench.v"],
                "hdl_toplevel": "top",
                "testbench": {
                    "verilog_top": "tb",
                    "dut_instance": "tb.dut",
                    "pass_marker": "PASS",
                    "fail_marker": "FAIL",
                },
                "options": {"sdf": {"file": sdf.name, "corner": "typ"}},
            }
        ),
        encoding="utf-8",
    )

    def verify() -> dict:
        code = main(["functional-verification", str(request), "--format", "json"])
        report = json.loads(capsys.readouterr().out)
        assert code == 0
        return report

    sdf.write_text(_ANNOTATED_SDF, encoding="utf-8")
    dated = verify()
    sdf_date.deliver(str(sdf), "request.sdf", ValueError)
    assert sdf.read_text(encoding="utf-8") == _ANNOTATED_SDF.replace(
        "Fri Jan  1 13:58:51 2027", _FIXED
    )
    fixed = verify()

    # The bench passes only when the SDF's 7 ps arc is the delay applied.
    assert dated["status"] == fixed["status"] == "pass"
    before, after = dated["environment"]["sdf"], fixed["environment"]["sdf"]
    assert before["annotated"] is after["annotated"] is True
    # Each report names the bytes it read; nothing else about the run moved.
    assert after["file"]["sha256"] == _sha256(sdf) != before["file"]["sha256"]
    assert {**after, "file": None} == {**before, "file": None}
