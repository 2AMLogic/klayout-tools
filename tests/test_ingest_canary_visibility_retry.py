"""The live cases' transient-visibility retry (issues #9723, #9728).

GitHub's REST API answered the `gh api` visibility read with a 503 or a 504
in two CI runs of one day (#9713, #9723), failing `Tests (Python 3.x)` legs
whose only fault was the moment they asked. A `Tests (Python 3.12)` leg later
lost the GF180 ingest to an exit-1 read whose stderr was a JSON decoder's
complaint, not an HTTP status (#9728); its rerun passed. The live cases --
those of `test_ingest_canary_latest_pointer.py` and the GF180 layout ingest of
`test_ingest_canary.py` -- now request `transient_visibility_retry`, the
fixture `tests/conftest.py` shares, which wraps `repo_visibility` in
`retry_transient_visibility` (`ingest_canary_helpers.py`): up to three reads,
0.25 s and 0.5 s apart, for as long as the CLI reports one of those two
statuses, or exactly the recorded decoder diagnostic from an exit-1 read of
the repository being probed -- nothing that merely resembles it.
`scripts/ingest-canary.py` itself is unchanged -- its gate still fails closed
on a single refusal.

These tests script the CLI's answers, so they need no GitHub access. The two
5xx are what the failed `Tests (Python 3.10)` leg of run 48582061285 printed
(attempt 1 of PR #9720); the decoder diagnostic is what the failed `Tests
(Python 3.12)` leg of run 48582626676 printed (attempt 1).
"""

import inspect
import re
import subprocess
from pathlib import Path

import pytest

import test_ingest_canary
import test_ingest_canary_latest_pointer as pointer
from ingest_canary_helpers import ic, retry_transient_visibility

# The tests here request the shared fixture (`tests/conftest.py`) by mark.
_WITH_RETRY = pytest.mark.usefixtures("transient_visibility_retry")

# What `subprocess.run` returns for `gh api repos/<repo> --jq .visibility`:
# `(returncode, stdout, stderr)`. The missing login, the rejected token and
# the 404 were read off the CLI as well; the 500 has their shape.
_VISIBILITY_READ = ["gh", "api", "repos/2AMLogic/sky130-sar-adc", "--jq", ".visibility"]
_PUBLIC = (0, "public\n", "")
_PRIVATE = (0, "private\n", "")
_GH_SERVER_UNAVAILABLE = (
    1,
    "",
    "gh: No server is currently available to service your request. Sorry about "
    "that. Please try resubmitting your request and contact us if the problem "
    "persists. (HTTP 503)",
)
_GH_SERVER_TIMED_OUT = (
    1,
    "",
    "gh: We couldn't respond to your request in time. Sorry about that. Please "
    "try resubmitting your request and contact us if the problem persists. "
    "(HTTP 504)",
)
_GH_INTERNAL_SERVER_ERROR = (1, "", "gh: Internal Server Error (HTTP 500)")
_GH_BAD_CREDENTIALS = (1, "", "gh: Bad credentials (HTTP 401)")
_GH_NOT_LOGGED_IN = (
    4,
    "",
    "gh: To get started with GitHub CLI, please run:  gh auth login\n"
    "Alternatively, populate the GH_TOKEN environment variable with a GitHub "
    "API authentication token.",
)
_GH_NOT_FOUND = (1, "", "gh: Not Found (HTTP 404)")

# The decoder diagnostic the failed Python 3.12 leg printed: `gh api` exit 1
# with a JSON decoder's complaint where a failure usually ends in `(HTTP
# nnn)`.
_GH_DECODE_DIAGNOSTIC = "invalid character 'o' in literal null (expecting 'u')"
_GH_DECODE_FAILURE = (1, "", _GH_DECODE_DIAGNOSTIC)
# The recorded failure as `repo_visibility` words it for the harness's repo:
# exit code, repository and diagnostic -- the exact text the retry matches.
_GH_DECODE_FAILURE_ERROR = (
    "could not determine visibility of 2AMLogic/sky130-sar-adc via `gh api` "
    f"(exit 1): {_GH_DECODE_DIAGNOSTIC}"
)


def _script_gh(monkeypatch, *reads):
    """Answer the visibility read's `subprocess.run` with the next of
    `reads` -- one read more than scripted is a `StopIteration` -- and record
    the backoff instead of sleeping. Returns the `(commands run, delays
    slept)`."""
    answers = iter(reads)
    commands = []
    delays = []

    def run(cmd, **kwargs):
        commands.append(cmd)
        return subprocess.CompletedProcess(cmd, *next(answers))

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(ic, "_sleep", delays.append)
    return commands, delays


def _gate_only_ingest(tmp_path, monkeypatch):
    """`ic.ingest("2AMLogic/sky130-sar-adc")` with only its gate live: the
    clone hands back an empty repository, so a read the gate accepts ends in
    the pre-layout card. Returns the zero-argument call."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    monkeypatch.setattr(ic, "repo_description", lambda repo: None)
    monkeypatch.setattr(ic, "clone_repo", lambda repo, cache, ref: (repo_dir, ref))

    def ingest():
        return ic.ingest(
            "2AMLogic/sky130-sar-adc", blocks_dir=tmp_path / "blocks", ref="deadbeef"
        )

    return ingest


def _spy_on_clone(monkeypatch):
    """Turn the gate's clone into a no-op that only records its calls.
    Returns the record."""
    clones = []
    monkeypatch.setattr(ic, "clone_repo", lambda *args: clones.append(args))
    return clones


def _card(tmp_path) -> Path:
    """The card `ingest` writes for the SAR slug."""
    return tmp_path / "blocks" / "sky130-sar-adc" / "output" / "layout.json"


@_WITH_RETRY
def test_healthy_read_costs_one_call_and_no_delay(tmp_path, monkeypatch):
    """A read GitHub answers at once is one `gh api` call and no backoff, and
    the ingest goes past the gate to write its card as before."""
    commands, delays = _script_gh(monkeypatch, _PUBLIC)

    layout = _gate_only_ingest(tmp_path, monkeypatch)()

    assert commands == [_VISIBILITY_READ]
    assert delays == []
    assert layout["status"] == ic.IN_DESIGN_STATUS
    assert _card(tmp_path).is_file()


@pytest.mark.parametrize(
    ("refusals", "delays"),
    [
        ((_GH_SERVER_UNAVAILABLE,), [0.25]),
        ((_GH_SERVER_TIMED_OUT,), [0.25]),
        ((_GH_SERVER_TIMED_OUT, _GH_SERVER_UNAVAILABLE), [0.25, 0.5]),
        ((_GH_DECODE_FAILURE,), [0.25]),
        ((_GH_DECODE_FAILURE, _GH_SERVER_TIMED_OUT), [0.25, 0.5]),
    ],
    ids=["503", "504", "504-then-503", "decoder-failure", "decode-then-504"],
)
@_WITH_RETRY
def test_recovers_when_github_answers_again(tmp_path, monkeypatch, refusals, delays):
    """Each transient refusal costs one more read after the next delay, and
    the visibility GitHub then returns is the one the gate acts on."""
    commands, slept = _script_gh(monkeypatch, *refusals, _PUBLIC)

    layout = _gate_only_ingest(tmp_path, monkeypatch)()

    assert commands == [_VISIBILITY_READ] * (len(refusals) + 1)
    assert slept == delays
    assert layout["status"] == ic.IN_DESIGN_STATUS
    assert _card(tmp_path).is_file()


@pytest.mark.parametrize(
    ("refusals", "match"),
    [
        ((_GH_SERVER_UNAVAILABLE,) * 3, r"\(HTTP 503\)$"),
        ((_GH_SERVER_TIMED_OUT,) * 3, r"\(HTTP 504\)$"),
        (
            (_GH_SERVER_UNAVAILABLE, _GH_SERVER_UNAVAILABLE, _GH_SERVER_TIMED_OUT),
            r"\(HTTP 504\)$",
        ),
        ((_GH_DECODE_FAILURE,) * 3, re.escape(_GH_DECODE_FAILURE_ERROR)),
    ],
    ids=["503", "504", "503-503-504", "decoder-failure"],
)
@_WITH_RETRY
def test_gives_up_after_three_reads_with_the_last_error(
    tmp_path, monkeypatch, refusals, match
):
    """Three refusals end the ingest with the *last* read's `IngestError`,
    0.75 s of backoff after the first: an outage longer than the backoff
    still fails the leg, without reaching the clone or writing anything."""
    commands, delays = _script_gh(monkeypatch, *refusals)
    ingest = _gate_only_ingest(tmp_path, monkeypatch)
    clones = _spy_on_clone(monkeypatch)

    with pytest.raises(ic.IngestError, match=match):
        ingest()

    assert commands == [_VISIBILITY_READ] * 3
    assert delays == [0.25, 0.5]
    assert clones == []
    assert not (tmp_path / "blocks").exists()


@pytest.mark.parametrize(
    "refusal",
    [
        _GH_NOT_LOGGED_IN,
        _GH_BAD_CREDENTIALS,
        _GH_NOT_FOUND,
        _GH_INTERNAL_SERVER_ERROR,
        (0, "", ""),
        (1, "", "invalid character 'x' in literal null (expecting 'u')"),
        (1, "", "invalid character 'o' in literal true (expecting 'r')"),
        (1, "", "invalid character 'o' in literal null"),
        (1, "", f"gh: {_GH_DECODE_DIAGNOSTIC}"),
        (2, "", _GH_DECODE_DIAGNOSTIC),
    ],
    ids=[
        "not-logged-in",
        "bad-credentials",
        "not-found",
        "500",
        "empty-output",
        "decode-other-character",
        "decode-other-literal",
        "decode-truncated",
        "decode-prefixed",
        "decode-other-exit-code",
    ],
)
@_WITH_RETRY
def test_leaves_other_failures_alone(tmp_path, monkeypatch, refusal):
    """Only the two transient statuses and the recorded decoder failure are
    read again. No login, a rejected token, a 404, a 500, an empty answer, a
    decoder diagnostic that merely resembles the recorded one and the
    recorded text from another exit code fail on their first read with no
    backoff -- the gate's fail-closed behaviour, unchanged -- even though the
    next read would have answered."""
    commands, delays = _script_gh(monkeypatch, refusal, _PUBLIC)

    with pytest.raises(ic.IngestError):
        _gate_only_ingest(tmp_path, monkeypatch)()

    assert commands == [_VISIBILITY_READ]
    assert delays == []
    assert not (tmp_path / "blocks").exists()


@pytest.mark.parametrize(
    "refusal",
    [_GH_SERVER_UNAVAILABLE, _GH_DECODE_FAILURE],
    ids=["503", "decoder-failure"],
)
@_WITH_RETRY
def test_still_refuses_a_private_repo_after_a_transient_refusal(
    tmp_path, monkeypatch, refusal
):
    """A transient refusal followed by `private` is a refusal: the gate sees
    the visibility GitHub returned and fails closed exactly as without the
    retry, without reaching the clone or writing anything."""
    commands, delays = _script_gh(monkeypatch, refusal, _PRIVATE)
    ingest = _gate_only_ingest(tmp_path, monkeypatch)
    clones = _spy_on_clone(monkeypatch)

    with pytest.raises(ic.IngestError, match='not "public"'):
        ingest()

    assert commands == [_VISIBILITY_READ] * 2
    assert delays == [0.25]
    assert clones == []
    assert not (tmp_path / "blocks").exists()


@_WITH_RETRY
def test_leaves_a_later_failure_alone(tmp_path, monkeypatch):
    """A failure after the gate -- here the clone's -- is not the read's to
    retry: it leaves `ingest` as it always did, after a single read."""

    def clone_fails(repo, cache, ref):
        raise ic.IngestError(f"git clone failed for {repo}: network down")

    commands, delays = _script_gh(monkeypatch, _PUBLIC)
    ingest = _gate_only_ingest(tmp_path, monkeypatch)
    monkeypatch.setattr(ic, "clone_repo", clone_fails)

    with pytest.raises(ic.IngestError, match="git clone failed"):
        ingest()

    assert commands == [_VISIBILITY_READ]
    assert delays == []
    assert not (tmp_path / "blocks").exists()


def test_decoder_failure_naming_another_repository_is_not_retried(monkeypatch):
    """The recorded diagnostic counts only as the visibility error of the
    repository being read. Raised for another repository -- a message a
    match on the diagnostic alone would accept -- it propagates at once."""
    reads = []
    delays = []
    monkeypatch.setattr(ic, "_sleep", delays.append)

    def probe(repo):
        reads.append(repo)
        raise ic.IngestError(_GH_DECODE_FAILURE_ERROR)

    with pytest.raises(ic.IngestError, match=re.escape(_GH_DECODE_DIAGNOSTIC)):
        retry_transient_visibility(probe)("2AMLogic/gf180-bandgap")

    assert reads == ["2AMLogic/gf180-bandgap"]
    assert delays == []


@pytest.mark.parametrize(
    ("refusal", "match"),
    [
        (_GH_SERVER_UNAVAILABLE, r"\(HTTP 503\)$"),
        (_GH_DECODE_FAILURE, re.escape(_GH_DECODE_FAILURE_ERROR)),
    ],
    ids=["503", "decoder-failure"],
)
def test_gate_reads_visibility_once_without_the_retry(
    tmp_path, monkeypatch, refusal, match
):
    """The retry lives in the fixture, not in `scripts/ingest-canary.py`:
    without it a transient refusal -- the recorded decoder failure included
    -- is still the hard single-read failure the production gate fails closed
    on, even though a second read would answer."""
    commands, delays = _script_gh(monkeypatch, refusal, _PUBLIC)

    with pytest.raises(ic.IngestError, match=match):
        _gate_only_ingest(tmp_path, monkeypatch)()

    assert commands == [_VISIBILITY_READ]
    assert delays == []
    assert not (tmp_path / "blocks").exists()


@pytest.mark.parametrize(
    "live_case",
    [
        pointer.test_live_sky130_bandgap_gds_less_pointer_is_not_borrowed,
        pointer.test_live_sky130_sar_adc_refresh_keeps_the_sequencer,
        test_ingest_canary.test_full_ingest_real_public_canary_with_layout,
    ],
    ids=["bandgap-fresh-and-refresh", "sar-adc-refresh", "gf180-bandgap-layout"],
)
def test_live_cases_request_the_fixture(live_case):
    """Each live case -- the bandgap's, for both `fresh` and `refresh`; the
    SAR's; and the GF180 layout ingest whose Python 3.12 leg recorded the
    decoder failure -- requests the shared fixture as a parameter, so its
    visibility is read through the retry. A dropped request would pass for as
    long as GitHub answers, so it is pinned here."""
    assert "transient_visibility_retry" in inspect.signature(live_case).parameters
