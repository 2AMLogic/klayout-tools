"""``klt release`` argument parser (issue #12407).

Parser registration lives here; the ``run_*`` handlers stay in
``release_cmd``. Shared helpers are passed in as callables, following
``parsers/deck.py``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from ...release_pack import DEFAULT_SIZE
from ...render_preset import PRESET_DECKS
from .. import release_cmd


def add_release_parser(
    subparsers: argparse._SubParsersAction,
    no_subcommand_handler: Callable[..., Any],
    add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``release`` verb with its ``pack``, ``check`` and
    ``publish`` subcommands."""
    parser = subparsers.add_parser(
        "release",
        help="pack, check and publish a block's tagged release package",
        description=(
            "Build a block's release package from its signoff manifest and "
            "layout (`pack`), verify a package directory or a published "
            "GitHub release (`check`), and publish a package as a release "
            "(`publish`). See docs/cli/release.md."
        ),
    )
    commands = parser.add_subparsers(dest="release_command", metavar="<subcommand>")
    parser.set_defaults(func=no_subcommand_handler(parser))
    _add_pack(commands, add_format_arg)
    _add_check(commands, add_format_arg)
    _add_publish(commands, add_format_arg)


def _add_pack(commands: Any, add_format_arg: Callable[..., Any]) -> None:
    pack = commands.add_parser(
        "pack",
        help="write a block's release package into a new directory",
        description=(
            "Grade the block manifest as `klt signoff --manifest "
            "--reproducible` does and write the layout (compressed GDSII "
            "and OASIS), the LVS reference netlist, three renders, the "
            "manifest, the signoff report, the DRC and LVS reports cited "
            "for T1 items 3, 4 and 11, provenance, release notes and SHA256SUMS into "
            "--output. Run it from the directory `klt signoff --manifest` "
            "is run from: evidence paths resolve against the working "
            "directory. A block that does not pass T1 is packed as a "
            "pre-release."
        ),
    )
    pack.add_argument(
        "--manifest", required=True, metavar="FILE", help="the block's signoff manifest"
    )
    pack.add_argument(
        "--layout",
        required=True,
        metavar="FILE",
        help="the checked layout: GDSII (plain or gzip-compressed) or OASIS",
    )
    pack.add_argument(
        "-o",
        "--output",
        required=True,
        metavar="DIR",
        help="package directory to write; must be new or empty",
    )
    pack.add_argument(
        "--netlist",
        metavar="FILE",
        help=(
            "the netlist LVS compared the layout against (default: the "
            "reference the cited LVS report names)"
        ),
    )
    pack.add_argument(
        "--extract-report",
        action="append",
        metavar="FILE",
        help=(
            "a `klt extract` report that wrote the netlist a cited LVS "
            "report compared; needed when LVS ran on a pre-extracted "
            "netlist (repeatable)"
        ),
    )
    pack.add_argument(
        "--top", metavar="CELL", help="top cell (default: the stream's only top cell)"
    )
    pack.add_argument(
        "--pdk",
        metavar="NAME",
        help="supply the PDK name if the DRC reports omit it",
    )
    pack.add_argument(
        "--pdk-revision",
        metavar="REV",
        help="supply the PDK revision if the DRC reports omit it",
    )
    pack.add_argument(
        "--render-pdk",
        choices=PRESET_DECKS,
        help="style the overview render with `klt render --preset showcase --pdk`",
    )
    pack.add_argument(
        "--fill-cells",
        action="append",
        metavar="GLOB",
        help=(
            "cell-name glob of dummy-fill cells, removed from the overview "
            "and no-fill renders (repeatable; `klt render --exclude-cells`)"
        ),
    )
    pack.add_argument(
        "--fill-datatypes",
        action="append",
        type=int,
        metavar="N",
        help=(
            "datatype of dummy-fill shapes, removed from the overview and "
            "no-fill renders (repeatable; `klt render --exclude-datatypes`)"
        ),
    )
    pack.add_argument(
        "--width",
        type=int,
        default=DEFAULT_SIZE,
        help=f"render width in pixels (default: {DEFAULT_SIZE})",
    )
    pack.add_argument(
        "--height",
        type=int,
        default=DEFAULT_SIZE,
        help=f"render height in pixels (default: {DEFAULT_SIZE})",
    )
    pack.add_argument(
        "--source-commit",
        metavar="SHA",
        help=(
            "the commit the files come from, for a tree that is not a git "
            "checkout; such a package is always a pre-release"
        ),
    )
    pack.add_argument(
        "--repo-root",
        metavar="DIR",
        help="the block checkout (default: the git work tree holding --manifest)",
    )
    pack.add_argument(
        "--tiers-doc",
        metavar="FILE",
        help="alternate signoff checklist (overrides KLT_TIERS_DOC)",
    )
    pack.add_argument(
        "--asset-base-url",
        metavar="URL",
        help=(
            "prefix for the overview image in the release notes, e.g. "
            "https://github.com/OWNER/REPO/releases/download/TAG"
        ),
    )
    add_format_arg(pack)
    pack.set_defaults(func=release_cmd.run_pack_cmd)


def _add_expectations(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--expect-block",
        metavar="NAME",
        help="fail unless the package is for this block",
    )
    parser.add_argument(
        "--expect-pdk", metavar="NAME", help="fail unless the package is for this PDK"
    )


def _add_check(commands: Any, add_format_arg: Callable[..., Any]) -> None:
    check = commands.add_parser(
        "check",
        help="verify a release package directory or a published release",
        description=(
            "Verify a package `klt release pack` wrote: every file against "
            "SHA256SUMS, the packaged stream against the layout evidence "
            "the DRC, LVS and signoff reports cite, the netlist against the "
            "LVS reference, and the block and PDK against --expect-block / "
            "--expect-pdk. With --repo and --tag instead of a directory, "
            "download the published release's assets with `gh`, check them "
            "the same way, and also require the tag to resolve to the "
            "provenance commit and the release not to be a draft."
        ),
    )
    check.add_argument("package", nargs="?", metavar="DIR", help="package directory")
    check.add_argument(
        "--repo", metavar="OWNER/NAME", help="repository of a published release"
    )
    check.add_argument("--tag", metavar="TAG", help="tag of a published release")
    _add_expectations(check)
    add_format_arg(check)
    check.set_defaults(func=release_cmd.run_check_cmd)


def _add_publish(commands: Any, add_format_arg: Callable[..., Any]) -> None:
    publish = commands.add_parser(
        "publish",
        help="publish a release package as a GitHub release",
        description=(
            "Create the GitHub release for --tag in --repo from a package "
            "directory, with `gh`: every packaged file as an asset, the "
            "packaged notes as the body, targeting the provenance commit, "
            "flagged as a pre-release unless the package is a passing "
            "release. Refuses a package that fails `klt release check`, and "
            "refuses a tag that already has a release unless "
            "--replace-existing is given."
        ),
    )
    publish.add_argument("package", metavar="DIR", help="package directory")
    publish.add_argument("--repo", required=True, metavar="OWNER/NAME")
    publish.add_argument("--tag", required=True, metavar="TAG")
    publish.add_argument(
        "--replace-existing",
        action="store_true",
        help="replace the assets and notes of an existing release for --tag",
    )
    add_format_arg(publish)
    publish.set_defaults(func=release_cmd.run_publish_cmd)
