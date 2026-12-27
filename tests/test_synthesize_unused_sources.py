"""Named sources a `klt synthesize` request declares that its top never uses
(issue #10945).

`hierarchy -check -top` drops every module the requested top cannot reach, and
nothing in the report said so. The Yosys log already holds the evidence: each
source's front-end section names the modules it defined, and the `hierarchy`
pass names each module it removed. This module covers the diagnostic built
from those lines -- `synthesize_unused_sources`, surfaced as the report's
`sources_unused` -- on real-shaped logs and through stubbed runs. The live
counterpart is `tests/test_synthesize_modules_live.py`.
"""

from __future__ import annotations

import json
import os
from itertools import chain
from pathlib import Path

import pytest

from klayout_tools import synthesize
from klayout_tools import synthesize_unused_sources as unused
from klayout_tools.cli import main
from klayout_tools.synthesize import run_synthesize
from test_synthesize import (
    _base_request,
    _setup_success_env,
    _stub_yosys_success,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.fixture
def repo_path(tmp_path: Path) -> Path:
    """`tests/test_synthesize.py`'s own `tmp_path` override (which seeds a
    `.git` marker, issue #1844) is module-local; this reproduces it, so path
    fields report `scope: "repo"` and the script carries relative paths."""
    (tmp_path / ".git").mkdir()
    return tmp_path


_PAD = "module pad; endmodule\n"

_LIVE_SHAPED_LOG = "\n".join(
    [
        "1. Executing Liberty frontend: $PDK_ROOT/gf180mcuD/libs.ref/liberty.lib",
        "Successfully finished Liberty frontend.",
        "",
        "2. Executing Verilog-2005 frontend: top2.v",
        "Parsing Verilog input from `top2.v' to AST representation.",
        "Generating RTLIL representation for module `\\top'.",
        "Successfully finished Verilog frontend.",
        "",
        "3. Executing Verilog-2005 frontend: leaf.v",
        "Parsing Verilog input from `leaf.v' to AST representation.",
        "Generating RTLIL representation for module `\\leaf'.",
        "Successfully finished Verilog frontend.",
        "",
        "4. Executing Verilog-2005 frontend: leaf_b.v",
        "Parsing Verilog input from `leaf_b.v' to AST representation.",
        "Generating RTLIL representation for module `\\leaf_b'.",
        "Successfully finished Verilog frontend.",
        "",
        "5. Executing Verilog-2005 frontend: unused.v",
        "Parsing Verilog input from `unused.v' to AST representation.",
        "Generating RTLIL representation for module `\\unused'.",
        "Successfully finished Verilog frontend.",
        "",
        "6. Executing HIERARCHY pass (managing design hierarchy).",
        "",
        "6.1. Analyzing design hierarchy..",
        "Top module:  \\top",
        "Used module:     \\leaf_b",
        "Used module:     \\leaf",
        "",
        "6.2. Analyzing design hierarchy..",
        "Top module:  \\top",
        "Used module:     \\leaf_b",
        "Used module:     \\leaf",
        "Removing unused module `\\unused'.",
        "Removed 1 unused modules.",
        "",
        "7. Executing SYNTH pass.",
    ]
)


def _frontend(number: int, text: str, *modules: str, stored: bool = False) -> list[str]:
    """One ``read_verilog`` front-end section as Yosys logs it. ``stored`` is
    the ``-defer`` form, which keeps the AST instead of generating."""
    lines = [
        f"{number}. Executing Verilog-2005 frontend: {text}",
        f"Parsing Verilog input from `{text}' to AST representation.",
    ]
    for module in modules:
        name = f"$abstract\\{module}" if stored else f"\\{module}"
        verb = "Storing AST" if stored else "Generating RTLIL"
        lines.append(f"{verb} representation for module `{name}'.")
    return [*lines, "Successfully finished Verilog frontend.", ""]


def _hierarchy(
    number: int, top: str, *, removed=(), derived=(), deferred: bool = False
) -> list[str]:
    """The ``hierarchy -check -top`` section: each derive it performed for the
    top's own elaboration, then each module it removed. In ``-defer`` mode it
    is the abstract definitions that go, the used ones included."""
    lines = [
        f"{number}. Executing HIERARCHY pass (managing design hierarchy).",
        "",
        f"{number}.1. Analyzing design hierarchy..",
        f"Top module:  \\{top}",
    ]
    for step, name in enumerate(derived, start=2):
        lines.append(
            f"{number}.{step}. Executing AST frontend in derive mode using "
            f"pre-parsed AST for module `\\{name}'."
        )
    for name in removed:
        prefix = "$abstract\\" if deferred else "\\"
        lines.append(f"Removing unused module `{prefix}{name}'.")
    lines.append(f"Removed {len(removed)} unused modules.")
    return [*lines, ""]


def _log(*sections: list[str]) -> str:
    return "\n".join(chain.from_iterable(sections))


def _indices(root: Path, log: str, *names: str) -> list[int]:
    """`unused_source_indices` on a log whose front-end sections spell the
    sources relative to ``root``, the commit-safe form of the script."""
    sources = [str(root / name) for name in names]
    return unused.unused_source_indices(log, sources, repo_root=str(root))


def _run(
    root: Path,
    monkeypatch,
    declared: list[str],
    log: str,
    files: dict[str, str] | None = None,
    **request,
) -> dict:
    """`_setup_success_env`'s PDK install, a request naming ``declared``
    (``gcd.v`` among them is the top) and a stubbed Yosys whose run log is
    ``log``: the report. ``files`` maps a source path to its text; a source
    it does not name gets an empty module of its own."""
    _setup_success_env(root, monkeypatch)
    texts = {
        str(Path(entry) if os.path.isabs(entry) else root / entry): text
        for entry, text in (files or {}).items()
    }
    for entry in declared:
        path = Path(entry) if os.path.isabs(entry) else root / entry
        if str(path) not in texts:
            path.parent.mkdir(parents=True, exist_ok=True)
            texts[str(path)] = f"module {path.stem}; endmodule\n"
    for path, text in texts.items():
        Path(path).write_text(text, encoding="utf-8")
    request_path = _write_request(
        root / "request.json", _base_request(sources=list(declared), **request)
    )
    _stub_yosys_success(monkeypatch, yosys_log=log)
    return run_synthesize(request_path)


def _listed(report: dict) -> list[str | None]:
    return [entry["path"] for entry in report["sources_unused"]]


_BOTH_REMOVED = _log(
    _hierarchy(5, "gcd", removed=["pad", "extra"]),
    _frontend(1, "pad.v", "pad"),
    _frontend(2, "gcd.v", "gcd"),
    _frontend(3, "extra.v", "extra"),
)
_EXTRA_DERIVED = _log(
    _hierarchy(5, "gcd", removed=["pad", "extra"], derived=["extra"]),
    _frontend(1, "pad.v", "pad"),
    _frontend(2, "gcd.v", "gcd"),
    _frontend(3, "extra.v", "extra"),
)


def test_live_shaped_log_names_the_source_whose_only_module_was_removed(tmp_path):
    """Yosys 0.67+post output trimmed from `yosys -s` on the issue's design:
    `top2.v` instantiates `leaf.v` and `leaf_b.v`, nothing instantiates
    `unused.v`, and the liberty read comes first as in the production script.
    """
    assert _indices(
        tmp_path, _LIVE_SHAPED_LOG, "top2.v", "leaf.v", "leaf_b.v", "unused.v"
    ) == [3]


@pytest.mark.parametrize(
    ("log", "names", "expected"),
    [
        pytest.param(
            _BOTH_REMOVED, ("pad.v", "gcd.v", "extra.v"), [0, 2], id="removed"
        ),
        pytest.param(
            _EXTRA_DERIVED,
            ("pad.v", "gcd.v", "extra.v"),
            [0],
            id="parameterised-instance",
        ),
        pytest.param("", ("pad.v", "gcd.v"), [], id="no-log-evidence"),
        pytest.param(
            _log(_frontend(1, "pad.v", "pad")),
            ("pad.v", "gcd.v"),
            [],
            id="no-hierarchy-section",
        ),
        pytest.param(
            _log(_hierarchy(3, "gcd", removed=["pad"]), _frontend(1, "gcd.v", "gcd")),
            ("pad.v", "gcd.v"),
            [],
            id="no-front-end-section-for-the-removed-module",
        ),
        pytest.param(
            _log(
                _hierarchy(
                    6, "gcd", removed=["pad", "gcd"], derived=["gcd"], deferred=True
                ),
                _frontend(1, "pad.v", "pad", stored=True),
                _frontend(2, "gcd.v", "gcd", stored=True),
            ),
            ("pad.v", "gcd.v"),
            [0],
            id="deferred",
        ),
        pytest.param(
            _log(
                _hierarchy(
                    6,
                    "gcd",
                    removed=["pad", "gcd", "helper"],
                    derived=["gcd", "helper"],
                    deferred=True,
                ),
                _frontend(1, "pad.v", "pad", stored=True),
                _frontend(2, "gcd.v", "gcd", stored=True),
                _frontend(3, "helper.v", "helper", stored=True),
            ),
            ("pad.v", "gcd.v", "helper.v"),
            [0],
            id="deferred-parameterised-instance",
        ),
    ],
)
def test_indices_from_the_log(tmp_path, log, names, expected):
    assert _indices(tmp_path, log, *names) == expected


def test_a_source_with_a_retained_and_a_removed_module_is_used(tmp_path):
    log = _log(
        _hierarchy(4, "gcd", removed=["orphan", "links"]),
        _frontend(1, "mixed.v", "orphan", "helper"),
        _frontend(2, "gcd.v", "gcd"),
        _frontend(3, "links.v", "links"),
    )
    assert _indices(tmp_path, log, "mixed.v", "gcd.v", "links.v") == [2]


@pytest.mark.parametrize("repo_root", [None, "given"])
def test_the_front_end_path_text_may_be_absolute_or_repo_relative(tmp_path, repo_root):
    """Without a repo root only the absolute spelling is a match: the
    executed script wrote absolute paths (the statistics-dump capture)."""
    sources = [str(tmp_path / "pad.v"), str(tmp_path / "gcd.v")]
    relative = _log(_hierarchy(3, "gcd", removed=["pad"]), _frontend(1, "pad.v", "pad"))
    absolute = _log(
        _hierarchy(3, "gcd", removed=["pad"]), _frontend(1, sources[0], "pad")
    )
    kwargs = {"repo_root": str(tmp_path)} if repo_root else {}

    assert unused.unused_source_indices(absolute, sources, **kwargs) == [0]
    assert unused.unused_source_indices(relative, sources, **kwargs) == (
        [0] if repo_root else []
    )


def test_a_log_that_read_a_converted_file_attributes_nothing(tmp_path):
    converted = str(tmp_path / ".klt" / "synthesize" / "run-1" / "gcd_sv2v.v")
    log = _log(
        _frontend(1, converted, "gcd", "pad"), _hierarchy(3, "gcd", removed=["pad"])
    )

    assert _indices(tmp_path, log, "gcd.v", "pad.v") == []


def test_a_blackbox_only_source_is_not_listed(tmp_path):
    """An empty module is a blackbox, which `hierarchy` keeps without logging
    a removal: there is no evidence, so nothing is claimed."""
    log = _log(_frontend(1, "pad.v", "pad"), _hierarchy(3, "gcd"))

    assert _indices(tmp_path, log, "pad.v", "gcd.v") == []


def test_a_derive_before_hierarchy_does_not_keep_a_module(tmp_path):
    """``chparam`` derives before ``hierarchy`` runs; only a derive the top's
    own elaboration performed says a removed module is in use."""
    log = "\n".join(
        [
            *_frontend(1, "pad.v", "pad"),
            *_frontend(2, "gcd.v", "gcd"),
            "4. Executing AST frontend in derive mode using pre-parsed AST for "
            "module `\\pad'.",
            *_hierarchy(5, "gcd", removed=["pad"]),
        ]
    )

    assert _indices(tmp_path, log, "pad.v", "gcd.v") == [0]


def test_a_single_source_request_is_never_reported(tmp_path):
    log = _log(_frontend(1, "gcd.v", "gcd"), _hierarchy(3, "gcd", removed=["gcd"]))

    assert _indices(tmp_path, log, "gcd.v") == []


def test_report_lists_unused_sources_in_request_order_with_request_relative_names(
    repo_path, monkeypatch
):
    report = _run(repo_path, monkeypatch, ["pad.v", "gcd.v", "extra.v"], _BOTH_REMOVED)

    assert report["sources_unused"] == [
        {"path": "pad.v", "scope": "request"},
        {"path": "extra.v", "scope": "request"},
    ]


def test_report_keeps_a_source_whose_module_a_parameterised_instance_derived(
    repo_path, monkeypatch
):
    report = _run(repo_path, monkeypatch, ["pad.v", "gcd.v", "extra.v"], _EXTRA_DERIVED)

    assert report["sources_unused"] == [{"path": "pad.v", "scope": "request"}]


def test_report_without_log_evidence_lists_nothing(repo_path, monkeypatch):
    report = _run(repo_path, monkeypatch, ["pad.v", "gcd.v"], "")

    assert report["sources_unused"] == []


def test_a_single_source_report_carries_an_empty_list(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_yosys_success(monkeypatch)

    assert run_synthesize(request_path)["sources_unused"] == []


def test_an_absolutely_spelled_source_is_the_usual_envelope(repo_path, monkeypatch):
    outside = repo_path.parent / "outside-10945"
    outside.mkdir()
    declared = [str(outside / "pad.v"), "gcd.v", str(repo_path / "extra.v")]
    report = _run(
        repo_path,
        monkeypatch,
        declared,
        _log(
            _frontend(1, declared[0], "pad"),
            _frontend(2, "gcd.v", "gcd"),
            _frontend(3, "extra.v", "extra"),
            _hierarchy(5, "gcd", removed=["pad", "extra"]),
        ),
    )

    assert report["sources_unused"] == [
        {"path": None, "scope": "external"},
        {"path": "extra.v", "scope": "repo"},
    ]
    assert str(outside) not in json.dumps(report)


@pytest.mark.parametrize(
    "log_names_a_source", [False, True], ids=["converted", "named"]
)
def test_an_sv2v_run_claims_nothing(repo_path, monkeypatch, log_names_a_source):
    """Yosys read one converted file; its modules cannot be attributed back to
    the named sources, whatever the log's front-end sections say."""

    def fake_convert(sources, output_path, error, defines=None):
        Path(output_path).write_text("module gcd; endmodule\n", encoding="utf-8")
        return output_path, "sv2v 0.0.13"

    monkeypatch.setattr(synthesize, "convert_sources", fake_convert)
    converted = str(repo_path / ".klt" / "synthesize" / "run-1" / "gcd_sv2v.v")
    frontends = (
        [_frontend(1, "pad.v", "pad"), _frontend(2, "gcd.v", "gcd")]
        if log_names_a_source
        else [_frontend(1, converted, "gcd", "pad")]
    )

    report = _run(
        repo_path,
        monkeypatch,
        ["pad.v", "gcd.v"],
        _log(*frontends, _hierarchy(3, "gcd", removed=["pad"])),
        sv_frontend="sv2v",
    )

    assert report["provenance"]["sv_frontend"]["route"] == "sv2v"
    assert report["sources_unused"] == []


def test_rerun_drifts_when_the_list_of_unused_sources_changes(repo_path, monkeypatch):
    report = _run(repo_path, monkeypatch, ["pad.v", "gcd.v", "extra.v"], _BOTH_REMOVED)
    report["sources_unused"] = report["sources_unused"][:1]
    report_path = repo_path / "gcd.synth.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")

    result = synthesize.rerun_synthesize_report(
        str(report_path), str(repo_path / "request.json")
    )

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == ["sources_unused"]


def test_text_output_names_the_unused_sources(repo_path, monkeypatch, capsys):
    _run(repo_path, monkeypatch, ["pad.v", "gcd.v", "extra.v"], _BOTH_REMOVED)
    argv = ["synthesize", str(repo_path / "request.json"), "--format", "text"]

    assert main(argv) == 0

    assert "sources_unused: pad.v, extra.v" in capsys.readouterr().out


def test_text_output_is_silent_when_nothing_is_unused(repo_path, monkeypatch, capsys):
    _run(repo_path, monkeypatch, ["pad.v", "gcd.v"], "")
    argv = ["synthesize", str(repo_path / "request.json"), "--format", "text"]

    assert main(argv) == 0

    assert "sources_unused" not in capsys.readouterr().out
