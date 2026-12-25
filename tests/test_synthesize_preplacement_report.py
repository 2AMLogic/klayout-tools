"""Report plumbing of the pre-placement repair verification (#9773)."""

from klayout_tools import synthesize
from klayout_tools.cli.synthesize_cmd import _print_preplacement_repair


def test_text_report_names_the_checks_only_when_they_ran(capsys):
    stage = {"status": "skipped", "repaired_netlist_path": None, "disclosure": "d"}
    _print_preplacement_repair(stage)
    assert "verified" not in capsys.readouterr().out
    instances = {"before": 266, "after": 284}
    _print_preplacement_repair(
        {
            **stage,
            "status": "repaired",
            "verification": {"deltas": {"instances": instances}},
        }
    )
    assert "verified: connectivity, scope, equivalence, determinism; +18 instances" in (
        capsys.readouterr().out
    )


def test_text_report_does_not_claim_an_unproven_equivalence(capsys):
    proof = {
        "status": "inconclusive",
        "accepted_on": ["connectivity", "scope"],
        "reason": "a hard macro",
    }
    deltas = {"instances": {"before": 1, "after": 2}}
    _print_preplacement_repair(
        {
            "status": "repaired",
            "repaired_netlist_path": None,
            "disclosure": "d",
            "verification": {"deltas": deltas, "equivalence": proof},
        }
    )
    out = capsys.readouterr().out
    assert "verified: connectivity, scope, determinism; +1 instances" in out
    assert "equivalence NOT proven: a hard macro" in out


def test_rerun_diff_ignores_the_proofs_run_scoped_evidence_only():
    def report(elapsed, artifacts, digest="ab"):
        return {
            "preplacement_repair": {
                "status": "repaired",
                "verification": {
                    "equivalence": {
                        "status": "equivalent",
                        "elapsed_s": elapsed,
                        "artifacts": artifacts,
                    },
                    "determinism": {"sha256": digest},
                },
            }
        }

    canonical = synthesize._canonicalize_synthesize_report_for_rerun_diff
    first = canonical(report(1.0, {"transition_log_path": "/run-a/t.log"}))
    assert first == canonical(report(2.5, {"transition_log_path": "/run-b/t.log"}))
    assert first != canonical(report(1.0, {}, digest="cd"))
