"""`request.requires_tools`: build-time tool pins resolved before any build
(issue #4473). Stub executables on a tmp ``PATH``; no real simulator."""

from __future__ import annotations

import hashlib
import stat
from pathlib import Path

import pytest

from klayout_tools import functional_verification as fv
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)
from test_functional_verification import (
    _RESULTS_XML_WITH_SKIP,
    _base_request,
    _FakeRunner,
    _setup_inputs,
    _stub_runner,
    _write_proposals,
    _write_request,
)


def _make_tool(bindir: Path, name: str, version_line: str, rc: int = 0) -> Path:
    bindir.mkdir(exist_ok=True)
    path = bindir / name
    path.write_text(
        "#!/bin/sh\n"
        'test "$1" = "--version" || exit 2\n'
        f"echo\necho '{version_line}' >&2\nexit {rc}\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _request(tmp_path: Path, bindir: Path, tools) -> str:
    _setup_inputs(tmp_path)
    return _write_request(
        tmp_path / "request.json",
        _base_request(env={"PATH": str(bindir)}, requires_tools=tools),
    )


@pytest.mark.parametrize(
    "tools",
    [
        "sail",
        {"name": "sail"},
        [["sail"]],
        [{}],
        [{"name": ""}],
        [{"name": 3}],
        [{"name": "a", "version": 1}],
        [{"name": "a", "sha256": 2}],
        [{"name": "a", "bogus": "x"}],
    ],
)
def test_malformed_requires_tools_is_a_request_error(tmp_path, tools):
    _setup_inputs(tmp_path)
    request_path = _write_request(
        tmp_path / "request.json", _base_request(requires_tools=tools)
    )
    with pytest.raises(FunctionalVerificationError, match="request.requires_tools"):
        run_functional_verification(request_path)


def test_all_unmet_tools_listed_and_no_build_started(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    tool = _make_tool(bindir, "sail", "Sail 0.19")
    request_path = _request(
        tmp_path,
        bindir,
        [
            {"name": "definitely-not-a-tool"},
            {"name": "sail", "version": "9.9"},
            {"name": "sail", "sha256": "0" * 64},
            {"name": "also-missing"},
        ],
    )
    runner = _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))
    with pytest.raises(FunctionalVerificationError) as info:
        run_functional_verification(request_path)

    exc = info.value
    assert exc.code == "missing_tool"
    assert [u["name"] for u in exc.details["unmet_tools"]] == [
        "definitely-not-a-tool",
        "sail",
        "sail",
        "also-missing",
    ]
    assert exc.details["unmet_tools"][1]["found"]["version"] == "Sail 0.19"
    assert exc.details["unmet_tools"][2]["found"]["sha256"] == _sha(tool)
    for name in ("definitely-not-a-tool", "also-missing"):
        assert name in str(exc)
    assert not list(tmp_path.glob("**/build_*.log"))
    assert not hasattr(runner, "build_kwargs") or not runner.build_kwargs


def test_present_tools_are_echoed_and_path_from_request_env_is_used(
    tmp_path, monkeypatch
):
    bindir = tmp_path / "bin"
    tool = _make_tool(bindir, "sail", "Sail 0.19.1", rc=1)  # non-zero --version
    request_path = _request(
        tmp_path,
        bindir,
        [{"name": "sail", "version": "0.19", "sha256": _sha(tool).upper()}],
    )
    _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))

    response = run_functional_verification(request_path)

    assert response["environment"]["tools"] == [
        {
            "name": "sail",
            "path": str(tool),
            "version": "Sail 0.19.1",
            "sha256": _sha(tool),
        }
    ]


@pytest.mark.parametrize(
    "script",
    ["#!/bin/sh\nexit 0\n", "#!/missing-klt-test-interpreter\n"],
    ids=["silent", "missing-interpreter"],
)
def test_unavailable_tool_banner_preserves_executable_details(tmp_path, script):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    tool = bindir / "sail"
    tool.write_text(script, encoding="utf-8")
    tool.chmod(0o755)
    request = _request(tmp_path, bindir, [{"name": "sail", "version": "0.19"}])
    with pytest.raises(FunctionalVerificationError) as error:
        run_functional_verification(request)
    assert error.value.code == "missing_tool"
    (unmet,) = error.value.details["unmet_tools"]
    assert unmet["found"] == {"path": str(tool), "version": None, "sha256": _sha(tool)}
    assert unmet["reason"] == "version '0.19' not in --version output"


@pytest.mark.parametrize("omitted", [True, False])
def test_omitted_or_empty_requires_tools_only_adds_empty_tools(
    tmp_path, monkeypatch, omitted
):
    _setup_inputs(tmp_path)
    extra = {} if omitted else {"requires_tools": []}
    request_path = _write_request(tmp_path / "request.json", _base_request(**extra))
    _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))

    response = run_functional_verification(request_path)

    assert response["environment"]["tools"] == []


_ICARUS_BANNER = "Icarus Verilog version 13.0 (stable) (v13_0)"


def _make_icarus_stub(bindir: Path) -> Path:
    """An ``iverilog`` that rejects ``--version`` like the real one and prints
    its banner only for ``-V`` (issue #7094)."""
    bindir.mkdir(exist_ok=True)
    path = bindir / "iverilog"
    path.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-V" ]; then\n'
        f"  echo '{_ICARUS_BANNER}'\n"
        "  echo 'Copyright stub'\n"
        "  exit 0\n"
        "fi\n"
        "echo \"$0: invalid option -- '-'\" >&2\n"
        "exit 1\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_mutations_report_unmet_tools_with_supported_cocotb(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    _make_icarus_stub(bindir)
    request = _request(
        tmp_path, bindir, [{"name": "nope"}, {"name": "iverilog", "version": "12.0"}]
    )
    proposals = _write_proposals(
        tmp_path / "proposals.json", {"scope": ["gcd.v"], "proposals": []}
    )
    monkeypatch.setattr(fv, "_cocotb_version", lambda: "2.1.0")

    with pytest.raises(FunctionalVerificationError) as info:
        fv.run_functional_verification_with_mutations(request, proposals)

    assert info.value.code == "missing_tool"
    missing, mismatched = info.value.details["unmet_tools"]
    assert missing["name"] == "nope"
    assert mismatched["found"]["version"] == _ICARUS_BANNER


def test_matching_iverilog_pin_is_probed_with_dash_v(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    tool = _make_icarus_stub(bindir)
    request_path = _request(tmp_path, bindir, [{"name": "iverilog", "version": "13.0"}])
    runner = _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))

    response = run_functional_verification(request_path)

    assert runner.build_kwargs
    assert response["environment"]["tools"] == [
        {
            "name": "iverilog",
            "path": str(tool),
            "version": _ICARUS_BANNER,
            "sha256": _sha(tool),
        }
    ]


def test_mismatched_iverilog_pin_reports_banner_and_no_build(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    tool = _make_icarus_stub(bindir)
    request_path = _request(tmp_path, bindir, [{"name": "iverilog", "version": "12.0"}])
    runner = _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))

    with pytest.raises(FunctionalVerificationError) as info:
        run_functional_verification(request_path)

    assert info.value.code == "missing_tool"
    (unmet,) = info.value.details["unmet_tools"]
    assert unmet["found"] == {
        "path": str(tool),
        "version": _ICARUS_BANNER,
        "sha256": _sha(tool),
    }
    assert unmet["reason"] == "version '12.0' not in -V output"
    assert not hasattr(runner, "build_kwargs") or not runner.build_kwargs
