"""Worker-environment capture on deck-list batch jobs (issue #5328), and
the required PDK revision match graded from it (issue #9399)."""

import hashlib
import json
import os
from unittest.mock import ANY

import pytest

from helpers.pdk_install_fixtures import scrub_pdk_search_space
from klayout_tools import sim, sim_batch_pdk, sim_decks_batch
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks as sd
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    install_fake_batch,
    run_local,
)

#: A worker capture of the image's PDK, in the shape of a job whose decks
#: never read it (issue #7981): nothing was staged under
#: ``options.stage_model_inputs``, so ``models_staged`` is false.
_IMAGE_CAPTURE = {
    "schema": 1,
    "simulator": {
        "requested_binary": "ngspice",
        "binary_source": "PATH",
        "selected_path": "/opt/ngspice/bin/ngspice",
        "version_banner": "ngspice-47",
        "version_probe": "ok",
    },
    "pdk": {
        "variant": "sky130A",
        "root": "/opt/pdk",
        "stamp_scheme": "sources-sha256",
        "stamp_sha256": "c" * 64,
        "stamp_text": "open_pdks c6d73a35f524070e85faff4a6a9eef49553ebc2b",
        "models_staged": False,
    },
    "cpu_model": "Fake CPU",
    "omp_num_threads": "1",
    "image_manifest": {"pdk_snapshot": "sky130A-2026.08.03"},
    "diagnostics": [],
}

#: A deck whose only file reference is the image's own PDK library: the
#: executing host resolves it, nothing is staged.
_IMAGE_DECK = (
    "* image deck\n.include $PDK_ROOT/sky130A/libs.tech/ngspice/sky130.lib.spice\n"
)


class TestDeckWorkerCapture:
    def test_job_command_runs_the_worker_capture(self):
        request = {"models": {"pdk": "sky130A"}, "options": {}}
        cmd = sim_decks_batch._deck_batch_command("enforce", request, ["m.lib"])
        assert "worker_environment.json" in cmd
        assert "sky130A" in cmd

    def test_report_carries_worker_environment_absent_when_not_captured(
        self, tmp_path, monkeypatch
    ):
        fleet = install_fake_batch(
            monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"})
        )
        report = run_local(tmp_path, batch_deck_request(tmp_path), outdir="out")
        assert fleet.spec is not None
        assert "worker_environment.json" in fleet.spec.cmd
        remote = report["environment"]["remote"]
        assert remote["worker_environment"]["capture"] == "absent"


class _CapturingFleet(_FakeFleet):
    """The fake fleet, plus a worker capture written beside the collected
    report, where the job command's preflight leaves it."""

    def __init__(self, status, capture):
        super().__init__(status)
        self.capture = capture

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        with open(
            os.path.join(local_dir, sb.BATCH_WORKER_ENVIRONMENT_FILENAME),
            "w",
            encoding="utf-8",
        ) as handle:
            json.dump(self.capture, handle)


def _pinned_deck_request(tmp_path, body, **unit):
    """A one-unit batch request whose deck reads ``model.lib`` beside it and
    declares that library as an input."""
    (tmp_path / "pinned.spice").write_text(body, encoding="utf-8")
    (tmp_path / "model.lib").write_text(
        ".lib tt\n* pinned tt models\n.endl tt\n", encoding="utf-8"
    )
    return batch_deck_request(
        tmp_path,
        decks=[
            {"id": "pinned", "deck": "pinned.spice", "inputs": ["model.lib"], **unit}
        ],
    )


def _worker_pdk(report):
    return report["environment"]["remote"]["worker_environment"]["pdk"]


def _run_captured(tmp_path, monkeypatch, request, status=None):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    fleet = _CapturingFleet(
        status or {"state": "done", "exit_code": "0"}, _IMAGE_CAPTURE
    )
    install_fake_batch(monkeypatch, fleet)
    return run_local(tmp_path, request, outdir="out")


class TestDeckStampScope:
    """Issue #7981: a deck whose directives read one of its declared inputs
    executes client-supplied bytes, so the worker image's PDK stamp is not
    evidence about the model files that ran."""

    @pytest.mark.parametrize("directive", [".include model.lib", ".lib model.lib tt"])
    def test_declared_input_read_by_a_relative_directive_reports_image(
        self, tmp_path, monkeypatch, directive
    ):
        request = _pinned_deck_request(tmp_path, f"* pinned deck\n{directive}\n")
        _, worker_request = sd.stage_deck_job(request, request_dir=str(tmp_path))
        unit = worker_request["decks"][0]
        assert [ref["name"] for ref in unit["inputs"]] == ["model.lib"]
        assert [ref["name"] for ref in unit["includes"]] == ["model.lib"]
        assert unit["host_resolved"] == []

        report = _run_captured(tmp_path, monkeypatch, request)

        assert report["status"] == "pass"
        # The stamp still identifies the image; only its claim changes.
        assert _worker_pdk(report) == {
            **_IMAGE_CAPTURE["pdk"],
            "stamp_scope": "image",
            "install": None,
            "store_layout": None,
        }

    def test_one_qualifying_unit_anywhere_in_the_job_suffices(
        self, tmp_path, monkeypatch
    ):
        (tmp_path / "image.spice").write_text(_IMAGE_DECK, encoding="utf-8")
        (tmp_path / "pinned.spice").write_text(
            "* pinned deck\n.include model.lib\n", encoding="utf-8"
        )
        (tmp_path / "model.lib").write_text("* pinned\n", encoding="utf-8")
        request = batch_deck_request(
            tmp_path,
            decks=[
                {"id": "image", "deck": "image.spice"},
                {"id": "pinned", "deck": "pinned.spice", "inputs": ["model.lib"]},
            ],
        )
        _, worker_request = sd.stage_deck_job(request, request_dir=str(tmp_path))
        first, second = worker_request["decks"]
        assert first["includes"] == [] and first["host_resolved"]
        assert not second["host_resolved"]

        report = _run_captured(tmp_path, monkeypatch, request)

        assert _worker_pdk(report)["stamp_scope"] == "image"

    def test_unrelated_input_beside_a_host_resolved_reference_stays_executed(
        self, tmp_path, monkeypatch
    ):
        (tmp_path / "image.spice").write_text(_IMAGE_DECK, encoding="utf-8")
        (tmp_path / "extra.spice").write_text("* extra input\n", encoding="utf-8")
        request = batch_deck_request(
            tmp_path,
            decks=[{"id": "image", "deck": "image.spice", "inputs": ["extra.spice"]}],
        )
        _, worker_request = sd.stage_deck_job(request, request_dir=str(tmp_path))
        unit = worker_request["decks"][0]
        assert [ref["name"] for ref in unit["inputs"]] == ["extra.spice"]
        assert unit["includes"] == [] and unit["host_resolved"]

        report = _run_captured(tmp_path, monkeypatch, request)

        assert _worker_pdk(report) == {
            **_IMAGE_CAPTURE["pdk"],
            "stamp_scope": "executed",
            "install": None,
            "store_layout": None,
        }

    def test_failed_job_recovery_reports_the_same_scope(self, tmp_path, monkeypatch):
        request = _pinned_deck_request(
            tmp_path, "* stub-exit: 3\n.include model.lib\n", outputs=[]
        )
        report = _run_captured(
            tmp_path, monkeypatch, request, status={"state": "failed", "exit_code": "4"}
        )
        assert report["units"][0]["exit_code"] == 3
        assert _worker_pdk(report)["stamp_scope"] == "image"

    def test_absent_capture_still_leaves_no_pdk_block(self, tmp_path, monkeypatch):
        monkeypatch.delenv("PDK_ROOT", raising=False)
        request = _pinned_deck_request(tmp_path, "* pinned deck\n.include model.lib\n")
        install_fake_batch(monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"}))
        report = run_local(tmp_path, request, outdir="out")
        worker = report["environment"]["remote"]["worker_environment"]
        assert worker["capture"] == "absent"
        assert worker["pdk"] is None

    def test_destinations_are_compared_within_a_unit(self):
        request = {
            "decks": [
                {"inputs": [{"name": "model.lib"}], "includes": []},
                {"inputs": [], "includes": [{"name": "model.lib"}]},
            ]
        }
        assert sim_batch_pdk.decks_execute_declared_inputs(request) is False

    @pytest.mark.parametrize(
        "shape",
        [
            None,
            {},
            {"decks": "u0"},
            {"decks": ["u0", None]},
            {"decks": [{"inputs": "model.lib", "includes": {"a": 1}}]},
            {"decks": [{"inputs": [{"staged": "a"}], "includes": [{"staged": "b"}]}]},
            {
                "decks": [
                    {"inputs": [{"name": "extra.spice"}], "includes": [{"name": "m"}]}
                ]
            },
        ],
    )
    def test_other_request_shapes_never_qualify(self, shape):
        # The collector's reader must not raise: an odd request shape may
        # only leave the scope alone, never spoil a good capture.
        assert sim_batch_pdk.decks_execute_declared_inputs(shape) is False


# --------------------------------------------------------------------------- #
# Required PDK revision match on a deck-list job (issue #9399)
# --------------------------------------------------------------------------- #


def _tree_sha(text):
    """The stamp ``SOURCES`` text hashes to: newline-normalised, each line
    right-stripped, as ``pdk_store.sources_pdk_stamp`` reads it."""
    normalized = "\n".join(line.rstrip() for line in text.strip().split("\n"))
    return hashlib.sha256(normalized.encode()).hexdigest()


#: The submitter's ``SOURCES`` text, and the stamp a worker running that
#: build reports: the digest ``pdk_store.sources_pdk_stamp`` takes of it.
_TREE_TEXT = "open_pdks c6d73a35f524070e85faff4a6a9eef49553ebc2b"
_PDK_SHA = _tree_sha(_TREE_TEXT)
_OTHER_SHA = "d" * 64


def _capture(stamp=_PDK_SHA, **pdk):
    """``_IMAGE_CAPTURE`` with the worker's PDK block overridden."""
    doc = json.loads(json.dumps(_IMAGE_CAPTURE))
    doc["pdk"].update(stamp_sha256=stamp, **pdk)
    return doc


def _local_pdk(tmp_path, monkeypatch, text=_TREE_TEXT):
    """A local ``sky130A`` install whose ``SOURCES`` is ``text``, as
    ``$PDK_ROOT``: what the submitter's own stamp is resolved from."""
    variant = tmp_path / "pdkroot" / "sky130A"
    (variant / "libs.tech").mkdir(parents=True)
    (variant / "SOURCES").write_text(text, encoding="utf-8")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdkroot"))


def _gated_request(tmp_path, *, pin=_PDK_SHA, enabled=True, deck=_IMAGE_DECK):
    """A one-unit batch request over an image deck, pinned to ``pin``
    (``None``: no pin, so the submitter's own install is the expectation)
    and requiring the check when ``enabled``."""
    (tmp_path / "image.spice").write_text(deck, encoding="utf-8")
    request = batch_deck_request(
        tmp_path, decks=[{"id": "image", "deck": "image.spice"}]
    )
    if pin is not None:
        request["models"]["pdk_expect"] = {"stamp_sha256": pin}
    request["options"]["require_pdk_match"] = enabled
    return request


def _comparison(report):
    return report["environment"]["remote"]["worker_environment"]["pdk_stamp_comparison"]


def _codes(unit):
    return [diagnostic["code"] for diagnostic in unit["diagnostics"]]


#: A worker that wrote no capture at all (a legacy runner).
_ABSENT = object()
_DEFAULT = object()


def _run_gated(tmp_path, monkeypatch, request, capture=_DEFAULT, *, tree=None):
    """One blocking batch job whose worker wrote ``capture`` (default: the
    pinned build), against a submitter with no local PDK, or ``tree``."""
    scrub_pdk_search_space(monkeypatch)
    if tree is not None:
        _local_pdk(tmp_path, monkeypatch, tree)
    status = {"state": "done", "exit_code": "0"}
    if capture is _ABSENT:
        fleet = _FakeFleet(status)
    else:
        fleet = _CapturingFleet(status, _capture() if capture is _DEFAULT else capture)
    install_fake_batch(monkeypatch, fleet)
    return run_local(tmp_path, request, outdir="out"), fleet


class TestDeckPdkMatch:
    """``options.require_pdk_match`` on a batch deck list grades the collected
    report against the worker's PDK stamp, as issue #3462 does for corners:
    the explicit pin when supplied, else the submitter's own stamp."""

    @pytest.mark.parametrize(
        ("pin", "tree", "status"),
        [
            (_PDK_SHA, None, "match"),  # a pin alone, no local install
            (_OTHER_SHA, None, "mismatch"),
            (_PDK_SHA, "open_pdks other", "match"),  # the pin wins over the tree
            (_OTHER_SHA, _TREE_TEXT, "mismatch"),
            (None, _TREE_TEXT, "match"),  # the client-resolved stamp
            (None, "open_pdks other", "mismatch"),
        ],
    )
    def test_required_check_matrix(self, tmp_path, monkeypatch, pin, tree, status):
        report, fleet = _run_gated(
            tmp_path, monkeypatch, _gated_request(tmp_path, pin=pin), tree=tree
        )

        comparison = _comparison(report)
        assert comparison["status"] == status and comparison["required"] is True
        if pin is not None:
            assert comparison["expected"] == {"stamp_sha256": pin}
        (unit,) = report["units"]
        if status == "match":
            assert report["status"] == "pass"
            assert unit["status"] == "pass" and unit["diagnostics"] == []
        else:
            assert report["status"] == "error" and report["errored"] == 1
            assert unit["status"] == "error"
            (diagnostic,) = unit["diagnostics"]
            assert diagnostic["code"] == f"pdk_stamp_{status}"
            assert diagnostic["severity"] == "error"
            # The message names the observed stamp and the expected one.
            assert f"worker stamp_sha256: {_PDK_SHA}" in diagnostic["message"]
            expected = pin or _tree_sha(tree)
            assert f"expected stamp_sha256: {expected}" in diagnostic["message"]
            assert _comparison(report) is comparison  # retained, not replaced
        # The policy is the submitter's: it never reaches the worker request.
        (uploaded,) = [i for i in fleet.spec.inputs if i.name == "request.json"]
        assert "require_pdk_match" not in json.loads(uploaded.content)["options"]

    @pytest.mark.parametrize(
        ("capture", "capture_state", "reason"),
        [
            (_ABSENT, "absent", "worker_stamp_unavailable"),  # a legacy worker
            ("{nope", "malformed", "worker_stamp_unavailable"),  # unparseable
            (_capture(stamp=_PDK_SHA + "0"), "ok", "worker_stamp_unavailable"),
            (_capture(variant="gf180mcuD"), "ok", "variant_differs"),
            # A scheme no klt worker reports; either of theirs takes a pin
            # (issue #12455, ``test_sim_decks_pdk_match.py``).
            (_capture(stamp_scheme="other"), "ok", "scheme_differs"),
        ],
        ids=["absent", "malformed", "short-digest", "variant", "scheme"],
    )
    def test_unusable_evidence_is_not_comparable(
        self, tmp_path, monkeypatch, capture, capture_state, reason
    ):
        report, _ = _run_gated(tmp_path, monkeypatch, _gated_request(tmp_path), capture)

        assert _comparison(report) == {
            "required": True,
            "expected": {"stamp_sha256": _PDK_SHA},
            "status": "not_comparable",
            "reason": reason,
        }
        assert report["status"] == "error"
        (diagnostic,) = report["units"][0]["diagnostics"]
        assert diagnostic["code"] == "pdk_stamp_not_comparable"
        assert f"not_comparable ({reason})" in diagnostic["message"]
        worker = report["environment"]["remote"]["worker_environment"]
        assert worker["capture"] == capture_state
        # The observed stamp is named when one was read, else "absent".
        observed = (
            "absent" if capture_state != "ok" or "unavailable" in reason else _PDK_SHA
        )
        assert f"worker stamp_sha256: {observed}" in diagnostic["message"]

    @pytest.mark.parametrize("scheme", ["sources-sha256", "store-version-sha256"])
    def test_image_only_stamp_cannot_pass_a_required_check(
        self, tmp_path, monkeypatch, scheme
    ):
        # Issue #7981: the deck executes one of its declared inputs, so the
        # image stamp -- equal though it is -- does not describe what ran.
        request = _pinned_deck_request(tmp_path, "* pinned deck\n.include model.lib\n")
        request["models"]["pdk_expect"] = {"stamp_sha256": _PDK_SHA}
        request["options"]["require_pdk_match"] = True
        capture = _capture(stamp_scheme=scheme)
        report, _ = _run_gated(tmp_path, monkeypatch, request, capture)

        assert _comparison(report) == {
            "required": True,
            "expected": {"stamp_sha256": _PDK_SHA},
            "status": "not_comparable",
            "reason": "stamp_scope_image",
        }
        assert _codes(report["units"][0]) == ["pdk_stamp_not_comparable"]

    def test_ungated_legacy_capture_stays_advisory(self, tmp_path, monkeypatch):
        # An older worker's capture: no models_staged, no stamp_scope. Without
        # enforcement the comparison is recorded and nothing is graded.
        legacy = _capture()
        del legacy["pdk"]["models_staged"]
        request = _gated_request(tmp_path, pin=_OTHER_SHA, enabled=False)
        report, _ = _run_gated(tmp_path, monkeypatch, request, legacy)

        assert report["status"] == "pass"
        assert report["units"][0]["diagnostics"] == []
        assert _worker_pdk(report)["stamp_scope"] == "executed"
        assert _comparison(report) == {
            "status": "mismatch",
            "warning": ANY,
            "expected": {"stamp_sha256": _OTHER_SHA},
        }

    def test_a_matching_stamp_preserves_simulation_errors(self, tmp_path, monkeypatch):
        report, _ = _run_gated(
            tmp_path,
            monkeypatch,
            _gated_request(tmp_path, deck=_IMAGE_DECK + "* stub-exit: 3\n"),
        )

        assert _comparison(report)["status"] == "match"
        assert report["status"] == "error" and report["errored"] == 1
        (unit,) = report["units"]
        assert unit["exit_code"] == 3 and _codes(unit)[0] == "engine_exit"
        assert not [code for code in _codes(unit) if code.startswith("pdk_stamp_")]

    def test_a_mismatch_is_added_beside_the_simulation_error(
        self, tmp_path, monkeypatch
    ):
        report, _ = _run_gated(
            tmp_path,
            monkeypatch,
            _gated_request(
                tmp_path, pin=_OTHER_SHA, deck=_IMAGE_DECK + "* stub-exit: 3\n"
            ),
        )

        (unit,) = report["units"]
        assert unit["status"] == "error" and unit["exit_code"] == 3
        assert _codes(unit)[0] == "engine_exit"
        assert _codes(unit)[-1] == "pdk_stamp_mismatch"
        assert report["errored"] == 1 and report["timed_out"] == 0

    def test_flag_overrides_the_option(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PDK_ROOT", str(tmp_path / "missing-install"))
        fleet = _CapturingFleet({"state": "done", "exit_code": "0"}, _capture())
        install_fake_batch(monkeypatch, fleet)
        request = _gated_request(tmp_path, pin=_OTHER_SHA, enabled=False)
        assert run_local(tmp_path, request, outdir="out")["status"] == "pass"

        report = sim.run_sim(
            str(tmp_path / "request.json"),
            backend="batch",
            artifacts_dir=str(tmp_path / "out"),
            require_pdk_match=True,
        )
        assert _codes(report["units"][0]) == ["pdk_stamp_mismatch"]
        assert _comparison(report)["required"] is True
