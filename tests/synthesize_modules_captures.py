"""Byte-real `stat -liberty ... -json` captures behind the `klt synthesize`
per-module rows (issue #10755), trimmed to the keys the reader uses.

Each design was mapped through the pass sequence `_write_script` emits
against gf180mcu `gf180mcu_fd_sc_mcu9t5v0` `tt_025C_3v30`, on two Yosys
builds that disagree about what a module's own `area` means:

- Yosys 0.67+post (`b8e7da6f4`, the pinned build): a module's `area` and
  `sequential_area` already include its submodules. In `_HIER_067` `top` owns
  6 cells and reports `area: 2097.0432`, the whole design's figure.
- Yosys 0.33 (`2584903a0`, Ubuntu 24.04's build): a module's `area` covers
  only its own cells, the key is omitted when that is zero, and there is no
  `sequential_area`. In `_HIER_033` the same `top` reports `area: 248.3712`
  and `mid`, a pure wrapper, has no `area` at all.

On both builds `design` is the hierarchy-wide rollup, scaled by instance
count, which is what lets the reader tell the two apart.
"""

from __future__ import annotations

_XOR2_1 = "gf180mcu_fd_sc_mcu9t5v0__xor2_1"
_XOR2_2 = "gf180mcu_fd_sc_mcu9t5v0__xor2_2"
_DFFQ_1 = "gf180mcu_fd_sc_mcu9t5v0__dffq_1"
_PARAMOD_LEAF = "$paramod\\leaf\\W=s32'00000000000000000000000000000110"

#: `top` (one flop of its own) instantiates `mid` once and `leaf #(.W(6))`
#: once; `mid` instantiates `leaf` twice. So `leaf` is reached at two levels
#: and three times in all, and the parameterised instance is a module of its
#: own. An `unused` module sits beside them; `hierarchy -top` drops it before
#: `stat` runs, so it is in neither capture.
_HIER_067 = {
    "modules": {
        "\\top": {
            "num_cells": 6,
            "num_submodules": 2,
            "area": 2097.0432,
            "sequential_area": 1185.408,
            "num_cells_by_type": {_DFFQ_1: 1, _XOR2_2: 5, _PARAMOD_LEAF: 1, "mid": 1},
        },
        "\\mid": {
            "num_cells": 0,
            "num_submodules": 2,
            "area": 1016.064,
            "sequential_area": 632.2176,
            "num_cells_by_type": {"leaf": 2},
        },
        "\\leaf": {
            "num_cells": 8,
            "num_submodules": 0,
            "area": 508.032,
            "sequential_area": 316.1088,
            "num_cells_by_type": {_DFFQ_1: 4, _XOR2_2: 4},
        },
        _PARAMOD_LEAF: {
            "num_cells": 12,
            "num_submodules": 0,
            "area": 762.048,
            "sequential_area": 474.1632,
            "num_cells_by_type": {_DFFQ_1: 6, _XOR2_2: 6},
        },
    },
    "design": {
        "num_cells": 34,
        "num_submodules": 2,
        "area": 2097.0432,
        "sequential_area": 1185.408,
        "num_cells_by_type": {_DFFQ_1: 15, _XOR2_2: 19, _PARAMOD_LEAF: 1, "mid": 1},
    },
}

_HIER_033 = {
    "modules": {
        "\\top": {
            "num_cells": 8,
            "area": 248.3712,
            "num_cells_by_type": {_PARAMOD_LEAF: 1, _DFFQ_1: 1, _XOR2_1: 5, "mid": 1},
        },
        "\\mid": {"num_cells": 2, "num_cells_by_type": {"leaf": 2}},
        "\\leaf": {
            "num_cells": 8,
            "area": 451.584,
            "num_cells_by_type": {_DFFQ_1: 4, _XOR2_1: 4},
        },
        _PARAMOD_LEAF: {
            "num_cells": 12,
            "area": 677.376,
            "num_cells_by_type": {_DFFQ_1: 6, _XOR2_1: 6},
        },
    },
    "design": {
        "num_cells": 34,
        "area": 1828.9152,
        "num_cells_by_type": {_DFFQ_1: 15, _XOR2_1: 19},
    },
}

#: The issue's reproduction: `top` wraps `leaf`, whose inferred memory was
#: lowered to flip-flops and multiplexers. A single module holds every cell,
#: so its row is the whole design.
_REPRO_067 = {
    "modules": {
        "\\top": {
            "num_cells": 0,
            "num_submodules": 1,
            "area": 17654.112,
            "sequential_area": 8851.0464,
            "num_cells_by_type": {"leaf": 1},
        },
        "\\leaf": {
            "num_cells": 329,
            "num_submodules": 0,
            "area": 17654.112,
            "sequential_area": 8851.0464,
            "num_cells_by_type": {
                "gf180mcu_fd_sc_mcu9t5v0__and2_2": 2,
                "gf180mcu_fd_sc_mcu9t5v0__and2_4": 1,
                "gf180mcu_fd_sc_mcu9t5v0__aoi211_2": 1,
                "gf180mcu_fd_sc_mcu9t5v0__aoi211_4": 1,
                "gf180mcu_fd_sc_mcu9t5v0__aoi21_1": 2,
                "gf180mcu_fd_sc_mcu9t5v0__aoi21_2": 1,
                "gf180mcu_fd_sc_mcu9t5v0__aoi21_4": 2,
                "gf180mcu_fd_sc_mcu9t5v0__buf_1": 4,
                "gf180mcu_fd_sc_mcu9t5v0__buf_12": 1,
                "gf180mcu_fd_sc_mcu9t5v0__buf_2": 1,
                "gf180mcu_fd_sc_mcu9t5v0__buf_3": 2,
                "gf180mcu_fd_sc_mcu9t5v0__buf_8": 2,
                "gf180mcu_fd_sc_mcu9t5v0__clkbuf_1": 2,
                "gf180mcu_fd_sc_mcu9t5v0__clkbuf_4": 1,
                "gf180mcu_fd_sc_mcu9t5v0__clkinv_1": 5,
                _DFFQ_1: 112,
                "gf180mcu_fd_sc_mcu9t5v0__mux2_1": 98,
                "gf180mcu_fd_sc_mcu9t5v0__mux2_2": 1,
                "gf180mcu_fd_sc_mcu9t5v0__mux4_1": 24,
                "gf180mcu_fd_sc_mcu9t5v0__mux4_2": 5,
                "gf180mcu_fd_sc_mcu9t5v0__nand2_1": 19,
                "gf180mcu_fd_sc_mcu9t5v0__nand2_2": 1,
                "gf180mcu_fd_sc_mcu9t5v0__nand3_2": 1,
                "gf180mcu_fd_sc_mcu9t5v0__nor2_1": 14,
                "gf180mcu_fd_sc_mcu9t5v0__nor2_2": 3,
                "gf180mcu_fd_sc_mcu9t5v0__oai21_4": 1,
                "gf180mcu_fd_sc_mcu9t5v0__tiel": 2,
                "gf180mcu_fd_sc_mcu9t5v0__xnor2_1": 4,
                "gf180mcu_fd_sc_mcu9t5v0__xnor3_1": 4,
                _XOR2_1: 10,
                _XOR2_2: 1,
                "gf180mcu_fd_sc_mcu9t5v0__xor2_4": 1,
            },
        },
    },
    "design": {
        "num_cells": 329,
        "num_submodules": 1,
        "area": 17654.112,
        "sequential_area": 8851.0464,
    },
}

#: Same design on Yosys 0.33. `top`'s block has no `area` (it owns none) and
#: its `num_cells` counts the one submodule instance.
_REPRO_033 = {
    "modules": {
        "\\top": {"num_cells": 1, "num_cells_by_type": {"leaf": 1}},
        "\\leaf": {
            "num_cells": 313,
            "area": 16844.0832,
            "num_cells_by_type": {
                "gf180mcu_fd_sc_mcu9t5v0__and2_1": 9,
                "gf180mcu_fd_sc_mcu9t5v0__aoi21_1": 3,
                "gf180mcu_fd_sc_mcu9t5v0__clkinv_1": 2,
                _DFFQ_1: 112,
                "gf180mcu_fd_sc_mcu9t5v0__mux2_1": 96,
                "gf180mcu_fd_sc_mcu9t5v0__mux4_1": 30,
                "gf180mcu_fd_sc_mcu9t5v0__nand2_1": 21,
                "gf180mcu_fd_sc_mcu9t5v0__nand3_1": 1,
                "gf180mcu_fd_sc_mcu9t5v0__nand4_1": 1,
                "gf180mcu_fd_sc_mcu9t5v0__nor2_1": 10,
                "gf180mcu_fd_sc_mcu9t5v0__oai21_1": 4,
                "gf180mcu_fd_sc_mcu9t5v0__or2_1": 3,
                "gf180mcu_fd_sc_mcu9t5v0__tiel": 2,
                "gf180mcu_fd_sc_mcu9t5v0__xnor2_1": 3,
                "gf180mcu_fd_sc_mcu9t5v0__xnor3_1": 5,
                _XOR2_1: 9,
                "gf180mcu_fd_sc_mcu9t5v0__xor3_1": 2,
            },
        },
    },
    "design": {"num_cells": 313, "area": 16844.0832},
}

#: `top` instantiates `blk`, which holds every standard cell, and one
#: `(* blackbox *) module bb_hard`. Yosys lists no block for the blackbox
#: module on either build; its instance is a cell of `top` with no area.
_BB_067 = {
    "modules": {
        "\\top": {
            "num_cells": 1,
            "num_submodules": 1,
            "area": 519.3216,
            "sequential_area": 316.1088,
            "num_cells_by_type": {"bb_hard": 1, "blk": 1},
        },
        "\\blk": {
            "num_cells": 9,
            "num_submodules": 0,
            "area": 519.3216,
            "sequential_area": 316.1088,
            "num_cells_by_type": {
                _DFFQ_1: 4,
                "gf180mcu_fd_sc_mcu9t5v0__tiel": 1,
                _XOR2_2: 4,
            },
        },
    },
    "design": {
        "num_cells": 10,
        "num_submodules": 1,
        "area": 519.3216,
        "sequential_area": 316.1088,
    },
}

_BB_033 = {
    "modules": {
        "\\top": {"num_cells": 2, "num_cells_by_type": {"bb_hard": 1, "blk": 1}},
        "\\blk": {
            "num_cells": 9,
            "area": 462.8736,
            "num_cells_by_type": {
                _DFFQ_1: 4,
                "gf180mcu_fd_sc_mcu9t5v0__tiel": 1,
                _XOR2_1: 4,
            },
        },
    },
    "design": {"num_cells": 10, "area": 462.8736},
}

#: Combinational only: `top` instantiates `c1` twice. Yosys 0.67 writes
#: `sequential_area: 0.0` beside every `area`; Yosys 0.33 writes neither key
#: on the wrapper `top`.
_COMB_067 = {
    "modules": {
        "\\top": {
            "num_cells": 0,
            "num_submodules": 2,
            "area": 90.3168,
            "sequential_area": 0.0,
            "num_cells_by_type": {"c1": 2},
        },
        "\\c1": {
            "num_cells": 4,
            "num_submodules": 0,
            "area": 45.1584,
            "sequential_area": 0.0,
            "num_cells_by_type": {"gf180mcu_fd_sc_mcu9t5v0__clkinv_1": 4},
        },
    },
    "design": {
        "num_cells": 8,
        "num_submodules": 2,
        "area": 90.3168,
        "sequential_area": 0.0,
    },
}

_COMB_033 = {
    "modules": {
        "\\top": {"num_cells": 2, "num_cells_by_type": {"c1": 2}},
        "\\c1": {
            "num_cells": 4,
            "area": 45.1584,
            "num_cells_by_type": {"gf180mcu_fd_sc_mcu9t5v0__clkinv_1": 4},
        },
    },
    "design": {"num_cells": 8, "area": 90.3168},
}

#: `top` instantiates `lat`, whose only cell is an inferred latch that no
#: liberty cell maps. Yosys omits both area keys from a block with no
#: liberty-recognised cell, here `lat`'s.
_LAT_067 = {
    "modules": {
        "\\top": {
            "num_cells": 1,
            "num_submodules": 1,
            "area": 11.2896,
            "sequential_area": 0.0,
            "num_cells_by_type": {"gf180mcu_fd_sc_mcu9t5v0__tiel": 1, "lat": 1},
        },
        "\\lat": {
            "num_cells": 1,
            "num_submodules": 0,
            "num_cells_by_type": {"$_DLATCH_P_": 1},
        },
    },
    "design": {
        "num_cells": 2,
        "num_submodules": 1,
        "area": 11.2896,
        "sequential_area": 0.0,
    },
}

#: Yosys 0.33, `stat -json` with no liberty (no area on any block): `top2`
#: instantiates `upper`, `mid` and `leaf` once each; `upper` instantiates
#: `mid` twice; `mid` instantiates `leaf` three times and holds one `$_XOR_`.
_DEEP_033 = {
    "modules": {
        "\\leaf": {"num_cells": 1, "num_cells_by_type": {"$_NAND_": 1}},
        "\\mid": {"num_cells": 4, "num_cells_by_type": {"$_XOR_": 1, "leaf": 3}},
        "\\upper": {"num_cells": 2, "num_cells_by_type": {"mid": 2}},
        "\\top2": {
            "num_cells": 3,
            "num_cells_by_type": {"leaf": 1, "mid": 1, "upper": 1},
        },
    }
}

#: One flop and nothing else: the single-module shape of every flat design.
_FLAT = {
    "modules": {
        "\\gcd": {
            "num_cells": 335,
            "area": 2951.5808,
            "sequential_area": 1251.2,
            "num_cells_by_type": {
                "sky130_fd_sc_hd__xor2_1": 6,
                "sky130_fd_sc_hd__a211o_1": 1,
                "sky130_fd_sc_hd__dfrtp_1": 50,
            },
        }
    }
}
