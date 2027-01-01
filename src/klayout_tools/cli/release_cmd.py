"""``klt release`` commands: pack, check and publish a block's release
package (issue #12407).

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/release.md`` for the full table):
    0 - ``pack``: the package was written and passes its own check, whether
        it is a release or a pre-release; ``check``: the package passes;
        ``publish``: the release was published
    1 - failed to run (an unreadable input, a manifest that cannot be
        graded, a non-empty output directory, a ``gh`` failure, ...) --
        returned by ``emit_error`` as ``output.ERROR_EXIT_CODE``
    3 - a report was written and its verdict is not a pass: ``pack`` wrote a
        package that fails its own check, ``check`` found failures,
        ``publish`` refused
    (2 is reserved for usage errors, as with every other ``klt`` subcommand.)
"""

from __future__ import annotations

import argparse
from typing import Any

from ..release_check import check_package
from ..release_pack import PackOptions, run_pack
from ..release_package import ReleaseError
from ..release_remote import check_release, publish_package
from .output import EXIT_USAGE_ERROR, emit_error, emit_success

#: A report was written and its verdict is not a pass.
EXIT_NOT_PASSED = 3


def run_pack_cmd(args: argparse.Namespace) -> int:
    options = PackOptions(
        manifest=args.manifest,
        layout=args.layout,
        output_dir=args.output,
        netlist=args.netlist,
        extract_reports=tuple(args.extract_report or ()),
        top=args.top,
        pdk=args.pdk,
        pdk_revision=args.pdk_revision,
        render_pdk=args.render_pdk,
        fill_cells=tuple(args.fill_cells or ()),
        fill_datatypes=tuple(args.fill_datatypes or ()),
        width=args.width,
        height=args.height,
        source_commit=args.source_commit,
        repo_root=args.repo_root,
        tiers_doc=args.tiers_doc,
        asset_base_url=args.asset_base_url,
    )
    try:
        report = run_pack(options)
    except ReleaseError as exc:
        return emit_error("release pack", str(exc), args.format)
    emit_success(report, args.format, _print_pack_text)
    return 0 if report["check"]["status"] == "pass" else EXIT_NOT_PASSED


def run_check_cmd(args: argparse.Namespace) -> int:
    remote = args.repo is not None or args.tag is not None
    if remote == (args.package is not None) or (
        remote and None in (args.repo, args.tag)
    ):
        return emit_error(
            "release check",
            "give either a package directory, or --repo OWNER/NAME with --tag TAG",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    expected = {"expect_block": args.expect_block, "expect_pdk": args.expect_pdk}
    try:
        if remote:
            report = check_release(args.repo, args.tag, **expected)
        else:
            report = check_package(args.package, **expected)
    except ReleaseError as exc:
        return emit_error("release check", str(exc), args.format)
    emit_success(report, args.format, _print_check_text)
    return 0 if report["status"] == "pass" else EXIT_NOT_PASSED


def run_publish_cmd(args: argparse.Namespace) -> int:
    try:
        report = publish_package(
            args.package, args.repo, args.tag, replace_existing=args.replace_existing
        )
    except ReleaseError as exc:
        return emit_error("release publish", str(exc), args.format)
    emit_success(report, args.format, _print_publish_text)
    return 0 if report["status"] == "published" else EXIT_NOT_PASSED


def _print_failures(failures: list[dict[str, Any]]) -> None:
    for failure in failures:
        where = f" [{failure['file']}]" if failure.get("file") else ""
        print(f"  {failure['code']}{where}: {failure['message']}")


def _print_pack_text(report: dict[str, Any]) -> None:
    print(f"block: {report['block']}")
    print(f"release_status: {report['release_status']}")
    print(f"output_dir: {report['output_dir']}")
    print(f"source_commit: {report['source']['commit']}")
    print(f"layout_content_hash: {report['layout_content_hash']}")
    print(
        f"T1: {report['t1_met_count']}/{report['t1_item_count']} items met "
        f"(tier: {report['tier'] or 'none'})"
    )
    for item in report["unmet_items"]:
        print(f"  unmet #{item['id']} {item['title']}: {item['reason']}")
    print(f"files: {len(report['files'])}")
    print(f"check: {report['check']['status']}")
    _print_failures(report["check"]["failures"])


def _print_check_text(report: dict[str, Any]) -> None:
    print(f"package: {report['package']}")
    print(f"status: {report['status']}")
    print(f"block: {report['block']}")
    print(f"release_status: {report['release_status']}")
    print(f"source_commit: {report['source_commit']}")
    print(f"layout_content_hash: {report['layout_content_hash']}")
    print(f"verified_file_count: {report['verified_file_count']}")
    print(f"failure_count: {report['failure_count']}")
    _print_failures(report["failures"])


def _print_publish_text(report: dict[str, Any]) -> None:
    print(f"status: {report['status']}")
    print(f"repo: {report['repo']}")
    print(f"tag: {report['tag']}")
    print(f"release_status: {report['release_status']}")
    if report["status"] == "published":
        print(f"prerelease: {report['prerelease']}")
        print(f"url: {report['url']}")
        print(f"assets: {len(report['assets'])}")
        return
    print(f"reason: {report['reason']}")
    print(f"message: {report['message']}")
    _print_failures(report["failures"])
