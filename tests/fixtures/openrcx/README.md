# openrcx fixture (issue #12076)

`routed.def` is a small routed sky130A design (six `sky130_fd_sc_hd` cells,
ten signal nets) for the live OpenRCX test in
`tests/test_extract_openrcx_live.py`. It is committed so that test does not
have to route it on every run.

Generated with OpenROAD `26Q3-1510-g6cb3f2b704` from
`defs.buffered` in `../sta_clock_propagation/captures.json`, against the
sky130A `nom` tech LEF and `sky130_fd_sc_hd.lef`:

```tcl
set_thread_count 1
read_lef  <sky130_fd_sc_hd__nom.tlef>
read_lef  <sky130_fd_sc_hd.lef>
read_def  buffered.def
initialize_floorplan -die_area {0 0 100 100} -core_area {5 5 95 95} -site unithd
make_tracks
place_pins -hor_layers met3 -ver_layers met2
global_placement -density 0.3
detailed_placement
set_routing_layers -signal met1-met5
global_route
detailed_route
write_def routed.def
```

The PDK's LEFs and OpenRCX rules files are resolved from the sky130A install
(`PDK_ROOT`), not vendored.
