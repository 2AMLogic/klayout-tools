"""``spef_path`` on a ``klt extract --backend batch`` report (issues #9586, #9587).

The shape a local run gives (``tests/test_extract_spef_envelope.py``): the
``{path, scope}`` envelope against the checkout holding the input layout, built
on this host from the caller's own ``spef`` path -- never the runner's scratch
path and never an absolute path. The fixtures and the fake runner are
``tests/test_extract_batch.py``'s.
"""

from __future__ import annotations

import json

import test_extract_batch as teb

# pytest finds fixtures by module attribute name.
repo = teb.repo
fake = teb.fake


def test_spef_inside_the_layouts_checkout_is_a_repo_relative_envelope(
    repo, fake, tmp_path, capsys
):
    fake.outputs = teb._runner_outputs(spef=True)
    spef = repo / "layout" / "o.spef"
    assert teb._run_doc(teb._request_doc(repo, tmp_path, spef=str(spef))) == 0
    assert spef.read_text(encoding="utf-8") == teb.SPEF
    report = json.loads(capsys.readouterr().out)
    assert report["spef_path"] == {"path": "layout/o.spef", "scope": "repo"}
    assert str(repo) not in json.dumps(report["spef_path"])
