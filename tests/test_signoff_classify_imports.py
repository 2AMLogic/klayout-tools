"""The envelope classifier is a leaf: ``klt signoff``'s consumers recognise
evidence without loading the orchestrator (issue #8165)."""

import json
import subprocess
import sys


def _run(script: str) -> None:
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr


def test_attest_item8_recognises_envelopes_without_loading_the_orchestrator(tmp_path):
    (tmp_path / "drc.json").write_text(
        json.dumps({"schema_version": 1, "status": "pass", "violations": []})
    )
    script = (
        "import sys\n"
        "import klayout_tools.signoff_attest_item8 as m\n"
        f"assert m._recognition({str(tmp_path)!r}, 'drc.json') == ('drc', None)\n"
        "assert 'klayout_tools.signoff' not in sys.modules\n"
    )
    _run(script)


def test_classifier_loads_only_its_leaf_siblings():
    script = (
        "import sys, klayout_tools.signoff_classify\n"
        "assert 'klayout' not in sys.modules\n"
        "assert sorted(m for m in sys.modules if m.startswith('klayout_tools.')) "
        "== ['klayout_tools._jsongz', 'klayout_tools._jsonnum', "
        "'klayout_tools.signoff_base', 'klayout_tools.signoff_classify', "
        "'klayout_tools.signoff_envelopes', 'klayout_tools.signoff_sta_constraints', "
        "'klayout_tools.signoff_sta_geometry', 'klayout_tools.signoff_unmet_reasons']\n"
    )
    _run(script)


def test_orchestrator_re_exports_share_the_classifier_objects():
    from klayout_tools import signoff, signoff_base, signoff_classify

    assert signoff._classify is signoff_classify._classify
    assert signoff._classify_failure_reason is signoff_classify._classify_failure_reason
    assert signoff.EnvelopeVersionSkewError is signoff_base.EnvelopeVersionSkewError


def test_structural_kinds_table_keeps_the_documented_recognition_order():
    from klayout_tools import signoff_classify

    assert [kind for kind, _ in signoff_classify._STRUCTURAL_KINDS] == [
        "seam-check",
        "drc",
        "lvs",
        "sim",
        "yield",
        "extract",
        "pex",
        "power",
        "sta",
        "functional-verification",
        "erc",
        "place-and-route",
        "socket-check",
        "lef-abstract",
        "synthesize",
    ]


def test_overlapping_markers_classify_by_the_earlier_kind():
    """Each pair shares a marker; the earlier table entry must win."""
    from klayout_tools import signoff_classify

    seam_check = {
        "schema_version": 1,
        "status": "pass",
        "violations": [],
        "tiling": None,
        "bands_um": None,
    }
    assert signoff_classify._classify(seam_check, "s.json") == "seam-check"
    yield_report = {
        "schema_version": 1,
        "status": "pass",
        "measurements": [],
        "measurement_count": 0,
        "source": {},
    }
    assert signoff_classify._classify(yield_report, "y.json") == "yield"
