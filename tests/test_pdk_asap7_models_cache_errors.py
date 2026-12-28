"""File-specific errors while repairing an existing ASAP7 model cache."""

import errno

import pytest

from klayout_tools import pdk_asap7_models as models
from test_pdk_asap7_models import (
    INVBUF,
    SEQ,
    _run_json,
    _verilog,
    isolate,
    make_upstream,
)


@pytest.mark.parametrize("failure", ["lock", "stage", "publish", "changed_under_lock"])
def test_cache_repair_failure_names_the_damaged_file(
    tmp_path, monkeypatch, capsys, failure
):
    isolate(monkeypatch, tmp_path)
    url, _ = make_upstream(tmp_path, monkeypatch)
    cache = tmp_path / "cache"
    code, first, _ = _run_json(capsys, cache, "--from", url)
    assert code == 0
    verilog = _verilog(first["root"])
    model = verilog / INVBUF
    original = model.read_bytes()
    model.unlink()

    def denied(*args, **kwargs):
        raise PermissionError(errno.EACCES, "permission denied")

    expected = INVBUF
    if failure == "lock":
        monkeypatch.setattr(models, "_lock_writer", denied)
    elif failure == "stage":
        monkeypatch.setattr(models.tempfile, "TemporaryDirectory", denied)
    else:
        monkeypatch.setattr(models, "_publish", denied)
        if failure == "changed_under_lock":
            # Another writer repairs INVBUF and removes SEQ before we get the lock.
            def change_cache(fd):
                model.write_bytes(original)
                (verilog / SEQ).unlink()

            monkeypatch.setattr(models, "_lock_writer", change_cache)
            expected = SEQ

    code, error, captured = _run_json(capsys, cache, "--from", url)
    assert code == 1 and captured.out == ""
    assert error["error"]["code"] == "asap7_models_cache_error"
    assert error["error"]["reason"] == "EACCES"
    assert error["error"]["file"] == expected
    assert str(tmp_path) not in captured.err
    assert not (verilog / expected).exists()
