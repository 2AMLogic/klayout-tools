"""Windows home paths in text and JSON evidence (issue #12550)."""

import json
import time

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


@pytest.mark.parametrize(
    ("first", "separator", "second"),
    [
        ("/home/alice/a.gds", ",", r"C:\Users\bob\b.gds"),
        (r"C:\Users\alice\bin", ";", "/home/bob/bin"),
        ("/home/alice/a,b;c.gds", ",", "C:/Users/bob/b,c;d.gds"),
        ("C:/Users/alice/bin", ":", "/Users/bob/bin"),
        ("/Users/alice/x", ":", "/Users/bob/y"),
        ("C:/Users/alice/x", "=", "C:/Users/bob/y"),
        ("/home/alice/x", "=", "C:/Users/bob/y"),
        (r"C:\Users\alice\src", "=", "/home/bob/src"),
        ("/home/alice/src", "=", "/home/bob/src"),
    ],
)
def test_find_leaks_separates_paths_at_delimiters(first, separator, second):
    text = f"PATH={first}{separator}{second}"
    assert [leak["match"] for leak in ep.find_leaks(text)] == [first, second]


@pytest.mark.parametrize("second", ["C:/Users/bob/y", "/home/bob/y"])
def test_find_leaks_separates_single_quoted_paths(second):
    text = f"['C:/Users/alice/x','{second}']"
    assert [leak["match"] for leak in ep.find_leaks(text)] == [
        "C:/Users/alice/x',",
        f"{second}']",
    ]


@pytest.mark.parametrize("tail", ["", r'\q"}'])
def test_find_leaks_reads_an_unterminated_json_string_once(tail):
    path = "C:/Users/someone/a.gds"
    log = json.dumps([{"a": "b"}] * 4000)
    record = json.dumps({"file": path, "log": log}).removesuffix('"}') + tail
    started = time.process_time()
    leaks = ep.find_leaks(record)
    # Rescanning from every escaped quote takes over ten CPU seconds here.
    assert time.process_time() - started < 2
    assert leaks == [{"kind": "home-path", "match": path, "line": 1}]


def test_find_leaks_distinguishes_json_whitespace_from_windows_separators():
    path = r"C:\Users\alice\new\test.gds"
    assert ep.find_leaks(f'file="{path}"') == [
        {"kind": "home-path", "match": path, "line": 1}
    ]
    record = json.dumps({"log": f"input:\n{path}\r\n\t/Users/bob/b.gds\nfinished"})
    assert ep.find_leaks(record) == [
        {"kind": "home-path", "match": r"C:\\Users\\alice\\new\\test.gds", "line": 1},
        {"kind": "home-path", "match": "/Users/bob/b.gds", "line": 1},
    ]


def test_find_leaks_only_reads_escapes_in_the_json_part_of_a_log_line():
    text = r'path: "project\t/home/runner/x" {"log" : "run\t/home/bob/y"}'
    assert ep.find_leaks(text) == [
        {"kind": "home-path", "match": "/home/bob/y", "line": 1}
    ]


def test_find_leaks_allows_a_line_break_before_the_json_colon():
    text = json.dumps({"log": "input:\n/home/bob/y"}, separators=(",", "\n  : "))
    assert ep.find_leaks(text) == [
        {"kind": "home-path", "match": "/home/bob/y", "line": 2}
    ]


@pytest.mark.parametrize(
    "path", [r"C:/Users\tom\test.gds", r"C:/Users/tom\test.gds", r"C:/Users\bob\n.gds"]
)
def test_cli_scan_keeps_a_quoted_path_that_looks_like_json_escapes(
    tmp_path, capsys, path
):
    log = tmp_path / "run.log"
    log.write_text(f'file="{path}"\n')
    command = ["env-provenance", "scan", str(log)]

    assert main(command) == 3
    assert capsys.readouterr().out.splitlines() == [
        f"{log}:1: home-path: {path}",
        "leaked: 1 leak(s) in 1 file(s)",
    ]

    assert main([*command, "--format", "json"]) == 3
    assert json.loads(capsys.readouterr().out)["files"][0]["leaks"] == [
        {"kind": "home-path", "match": path, "line": 1}
    ]


@pytest.mark.parametrize(
    ("text", "matches"),
    [
        # JSON would read these separators as tabs, so the whole path is kept.
        (r'{"file": "C:/Users\tom\test.gds"}', [r"C:/Users\tom\test.gds"]),
        # An escape before another home path separates the two.
        (
            r'{"log": "C:/Users\tom\test.gds\n/home/bob/x\n"}',
            [r"C:/Users\tom\test.gds", "/home/bob/x"],
        ),
        (r'{"log": "C:/Users\nC:\\Users\\bob\\x\n"}', [r"C:\\Users\\bob\\x"]),
        (r'{"log": "C:/Users/tom\n/home/bob\n"}', ["C:/Users/tom", "/home/bob"]),
        # Reading the second path's separator as a tab must not extend the first.
        (
            r'{"log": "/home/alice/a,C:/Users\tom\test.gds"}',
            ["/home/alice/a", r"C:/Users\tom\test.gds"],
        ),
        # A record cut off mid-string still separates paths from escapes.
        (r'{"log": "input:\nC:\\Users\\tom\\a.g', [r"C:\\Users\\tom\\a.g"]),
    ],
)
def test_find_leaks_never_drops_a_path_to_a_json_escape(text, matches):
    assert [leak["match"] for leak in ep.find_leaks(text)] == matches


@pytest.mark.parametrize(
    ("log", "matches"),
    [
        # A directory or user named "t" is part of the path in either spelling.
        (
            r"C:\Users\alice\project\t/home/runner/a.gds",
            [r"C:\Users\alice\project\t/home/runner/a.gds"],
        ),
        (r"C:\Users\t/home/runner/a.gds", [r"C:\Users\t/home/runner/a.gds"]),
        (r"project\t/home/runner/a.gds", []),
        (r"project\u0020/home/runner/a.gds", []),
        (r'input: "C:\Users\someone\a.gds"', [r"C:\Users\someone\a.gds"]),
        # A real tab still separates two paths, even after a trailing separator.
        (
            "C:\\Users\\alice\\project\t/home/runner/a.gds",
            [r"C:\Users\alice\project", "/home/runner/a.gds"],
        ),
        (
            "C:\\Users\\alice\\project\\\t/home/runner/a.gds",
            ["C:\\Users\\alice\\project\\", "/home/runner/a.gds"],
        ),
    ],
)
@pytest.mark.parametrize("spelling", ["plain", "json", "truncated"])
def test_cli_scan_distinguishes_separators_from_escapes(
    tmp_path, capsys, log, matches, spelling
):
    record = tmp_path / "record.log"
    if spelling != "plain":
        log = json.dumps({"log": log})
        if spelling == "truncated":
            log = log.removesuffix('"}')
        matches = [match.replace("\\", "\\\\") for match in matches]
    record.write_text(log)
    command = ["env-provenance", "scan", str(record)]
    status = 3 if matches else 0

    assert main(command) == status
    assert capsys.readouterr().out.splitlines()[: len(matches)] == [
        f"{record}:1: home-path: {match}" for match in matches
    ]

    assert main([*command, "--format", "json"]) == status
    payload = json.loads(capsys.readouterr().out)
    assert payload["leak_count"] == len(matches)
    assert payload["files"][0]["leaks"] == [
        {"kind": "home-path", "match": match, "line": 1} for match in matches
    ]


def test_assert_no_leaks_accepts_a_relative_windows_path(monkeypatch):
    monkeypatch.setattr(ep, "_local_identifiers", lambda: [])
    ep.assert_no_leaks({"path": r"project\t/home/runner/a.gds"})


def test_find_leaks_preserves_trailing_backslashes_and_verbatim_identifiers():
    record = json.dumps({"log": "C:\\Users\\alice\\\nfinished"})
    assert ep.find_leaks(record, extra_identifiers=[r"alice\\\nfinished"]) == [
        {"kind": "home-path", "match": r"C:\\Users\\alice\\", "line": 1},
        {"kind": "identifier", "match": r"alice\\\nfinished", "line": 1},
    ]


def test_find_leaks_preserves_unicode_escapes_inside_the_path():
    log = "input:\u00a0" + r"C:\Users\alice\café.gds" + "\vfinished"
    assert ep.find_leaks(json.dumps({"log": log})) == [
        {"kind": "home-path", "match": r"C:\\Users\\alice\\caf\u00e9.gds", "line": 1}
    ]


def test_find_leaks_ignores_an_escaped_windows_placeholder():
    assert ep.find_leaks(json.dumps({"file": r"C:\Users\<author>\a.gds"})) == []


@pytest.mark.parametrize(
    ("prefix", "indent", "line"),
    [("", None, 1), ("", 2, 2), ("input:\n", None, 1), ("input:\t", None, 1)],
)
def test_cli_scan_escaped_windows_home_path(tmp_path, capsys, prefix, indent, line):
    record = tmp_path / "record.json"
    log = prefix + r"C:\Users\someone\a.gds"
    record.write_text(json.dumps({"log": log}, indent=indent))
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
