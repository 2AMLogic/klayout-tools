"""``artifact:<key>`` values for ``klt sta``'s ``def`` / ``verilog`` / ``spef``
(issue #10185).

A repository that keeps large derived evidence in the artifact store commits a
manifest, not the bytes, so a request naming such an input by path could only
name wherever someone staged it by hand. These three request fields therefore
also take the ``uri`` of a manifest entry verbatim, and ``klt sta`` fetches the
object through ``$KLT_ARTIFACT_BROKER`` itself.

A run, ``--check`` and ``--check --rerun`` all resolve these fields through
this module, so two rules hold for each of them:

- **A value that starts with ``artifact:`` is a URI and nothing else.** It is
  never also tried as a file name, however it fails -- the rule ``klt artifact
  get`` applies to its ``REF``.
- **Only verified bytes are used.** :func:`~.artifact_objects.fetch_to` writes
  the local copy only once its sha256 matches the digest in the URI's key and
  the broker's own key, so the engine never starts on anything else.

Resolution takes two steps, because a run only knows where it writes after the
whole request has validated. :func:`names_stored_object` runs where a field is
resolved: it checks the URI's shape, contacts nothing, and leaves the URI as
the field's value. :meth:`StoredInputs.fetch` then exchanges that value for a
local file once the destination directory exists.

The artifact client is imported on first use only: a request with no stored
input never loads it and never reads ``$KLT_ARTIFACT_BROKER``.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from typing import TYPE_CHECKING, Any

from .post_route_sta_errors import PostRouteStaError

if TYPE_CHECKING:
    from .artifact_verify import BrokerClient, FetchTarget

#: ``artifact_verify.URI_SCHEME`` and its colon, spelled out so that telling a
#: path from a URI needs no import of the artifact client.
_URI_PREFIX = "artifact:"

#: Where the fetched copies go, beneath the directory a run writes into.
FETCH_SUBDIR = "artifact-inputs"

#: A fetched copy is named ``<sha256><suffix>`` -- the store keeps no file
#: name. The suffix follows the request field, and the geometry file's stem
#: goes on to name the generated scripts and any SDF, so the name must be the
#: same on every run of one request.
_SUFFIXES = {"def": ".def", "verilog": ".v", "spef": ".spef"}


def _refusal(name: str, uri: str, code: str, problem: object) -> PostRouteStaError:
    return PostRouteStaError(f"request.{name}: cannot use {uri} ({code}): {problem}")


def _target(name: str, uri: str) -> FetchTarget:
    """What to fetch for ``uri`` and the digest its bytes must have -- both
    read from the URI's key, exactly as ``klt artifact get artifact:<key>``
    reads them."""
    from .artifact_objects import target_for_uri
    from .artifact_verify import ArtifactError

    try:
        return target_for_uri(uri, None)
    except ArtifactError as exc:
        raise _refusal(name, uri, exc.code, exc) from exc


def names_stored_object(name: str, value: str) -> bool:
    """Whether ``value``, given for request field ``name`` (``def``,
    ``spef.max``), is an ``artifact:`` URI rather than a path.

    ``True`` means the caller keeps ``value`` as the field's resolved value
    until :meth:`StoredInputs.fetch` exchanges it. Raises
    :class:`PostRouteStaError` for a URI no manifest entry could carry (no
    key, or a key that does not end in a sha256).
    """
    if not value.startswith(_URI_PREFIX):
        return False
    _target(name, value)
    return True


def resolve_def(def_field: Any, request_dir: str) -> str:
    """Resolve ``request.def`` -- :func:`resolve_geometry`, the one rule both
    geometry sources share: a path relative to the request file's own
    directory, or (issue #10185) an ``artifact:`` URI."""
    return resolve_geometry("def", def_field, request_dir)


def resolve_verilog(verilog_field: Any, request_dir: str) -> str:
    """Resolve ``request.verilog`` (issue #1825) -- the mutually-exclusive
    counterpart to :func:`resolve_def` for a from-scratch, netlist-input
    request, resolved by the same rule."""
    return resolve_geometry("verilog", verilog_field, request_dir)


def resolve_geometry(name: str, value: Any, request_dir: str) -> str:
    """Resolve ``request.def`` or ``request.verilog`` (``name`` says which).

    The two geometry sources differ in what they feed the OpenSTA session,
    not in how a caller-supplied value is resolved: a non-empty string that is
    either a path -- relative to the request file's own directory, and it must
    exist and be readable -- or an ``artifact:`` URI, returned as it is for
    :meth:`StoredInputs.fetch`.
    """
    if not isinstance(value, str) or not value:
        raise PostRouteStaError(f"request.{name} must be a non-empty string")
    if names_stored_object(name, value):
        return value
    path = value if os.path.isabs(value) else os.path.join(request_dir, value)
    if not os.path.isfile(path):
        raise PostRouteStaError(f"{name} not found: {value}")
    try:
        with open(path, "rb"):
            pass
    except OSError as exc:
        raise PostRouteStaError(f"could not read {name} '{value}': {exc}") from exc
    return os.path.abspath(path)


class StoredInputs:
    """Fetch one request's stored inputs, verified, into ``directory``.

    ``directory`` is the run's scratch directory: the generated Tcl is kept as
    a debuggable artifact and names its inputs by absolute path, so a fetched
    copy has to outlive the run. Without one (``--check``, which keeps
    nothing) the copies go to a temporary directory, created on the first
    fetch and removed on leaving the ``with`` block.

    Nothing is reused from an earlier run: every distinct URI is fetched and
    verified again, replacing the copy a previous run left.
    """

    def __init__(self, directory: str | None = None) -> None:
        self._directory = directory
        self._temporary: str | None = None
        self._client: BrokerClient | None = None
        self._fetched: dict[str, str] = {}  # local path -> the URI it holds
        self._uris: dict[str, str] = {}  # request field -> its URI

    def __enter__(self) -> StoredInputs:
        return self

    def __exit__(self, *exc_info: object) -> None:
        if self._temporary is not None:
            shutil.rmtree(self._temporary, ignore_errors=True)

    def fetch(self, name: str, value: str | None) -> str | None:
        """The engine path for request field ``name``: ``value`` itself when
        it is already a path (or ``None``), else the verified local copy of
        the object it names. Raises :class:`PostRouteStaError`, naming the
        field and the artifact client's error code, when verified bytes cannot
        be had."""
        return None if value is None else self._engine_path(name, value)

    def fetch_map(
        self, name: str, values: dict[str, str] | None
    ) -> dict[str, str] | None:
        """:meth:`fetch` over a map-form field, each entry as ``name.<key>``;
        ``None`` (the field is not a map) stays ``None``."""
        if values is None:
            return None
        return {
            key: self._engine_path(f"{name}.{key}", value)
            for key, value in values.items()
        }

    def envelope(self, report_field: str) -> dict[str, Any] | None:
        """The ``{path, scope}`` identity of the input the response reports as
        ``report_field`` (``def_path``, ``spef_path.max``), or ``None`` when it
        was not fetched from the store.

        A stored input is identified by its URI, never by where its copy
        landed: that is the same in every checkout, and it is the form ``klt
        signoff --artifact-manifest`` resolves in an envelope's input path.
        """
        uri = self._uris.get(report_field.replace("_path", "", 1))
        return None if uri is None else {"path": uri, "scope": "repo"}

    def _engine_path(self, name: str, value: str) -> str:
        if not value.startswith(_URI_PREFIX):
            return value
        from .artifact_objects import fetch_to
        from .artifact_verify import ArtifactError, resolve_broker

        target = _target(name, value)
        filename = target.sha256 + _SUFFIXES[name.split(".", 1)[0]]
        try:
            if self._directory is None:
                self._directory = self._temporary = tempfile.mkdtemp(
                    prefix="klt-sta-artifact-inputs-"
                )
            path = os.path.join(self._directory, FETCH_SUBDIR, filename)
            if self._fetched.get(path) != value:
                if self._client is None:
                    self._client = resolve_broker(None)
                fetch_to(self._client, target, path)
                self._fetched[path] = value
        except ArtifactError as exc:
            raise _refusal(name, value, exc.code, exc) from exc
        except OSError as exc:
            raise PostRouteStaError(
                f"request.{name}: could not write the fetched copy of {value}: {exc}"
            ) from exc
        self._uris[name] = value
        return path
