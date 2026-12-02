"""Exercise both Phase 2 CLI paths against the published baseline bytes."""

import json

import pytest
from tests.test_tt_corpus_baseline import CORPUS, ROOT, sta_report

PUBLISHED = CORPUS / "tt_sky130_baseline.json"


@pytest.mark.parametrize("explicit", [False, True])
def test_phase2_sample_is_reproduced_byte_for_byte(tmp_path, monkeypatch, explicit):
    """The default path, and --sample naming the Phase 2 file, emit the published bytes.

    The published source archives are not committed, so the staged archive is a
    placeholder and the request writer is replaced; everything else is the
    real path over the published manifests, licenses, digests and pins.
    """
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import tt_corpus_baseline as baseline

    published = json.loads(PUBLISHED.read_text())
    pins = published["pins"]
    tops = {}
    (tmp_path / "blobs").mkdir()
    for design in published["designs"]:
        digest = design["source_sha256"]
        tops[digest] = design["macro"]
        path = tmp_path / "manifests/tt06" / (design["macro"] + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    **{key: design[key] for key in baseline.IDENTITY},
                    "shuttle": "tt06",
                    "pdk": "sky130A",
                    "license": design["license"],
                    "excluded": False,
                    "exclusion_reason": None,
                    "artifacts": {"sources": {"sha256": digest}},
                }
            )
        )
        (tmp_path / "blobs" / digest).write_bytes(
            b"placeholder: archives are not committed"
        )
    designs = {design["macro"]: design for design in published["designs"]}

    def synthesize(work, top):
        design = designs[top]
        mapped = work / ".klt/synthesize/published" / f"{top}_synth.v"
        mapped.parent.mkdir(parents=True)
        mapped.write_text(f"// {top}\n")
        return {
            "run_id": "published",
            "netlist_sha256": baseline.sha256(mapped),
            "status": "ok",
            "hdl_toplevel": top,
            "instance_count": design["instance_count"],
            "area_um2": design["area_um2"],
            "engine_version": pins["yosys"].split()[1],
            "provenance": {
                "klt_version": pins["klt_version"],
                "klt_git_commit": pins["klt_git_commit"],
                "deck": pins["deck"],
                "pdk": pins["pdk"],
            },
        }

    monkeypatch.setattr(
        baseline, "tool_builds", lambda: {"yosys": pins["yosys"], "abc": pins["abc"]}
    )
    monkeypatch.setattr(baseline, "write_request", lambda blob, work: tops[blob.name])
    monkeypatch.setattr(baseline, "synthesize", synthesize)

    def time_netlist(netlist, digest, top, period, work):
        assert baseline.sha256(netlist) == digest
        assert period == 1e9 / designs[top]["clock_hz"]
        reply = sta_report({"macro": top}, digest)
        reply["engine_version"] = pins["openroad"]
        reply["worst_slack_ns"] = designs[top]["worst_slack_ns"]
        reply["provenance"].update(
            klt_version=pins["klt_version"], pdk=pins["pdk"], deck=pins["deck"]
        )
        return reply

    monkeypatch.setattr(baseline, "time_netlist", time_netlist)
    output = tmp_path / "baseline.json"
    arguments = ["--cache-dir", str(tmp_path), "--output", str(output)]
    if explicit:
        arguments += ["--sample", str(CORPUS / "tt06_sky130_sample.json")]
    assert baseline.main(arguments) == 0
    assert output.read_bytes() == PUBLISHED.read_bytes()
