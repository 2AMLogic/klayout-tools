"""Pinned acquisition of the ASAP7 RVT/TT Verilog cell models (issue #8772).

Gate-level simulation of an ASAP7 design needs the standard-cell library's
behavioural Verilog models. ``scripts/assemble-asap7-pdk-root.py`` publishes
them from an *initialized checkout* into a descriptor root and records the
bytes it read in ``klt-pdk-sources.json`` -- but it records rather than
checks: a locally edited model is assembled, hashed and served exactly as
faithfully as the upstream one, at the same three Git revisions. This module
is the pinned path: the five RVT/TT model files, their expected SHA-256
digests and the upstream location they come from are kept in the installed
package, and the bytes are checked against that table on acquisition and on
every cache reuse.

The published root reuses the assembler's ``views.asap7sc7p5t_rvt.verilog``
layout and order, so ``klt functional-verification`` consumes it through the
unchanged ``request.pdk`` descriptor route (issue #7695)::

    <cache>/pdk-models/asap7sc7p5t_rvt-tt-<cells commit[:12]>/
      klt-pdk.json
      klt-pdk-sources.json
      libs/asap7sc7p5t_rvt/verilog/asap7sc7p5t_{AO,INVBUF,OA,SEQ,SIMPLE}_RVT_TT_*.v

``<cache>`` is ``$KLT_CACHE_DIR`` when set, else ``${XDG_CACHE_HOME:-~/.cache}``
plus ``klt`` -- the root :mod:`klayout_tools.liberty_merge` already caches
under, so one mounted directory serves every klt cache consumer.

A root is published only by renaming a fully staged directory whose every
model matched its pin, so a bad download never leaves a partial root. A
cached model that is missing or changed is fetched again and re-checked; when
that repair cannot succeed (upstream unreachable, or serving other bytes) the
error names the offending file and no root is returned.

A fetch that fails *transiently* -- HTTP 429 or 5xx, a connection that was
reset, refused or timed out, or closed before the response was complete -- is
tried again within the same invocation: only that model, at most
:data:`FETCH_ATTEMPTS` times, waiting :data:`FETCH_RETRY_DELAYS` in between.
Any other failure ends the run at the first attempt, and when the attempts
run out the error describes the final one.
"""

from __future__ import annotations

import errno
import hashlib
import http.client
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from time import sleep
from typing import Any, NamedTuple

from ._pdk_descriptor_reader import DESCRIPTOR_FILENAME, SCHEMA_VERSION
from .liberty_merge import cache_root

#: The provenance sidecar ``scripts/assemble-asap7-pdk-root.py`` writes.
SOURCES_FILENAME = "klt-pdk-sources.json"

#: The ``klt-pdk.json`` ``variant`` and the ``cell_library`` the models serve.
VARIANT = "asap7"
CELL_LIBRARY = "asap7sc7p5t_rvt"

#: Reference pins (issue #8772): the ASAP7 superproject and the standard-cell
#: repository revision it selects. The five digests below are what the bytes
#: are checked against; the revisions record where the pins were derived from.
ASAP7_COMMIT = "d24f8b857ff74cf5b21ab18a7e1b11a3954c449b"
#: The standard-cell repository's own name, as the assembler's ``CELLS``.
CELLS_NAME = "asap7sc7p5t_28"
CELLS_REPOSITORY = f"The-OpenROAD-Project/{CELLS_NAME}"
CELLS_COMMIT = "f970bd3c3292b79ae4d022a3ec80533534614066"

#: Where the models are fetched from: the ``Verilog/`` directory of the pinned
#: standard-cell repository revision, one raw file per model.
DEFAULT_URL_BASE = (
    f"https://raw.githubusercontent.com/{CELLS_REPOSITORY}/{CELLS_COMMIT}/Verilog"
)

#: Subdirectory of the klt cache root the published roots live under.
CACHE_SUBDIR = "pdk-models"

FETCH_TIMEOUT_S = 60.0

#: Largest model accepted; the pinned files are all far below this.
MAX_MODEL_BYTES = 8 << 20

#: How many times one model is fetched when the upstream keeps failing
#: transiently (:func:`_is_transient`): the first attempt plus one retry per
#: wait in :data:`FETCH_RETRY_DELAYS`.
FETCH_ATTEMPTS = 5

#: Backoff before the first retry of a transiently failed fetch, doubled for
#: every further retry and never more than ``FETCH_BACKOFF_MAX_S``.
FETCH_BACKOFF_INITIAL_S = 1.0
FETCH_BACKOFF_MAX_S = 8.0

#: The wait before each retry, in order. The final attempt is never followed
#: by a wait, so a model that keeps failing costs at most their sum.
FETCH_RETRY_DELAYS: tuple[float, ...] = tuple(
    min(FETCH_BACKOFF_INITIAL_S * 2**retry, FETCH_BACKOFF_MAX_S)
    for retry in range(FETCH_ATTEMPTS - 1)
)

#: Errnos of a connection that was reset, refused or timed out.
_TRANSIENT_ERRNOS = frozenset({errno.ECONNRESET, errno.ETIMEDOUT, errno.ECONNREFUSED})

#: What a failed ``fetch`` raises: the transport, ``http.client`` and a bad URL.
_FETCH_ERRORS = (OSError, http.client.HTTPException, ValueError)


class PinnedModel(NamedTuple):
    """One model file: its upstream basename and the SHA-256 of its bytes."""

    name: str
    sha256: str


#: The five RVT/TT models in the assembler's ``GROUPS`` order -- the order
#: ``views.asap7sc7p5t_rvt.verilog`` lists them and a simulator compiles them.
PINNED_MODELS: tuple[PinnedModel, ...] = (
    PinnedModel(
        "asap7sc7p5t_AO_RVT_TT_201020.v",
        "fdaceb42503410b3d329b54443c4957bc4a6cafb2f84743c53a10c2055e87515",
    ),
    PinnedModel(
        "asap7sc7p5t_INVBUF_RVT_TT_201020.v",
        "8804a647af1e2161c13fffcaef9ec50786494534872ec50adaae593967a3b459",
    ),
    PinnedModel(
        "asap7sc7p5t_OA_RVT_TT_201020.v",
        "d98d028cdc47061912c4dffe12af420b65d3ce3f89f728c5a03d9819967b77b4",
    ),
    PinnedModel(
        "asap7sc7p5t_SEQ_RVT_TT_220101.v",
        "6e63ff4b5587097a76bf395c6f2383035368d5c8d95dbf551ba324d3a9537fde",
    ),
    PinnedModel(
        "asap7sc7p5t_SIMPLE_RVT_TT_201020.v",
        "849946d9b648ef58f39a97027de5e7f24051f6ef4fded598dec861e3257ea4b6",
    ),
)


class Asap7ModelsError(Exception):
    """No root could be published whose every model matches its pin."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


Fetch = Callable[[str, float], bytes]

_PINS = Sequence[PinnedModel]


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _pins(pins: _PINS | None) -> _PINS:
    return PINNED_MODELS if pins is None else pins


def model_relpath(model: PinnedModel) -> str:
    """Root-relative POSIX path of ``model`` (the assembler's ``verilog/`` layout)."""
    return f"libs/{CELL_LIBRARY}/verilog/{model.name}"


def model_root(cache_dir: str | os.PathLike[str] | None = None) -> Path:
    """The published root for :data:`PINNED_MODELS` under ``cache_dir``.

    ``cache_dir`` defaults to the klt cache root (:func:`cache_root`). The
    last directory names the library, corner and standard-cell revision, so
    a pin bump publishes a new root instead of rewriting one a consumer may
    be reading.
    """
    base = cache_dir if cache_dir is not None else cache_root()
    return (
        Path(os.path.abspath(os.path.expanduser(str(base))))
        / CACHE_SUBDIR
        / f"{CELL_LIBRARY}-tt-{CELLS_COMMIT[:12]}"
    )


def descriptor_document(pins: _PINS | None = None) -> dict[str, Any]:
    """The root's ``klt-pdk.json``: the ``views.<library>.verilog`` map, in
    the pin's order. The same layout the ASAP7 assembler writes, without its
    Liberty and physical views -- this root is the simulation models only."""
    return {
        "schema_version": SCHEMA_VERSION,
        "variant": VARIANT,
        "assets": {"libs_ref": "libs"},
        "views": {CELL_LIBRARY: {"verilog": [model_relpath(m) for m in _pins(pins)]}},
    }


def sources_document(root: Path, pins: _PINS | None = None) -> dict[str, Any]:
    """The root's ``klt-pdk-sources.json``, in the assembler's shape: the
    pinned revisions, each consumed input's digest keyed as it is in an
    upstream checkout, and every published file's digest."""
    outputs = {
        path.relative_to(root).as_posix(): _digest(path.read_bytes())
        for path in sorted(root.rglob("*"))
        if path.is_file() and path != root / SOURCES_FILENAME
    }
    return _sources_from_digests(_pins(pins), outputs)


def _sources_from_digests(pins: _PINS, outputs: dict[str, str]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "commits": {".": ASAP7_COMMIT, CELLS_NAME: CELLS_COMMIT},
        "inputs": {f"{CELLS_NAME}/Verilog/{m.name}": m.sha256 for m in pins},
        "outputs": outputs,
        "normalizations": {},
        "acquisition": {"repository": CELLS_REPOSITORY},
    }


def verify_root(root: Path, pins: _PINS | None = None) -> list[str]:
    """Root-relative paths under ``root`` that do not match the pin.

    A model that is missing, unreadable or changed, plus
    the descriptor or provenance sidecar when either differs from its pinned content.
    ``[]`` means the root may be used as is, with nothing fetched.
    """
    expected = {model_relpath(m): m.sha256 for m in _pins(pins)}
    expected[DESCRIPTOR_FILENAME] = _digest(_json_bytes(descriptor_document(pins)))
    sidecar = _json_bytes(_sources_from_digests(_pins(pins), expected))
    expected[SOURCES_FILENAME] = _digest(sidecar)
    problems = []
    for rel, want in expected.items():
        data = _read(root / rel)
        if data is None or _digest(data) != want:
            problems.append(rel)
    return problems


def _cache_problems(root: Path, pins: _PINS) -> list[str] | None:
    """Unverified files in publication order, or None for a cold cache."""
    return verify_root(root, pins) if os.path.isdir(root) else None


def _json_bytes(value: dict[str, Any]) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _checked_url_base(url_base: str) -> str:
    error = Asap7ModelsError(
        "asap7_models_bad_source",
        "model source must be an https://, http:// or file:// URL base",
    )
    try:
        parsed = urllib.parse.urlsplit(url_base.strip())
        if parsed.scheme in ("http", "https") and parsed.hostname:
            # urlsplit validates the port only when this property is read.
            _ = parsed.port
        elif parsed.scheme != "file" or not parsed.path:
            raise error
    except ValueError as exc:
        raise error from exc
    return parsed._replace(path=parsed.path.rstrip("/")).geturl()


def _cause(exc: BaseException) -> BaseException | str:
    """The transport's own exception: a ``URLError`` carries it in ``reason``."""
    return exc.reason if isinstance(exc, urllib.error.URLError) else exc


def _failure_reason(exc: BaseException) -> str:
    """A path-free description of a failed fetch (``HTTP 404``, ``ECONNREFUSED``)."""
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    reason = _cause(exc)
    if isinstance(reason, OSError):
        return errno.errorcode.get(reason.errno or 0) or type(reason).__name__
    if isinstance(reason, BaseException):
        return type(reason).__name__
    return str(reason)[:80]


def _is_transient(exc: BaseException) -> bool:
    """Whether a failed fetch may succeed if tried again: the upstream answered
    429 or 5xx, the connection was reset, refused or timed out, or it closed
    before the response was complete. Anything else fails for good."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 429 or 500 <= exc.code < 600
    cause = _cause(exc)
    if isinstance(cause, (http.client.RemoteDisconnected, http.client.IncompleteRead)):
        return True
    # ``socket.timeout`` is ``TimeoutError``, which may carry no errno.
    return isinstance(cause, TimeoutError) or (
        isinstance(cause, OSError) and cause.errno in _TRANSIENT_ERRNOS
    )


def _fetch_url(url: str, timeout: float) -> bytes:
    # _checked_url_base allow-listed the scheme and the caller checks the pin.
    # A bounded read returns a cut-short body silently; HTTP then owes ``length``.
    with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310
        data = response.read(MAX_MODEL_BYTES + 1)
        owed = getattr(response, "length", None)
    if owed and len(data) <= MAX_MODEL_BYTES:
        raise http.client.IncompleteRead(data, owed)
    return data


def _fetch_error(model: PinnedModel, exc: BaseException) -> Asap7ModelsError:
    reason = _failure_reason(exc)
    return Asap7ModelsError(
        "asap7_model_fetch_failed",
        f"cannot fetch {model.name}: {reason}",
        file=model.name,
        reason=reason,
    )


def _fetched(fetch: Fetch, url: str, model: PinnedModel) -> bytes:
    """``fetch(url)``, tried again after each wait in :data:`FETCH_RETRY_DELAYS`
    while the failure is transient; any other failure raises at once."""
    delays = iter(FETCH_RETRY_DELAYS)
    while True:
        try:
            return fetch(url, FETCH_TIMEOUT_S)
        except _FETCH_ERRORS as exc:
            delay = next(delays, None)
            if delay is None or not _is_transient(exc):
                raise _fetch_error(model, exc) from exc
            sleep(delay)


def _pinned_bytes(fetch: Fetch, url_base: str, model: PinnedModel) -> bytes:
    data = _fetched(fetch, f"{url_base}/{model.name}", model)
    if len(data) > MAX_MODEL_BYTES:
        raise Asap7ModelsError(
            "asap7_model_fetch_failed",
            f"cannot fetch {model.name}: larger than {MAX_MODEL_BYTES} bytes",
            file=model.name,
            reason="too_large",
        )
    actual = _digest(data)
    if actual != model.sha256:
        raise Asap7ModelsError(
            "asap7_model_digest_mismatch",
            f"{model.name}: fetched bytes do not match the pinned SHA-256 "
            f"(expected {model.sha256}, got {actual})",
            file=model.name,
            expected=model.sha256,
            actual=actual,
        )
    return data


def _publish(stage: Path, root: Path) -> None:
    """Move the fully verified ``stage`` onto ``root``, replacing what is there."""
    if root.is_symlink() or root.exists():
        trash = root.with_name(f".{root.name}.replaced-{os.getpid()}-{time.time_ns()}")
        os.replace(root, trash)
        try:
            os.replace(stage, root)
        except OSError:
            os.replace(trash, root)
            raise
        if trash.is_symlink() or not trash.is_dir():
            trash.unlink(missing_ok=True)
        else:
            shutil.rmtree(trash, ignore_errors=True)
    else:
        os.replace(stage, root)


def _report(root: Path, pins: _PINS, states: Sequence[str]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "root": str(root),
        "variant": VARIANT,
        "cell_library": CELL_LIBRARY,
        "revision": CELLS_COMMIT,
        "asap7_commit": ASAP7_COMMIT,
        "cached": list(states).count("cached"),
        "fetched": list(states).count("fetched"),
        "models": [
            {"path": model_relpath(model), "sha256": model.sha256, "status": state}
            for model, state in zip(pins, states, strict=True)
        ],
        "pdk": {"variant": VARIANT, "root": str(root), "cell_library": CELL_LIBRARY},
    }


def _lock_writer(fd: int) -> None:
    """Wait for the cache writer. Closing the file releases the lock."""
    if sys.platform == "win32":
        import msvcrt

        # LK_LOCK waits for ten seconds per attempt. A cold download may
        # take longer, so keep waiting if the region is still locked.
        while True:
            try:
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                return
            except OSError as exc:
                if exc.errno != errno.EDEADLK:
                    raise
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX)


def _install_models(
    root: Path, pins: _PINS, url_base: str, fetch: Fetch
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(
        dir=root.parent, prefix=f".{root.name}.stage-"
    ) as tmp:
        stage = Path(tmp) / "root"
        states: list[str] = []
        for model in pins:
            relpath = model_relpath(model)
            data = _read(root / relpath)
            if data is not None and _digest(data) == model.sha256:
                states.append("cached")
            else:
                data = _pinned_bytes(fetch, url_base, model)
                states.append("fetched")
            target = stage / relpath
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        (stage / DESCRIPTOR_FILENAME).write_bytes(
            _json_bytes(descriptor_document(pins))
        )
        (stage / SOURCES_FILENAME).write_bytes(
            _json_bytes(sources_document(stage, pins))
        )
        _publish(stage, root)
    return _report(root, pins, states)


def acquire_asap7_models(
    *,
    cache_dir: str | os.PathLike[str] | None = None,
    url_base: str = DEFAULT_URL_BASE,
    pins: _PINS | None = None,
    fetch: Fetch | None = None,
) -> dict[str, Any]:
    """Return a root whose every pinned model matches its SHA-256.

    A root that already verifies is returned with nothing fetched. Otherwise
    each model is taken from the root when its bytes still match, else
    fetched from ``url_base`` (``<url_base>/<name>``) and checked -- a
    transient fetch failure is retried within this call (:data:`FETCH_ATTEMPTS`
    attempts at most, :data:`FETCH_RETRY_DELAYS` in between) -- the
    complete set, descriptor and sidecar are staged beside the root and the
    verified stage is renamed onto it. Raises :class:`Asap7ModelsError` --
    naming ``file`` -- when a model cannot be fetched or does not match its
    pin, in which case an existing root is left as found and never returned.
    """
    url_base = _checked_url_base(url_base)
    pins = _pins(pins)
    fetch = fetch or _fetch_url
    root = model_root(cache_dir)
    problems = _cache_problems(root, pins)
    if problems == []:
        return _report(root, pins, ["cached"] * len(pins))

    try:
        root.parent.mkdir(parents=True, exist_ok=True)
        # Keep the lock file in place so all writers open the same inode.
        with root.with_name(f".{root.name}.lock").open("a+b") as lock:
            _lock_writer(lock.fileno())
            problems = _cache_problems(root, pins)
            if problems == []:
                return _report(root, pins, ["cached"] * len(pins))
            return _install_models(root, pins, url_base, fetch)
    except OSError as exc:
        reason = _failure_reason(exc)
        details = {"reason": reason}
        message = "cannot write the ASAP7 model cache"
        if problems:
            filename = Path(problems[0]).name
            details["file"] = filename
            message = f"cannot restore {filename} in the ASAP7 model cache"
        raise Asap7ModelsError(
            "asap7_models_cache_error", f"{message}: {reason}", **details
        ) from exc
