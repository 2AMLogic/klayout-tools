"""Item 11 reads all interpreted values of a cited ERC supply spec."""

import pytest

from klayout_tools.signoff_power_delivery_spec_hash import _read_erc_supply_spec


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"nets":[{"islands":1e400,"islands":1}]}', None),
        ('{"nets":[{"islands":1,"islands":1e400}]}', None),
        ('{"nets":[{"islands":NaN}],"nets":[]}', None),
        (
            '{"nets":[{"_comment":{"a":1e400,"a":0},"islands":1}]}',
            {"nets": [{"islands": 1}]},
        ),
        ('{"_comment":1e400,"_comment":0}', {}),
        ('{"nets":[{"islands":2,"islands":1}]}', {"nets": [{"islands": 1}]}),
        (
            '{"nets":[{"expected_conductor_boxes":{"_comment":1e400,"_comment":[]}}]}',
            None,
        ),
    ],
    ids=[
        "first",
        "last",
        "overwritten-parent",
        "inside-comment",
        "repeated-comment",
        "finite",
        "role-name",
    ],
)
def test_duplicate_members_respect_the_annotation_boundary(tmp_path, raw, expected):
    path = tmp_path / "supply.json"
    path.write_text(raw)
    read = _read_erc_supply_spec(str(path))
    assert (read[0] if read else None) == expected
