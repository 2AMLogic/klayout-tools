"""Pinned acquisition of the ASAP7 RVT/TT Verilog models (issue #8772).

Every tree is fabricated under ``tmp_path`` -- no vendored PDK data and no
external network: the ``upstream`` fixture plays the pinned ``Verilog/`` directory
through a ``file://`` URL, and the pin table is swapped for the digests of the
fixture's bytes (the installed :data:`PINNED_MODELS` stays the real table).
Transient upstream failures are a localhost mirror answering scripted status
codes or a scripted ``fetch`` raising, and every backoff wait is recorded
rather than slept. The gate-level consumption of the root is covered by
``test_pdk_asap7_models_gate_level.py``.
"""

from __future__ import annotations

import errno
import hashlib
import http.client
import json
import multiprocessing
import shutil
import threading
import urllib.error
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from functools import partial
from http.server import (
    BaseHTTPRequestHandler,
    HTTPServer,
    SimpleHTTPRequestHandler,
)
from itertools import pairwise
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space
from klayout_tools import pdk_asap7_models as models
from klayout_tools.cli import main
from klayout_tools.liberty_merge import CACHE_ENV
from klayout_tools.pdk import find_pdk
from klayout_tools.pdk_asap7_models import PinnedModel, acquire_asap7_models
from klayout_tools.pdk_cell_models import resolve_cell_models_for_cell_library
from klayout_tools.pdk_descriptor import load_descriptor

LIBRARY = models.CELL_LIBRARY
ROOT_NAME = f"pdk-models/{LIBRARY}-tt-{models.CELLS_COMMIT[:12]}"
UNREACHABLE = "http://127.0.0.1:9/Verilog"
INVBUF = "asap7sc7p5t_INVBUF_RVT_TT_201020.v"
SEQ = "asap7sc7p5t_SEQ_RVT_TT_220101.v"
GROUP_DATES = {
    "AO": "201020",
    "INVBUF": "201020",
    "OA": "201020",
    "SEQ": "220101",
    "SIMPLE": "201020",
}

# The cells the gate-level bench instantiates: the real upstream names and
# pins, with the real libraries' zero-delay specify blocks.
AND2 = """`timescale 1ns/10ps
`celldefine
module AND2x2_ASAP7_75t_R (Y, A, B);
	output Y;
	input A, B;
	and (Y, A, B);
	specify
		(A => Y) = 0;
		(B => Y) = 0;
	endspecify
endmodule
`endcelldefine
"""
INV = """`timescale 1ns/10ps
`celldefine
module INVx2_ASAP7_75t_R (Y, A);
	output Y;
	input A;
	not (Y, A);
	specify
		(A => Y) = 0;
	endspecify
endmodule
`endcelldefine
"""


def _model_bytes(model: PinnedModel) -> bytes:
    group = model.name.removeprefix("asap7sc7p5t_").split("_")[0]
    if group == "INVBUF":
        return INV.encode()
    if group == "SIMPLE":
        return AND2.encode()
    return f"module {group.lower()}_fixture; endmodule\n".encode()


def isolate(monkeypatch, tmp_path):
    """Scrub the PDK search space and every cache-location variable."""
    isolate_pdk_search_space(monkeypatch, tmp_path)
    monkeypatch.delenv(CACHE_ENV, raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)


def make_upstream(tmp_path, monkeypatch):
    """A local ``Verilog/`` directory holding the five models, plus the pin
    table for its bytes installed as the module's :data:`PINNED_MODELS`."""
    folder = tmp_path / "upstream" / "Verilog"
    folder.mkdir(parents=True)
    pins = []
    for model in models.PINNED_MODELS:
        data = _model_bytes(model)
        (folder / model.name).write_bytes(data)
        pins.append(PinnedModel(model.name, hashlib.sha256(data).hexdigest()))
    monkeypatch.setattr(models, "PINNED_MODELS", tuple(pins))
    return folder.as_uri(), tuple(pins)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    isolate(monkeypatch, tmp_path)


@pytest.fixture(autouse=True)
def sleeps(monkeypatch):
    """Every backoff wait, in order: recorded, never slept."""
    recorded: list[float] = []
    monkeypatch.setattr(models, "sleep", recorded.append)
    return recorded


@pytest.fixture
def upstream(tmp_path, monkeypatch):
    return make_upstream(tmp_path, monkeypatch)


#: The pin table of the fixture's bytes, for expectations fixed at import time.
FIXTURE_PINS = tuple(
    PinnedModel(model.name, hashlib.sha256(_model_bytes(model)).hexdigest())
    for model in models.PINNED_MODELS
)
OTHER_BYTES = b"module other; endmodule\n"


class _MirrorHandler(BaseHTTPRequestHandler):
    """One request: logged, then answered with the next scripted status for
    that file or, once its script is used up, with the file's bytes."""

    def do_GET(self):
        mirror: _Mirror = self.server
        name = self.path.rsplit("/", 1)[-1]
        mirror.requests.append(name)
        script = mirror.script.get(name)
        code = script.pop(0) if script else 200
        path = mirror.folder / name
        body = path.read_bytes() if code == 200 and path.is_file() else b"mirror\n"
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class _Mirror(HTTPServer):
    """A localhost mirror of a ``Verilog/`` directory that logs every request
    and answers each scripted file with its status codes, in order."""

    def __init__(self, folder: Path, script: dict[str, list[int]] | None = None):
        # Set first: HTTPServer's own __init__ binds and listens at once.
        self.folder = folder
        self.script = {name: list(codes) for name, codes in (script or {}).items()}
        self.requests: list[str] = []
        super().__init__(("127.0.0.1", 0), _MirrorHandler)


@contextmanager
def mirror_of(folder: Path, script: dict[str, list[int]] | None = None):
    """Serve ``folder`` over HTTP on localhost; yields the running mirror."""
    server = _Mirror(folder, script)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def _mirror_url(mirror: _Mirror) -> str:
    return f"http://127.0.0.1:{mirror.server_port}"


class _Scripted:
    """A ``fetch`` of ``folder``'s files that answers the requests for
    ``model`` with ``answers`` in order -- bytes to return or an exception to
    raise -- before serving it; every request is logged."""

    def __init__(self, folder: Path, model: str, answers: list) -> None:
        self.folder, self.model, self.answers = folder, model, list(answers)
        self.requests: list[str] = []

    def __call__(self, url: str, timeout: float) -> bytes:
        name = url.rsplit("/", 1)[-1]
        self.requests.append(name)
        answer = self.answers.pop(0) if name == self.model and self.answers else None
        if isinstance(answer, BaseException):
            raise answer
        return (self.folder / name).read_bytes() if answer is None else answer


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://mirror/x.v", code, "scripted", None, None)


def _run(cache, *options):
    return main(["pdk", "asap7-models", "--cache-dir", str(cache), *options])


def _run_json(capsys, cache, *options):
    code = _run(cache, "--format", "json", *options)
    captured = capsys.readouterr()
    return code, json.loads(captured.err if code else captured.out), captured


def _verilog(root: str) -> Path:
    return Path(root) / "libs" / LIBRARY / "verilog"


# --- the pin table -----------------------------------------------------------


def test_pinned_table_names_the_assembler_groups_in_its_order():
    assert [model.name for model in models.PINNED_MODELS] == [
        f"asap7sc7p5t_{group}_RVT_TT_{date}.v" for group, date in GROUP_DATES.items()
    ]
    assert list(GROUP_DATES) == ["AO", "INVBUF", "OA", "SEQ", "SIMPLE"]
    assert LIBRARY == "asap7sc7p5t_rvt" and models.VARIANT == "asap7"
    assert models.CELLS_COMMIT == models.DEFAULT_URL_BASE.split("/")[-2]
    assert models.DEFAULT_URL_BASE.endswith(f"/{models.CELLS_COMMIT}/Verilog")
    for model in models.PINNED_MODELS:
        assert len(model.sha256) == 64 and model.sha256 == model.sha256.lower()
        int(model.sha256, 16)
        assert models.model_relpath(model) == f"libs/{LIBRARY}/verilog/{model.name}"


def test_root_is_named_for_the_library_corner_and_cells_revision(tmp_path):
    assert models.model_root(tmp_path / "cache") == tmp_path / "cache" / ROOT_NAME
    assert models.model_root("relative") == Path.cwd() / "relative" / ROOT_NAME


@pytest.mark.parametrize(
    "env, expected",
    [
        ({"KLT_CACHE_DIR": "{home}/klt-cache"}, "{home}/klt-cache"),
        ({"XDG_CACHE_HOME": "{home}/xdg"}, "{home}/xdg/klt"),
        ({}, "{home}/.cache/klt"),
    ],
)
def test_default_cache_location_follows_the_klt_cache_convention(
    tmp_path, monkeypatch, capsys, upstream, env, expected
):
    url, _ = upstream
    home = tmp_path / "home"
    for name, value in env.items():
        monkeypatch.setenv(name, value.format(home=home))
    assert main(["pdk", "asap7-models", "--from", url, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["root"] == str(Path(expected.format(home=home)) / ROOT_NAME)


# --- acquisition and cache reuse ---------------------------------------------


def test_empty_cache_acquires_every_model_from_the_upstream(tmp_path, capsys, upstream):
    url, pins = upstream
    code, report, _ = _run_json(capsys, tmp_path / "cache", "--from", url)
    assert code == 0
    root = models.model_root(tmp_path / "cache")
    assert report == {
        "schema_version": 1,
        "root": str(root),
        "variant": "asap7",
        "cell_library": LIBRARY,
        "revision": models.CELLS_COMMIT,
        "asap7_commit": models.ASAP7_COMMIT,
        "cached": 0,
        "fetched": 5,
        "models": [
            {"path": models.model_relpath(m), "sha256": m.sha256, "status": "fetched"}
            for m in pins
        ],
        "pdk": {"variant": "asap7", "root": str(root), "cell_library": LIBRARY},
    }
    for model in pins:
        assert (_verilog(report["root"]) / model.name).read_bytes() == _model_bytes(
            model
        )
    descriptor = load_descriptor(report["root"])
    assert descriptor["variant"] == "asap7"
    assert descriptor["views"][LIBRARY]["verilog"] == [
        str(root / models.model_relpath(m)) for m in pins
    ]
    sidecar = json.loads((root / "klt-pdk-sources.json").read_text())
    assert sidecar == {
        "schema_version": 1,
        "commits": {".": models.ASAP7_COMMIT, "asap7sc7p5t_28": models.CELLS_COMMIT},
        "inputs": {f"asap7sc7p5t_28/Verilog/{m.name}": m.sha256 for m in pins},
        "outputs": {
            "klt-pdk.json": hashlib.sha256(
                (root / "klt-pdk.json").read_bytes()
            ).hexdigest(),
            **{models.model_relpath(m): m.sha256 for m in pins},
        },
        "normalizations": {},
        "acquisition": {"repository": "The-OpenROAD-Project/asap7sc7p5t_28"},
    }
    assert sorted(p.name for p in root.iterdir()) == [
        "klt-pdk-sources.json",
        "klt-pdk.json",
        "libs",
    ]
    info = find_pdk(variant="asap7", root=report["root"])
    assert info["layout"] == "descriptor" and info["root"] == str(root)
    assert resolve_cell_models_for_cell_library(
        LIBRARY, ValueError, variant="asap7", root=report["root"]
    )[0] == [str(root / models.model_relpath(m)) for m in pins]


def test_concurrent_cold_starts_share_one_download(tmp_path, upstream):
    url, pins = upstream
    cache = tmp_path / "cache"
    root = models.model_root(cache)
    ctx = multiprocessing.get_context("spawn")
    workers = 4
    start = ctx.Barrier(workers)
    with ProcessPoolExecutor(
        workers, mp_context=ctx, initializer=start.wait, initargs=(30,)
    ) as pool:
        futures = [
            pool.submit(acquire_asap7_models, cache_dir=cache, url_base=url, pins=pins)
            for _ in range(workers)
        ]
        reports = [future.result(timeout=45) for future in futures]
    assert {report["root"] for report in reports} == {str(root)}
    assert sorted(report["fetched"] for report in reports) == [0, 0, 0, 5]
    assert models.verify_root(root, pins) == []


@pytest.mark.parametrize("suffix", ["", "/"])
def test_http_mirror_at_server_root(tmp_path, capsys, upstream, suffix):
    url, pins = upstream
    handler = partial(SimpleHTTPRequestHandler, directory=url.removeprefix("file://"))
    with HTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}{suffix}"
            code, report, _ = _run_json(capsys, tmp_path / "cache", "--from", base)
        finally:
            server.shutdown()
            thread.join()
    assert code == 0 and report["fetched"] == len(pins)
    assert models.verify_root(Path(report["root"]), pins) == []


def test_populated_cache_returns_the_same_root_without_the_upstream(
    tmp_path, capsys, upstream, monkeypatch
):
    url, pins = upstream
    cache = tmp_path / "cache"
    _, first, _ = _run_json(capsys, cache, "--from", url)

    def _never(*_args, **_kwargs):
        raise AssertionError("the upstream was contacted although the cache verifies")

    monkeypatch.setattr(models, "_fetch_url", _never)
    shutil.rmtree(Path(url.removeprefix("file://")))
    code, again, _ = _run_json(capsys, cache, "--from", url)
    assert code == 0
    assert again["root"] == first["root"] == str(models.model_root(cache))
    assert (again["cached"], again["fetched"]) == (5, 0)
    assert (
        [(m["path"], m["sha256"]) for m in again["models"]]
        == [(m["path"], m["sha256"]) for m in first["models"]]
        == [(models.model_relpath(p), p.sha256) for p in pins]
    )
    assert [m["status"] for m in again["models"]] == ["cached"] * 5
    root = models.model_root(cache)
    assert not list(root.parent.glob(f".{root.name}.stage-*"))


def test_text_output_prints_the_root_then_each_model(tmp_path, capsys, upstream):
    url, pins = upstream
    assert _run(tmp_path / "cache", "--from", url) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        f"root: {models.model_root(tmp_path / 'cache')}",
        "variant: asap7",
        f"cell_library: {LIBRARY}",
        f"revision: {models.CELLS_COMMIT}",
        "models: 5 (5 fetched, 0 cached)",
        *(f"  {models.model_relpath(m)}  {m.sha256}  [fetched]" for m in pins),
    ]


@pytest.mark.parametrize("damage", ["changed", "missing"])
def test_damaged_cached_model_is_restored_and_verified(
    tmp_path, capsys, upstream, damage
):
    url, pins = upstream
    cache = tmp_path / "cache"
    _, first, _ = _run_json(capsys, cache, "--from", url)
    invbuf = _verilog(first["root"]) / INVBUF
    if damage == "changed":
        # The revision and every recorded hash stay intact; only the bytes move.
        invbuf.write_bytes(b"module tampered; endmodule\n")
    else:
        invbuf.unlink()
    sidecar = (Path(first["root"]) / "klt-pdk-sources.json").read_bytes()
    assert models.verify_root(Path(first["root"]), pins) == [
        models.model_relpath(pins[1])
    ]
    code, repaired, _ = _run_json(capsys, cache, "--from", url)
    assert code == 0 and repaired["root"] == first["root"]
    assert (repaired["cached"], repaired["fetched"]) == (4, 1)
    assert [m["status"] for m in repaired["models"]] == [
        "cached",
        "fetched",
        "cached",
        "cached",
        "cached",
    ]
    assert invbuf.read_bytes() == _model_bytes(pins[1])
    assert models.verify_root(Path(repaired["root"]), pins) == []
    assert (Path(repaired["root"]) / "klt-pdk-sources.json").read_bytes() == sidecar


@pytest.mark.parametrize("filename", ["klt-pdk.json", "klt-pdk-sources.json"])
@pytest.mark.parametrize("damage", ["changed", "missing"])
def test_metadata_is_restored_from_the_intact_models(
    tmp_path, capsys, upstream, monkeypatch, filename, damage
):
    url, pins = upstream
    cache = tmp_path / "cache"
    _, first, _ = _run_json(capsys, cache, "--from", url)
    metadata = Path(first["root"]) / filename
    expected = metadata.read_bytes()
    if damage == "missing":
        metadata.unlink()
    else:
        metadata.write_text("{}")
    monkeypatch.setattr(
        models, "_fetch_url", lambda *_: pytest.fail("no model needs fetching")
    )
    code, repaired, _ = _run_json(capsys, cache, "--from", url)
    assert code == 0 and (repaired["cached"], repaired["fetched"]) == (5, 0)
    assert metadata.read_bytes() == expected
    assert load_descriptor(repaired["root"])["views"][LIBRARY]["verilog"] == [
        str(Path(repaired["root"]) / models.model_relpath(m)) for m in pins
    ]


# --- a transient upstream failure is retried within the invocation ------------


def test_retry_policy_is_finite_doubling_and_bounded():
    assert models.FETCH_ATTEMPTS == 5
    assert models.FETCH_RETRY_DELAYS == (1.0, 2.0, 4.0, 8.0)
    assert len(models.FETCH_RETRY_DELAYS) == models.FETCH_ATTEMPTS - 1
    assert models.FETCH_RETRY_DELAYS[-1] == models.FETCH_BACKOFF_MAX_S
    assert all(
        later == 2 * earlier for earlier, later in pairwise(models.FETCH_RETRY_DELAYS)
    )


def test_one_transient_http_error_is_retried_within_the_invocation(
    tmp_path, capsys, upstream, sleeps
):
    url, pins = upstream
    order = [model.name for model in pins]
    folder = Path(url.removeprefix("file://"))
    with mirror_of(folder, {INVBUF: [503]}) as mirror:
        code, report, _ = _run_json(
            capsys, tmp_path / "cache", "--from", _mirror_url(mirror)
        )
    assert code == 0 and (report["cached"], report["fetched"]) == (0, 5)
    # Only the failing model is requested again; every other one once.
    assert mirror.requests == [*order[:2], INVBUF, *order[2:]]
    assert sleeps == [1.0]
    assert models.verify_root(Path(report["root"]), pins) == []


@pytest.mark.parametrize("code", [429, 500, 503, 599])
def test_transient_http_status_is_retried(tmp_path, upstream, sleeps, code):
    url, pins = upstream
    scripted = _Scripted(Path(url.removeprefix("file://")), INVBUF, [_http_error(code)])
    report = acquire_asap7_models(
        cache_dir=tmp_path / "cache", url_base=url, pins=pins, fetch=scripted
    )
    assert (report["cached"], report["fetched"]) == (0, 5)
    assert scripted.requests.count(INVBUF) == 2 and sleeps == [1.0]
    assert models.verify_root(Path(report["root"]), pins) == []


TRANSIENT_TRANSPORT = [
    pytest.param(
        ConnectionResetError(errno.ECONNRESET, "Connection reset by peer"), "ECONNRESET"
    ),
    pytest.param(
        ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"), "ECONNREFUSED"
    ),
    pytest.param(TimeoutError(errno.ETIMEDOUT, "Connection timed out"), "ETIMEDOUT"),
    pytest.param(TimeoutError("The read operation timed out"), "TimeoutError"),
    pytest.param(
        http.client.RemoteDisconnected("Remote end closed connection without response"),
        "RemoteDisconnected",
    ),
    pytest.param(http.client.IncompleteRead(b"module partial;", 64), "IncompleteRead"),
]


@pytest.mark.parametrize("wrapped", [False, True], ids=["direct", "URLError.reason"])
@pytest.mark.parametrize(
    "failure, reason",
    TRANSIENT_TRANSPORT,
    ids=[case.values[1] for case in TRANSIENT_TRANSPORT],
)
def test_transient_transport_failure_is_retried(
    tmp_path, upstream, sleeps, failure, reason, wrapped
):
    url, pins = upstream
    answer = urllib.error.URLError(failure) if wrapped else failure
    scripted = _Scripted(Path(url.removeprefix("file://")), INVBUF, [answer])
    report = acquire_asap7_models(
        cache_dir=tmp_path / "cache", url_base=url, pins=pins, fetch=scripted
    )
    assert (report["cached"], report["fetched"]) == (0, 5)
    assert scripted.requests.count(INVBUF) == 2 and sleeps == [1.0]
    assert models.verify_root(Path(report["root"]), pins) == []


def test_exhausted_retries_report_the_final_attempt_and_publish_nothing(
    tmp_path, capsys, upstream, sleeps
):
    url, _ = upstream
    folder = Path(url.removeprefix("file://"))
    # Every attempt fails, the last one differently: that is the one named.
    codes = [500] * (models.FETCH_ATTEMPTS - 1) + [599]
    with mirror_of(folder, {INVBUF: codes}) as mirror:
        code, error, captured = _run_json(
            capsys, tmp_path / "cache", "--from", _mirror_url(mirror)
        )
    assert code == 1 and captured.out == ""
    assert error["error"] == {
        "command": "pdk asap7-models",
        "message": f"cannot fetch {INVBUF}: HTTP 599",
        "code": "asap7_model_fetch_failed",
        "file": INVBUF,
        "reason": "HTTP 599",
    }
    assert mirror.requests.count(INVBUF) == models.FETCH_ATTEMPTS
    assert sleeps == [1.0, 2.0, 4.0, 8.0]
    # No published root and no leftover stage: the writer's lock alone.
    root = models.model_root(tmp_path / "cache")
    assert set(root.parent.iterdir()) == {root.with_name(f".{root.name}.lock")}


PERMANENT_FAILURES = [
    pytest.param(
        lambda: _http_error(404),
        "asap7_model_fetch_failed",
        {"file": INVBUF, "reason": "HTTP 404"},
        id="HTTP 404",
    ),
    pytest.param(
        lambda: _http_error(403),
        "asap7_model_fetch_failed",
        {"file": INVBUF, "reason": "HTTP 403"},
        id="HTTP 403",
    ),
    pytest.param(
        lambda: urllib.error.URLError(FileNotFoundError(errno.ENOENT, "gone", "x.v")),
        "asap7_model_fetch_failed",
        {"file": INVBUF, "reason": "ENOENT"},
        id="missing file",
    ),
    pytest.param(
        lambda: http.client.BadStatusLine("not an HTTP status line"),
        "asap7_model_fetch_failed",
        {"file": INVBUF, "reason": "BadStatusLine"},
        id="malformed response",
    ),
    pytest.param(
        lambda: b"\0" * (models.MAX_MODEL_BYTES + 1),
        "asap7_model_fetch_failed",
        {"file": INVBUF, "reason": "too_large"},
        id="oversized",
    ),
    pytest.param(
        lambda: OTHER_BYTES,
        "asap7_model_digest_mismatch",
        {
            "file": INVBUF,
            "expected": FIXTURE_PINS[1].sha256,
            "actual": hashlib.sha256(OTHER_BYTES).hexdigest(),
        },
        id="digest mismatch",
    ),
]


@pytest.mark.parametrize("answer, code, details", PERMANENT_FAILURES)
def test_permanent_failure_ends_at_the_first_attempt_without_backoff(
    tmp_path, upstream, sleeps, answer, code, details
):
    url, pins = upstream
    assert pins == FIXTURE_PINS
    # A second answer would be served to any retry and make it fail otherwise.
    scripted = _Scripted(
        Path(url.removeprefix("file://")), INVBUF, [answer(), OTHER_BYTES]
    )
    with pytest.raises(models.Asap7ModelsError) as exc_info:
        acquire_asap7_models(
            cache_dir=tmp_path / "cache", url_base=url, pins=pins, fetch=scripted
        )
    assert exc_info.value.code == code and exc_info.value.details == details
    assert scripted.requests.count(INVBUF) == 1 and sleeps == []
    root = models.model_root(tmp_path / "cache")
    assert set(root.parent.iterdir()) == {root.with_name(f".{root.name}.lock")}


def test_repair_retries_only_the_damaged_model(tmp_path, capsys, upstream, sleeps):
    url, pins = upstream
    cache = tmp_path / "cache"
    _, first, _ = _run_json(capsys, cache, "--from", url)
    (_verilog(first["root"]) / INVBUF).unlink()
    folder = Path(url.removeprefix("file://"))
    with mirror_of(folder, {INVBUF: [503]}) as mirror:
        code, repaired, _ = _run_json(capsys, cache, "--from", _mirror_url(mirror))
    assert code == 0 and repaired["root"] == first["root"]
    assert (repaired["cached"], repaired["fetched"]) == (4, 1)
    assert mirror.requests == [INVBUF, INVBUF] and sleeps == [1.0]
    assert models.verify_root(Path(repaired["root"]), pins) == []


# --- failures name the file and publish nothing ------------------------------


def test_cache_path_is_a_regular_file(tmp_path, capsys, upstream):
    cache = tmp_path / "cache"
    cache.write_text("keep this file")
    url, _ = upstream
    code, error, captured = _run_json(capsys, cache, "--from", url)
    assert code == 1 and captured.out == ""
    assert error["error"]["code"] == "asap7_models_cache_error"
    assert error["error"]["reason"] == "ENOTDIR"
    assert "file" not in error["error"]
    assert str(cache) not in captured.err
    assert cache.read_text() == "keep this file"


def test_repair_that_cannot_succeed_names_the_file_and_returns_no_root(
    tmp_path, capsys, upstream, sleeps
):
    url, _ = upstream
    cache = tmp_path / "cache"
    _, first, _ = _run_json(capsys, cache, "--from", url)
    tampered = b"module tampered; endmodule\n"
    invbuf = _verilog(first["root"]) / INVBUF
    invbuf.write_bytes(tampered)
    code, error, captured = _run_json(capsys, cache, "--from", UNREACHABLE)
    assert code == 1 and captured.out == ""
    # The refused connection is transient: retried to the limit, still no root.
    assert sleeps == [1.0, 2.0, 4.0, 8.0]
    assert error["error"] == {
        "command": "pdk asap7-models",
        "message": f"cannot fetch {INVBUF}: ECONNREFUSED",
        "code": "asap7_model_fetch_failed",
        "file": INVBUF,
        "reason": "ECONNREFUSED",
    }
    # The damaged root is left as found, never returned, never half-rewritten.
    assert invbuf.read_bytes() == tampered
    root = models.model_root(cache)
    assert not list(root.parent.glob(f".{root.name}.replaced-*"))


def test_upstream_serving_other_bytes_is_rejected_without_publishing(
    tmp_path, capsys, upstream
):
    url, pins = upstream
    # A mirror whose INVBUF differs from the pin while the other four match.
    mirror = tmp_path / "mirror"
    shutil.copytree(url.removeprefix("file://"), mirror)
    other = b"module other; endmodule\n"
    (mirror / INVBUF).write_bytes(other)
    cache = tmp_path / "cache"
    code, error, captured = _run_json(capsys, cache, "--from", mirror.as_uri())
    assert code == 1 and captured.out == ""
    assert error["error"] == {
        "command": "pdk asap7-models",
        "message": (
            f"{INVBUF}: fetched bytes do not match the pinned SHA-256 "
            f"(expected {pins[1].sha256}, got {hashlib.sha256(other).hexdigest()})"
        ),
        "code": "asap7_model_digest_mismatch",
        "file": INVBUF,
        "expected": pins[1].sha256,
        "actual": hashlib.sha256(other).hexdigest(),
    }
    # Not even the models that matched before the failing one are published.
    root = models.model_root(cache)
    assert set(root.parent.iterdir()) == {root.with_name(f".{root.name}.lock")}


def test_bad_initial_download_publishes_no_partial_root(tmp_path, capsys, upstream):
    url, _ = upstream
    (Path(url.removeprefix("file://")) / SEQ).unlink()
    cache = tmp_path / "cache"
    code, error, captured = _run_json(capsys, cache, "--from", url)
    assert code == 1 and captured.out == ""
    assert error["error"] == {
        "command": "pdk asap7-models",
        "message": f"cannot fetch {SEQ}: ENOENT",
        "code": "asap7_model_fetch_failed",
        "file": SEQ,
        "reason": "ENOENT",
    }
    root = models.model_root(cache)
    assert set(root.parent.iterdir()) == {root.with_name(f".{root.name}.lock")}


@pytest.mark.parametrize(
    "source",
    [
        "ftp://example.invalid",
        "http://[::1",
        "http:///Verilog",
        "https://:443",
        "https://mirror:bad",
        "file://",
    ],
)
def test_bad_source_is_a_usage_error(tmp_path, capsys, source):
    cache = tmp_path / "cache"
    code, error, captured = _run_json(capsys, cache, "--from", source)
    assert code == 2 and captured.out == ""
    assert error["error"]["code"] == "asap7_models_bad_source"
    assert not cache.exists()


def test_fetch_failure_names_the_file_without_the_host_path(tmp_path, monkeypatch):
    def _fail(url: str, timeout: float) -> bytes:
        raise urllib.error.URLError(FileNotFoundError(2, "gone", url))

    monkeypatch.setattr(models, "_fetch_url", _fail)
    with pytest.raises(models.Asap7ModelsError) as exc_info:
        acquire_asap7_models(cache_dir=tmp_path / "cache")
    assert exc_info.value.code == "asap7_model_fetch_failed"
    assert exc_info.value.details == {
        "file": models.PINNED_MODELS[0].name,
        "reason": "ENOENT",
    }
    assert str(tmp_path) not in str(exc_info.value)
    assert models.DEFAULT_URL_BASE not in str(exc_info.value)


def test_oversized_download_is_refused(tmp_path, monkeypatch):
    oversized = b"\0" * (models.MAX_MODEL_BYTES + 1)
    monkeypatch.setattr(models, "_fetch_url", lambda url, timeout: oversized)
    with pytest.raises(models.Asap7ModelsError) as exc_info:
        acquire_asap7_models(cache_dir=tmp_path / "cache")
    assert exc_info.value.code == "asap7_model_fetch_failed"
    assert exc_info.value.details == {
        "file": models.PINNED_MODELS[0].name,
        "reason": "too_large",
    }
    assert not models.model_root(tmp_path / "cache").exists()
