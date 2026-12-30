"""Worker-observed simulator identity out of ``environment.remote`` (issues
#3110, #5566): ``sim.apply_engine_host``'s two readers, kept together; split
out of :mod:`klayout_tools.sim_batch_features` (size ratchet). Also home to
``_compare_engine_builds``, the per-worker banner/digest comparison behind
``worker_environment.engine_build_comparison`` (#3095, #7959), moved here from
:mod:`klayout_tools.sim_batch` for the same reason, to ``apply_deck_engine_build``,
the deck-list report's worker ``engine_build`` without a submitter probe
(#11629), and to ``portable_batch_report``, the ``--portable-paths`` rewrite of
a single-request report."""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Any

from ._digest import normalize_sha256
from .ngspice_build import engine_version, simulator_digest
from .sim_engine_version import version_components


def _member_blocks(remote: Any) -> list[dict[str, Any] | None]:
    """One ``environment.remote``-shaped block per member of ``remote``:
    ``fleet[]`` when it carries one, else the one block itself."""
    if not isinstance(remote, dict):
        return [None]
    members = remote.get("fleet")
    if isinstance(members, list) and members:
        return [member if isinstance(member, dict) else None for member in members]
    return [remote]


def _simulators(blocks: list[dict[str, Any] | None]) -> list[dict[str, Any] | None]:
    """Each member's ``worker_environment.simulator`` block when its capture is
    ``"ok"``, else ``None``."""
    simulators: list[dict[str, Any] | None] = []
    for block in blocks:
        worker = block.get("worker_environment") if isinstance(block, dict) else None
        simulator = worker.get("simulator") if isinstance(worker, dict) else None
        ok = isinstance(worker, dict) and worker.get("capture") == "ok"
        simulators.append(simulator if ok and isinstance(simulator, dict) else None)
    return simulators


def _worker_simulators(remote: Any) -> list[dict[str, Any] | None]:
    """One entry per member of ``environment.remote``: its
    ``worker_environment.simulator`` block when ``capture`` is ``"ok"``, else
    ``None`` (one per member; ``[None]`` for a pre-#2834 runner or SSH)."""
    return _simulators(_member_blocks(remote))


def _deck_member_blocks(remote: Any) -> list[dict[str, Any] | None]:
    """:func:`_member_blocks` for a collected deck-list report. A split run
    keeps no run-level capture: each shard's own ``environment.remote`` sits
    under ``remote`` on its ``remote.shards[]`` entry (issue #10200), so those
    are the members -- one per shard, a shard whose outputs were not collected
    being ``None``, which no digest or banner can agree with."""
    shards = remote.get("shards") if isinstance(remote, dict) else None
    if isinstance(shards, list) and shards:
        return [
            shard.get("remote") if isinstance(shard, dict) else None for shard in shards
        ]
    return _member_blocks(remote)


def worker_ngspice_binary(remote: Any) -> str | None:
    """The worker-observed ngspice path out of ``environment.remote`` (issue #3110):
    ``worker_environment.simulator.selected_path`` when its capture is ``"ok"``.
    A sharded run reports a value only when every member captured the same
    path; ``None`` for a pre-#2834 runner, SSH ``remote``, or disagreement."""
    paths: set[str | None] = set()
    for simulator in _worker_simulators(remote):
        path = simulator.get("selected_path") if simulator else None
        paths.add(path if isinstance(path, str) and path else None)
    return next(iter(paths)) if len(paths) == 1 else None


def _worker_banner(
    simulators: list[dict[str, Any] | None],
) -> tuple[str | None, list[str]]:
    """``(agreed_banner, explaining_probe_codes)``: the ``version_banner``
    every member reported (same agreement rule as
    :func:`worker_ngspice_binary`), plus probe codes when it is missing."""
    banners: set[str | None] = set()
    probes: set[str] = set()
    for simulator in simulators:
        raw = simulator.get("version_banner") if simulator else None
        banner = raw.strip() if isinstance(raw, str) and raw.strip() else None
        banners.add(banner)
        probe = simulator.get("version_probe") if simulator else None
        if banner is None and isinstance(probe, str) and probe:
            probes.add(probe)
    if len(banners) != 1:
        return None, ["disagreement"]
    return next(iter(banners)), sorted(probes)


def _no_worker_banner(codes: list[str]) -> tuple[str, str]:
    """The ``(probe, reason)`` pair explaining a missing worker banner."""
    if codes == ["disagreement"]:
        return "disagreement", "the sharded members did not report the same banner"
    if codes == ["ok"]:
        # A clean probe with no banner is what the client-side probe reports as "error".
        return "error", "the worker's --version probe reported 'ok' but no banner"
    if len(codes) == 1:
        return codes[0], f"the worker's --version probe reported {codes[0]!r}"
    if len(codes) > 1:
        # Several members each recorded a concrete reason for the missing banner,
        # and the reasons differ (#6260): "absent" would read as "no capture at all".
        named = ", ".join(repr(code) for code in codes)
        return (
            "error",
            f"the sharded members' --version probes failed for different "
            f"reasons: {named}",
        )
    return "absent", "the worker reported no --version banner"


def _agreed(simulators: list[dict[str, Any] | None], key: str) -> str | None:
    """The non-empty string every member reports under ``key``, else ``None``
    (the same agreement rule as :func:`worker_ngspice_binary`)."""
    values = {
        simulator.get(key) if isinstance(simulator, dict) else None
        for simulator in simulators
    }
    values = {value if isinstance(value, str) and value else None for value in values}
    return next(iter(values)) if len(values) == 1 else None


def _worker_engine_build(simulators: list[dict[str, Any] | None]) -> dict[str, Any]:
    """``environment.engine_build`` describing the workers behind
    ``simulators`` (:func:`_simulators`): the banner every member reported
    (:func:`_worker_banner`), the digest when every member captured the same
    valid one, and ``probe``/``reason`` saying why either is missing.

    What the selected executable is rides along (issue #11664): the
    ``binary_kind`` and ``launcher_target`` every member agrees on, and the
    digest of a launcher's target when every member's agrees -- two of
    which differ behind one banner are a ``disagreement`` like two
    ``binary_sha256`` values."""
    digests = {
        normalize_sha256(simulator.get("binary_sha256")) if simulator else None
        for simulator in simulators
    }
    targets = {
        normalize_sha256(simulator.get("launcher_target_sha256")) if simulator else None
        for simulator in simulators
    }
    banner, codes = _worker_banner(simulators)
    probe, reason = ("ok", None) if banner else _no_worker_banner(codes)
    if banner and (len(digests - {None}) > 1 or len(targets - {None}) > 1):
        probe, reason = (
            "disagreement",
            "the sharded members reported different binary digests",
        )
    return {
        "version_banner": banner,
        "binary_sha256": next(iter(digests)) if len(digests) == 1 else None,
        "probe": probe,
        "reason": reason,
        "binary_kind": _agreed(simulators, "binary_kind"),
        "launcher_target": _agreed(simulators, "launcher_target"),
        "launcher_target_sha256": (next(iter(targets)) if len(targets) == 1 else None),
    }


def _apply_worker_build(
    environment: dict[str, Any],
    simulators: list[dict[str, Any] | None],
    deck_units: Sequence[dict[str, Any]],
) -> None:
    """Record the build and attribute a missing version from confirmed probes."""
    build = _worker_engine_build(simulators)
    environment["engine_build"] = build
    if (
        environment.get("engine_version") is not None
        or environment.get("engine", "ngspice") != "ngspice"
        or build["probe"] != "ok"
    ):
        return
    # An incomplete runner report can omit its roll-up while naming a unit's
    # version. A probe must not speak for those units or vouch for that roll-up.
    if any(unit.get("engine_version") is not None for unit in deck_units):
        return
    # A nonzero --version exit can leave a parseable banner in the capture.
    if _agreed(simulators, "version_probe") == "ok":
        version = engine_version(build["version_banner"])
        if version is not None and version_components(version) is not None:
            environment["engine_version"] = version
            environment["engine_version_source"] = "worker_probe"


def apply_worker_engine_build(
    environment: dict[str, Any], deck_units: Sequence[dict[str, Any]] = ()
) -> None:
    """Issue #5566: make ``environment.engine_build`` describe the *worker* on
    an off-host report, in place, keeping the submitter's probe verbatim under
    ``client_engine_build`` -- the same relocation #3110 made for
    ``ngspice_binary``, which left this field behind.

    The banner is the one every member reported (:func:`_worker_banner`);
    the digest is available when every member captured the same binary hash.
    Older captures can still provide a banner. With no usable worker
    banner it is ``None`` and ``probe``/``reason`` say why. Keyed on
    ``engine_build``'s presence and value: a report without one -- a deck
    list, which probes no submitter binary -- gains the worker's build alone
    and no ``client_engine_build`` (:func:`apply_deck_engine_build`, issue
    #11629); ``engine: "xyce"`` keeps a null build.

    The one thing not kept verbatim is the submitter's ``launcher_target``
    (issue #11664): a client path, which an off-host report does not carry
    (#9187), so it is ``None`` here while its digest stays."""
    if "engine_build" not in environment:
        apply_deck_engine_build(environment, deck_units)
        return
    environment["client_engine_build"] = _without_client_path(
        environment["engine_build"]
    )
    if environment["client_engine_build"] is None:
        return
    _apply_worker_build(
        environment, _worker_simulators(environment.get("remote")), deck_units
    )


def _without_client_path(build: dict[str, Any] | None) -> dict[str, Any] | None:
    """A submitter's build probe without the one path it may carry, its
    launcher's target (issue #11664): an off-host report names no client
    path (#9187). The target's digest is kept."""
    if isinstance(build, dict) and build.get("launcher_target") is not None:
        return {**build, "launcher_target": None}
    return build


def apply_deck_engine_build(
    environment: dict[str, Any], deck_units: Sequence[dict[str, Any]] = ()
) -> None:
    """Issue #11629: an off-host report with no submitter probe -- a deck-list
    report -- gets the ``engine_build`` a corner report carries, read from the
    worker capture alone. Nothing is relocated and nothing is compared: no
    ``client_engine_build`` and no ``engine_build_comparison``. Reached
    through :func:`apply_worker_engine_build`, so a ``local`` deck report,
    which never is, still carries no ``engine_build``.

    One job reads its own ``environment.remote``; a split run reads every
    shard's (:func:`_deck_member_blocks`), so the run-level ``version_banner``
    and ``binary_sha256`` appear only when every shard reports the same ones
    and each shard's own stay beside it under ``remote.shards[].remote``.
    A missing, legacy or failed capture leaves the field ``null`` with
    ``probe``/``reason`` saying which -- never a client value."""
    _apply_worker_build(
        environment,
        _simulators(_deck_member_blocks(environment.get("remote"))),
        deck_units,
    )


def _digest_comparison(
    worker_simulator: dict[str, Any] | None, client_build: dict[str, Any] | None
) -> dict[str, Any]:
    """``{"digest": "match" | "mismatch"}`` when both sides carry a valid digest
    of the simulator that ran (hex case ignored), else ``{}`` (issue #7959).
    Read through :func:`simulator_digest` (issue #11664): a launcher's
    script is not its simulator, so a side whose launcher target could not
    be read has nothing to compare and no verdict is reported."""
    worker = simulator_digest(worker_simulator)
    client = simulator_digest(client_build)
    if worker is None or client is None:
        return {}
    return {"digest": "match" if worker == client else "mismatch"}


def _compare_engine_builds(
    worker_simulator: dict[str, Any] | None, client_build: dict[str, Any] | None
) -> dict[str, Any]:
    """Compare the worker's ``--version`` banner with the client's
    ``environment.client_engine_build`` banner (#3095; the off-host probe key, #5566).
    ``not_comparable`` unless both sides have one; never a proven mismatch. Whitespace
    normalised; a match proves the same banner, not the same build options.

    With a valid digest of the simulator on both sides -- each read through
    :func:`simulator_digest`, a launcher's target rather than its script
    (issue #11664) -- the result also carries ``digest``
    (``"match"`` / ``"mismatch"``): the same binary or not, independent of the banner
    result because one banner covers many builds (#7959). Omitted -- the banner-only
    object, as before -- when either hash is absent, ``null`` or malformed."""
    digest = _digest_comparison(worker_simulator, client_build)
    worker = (worker_simulator or {}).get("version_banner")
    client = (client_build or {}).get("version_banner")
    if not isinstance(worker, str) or not isinstance(client, str):
        return {"status": "not_comparable", **digest}
    if not worker.strip() or not client.strip():
        return {"status": "not_comparable", **digest}
    if " ".join(worker.split()) == " ".join(client.split()):
        return {"status": "match", **digest}
    return {
        "status": "mismatch",
        "warning": (
            "the worker's ngspice --version banner differs from the local "
            "binary's; build options (e.g. FFT linkage) may differ, so "
            "results derived from them can differ from a local run"
        ),
        **digest,
    }


def portable_batch_report(
    report: dict[str, Any], *, enabled: bool, backend: str | None = None
) -> dict[str, Any]:
    """Make an opted-in report name no submitter-side binary path.

    A ``batch`` report (``environment.backend.resolved``,
    ``environment.remote.backend`` or ``backend``, whichever says so) omits
    ``environment.client_ngspice_binary``. A report whose engine ran on the
    submitting host -- ``environment.engine_host == "local"``, the ``local``
    and ``local-parallel`` backends -- keeps ``environment.ngspice_binary``
    as that binary's basename alone (issue #10937), as ``klt drc
    --portable-paths`` keeps ``environment.klayout_binary``:
    ``engine_version`` and ``engine_build.binary_sha256`` still identify the
    engine, and a launcher's ``engine_build.launcher_target`` keeps its
    basename alone as well (issue #11664). An off-host report keeps the
    worker's path, a ``null`` stays ``null``, and nothing else in the report
    changes."""
    if not enabled:
        return report
    env = report.get("environment") or {}
    binary = env.get("ngspice_binary")
    if env.get("engine_host") == "local" and isinstance(binary, str):
        environment = {**env, "ngspice_binary": os.path.basename(binary)}
        build = env.get("engine_build")
        if isinstance(build, dict) and isinstance(build.get("launcher_target"), str):
            environment["engine_build"] = {
                **build,
                "launcher_target": os.path.basename(build["launcher_target"]),
            }
        return {**report, "environment": environment}
    if "client_ngspice_binary" not in env:
        return report
    resolved = (env.get("backend") or {}).get("resolved")
    transport = (env.get("remote") or {}).get("backend")
    if (resolved or transport or backend) != "batch":
        return report
    portable_env = dict(env)
    portable_env.pop("client_ngspice_binary")
    return {**report, "environment": portable_env}
