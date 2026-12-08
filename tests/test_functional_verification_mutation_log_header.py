"""`klt functional-verification --mutations` combined-log headers (#9449).

Each ``mutants/mutant_<i>.log`` is the one artifact a ``--mutations`` report
names per mutant, and its ``log_path`` envelope is already repo-relative
(#6762) -- so the two ``klt``-written header lines must name each transcript
by file name only, never by the run host's absolute path: a committed
evidence record whose report is host-path-free must not have the path leak
back through the artifact beside it.

Split out of ``tests/test_functional_verification.py`` for the per-file size
ratchet (that module is baselined far over the hard limit); shared fixtures
are imported from it, the pattern ``test_functional_verification_base_dir.py``
uses.
"""

from __future__ import annotations

from klayout_tools.functional_verification import (
    run_functional_verification_with_mutations,
)
from test_functional_verification import (
    _MUTATION_BASELINE_XML,
    _MUTATION_KILLED_XML,
    _ContentAwareFakeRunner,
    _stub_mutation_runner,
    _write_mutation_proposals,
    _write_mutation_request,
)


def test_mutations_combined_log_headers_carry_no_host_path(tmp_path, monkeypatch):
    """Both ``klt``-written header lines of every mutant's combined log name
    the transcript by file name alone, and the transcripts themselves are
    still concatenated byte for byte. ``tmp_path`` is made "the invoking
    repo" so ``log_path`` comes back repo-relative, the way a real run's
    does."""
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    request_path = _write_mutation_request(tmp_path)
    proposals_path = _write_mutation_proposals(tmp_path)
    _stub_mutation_runner(
        monkeypatch,
        _ContentAwareFakeRunner(
            _MUTATION_BASELINE_XML, _MUTATION_KILLED_XML, "wire a = 9;"
        ),
    )

    report = run_functional_verification_with_mutations(request_path, proposals_path)

    results = report["mutation_testing"]["results"]
    assert len(results) == 2
    for entry in results:
        text = (tmp_path / entry["log_path"]["path"]).read_text(encoding="utf-8")
        headers = [line for line in text.splitlines() if line.startswith("--- ")]
        assert headers == [
            "--- build log (build_icarus.log) ---",
            "--- test log (test_icarus.log) ---",
        ]
        assert str(tmp_path) not in text
        assert "fake build log\n" in text
        assert "fake test log\n" in text
