"""``klt artifact`` argument parser, split out of :mod:`parser` (per-file size
ratchet, issue #5464) so the ``verify --local`` wiring (issue #5591) could land
without growing :mod:`parser` past its ceiling -- the same move
:mod:`parsers.pex` made for ``klt pex``. Parser-wide helpers are callables the
caller passes in, so this module never imports :mod:`parser` back.

The verb's logic lives in :mod:`klayout_tools.artifact_objects`,
:mod:`klayout_tools.artifact_preflight`, :mod:`klayout_tools.artifact_verify`,
:mod:`klayout_tools.artifact_verify_local`, :mod:`klayout_tools.artifact_restore`,
:mod:`.artifact_cmd` and :mod:`.artifact_test_store_cmd`. See docs/cli/artifact.md.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import artifact_objects
from . import artifact_cmd, artifact_test_store_cmd


def add_artifact_parser(
    subparsers: argparse._SubParsersAction,
    _no_subcommand_handler: Callable[..., Any],
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the artifact broker commands ``put``, ``preflight``, ``get``,
    ``verify`` and ``delete`` (issues #4063, #4101, #12545). The ``test-store``
    subcommand serves a loopback store for testing them (issue #12467).
    See docs/cli/artifact.md.
    """
    artifact_parser = subparsers.add_parser(
        "artifact",
        help="put/get/verify/delete evidence bytes in the fleet artifact store by "
        "sha256, with a committed manifest",
        description=(
            "Evidence bytes go to the artifact store through its broker; git "
            "keeps a manifest naming each object by sha256. The broker URL "
            f"comes from --broker or ${artifact_objects.ENV_BROKER}; there is "
            "no default. No credential is held: the broker identifies the "
            "caller by its network identity. Presigned URLs stay in-process "
            "and are never printed."
        ),
    )
    artifact_sub = artifact_parser.add_subparsers(
        dest="artifact_command", metavar="<subcommand>"
    )
    artifact_parser.set_defaults(func=_no_subcommand_handler(artifact_parser))

    put_parser = artifact_sub.add_parser(
        "put",
        help="store files and emit (or merge) manifest entries",
        description=(
            "Hash each file, ask the broker for a presigned PUT, upload with "
            "exactly the headers it returned, and emit one manifest entry per "
            "file. An object already stored is not re-sent and still succeeds. "
            "An upload that fails in transit, or that the store answers with "
            "a 500 or a 503, is retried on a fresh connection."
        ),
    )
    put_parser.add_argument("files", nargs="+", metavar="FILE", help="file(s) to store")
    put_parser.add_argument(
        "--manifest",
        metavar="PATH",
        default=None,
        help="merge the entries into this manifest JSON (created if absent); "
        "an entry with the sha256 and name of an existing one replaces it",
    )
    put_parser.add_argument(
        "--keep-existing-producer",
        action="store_true",
        help="with --manifest: leave an entry that already has a file's sha256 "
        "and name exactly as it is (producer included) instead of replacing "
        "it, so a resumed run only appends",
    )
    put_parser.add_argument(
        "--kind", choices=list(artifact_objects.CLIENT_KINDS), default="evidence"
    )
    put_parser.add_argument(
        "--name",
        default=None,
        help="entry name (single file only; default: the path relative to "
        "its git checkout)",
    )
    put_parser.add_argument(
        "--name-prefix",
        metavar="PREFIX",
        default=None,
        help="name each entry PREFIX/<path relative to --name-root>, so many "
        "files are stored in one run; takes no --name",
    )
    put_parser.add_argument(
        "--name-root",
        metavar="DIR",
        default=None,
        help="with --name-prefix: directory entry names are relative to "
        "(default: the current directory)",
    )
    put_parser.add_argument("--media-type", default=None, help="entry media_type")
    put_parser.add_argument(
        "--producer-tool", default=None, help="producer.tool (default: klt)"
    )
    put_parser.add_argument(
        "--producer-version",
        default=None,
        help="producer.version (default: this klt's version)",
    )
    put_parser.add_argument(
        "--commit",
        default=None,
        help="producer.commit (default: git HEAD of the current directory)",
    )
    _add_artifact_common_args(put_parser, repo=True, _add_format_arg=_add_format_arg)
    put_parser.set_defaults(func=artifact_cmd.run_put)

    preflight_parser = artifact_sub.add_parser(
        "preflight",
        help="check, before a long run, that the broker will take a put for "
        "the repo `put` would use (no file, no upload)",
        description=(
            "Before submitting a long job, check whether the broker accepts "
            "an evidence put from this caller. No file or upload is needed. "
            "The repo is resolved as for `put` (--repo, then "
            f"${artifact_objects.ENV_REPO}, then the git origin remote) and "
            "is named in the output whether the broker accepts or refuses. "
            "Exits 0 only when the broker accepts. Exits 1 on a refusal (with "
            "the broker's code and message), a missing or invalid broker or "
            "repo, an unreachable broker, or an unusable answer. Nothing is "
            "stored and no manifest is written. This confirms current access "
            "to the selected broker only. A test store cannot confirm "
            "fleet access. A put after the run can still fail."
        ),
    )
    _add_artifact_common_args(
        preflight_parser, repo=True, _add_format_arg=_add_format_arg
    )
    preflight_parser.set_defaults(func=artifact_cmd.run_preflight)

    get_parser = artifact_sub.add_parser(
        "get",
        help="fetch one object, or every entry of a manifest with --all, "
        "writing each only if its sha256 verifies",
        description=(
            "REF is a sha256 (stored under --repo), an artifact:<key> URI "
            "(a manifest entry's `uri`), or MANIFEST[#SHA256|NAME]. "
            "The bytes are written only when their recomputed sha256 matches "
            "both the manifest's digest and the key's. `-o -` writes the "
            "verified bytes to stdout instead of a JSON envelope. With "
            "--all, REF is a whole manifest and every entry is restored at "
            "its manifest name under -o DIR, verified the same way, through "
            "one broker client; an entry whose file already re-hashes to it "
            "is left alone, so an interrupted restore resumes."
        ),
    )
    get_parser.add_argument(
        "ref", metavar="REF", help="sha256, artifact:<key>, or MANIFEST[#SELECTOR]"
    )
    get_parser.add_argument(
        "-o",
        "--output",
        required=True,
        help="destination file, - for stdout, or (with --all) the directory "
        "entries are restored under",
    )
    get_parser.add_argument(
        "--force",
        action="store_true",
        help="replace an existing output file (with --all: replace an entry "
        "whose file exists but does not re-hash to it)",
    )
    get_parser.add_argument(
        "--all",
        action="store_true",
        help="restore every entry of a MANIFEST at its manifest name under "
        "-o DIR (one process, one broker client)",
    )
    get_parser.add_argument(
        "--prefix",
        metavar="PREFIX",
        default=None,
        help="with --all: restore only the entries whose name starts with PREFIX",
    )
    _add_artifact_common_args(get_parser, repo=True, _add_format_arg=_add_format_arg)
    get_parser.set_defaults(func=artifact_cmd.run_get)

    verify_parser = artifact_sub.add_parser(
        "verify",
        help="check manifest entries' size and sha256 against the store "
        "(every entry, or the one MANIFEST#SELECTOR names), check only that "
        "the store holds them with --presence, or re-hash local "
        "files in place with --local",
        description=(
            "Against the broker: stat each entry, then fetch and re-hash "
            "it. MANIFEST[#SELECTOR] checks that one entry alone (SELECTOR "
            "is an entry's sha256 or name): no other entry is stat'ed or "
            "fetched, and the report and exit code describe it alone. With "
            "--presence nothing is fetched: the store is asked which "
            "objects it holds, a page of up to 1000 at a time, and each "
            "entry must be there under its exact key with its recorded "
            "size. That is no proof of an object's contents, and the "
            'report (mode "presence") is not store verification for '
            "`klt signoff`. With "
            "--local no broker is contacted at all: each entry "
            "whose name resolves to a file under --root is re-hashed in "
            "place and its sha256 and size compared to the manifest, so a "
            "committed summary can be checked in a clean checkout with no "
            "credential. Exits 3 if any checked entry is missing or "
            "mismatched, 1 on a broker refusal, a bad manifest, a selector "
            "matching no entry, a local run in which no entry resolved, or "
            "a local entry name that escapes the verify root. A "
            "broker-backed run that stops early (an error, SIGINT or "
            "SIGTERM) writes nothing to stdout: the entries it had checked "
            "are in the error on stderr (--format json: error.partial), "
            "and a signal exits 128 plus its number."
        ),
    )
    verify_parser.add_argument(
        "manifest",
        metavar="MANIFEST",
        help="manifest to check; MANIFEST[#SELECTOR] checks one entry "
        "(SELECTOR is an entry's sha256 or name), against the broker or "
        "with --local",
    )
    verify_parser.add_argument(
        "--presence",
        action="store_true",
        help="check only that the store holds each entry under its exact "
        "key with its recorded size: a few broker calls, no download, "
        "contents not re-hashed",
    )
    verify_parser.add_argument(
        "--local",
        action="store_true",
        help="verify against files under --root instead of the store: no "
        "broker, no network, no credential",
    )
    verify_parser.add_argument(
        "--root",
        metavar="DIR",
        default=None,
        help="directory entry names resolve against (with --local; "
        "default: the manifest's git checkout root, else the current "
        "directory)",
    )
    _add_artifact_common_args(
        verify_parser, repo=False, _add_format_arg=_add_format_arg
    )
    verify_parser.set_defaults(func=artifact_cmd.run_verify)

    delete_parser = artifact_sub.add_parser(
        "delete",
        help="delete stored objects through the broker (dry run unless --yes)",
        description=(
            "REF is a sha256 (under --repo), an artifact:<key> URI or "
            "MANIFEST[#SELECTOR], as for `get`. Without --yes only `stat` is "
            "called and nothing is deleted. Each --keep MANIFEST protects the "
            "objects it names: a "
            "referenced target refuses the whole batch unless "
            "--force-referenced. An absent object is success. The broker "
            "must implement POST /v1/delete (else unsupported_operation)."
        ),
    )
    delete_parser.add_argument(
        "refs",
        nargs="+",
        metavar="REF",
        help="sha256, artifact:<key>, or MANIFEST[#SELECTOR]",
    )
    delete_parser.add_argument(
        "--keep",
        metavar="MANIFEST",
        action="append",
        default=[],
        help="manifest whose objects must not be deleted (repeatable)",
    )
    delete_parser.add_argument(
        "--yes", action="store_true", help="actually delete (default: dry run)"
    )
    delete_parser.add_argument(
        "--force-referenced",
        action="store_true",
        help="delete even objects a --keep manifest names",
    )
    _add_artifact_common_args(delete_parser, repo=True, _add_format_arg=_add_format_arg)
    delete_parser.set_defaults(func=artifact_cmd.run_delete)

    test_store_parser = artifact_sub.add_parser(
        "test-store",
        help="serve a loopback store for testing scripts that call put, "
        "preflight, get, verify or delete (not evidence storage)",
        description=(
            "Serve a broker and object store over DIR on 127.0.0.1 until "
            "interrupted, and first print the broker URL to pass to "
            f"--broker or ${artifact_objects.ENV_BROKER} (--format json: one "
            "JSON object on one line). Run put, preflight, get, verify and "
            "delete against it unchanged. Every report identifies the test "
            "store. Objects are files under DIR/objects/<key>; "
            "DIR/faults.json, read on every request, names the failures to "
            "produce (docs/cli/artifact.md). It is not evidence storage: a "
            "report made against it is no proof that the fleet store holds "
            "anything."
        ),
    )
    test_store_parser.add_argument(
        "--dir",
        metavar="DIR",
        required=True,
        help="directory the store keeps its objects and faults.json in "
        "(created if absent)",
    )
    test_store_parser.add_argument(
        "--port",
        metavar="N",
        type=int,
        default=0,
        help="loopback port to listen on (default: 0, a free port)",
    )
    _add_format_arg(test_store_parser)
    test_store_parser.set_defaults(func=artifact_test_store_cmd.run_test_store)


def _add_artifact_common_args(
    parser: argparse.ArgumentParser,
    *,
    repo: bool,
    _add_format_arg: Callable[..., Any],
) -> None:
    parser.add_argument(
        "--broker",
        metavar="URL",
        default=None,
        help=f"artifact broker base URL (default: ${artifact_objects.ENV_BROKER})",
    )
    if repo:
        parser.add_argument(
            "--repo",
            metavar="OWNER/NAME",
            default=None,
            help=f"repo the objects are stored under (default: "
            f"${artifact_objects.ENV_REPO}, else the git origin remote)",
        )
    _add_format_arg(parser)
