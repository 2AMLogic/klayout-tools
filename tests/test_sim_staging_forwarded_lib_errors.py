"""Error reporting for relative .lib cards under a forwarded PDK root."""

import pytest

from klayout_tools import sim
from klayout_tools import sim_staging as st
from test_sim_staging import _job, _write


@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize(
    "directory, comment",
    [('a"b', b""), ("O'Brien", b""), ("source", b"* \xff\n")],
    ids=["double-quote", "apostrophe", "non-utf8"],
)
def test_forwarded_relative_lib_rewrite_errors_name_the_card(
    tmp_path, monkeypatch, backend, directory, comment
):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    source = tmp_path / directory
    _write(source, "pdks/x.lib", ".lib tt\n.param res=1k\n.endl tt\n")
    carrier = source / "mid.inc"
    carrier.write_bytes(b"* mid\n.lib pdks/x.lib tt\n" + comment)
    netlist = _write(source, "body.cir", ".include mid.inc\n")
    with pytest.raises(sim.SimError) as error:
        _job(
            {"models": {"pdk_root": str(source / "pdks")}},
            netlist,
            source,
            backend=backend,
        )
    cause = error.value.__cause__
    assert isinstance(cause, st.IncludeStagingError)
    assert str(error.value) == f"backend '{backend}': {cause}"
    assert all(
        detail in str(cause) for detail in (str(carrier), "line 2", "pdks/x.lib")
    )
