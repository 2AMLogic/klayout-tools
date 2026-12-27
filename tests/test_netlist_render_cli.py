"""The CLI surface of ``klt netlist --render``, its missing-symbol report and
its units (issue #11345).

Split from ``test_netlist_render.py``, which holds the invocation contract
and the failure modes against the stub xschem; the stubs and helpers are
shared with it. Everything here runs against that stub too.
"""

# ruff: noqa: F811  (fixtures imported from the sibling test module)

from __future__ import annotations

import json
import os
import stat

import pytest

from klayout_tools._provenance import content_hash_bytes
from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError
from klayout_tools.netlist_render import (
    RENDER_XSCHEM_FLAGS,
    _pixels,
    _publish,
    _render_timeout_message,
    missing_symbols_warning,
    run_render,
)
from test_netlist import (  # noqa: F401  (fixtures and helpers from the sibling module)
    _fake_pdk_root,
    _write_schematic,
    _write_stub,
    argv_log,
)
from test_netlist_render import (
    _DRAW_NONZERO_EXIT,
    _STUB_DRAWS_MISSING_SYMBOL,
    _STUB_DRAWS_NONZERO_EXIT,
    _STUB_PREAMBLE,
    _SVG_BYTES,
    KNOWN_BYTES,
    _error,
)

# --------------------------------------------------------------------------- #
# (3) A symbol xschem could not load is drawn as a box, and reported
# --------------------------------------------------------------------------- #


def test_a_missing_symbol_is_reported_as_a_warning_not_a_failure(
    tmp_path, argv_log, capsys
):
    """The picture is the point, so the image is published with its
    placeholder boxes; the symbols xschem named go to ``warnings`` and
    stderr, deduplicated, so the gap is not silent."""
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_MISSING_SYMBOL)
    image = tmp_path / "block.svg"

    code = main(_render_argv(schematic, str(image), binary))

    assert code == 0
    captured = capsys.readouterr()
    assert "klt netlist: warning:" in captured.err
    assert "badge.sym" in captured.err
    payload = json.loads(captured.out)
    assert payload["status"] == "rendered"
    assert b"---MISSING SYMBOL---" in image.read_bytes()
    [warning] = payload["warnings"]
    assert warning["code"] == "missing_symbols"
    assert warning["count"] == 2
    assert warning["symbols"] == ["badge.sym"]
    assert "2 instance(s)" in warning["message"]


def test_a_missing_symbol_report_without_a_name_still_counts():
    warning = missing_symbols_warning([""])

    assert warning is not None
    assert warning["count"] == 1
    assert warning["symbols"] == []
    assert "of 1 instance(s)." in warning["message"]


def test_the_count_is_of_instances_and_the_names_are_deduplicated():
    warning = missing_symbols_warning(["b.sym", "a.sym", "b.sym"])

    assert warning is not None
    assert warning["count"] == 3
    assert warning["symbols"] == ["b.sym", "a.sym"]


def test_no_unresolved_instance_means_no_warning():
    assert missing_symbols_warning([]) is None


@pytest.mark.parametrize(
    ("label", "unresolved", "count"),
    [("---MISSING SYMBOL---", "", 0), ("A", "hidden.sym\\0", 1)],
    ids=["a-label-with-the-words", "a-hidden-placeholder"],
)
def test_the_warning_follows_symbol_resolution_not_the_drawn_text(
    tmp_path, argv_log, label, unresolved, count
):
    """A label may spell the placeholder's words, and a hidden instance draws
    no placeholder: only xschem's own resolution says which is missing."""
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(
        tmp_path,
        _STUB_PREAMBLE
        + f"""
printf '{unresolved}' > "$KLT_RENDER_REPORT"
printf '%s' '<svg xmlns="http://www.w3.org/2000/svg"><text>{label}</text></svg>' \\
  > "$plotfile"
exit 0
""",
    )

    report = run_render(schematic, str(tmp_path / "b.svg"), xschem_binary=binary)

    assert sum(w["count"] for w in report.get("warnings", [])) == count


def test_a_framed_image_is_published_without_namespace_prefixes(tmp_path, argv_log):
    """A label beyond the plot makes klt enlarge the view box; the published
    file is still xschem's markup, and the payload describes that file."""
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(
        tmp_path,
        _STUB_PREAMBLE
        + """
: > "$KLT_RENDER_REPORT"
printf '%s' '<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="700">' \\
  '<path d="M0 0L1 1"/><text font-size="20" transform="translate(900, 350)">' \\
  'WWWWWWWWWW</text></svg>' > "$plotfile"
exit 0
""",
    )
    image = tmp_path / "wide.svg"

    report = run_render(schematic, str(image), xschem_binary=binary)

    published = image.read_bytes()
    assert published.startswith(b"<svg viewBox=")
    assert b"<path " in published and b"<text " in published
    assert b"ns0:" not in published
    assert report["image"]["bytes"] == len(published)
    assert report["image"]["content_hash"] == content_hash_bytes(published)


# --------------------------------------------------------------------------- #
# (4) CLI surface: exit codes, usage errors and the shared envelope
# --------------------------------------------------------------------------- #


def _render_argv(schematic: str, image: str, binary: str, *extra: str) -> list[str]:
    return [
        "netlist",
        schematic,
        "--render",
        image,
        "--xschem-binary",
        binary,
        "--format",
        "json",
        *extra,
    ]


def test_cli_render_json_envelope(tmp_path, argv_log, capsys):
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)
    image = tmp_path / "block.svg"

    assert main(_render_argv(schematic, str(image), binary)) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 1
    assert payload["schematic"] == schematic
    assert payload["image"]["path"] == str(image)
    assert image.read_bytes() == _SVG_BYTES


def test_cli_render_text_output_qualifies_the_exit_status(tmp_path, argv_log, capsys):
    """As for a netlist, the courtesy rendering never prints the exit status
    bare next to a success."""
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)

    argv = _render_argv(schematic, str(tmp_path / "b.svg"), binary)
    assert main(argv[:-2]) == 0

    out = capsys.readouterr().out
    assert "status: rendered" in out
    assert "image: " in out
    assert "format: svg  size: 1000x700" in out
    assert "exit_status=10" in out
    assert "not the verdict" in out
    assert "-x" in out


def test_cli_error_uses_the_shared_error_envelope(tmp_path, argv_log, capsys):
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)

    code = main(
        _render_argv(str(tmp_path / "nope.sch"), str(tmp_path / "b.svg"), binary)
    )

    assert code == 1
    error = _error(capsys)
    assert error["command"] == "netlist"
    assert "schematic not found" in error["message"]


@pytest.mark.parametrize(
    "flag",
    [
        "--check",
        "--block",
        "--ignore-comments",
        "--relative-paths",
        "--no-provenance-header",
        "--canonical-wrap",
        "--allow-unevaluated-expr",
        "--erc",
        "--subckt block",
    ],
)
def test_flags_that_shape_the_export_do_not_apply_to_a_render(
    tmp_path, argv_log, capsys, flag
):
    """Each is a usage error (exit 2) through the envelope, naming the flag,
    and xschem is never launched."""
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)

    code = main(_render_argv(schematic, str(tmp_path / "b.svg"), binary, *flag.split()))

    assert code == 2
    named = flag.split()[0]
    assert _error(capsys)["message"] == (
        f"{named} shapes the SPICE export and does not apply with --render"
    )
    assert not argv_log.exists()


@pytest.mark.parametrize("via", ["flag", "environment"])
def test_the_batch_backend_is_refused_not_overridden(
    tmp_path, argv_log, capsys, monkeypatch, via
):
    """The image is always drawn here, so a batch request is refused with the
    way out, never silently run locally."""
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)
    extra: list[str] = []
    if via == "flag":
        extra = ["--backend", "batch"]
    else:
        monkeypatch.setenv("KLT_NETLIST_BACKEND", "batch")

    code = main(_render_argv(schematic, str(tmp_path / "b.svg"), binary, *extra))

    assert code == 1
    assert _error(capsys)["message"] == (
        "--render is not supported with --backend batch; use --backend local"
    )
    assert not argv_log.exists()

    assert (
        main(
            _render_argv(
                schematic, str(tmp_path / "b.svg"), binary, "--backend", "local"
            )
        )
        == 0
    )


def test_render_and_output_are_mutually_exclusive(tmp_path):
    schematic = _write_schematic(tmp_path)

    with pytest.raises(SystemExit) as excinfo:
        main(
            [
                "netlist",
                schematic,
                "-o",
                str(tmp_path / "block.spice"),
                "--render",
                str(tmp_path / "block.svg"),
            ]
        )

    assert excinfo.value.code == 2


# --------------------------------------------------------------------------- #
# (5) Units: the message, the publish step and the dimension reader
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("killed", [True, False])
def test_timeout_message_names_the_bound_the_flags_and_the_destination(killed):
    """Asserted without a subprocess, so the wording contract does not rest
    on the (slower) hang tests."""
    message = _render_timeout_message(
        ["xschem", *RENDER_XSCHEM_FLAGS], "out.svg", 7.5, killed, "some output", ""
    )

    assert "within 7.5s" in message
    assert " ".join(RENDER_XSCHEM_FLAGS) in message
    assert "No image was written to out.svg" in message
    assert "--timeout-s" in message
    assert "some output" in message
    assert ("SIGKILLed" in message) is killed
    assert ("exited on SIGTERM" in message) is not killed


def test_pixels_reads_only_plain_counts():
    assert _pixels("1000") == 1000
    assert _pixels("100%") is None
    assert _pixels("12.5") is None
    assert _pixels(None) is None


def test_publish_replaces_the_destination_in_one_step(tmp_path):
    """Nothing staged is left behind, and a new file keeps the caller's
    umask like any artifact klt writes."""
    target = tmp_path / "nested" / "block.svg"
    target.parent.mkdir()
    target.write_bytes(KNOWN_BYTES)

    _publish(str(target), b"<svg/>")

    assert target.read_bytes() == b"<svg/>"
    assert os.listdir(target.parent) == ["block.svg"]
    umask = os.umask(0)
    os.umask(umask)
    assert stat.S_IMODE(target.stat().st_mode) == 0o666 & ~umask


def test_publish_refuses_a_directory(tmp_path):
    (tmp_path / "dir.svg").mkdir()

    with pytest.raises(NetlistError, match="cannot replace non-regular output"):
        _publish(str(tmp_path / "dir.svg"), b"<svg/>")

    assert os.listdir(tmp_path / "dir.svg") == []


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root ignores directory permissions",
)
def test_publish_reports_an_unwritable_parent_and_leaves_nothing_staged(tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    os.chmod(locked, 0o500)
    try:
        with pytest.raises(NetlistError, match="could not write image to"):
            _publish(str(locked / "block.svg"), b"<svg/>")
    finally:
        os.chmod(locked, 0o700)
    assert os.listdir(locked) == []


def test_symbol_path_and_pdk_reach_the_renderer_as_they_do_the_export(
    tmp_path, argv_log, monkeypatch
):
    """The same environment the export builds: a resolved PDK exported,
    ``--symbol-path`` ahead of any inherited ``XSCHEM_USER_LIBRARY_PATH``, and
    the same directories handed to the forced search-path command."""
    root = _fake_pdk_root(tmp_path)
    syms = tmp_path / "syms"
    syms.mkdir()
    schematic = _write_schematic(tmp_path)
    env_log = tmp_path / "env.log"
    monkeypatch.setenv("ENV_LOG", str(env_log))
    binary = _write_stub(
        tmp_path,
        _STUB_PREAMBLE
        + r"""
printf 'PDK_ROOT=%s\nPDK=%s\nXSCHEM_USER_LIBRARY_PATH=%s\n' \
  "${PDK_ROOT-<unset>}" "${PDK-<unset>}" "${XSCHEM_USER_LIBRARY_PATH-<unset>}" \
  > "$ENV_LOG"
printf 'KLT_XSCHEM_SYMBOL_PATH=%s\n' "${KLT_XSCHEM_SYMBOL_PATH-<unset>}" \
  >> "$ENV_LOG"
"""
        + _DRAW_NONZERO_EXIT,
    )

    report = run_render(
        schematic,
        str(tmp_path / "block.svg"),
        xschem_binary=binary,
        pdk="sky130A",
        pdk_root=str(root),
        symbol_path=[str(syms)],
    )

    seen = dict(line.split("=", 1) for line in env_log.read_text().splitlines())
    assert seen == {
        "PDK_ROOT": str(root),
        "PDK": "sky130A",
        "XSCHEM_USER_LIBRARY_PATH": os.path.realpath(syms),
        "KLT_XSCHEM_SYMBOL_PATH": os.path.realpath(syms),
    }
    assert report["xschem"]["symbol_path"] == [os.path.realpath(syms)]
    assert report["pdk"]["variant"] == "sky130A"


def test_a_defaulted_pdk_variant_is_reported_as_it_is_for_a_netlist(
    tmp_path, argv_log, monkeypatch, capsys
):
    """The PDK half of the render is the export's: with a root holding two
    variants and no ``--pdk``, the defaulted one is a warning, never a fact."""
    root = tmp_path / "pdks"
    for variant in ("sky130A", "sky130B"):
        (root / variant / "libs.tech").mkdir(parents=True)
    monkeypatch.setenv("PDK_ROOT", str(root))
    monkeypatch.delenv("PDK", raising=False)
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)
    rc = tmp_path / "xschemrc"
    rc.write_text("# declares no PDK root\n", encoding="utf-8")

    argv = _render_argv(schematic, str(tmp_path / "b.svg"), binary, "--rcfile", str(rc))
    assert main(argv) == 0

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["pdk"]["variant"] == "sky130A"
    assert payload["pdk"]["variant_established"] is False
    [warning] = payload["warnings"]
    assert warning["code"] == "pdk_variant_unestablished"
    assert warning["message"] in captured.err
