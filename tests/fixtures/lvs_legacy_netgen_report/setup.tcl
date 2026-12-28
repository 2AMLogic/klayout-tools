permute default
property default
foreach dev {sky130_fd_pr__nfet_01v8 sky130_fd_pr__pfet_01v8_hvt} {
    permute "-circuit1 $dev" 1 3
    permute "-circuit2 $dev" 1 3
    property "-circuit1 $dev" tolerance {w 0.01} {l 0.01}
    property "-circuit2 $dev" tolerance {w 0.01} {l 0.01}
    property "-circuit1 $dev" delete as ad ps pd
    property "-circuit2 $dev" delete as ad ps pd
}
