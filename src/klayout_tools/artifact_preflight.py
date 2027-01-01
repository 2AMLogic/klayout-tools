"""``klt artifact preflight``: ask the broker, before a long run, whether it
will take a put for the repo ``put`` would store under (issue #12545).

``put`` learns that the broker refuses its repo only once it has a file to
hash, which for a harness is after the run that produced the file: an hour of
simulation, then ``403 repo_unknown`` on the first of 500 objects. The repo
may not even be the one the harness meant, since with no ``--repo`` and no
``$KLT_ARTIFACT_REPO`` it is read off the git ``origin`` remote, and a local
path there resolves to whatever its last two segments spell.

:func:`preflight_put` asks the question ``put`` asks, with nothing to store.
It resolves the repo through :func:`.artifact_objects.locate_repo`, the
resolution ``put`` uses, and sends the broker ``put``'s own request,
``POST /v1/put``, for :data:`PROBE`: a fixed document that is hashed here and
never sent anywhere. A ``stat`` or ``get`` would not do, because a broker can
admit a caller to read a repo it may not write. The answer is then held to
everything ``put`` holds it to before it sends a byte (the key names the
digest and reads back as a manifest ``uri``; an object not yet stored comes
with a presigned PUT the upload could use, bound to no other checksum), and
dropped. No connection to the store is opened, so no object is created; no
manifest is read or written.

The invariants of :mod:`.artifact_objects` hold here. The presigned URL the
broker may answer with is a bearer credential: it is parsed for shape and
discarded, and never reaches the report, an error or a log.

The verdict is the broker's answer *now*. It does not reserve anything: a
grant withdrawn, a broker that becomes unreachable or a store that rejects
the upload can still fail the ``put`` that follows the run.
"""

from __future__ import annotations

import hashlib
from typing import Any

from .artifact_objects import ENV_REPO, locate_repo, uri_for_key
from .artifact_put import _check_checksum_header
from .artifact_verify import (
    CLIENT_KINDS,
    ArtifactError,
    BrokerClient,
    Presigned,
    _check_key,
    _split_http_url,
)

#: The document whose put is asked about. Only its digest and size go to the
#: broker; the bytes themselves are never uploaded.
PROBE = b"klt artifact preflight\n"
PROBE_SHA256 = hashlib.sha256(PROBE).hexdigest()
PROBE_SIZE = len(PROBE)

#: How each :func:`.artifact_objects.locate_repo` source reads in text.
REPO_SOURCES = {
    "flag": "--repo",
    "env": f"${ENV_REPO}",
    "origin": "the git origin remote",
}


def _check_sendable(answer: Presigned) -> None:
    """Refuse a put answer the upload could not act on: the checks
    :func:`.artifact_put.upload` and the transfer under it make before a byte
    is sent, with the same codes."""
    _check_checksum_header(answer.headers, PROBE_SHA256)
    if answer.url is None or (answer.method or "PUT").upper() != "PUT":
        raise ArtifactError(
            "the artifact broker's put answer carries no presigned PUT",
            "broker_bad_response",
        )
    _split_http_url(answer.url, "the presigned URL")


def preflight_put(
    client: BrokerClient, repo: str | None, cwd: str | None = None
) -> dict[str, Any]:
    """Whether the broker takes an evidence put, from this caller, for the
    repo ``put`` would use: ``{"status": "accepted", "repo", "repo_source",
    "kind"}``, or an :class:`ArtifactError`.

    ``repo`` is the explicit ``--repo`` (or ``None``); ``repo_source`` says
    which of ``flag``, ``env`` and ``origin`` named the repo that was asked
    about. Once the repo is known, every failure names it too -- in the
    message, and as ``repo`` and ``repo_source`` beside the error's own
    details -- so a refusal says which repo was refused. Nothing is uploaded
    and nothing is written."""
    resolved, source = locate_repo(repo, cwd)
    kind = CLIENT_KINDS[0]
    try:
        answer = client.presign("put", kind, resolved, PROBE_SHA256, PROBE_SIZE)
        _check_key(answer.key, PROBE_SHA256)
        uri_for_key(answer.key)
        if not answer.exists:
            _check_sendable(answer)
    except ArtifactError as exc:
        raise ArtifactError(
            f"{resolved} (repo from {REPO_SOURCES[source]}): {exc}",
            exc.code,
            {**exc.details, "repo": resolved, "repo_source": source},
        ) from exc
    return {
        "status": "accepted",
        "repo": resolved,
        "repo_source": source,
        "kind": kind,
    }
