"""Windows home paths in text and JSON evidence (issue #12550)."""

import json

import pytest

from klayout_tools import env_provenance as ep
from klayout_tools.cli import main


@pytest.mark.parametrize(
    "text",
    [
        "C:/Users/someone/a.gds /Users/other/b.gds",
        '["C:/Users/someone/a.gds","/Users/other/b.gds"]',
    ],
)
def test_find_leaks_keeps_a_separate_posix_home_path(text):
    assert [leak["match"] for leak in ep.find_leaks(text)] == [
        "C:/Users/someone/a.gds",
        "/Users/other/b.gds",
    ]


def test_find_leaks_ignores_an_escaped_windows_placeholder():
    assert ep.find_leaks(json.dumps({"file": r"C:\Users\<author>\a.gds"})) == []


@pytest.mark.parametrize(("indent", "line"), [(None, 1), (2, 2)])
def test_cli_scan_escaped_windows_home_path(tmp_path, capsys, indent, line):
    record = tmp_path / "record.json"
    record.write_text(json.dumps({"file": r"C:\Users\someone\a.gds"}, indent=indent))
    command = ["env-provenance", "scan", str(record)]
    match = r"C:\\Users\\someone\\a.gds"

    assert main(command) == 3
    assert capsys.readouterr().out.splitlines() == [
        f"{record}:{line}: home-path: {match}",
        "leaked: 1 leak(s) in 1 file(s)",
    ]

    assert main([*command, "--format", "json"]) == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "leaked"
    assert payload["leak_count"] == 1
    assert payload["files"][0]["leaks"] == [
        {"kind": "home-path", "match": match, "line": line}
    ]
