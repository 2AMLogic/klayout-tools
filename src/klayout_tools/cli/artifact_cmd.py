"""``klt artifact put|preflight|get|verify|delete``: the fleet artifact-store
client (issue #4063). The logic lives in :mod:`klayout_tools.artifact_objects`
(put/get/delete), :mod:`klayout_tools.artifact_put` (the upload step of put),
:mod:`klayout_tools.artifact_manifest_write` (its manifest write),
:mod:`klayout_tools.artifact_preflight` (``preflight``: put's broker question,
asked with no file),
:mod:`klayout_tools.artifact_verify` (the verify closure),
:mod:`klayout_tools.artifact_verify_local` (``verify --local``),
:mod:`klayout_tools.artifact_presence` (``verify --presence``) and
:mod:`klayout_tools.artifact_restore` (``get --all``); this module only maps
arguments and emits through the shared envelope in
:mod:`.output` (``docs/json-contract.md``, ``docs/cli/artifact.md``).
``klt artifact test-store``, the loopback stand-in for the store that
consumers test against (issue #12467), is :mod:`.artifact_test_store_cmd`.

No presigned URL ever reaches this module's output: the library keeps URLs
in-process, and the payloads below carry digests, sizes, keys and manifest
entries only.

A run against a test store says so: its report carries ``test_store: true``
(a verify report ``mode: "test_store"`` too), its error ``error.test_store``,
and the text of either ends with a line naming the test store.

Exit codes:
    0 - put: every file stored (or already present). preflight: the broker
        accepts a put for the resolved repo. get: the object was
        fetched, re-hashed, matched and written (``--all``: every entry
        restored or already present). verify: every checked entry ok
        (``--presence``: in the store with its recorded size, not re-hashed).
    1 - not done: no broker configured, a broker refusal (its ``error`` and
        ``message`` are in the error envelope), an unreachable broker, a
        malformed manifest, an unreadable input, a verify ``#SELECTOR``
        naming no entry or entries of different digests
        (``entry_not_found``), or -- for get -- fetched
        bytes that did not re-hash to the manifest's digest and the key's
        (nothing is written) -- ``output.ERROR_EXIT_CODE``. A verify that
        stops after it has begun checking entries names the ones it had
        checked in ``error.partial`` (issue #12599). put adds: a
        ``--manifest`` that cannot be written (``write_failed``; the files
        are stored already). preflight: any of the above that a put with
        no file can meet, its ``error`` naming the resolved ``repo`` and
        ``repo_source`` once the repo is known. verify --local adds: no
        entry resolved to a file (``nothing_verified``) and an entry name
        that escapes the verify root (``name_escapes_root``).
        get --all adds: nothing to restore (``entry_not_found``), an entry
        name that escapes the output directory (``name_escapes_root``), two
        entries with different digests claiming one file (``duplicate_name``)
        and -- like a single get -- an output path that cannot be written
        (``write_failed``).
    (delete: 0 - dry run reported, or objects deleted / already absent; 1 - a
        referenced object, a broker refusal or an unreachable broker -- a
        broker without a delete op (404/405/501) is code
        ``unsupported_operation``, other refusals ``broker_refused``.)
    3 - verify: ran, and at least one checked entry is missing or
        mismatched (broker-backed, --presence or --local; with a
        ``#SELECTOR`` the one selected entry). get --all: ran, and at least
        one entry was not restored (missing, mismatched, ``output_exists``
        or ``no_name``)
    130, 143 - verify: stopped by SIGINT or SIGTERM (``128 + N``). The error
        envelope on stderr has code ``interrupted`` and, like any verify
        that stops early, the entries it had checked.
(2 is reserved for argparse usage errors.)
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Sequence
from typing import Any

from .. import artifact_objects as store
from .. import artifact_preflight as preflight
from .. import artifact_presence as presence
from .. import artifact_restore as restore
from .. import artifact_verify as verify
from .. import artifact_verify_local as verify_local
from .output import emit_error, emit_success

#: verify, or ``get --all``, ran and found an entry missing or not ok.
EXIT_VERIFY_FAILED = 3


def _error(command: str, exc: store.ArtifactError, fmt: str, client: Any = None) -> int:
    """The error envelope of a failed run. ``client`` is the broker client the
    run resolved, if it got that far: an error met against a test store says
    so, whether or not the store could be reached."""
    marker = store.store_marker(client)
    message = str(exc)
    if fmt != "json":
        message = verify.error_text(exc)
        message += f"\n{store.TEST_STORE_NOTICE}" if marker else ""
    details = {**exc.details, **marker}
    return emit_error(
        f"artifact {command}",
        message,
        fmt,
        exit_code=verify.exit_code(exc),
        code=exc.code,
        details=details or None,
    )


def _named_client(broker: str | None) -> store.BrokerClient | None:
    """The client of the broker this run names, to mark an error met before one
    was needed. ``None`` when none can be made (no broker, or a URL that does
    not parse): the error in hand stands. Nothing is sent."""
    try:
        return store.resolve_broker(broker)
    except (store.ArtifactError, ValueError):
        return None


def _emit(
    client: Any,
    payload: dict[str, Any],
    fmt: str,
    print_text: Callable[[dict[str, Any]], None],
) -> None:
    """Emit a broker-backed report, marked when ``client`` is a test store's."""
    payload.update(store.store_marker(client))

    def text(report: dict[str, Any]) -> None:
        print_text(report)
        if report.get("test_store"):
            print(store.TEST_STORE_NOTICE)

    emit_success(payload, fmt, text)


def _put_entry_names(args: argparse.Namespace) -> Sequence[str | None] | str:
    """The ``name`` each file is stored under, or the usage problem that
    refuses the run (exit 2): ``--name`` with several files, ``--name-prefix``
    with ``--name``, ``--name-root`` without ``--name-prefix``, a file outside
    the root, or two files that would get one name."""
    if args.name_prefix is None:
        if args.name_root is not None:
            return "--name-root applies to --name-prefix only"
        if args.name is not None and len(args.files) > 1:
            return "--name applies to a single file"
        return [args.name] * len(args.files)
    if args.name is not None:
        return "--name-prefix names every file; it takes no --name"
    return _prefixed_names(args.files, args.name_prefix, args.name_root or os.getcwd())


def _prefixed_names(files: list[str], prefix: str, root: str) -> Sequence[str] | str:
    """``PREFIX`` and each file's path relative to ``root``, joined by one
    ``/``. Both paths are resolved first, so a symlink is followed; a file
    whose real path is not under the root's, or a second file that resolves
    to a name already taken, is the usage problem."""
    root_real = os.path.realpath(root)
    head = prefix.rstrip("/")
    names: list[str] = []
    claimed: dict[str, str] = {}
    for path in files:
        relative = os.path.relpath(os.path.realpath(path), root_real)
        if relative == os.curdir or relative.split(os.sep)[0] == os.pardir:
            return f"{path} is not under the --name-root {root}"
        name = head + ("/" if head else "") + relative.replace(os.sep, "/")
        if name in claimed:
            return f"{path} and {claimed[name]} are both named {name!r}"
        claimed[name] = path
        names.append(name)
    return names


def run_put(args: argparse.Namespace) -> int:
    names = _put_entry_names(args)
    if isinstance(names, str):
        return emit_error("artifact put", names, args.format, exit_code=2)
    if args.keep_existing_producer and not args.manifest:
        problem = "--keep-existing-producer applies to --manifest only"
        return emit_error("artifact put", problem, args.format, exit_code=2)
    client = None
    try:
        client = store.resolve_broker(args.broker)
        repo = store.resolve_repo(args.repo)
        producer = store.producer_block(
            repo,
            tool=args.producer_tool,
            version=args.producer_version,
            commit=args.commit,
        )
        results = [
            store.put_file(
                client,
                path,
                repo=repo,
                producer=producer,
                kind=args.kind,
                name=name,
                media_type=args.media_type,
            )
            for path, name in zip(args.files, names, strict=True)
        ]
        entries = [r["entry"] for r in results]
        merge = None
        if args.manifest:
            merged = store.add_entries(
                args.manifest, entries, keep_existing=args.keep_existing_producer
            )
            # Report the entries as the manifest now holds them: one the merge
            # kept (--keep-existing-producer) is the stored entry, not this run's.
            entries = merged["entries"]
            merge = {"appended": merged["appended"], "restamped": merged["restamped"]}
    except store.ArtifactError as exc:
        return _error("put", exc, args.format, client)
    payload = {
        "schema_version": 1,
        "status": "stored",
        "manifest": args.manifest,
        "entries": entries,
        "objects": [
            {"sha256": r["entry"]["sha256"], "key": r["key"], "uploaded": r["uploaded"]}
            for r in results
        ],
        "merge": merge,
    }
    _emit(client, payload, args.format, _print_put_text)
    return 0


def _print_put_text(payload: dict[str, Any]) -> None:
    for entry, obj in zip(payload["entries"], payload["objects"], strict=True):
        verb = "stored " if obj["uploaded"] else "present"
        print(f"{verb} {entry['sha256']}  {entry['size']:>12}  {entry.get('name', '')}")
    merge = payload["merge"]
    if merge is not None:
        print(
            f"manifest: {payload['manifest']} ({merge['appended']} appended, "
            f"{merge['restamped']} re-stamped)"
        )


def run_preflight(args: argparse.Namespace) -> int:
    client = None
    try:
        client = store.resolve_broker(args.broker)
        report = preflight.preflight_put(client, args.repo)
    except store.ArtifactError as exc:
        return _error("preflight", exc, args.format, client)
    _emit(client, {"schema_version": 1, **report}, args.format, _print_preflight_text)
    return 0


def _print_preflight_text(payload: dict[str, Any]) -> None:
    where = preflight.REPO_SOURCES[payload["repo_source"]]
    print(
        f"accepted: the broker takes {payload['kind']} puts for "
        f"{payload['repo']} (repo from {where})"
    )


def _is_bare_sha256(ref: str) -> bool:
    return len(ref) == 64 and all(c in "0123456789abcdef" for c in ref)


def _target_for_ref(
    ref: str, repo: str | None
) -> tuple[store.FetchTarget, dict[str, Any] | None]:
    """A bare sha256 (with the repo from config), an ``artifact:<key>`` URI (as
    a manifest entry's ``uri`` publishes it), or ``MANIFEST[#SELECTOR]``."""
    if _is_bare_sha256(ref):
        return store.FetchTarget(
            kind="evidence", repo=store.resolve_repo(repo), sha256=ref
        ), None
    if ref.startswith(f"{store.URI_SCHEME}:"):
        return store.target_for_uri(ref, repo), None
    path, _, selector = ref.partition("#")
    entry = store.select_entry(store.load_manifest(path), selector or None, path)
    return store.target_for_entry(entry), entry


def _fetch_to_path(
    client: store.BrokerClient, target: store.FetchTarget, output: str
) -> dict[str, Any]:
    """:func:`store.fetch_to` into the file ``output``. The OS refusing
    ``output``'s directory, the ``.part`` file beside it or the move of the
    verified file over ``output`` is ``write_failed``, as from ``get --all``
    (issue #10453). Not the ``-o -`` path, whose stream is not a file of
    ``get``'s to report on."""
    try:
        return store.fetch_to(client, target, output)
    except OSError as exc:
        raise store.ArtifactError(
            f"cannot write {output}: {exc.strerror or exc}", "write_failed"
        ) from None


def run_get(args: argparse.Namespace) -> int:
    if getattr(args, "all", False):
        return _run_get_all(args)
    if getattr(args, "prefix", None) is not None:
        return emit_error(
            "artifact get", "--prefix applies to --all only", args.format, exit_code=2
        )
    to_stdout = args.output == "-"
    if not to_stdout and os.path.exists(args.output) and not args.force:
        exists = store.ArtifactError(
            f"{args.output} exists; pass --force to replace it", "output_exists"
        )
        return _error("get", exists, args.format, _named_client(args.broker))
    client = None
    try:
        client = store.resolve_broker(args.broker)
        target, entry = _target_for_ref(args.ref, args.repo)
        if to_stdout:
            observed = store.fetch_to(client, target, sys.stdout.buffer)
        else:
            observed = _fetch_to_path(client, target, args.output)
    except store.ArtifactError as exc:
        return _error("get", exc, args.format, client)
    if to_stdout:
        # stdout carries the verified bytes themselves (so a command-backed
        # `klt signoff --manifest` evidence entry can grade them); no envelope.
        # With no report to mark, a test store is named on stderr instead.
        if store.store_marker(client):
            store.progress_to_stderr(f"klt artifact get: {store.TEST_STORE_NOTICE}")
        return 0
    payload = {
        "schema_version": 1,
        "status": "verified",
        "sha256": observed["sha256"],
        "size": observed["size"],
        "key": observed["key"],
        "name": entry.get("name") if entry else None,
        "output": args.output,
    }
    _emit(client, payload, args.format, _print_get_text)
    return 0


def _print_get_text(payload: dict[str, Any]) -> None:
    print(
        f"verified {payload['sha256']}  {payload['size']} bytes -> {payload['output']}"
    )


def _get_all_usage_problem(ref: str, output: str) -> str | None:
    """Why ``--all`` cannot take this ``REF`` and ``-o``, or ``None``. The
    restore is explicit: ``-o`` is never reinterpreted as a directory."""
    if _is_bare_sha256(ref):
        return "--all takes a manifest, not a bare sha256"
    if ref.startswith(f"{store.URI_SCHEME}:"):
        return f"--all takes a manifest, not a {store.URI_SCHEME}:<key> URI"
    if "#" in ref:
        return "--all restores a whole manifest; pass MANIFEST with no #SELECTOR"
    if output == "-":
        return "--all restores entries under -o DIR, not to stdout (-o -)"
    return None


def _run_get_all(args: argparse.Namespace) -> int:
    problem = _get_all_usage_problem(args.ref, args.output)
    if problem is not None:
        return emit_error("artifact get", problem, args.format, exit_code=2)
    client = None
    try:
        client = store.resolve_broker(args.broker)
        report = restore.restore_manifest(
            client,
            args.ref,
            args.output,
            prefix=args.prefix,
            force=args.force,
            progress=store.progress_to_stderr,
        )
    except store.ArtifactError as exc:
        return _error("get", exc, args.format, client)
    payload = {"schema_version": 1, **report}
    _emit(client, payload, args.format, _print_restore_text)
    return 0 if report["status"] == "ok" else EXIT_VERIFY_FAILED


def _print_restore_text(payload: dict[str, Any]) -> None:
    for result in payload["entries"]:
        print(f"{result['status']:<14} {result['sha256']}  {result.get('name') or ''}")
    print(
        f"{payload['manifest']} -> {payload['output']}: {payload['status']} "
        f"({payload['failed_count']} of {payload['entry_count']} failed)"
    )


def _verify_usage_problem(args: argparse.Namespace) -> str | None:
    quick = getattr(args, "presence", False)
    if getattr(args, "local", False):
        return "--presence asks the store; it takes no --local" if quick else None
    return "--root applies to --local only" if getattr(args, "root", None) else None


def run_verify(args: argparse.Namespace) -> int:
    problem = _verify_usage_problem(args)
    if problem is not None:
        return emit_error("artifact verify", problem, args.format, exit_code=2)
    if getattr(args, "local", False):
        return _run_verify_local(args)
    path, _, selector = args.manifest.partition("#")
    progress = store.progress_to_stderr
    client = None
    try:
        client = store.resolve_broker(args.broker)
        # A signal that stops the check is reported like an error that does.
        with verify.stoppable():
            if getattr(args, "presence", False):
                report = presence.verify_presence(
                    client, path, selector or None, progress
                )
            elif selector:
                report = store.verify_selected(client, path, selector, progress)
            else:
                report = store.verify_manifest(client, path, progress)
    except store.ArtifactError as exc:
        return _error("verify", exc, args.format, client)
    payload = {"schema_version": 1, "manifest": path, **report}
    _emit(client, payload, args.format, _print_verify_text)
    return 0 if report["status"] == "ok" else EXIT_VERIFY_FAILED


def _run_verify_local(args: argparse.Namespace) -> int:
    path, _, selector = args.manifest.partition("#")
    try:
        report = verify_local.verify_manifest_local(path, selector or None, args.root)
    except store.ArtifactError as exc:
        return _error("verify", exc, args.format)
    payload = {"schema_version": 1, "manifest": path, **report}
    emit_success(payload, args.format, _print_verify_text)
    return 0 if report["status"] == "ok" else EXIT_VERIFY_FAILED


def _print_verify_text(payload: dict[str, Any]) -> None:
    for result in payload["entries"]:
        line = f"{result['status']:<14} {result['sha256']}  {result.get('name') or ''}"
        if payload.get("mode") == "local" and result.get("path"):
            line += f"  ({result['path']})"
        print(line)
    print(
        f"{payload['manifest']}: {payload['status']} "
        f"({payload['failed_count']} of {payload['entry_count']} failed)"
    )
    if payload.get("rehashed") is False:
        print(presence.NOT_REHASHED_NOTICE)


def run_delete(args: argparse.Namespace) -> int:
    client = None
    try:
        client = store.resolve_broker(args.broker)
        targets = [_target_for_ref(ref, args.repo)[0] for ref in args.refs]
        report = store.delete_objects(
            client,
            targets,
            keep_manifests=args.keep,
            yes=args.yes,
            force_referenced=args.force_referenced,
        )
    except store.ArtifactError as exc:
        return _error("delete", exc, args.format, client)
    payload = {"schema_version": 1, **report}
    _emit(client, payload, args.format, _print_delete_text)
    return 0


def _print_delete_text(payload: dict[str, Any]) -> None:
    for obj in payload["objects"]:
        print(f"{obj['status']:<12} {obj['sha256']}")
    if payload["status"] == "dry_run":
        print("dry run: nothing deleted; pass --yes to delete")
    if not payload["guard"]["checked"]:
        print("no --keep manifest given: references were NOT checked")
