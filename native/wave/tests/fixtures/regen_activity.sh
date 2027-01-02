#!/bin/sh
# Regenerate the `activity*` fixtures from activity.v with Icarus Verilog
# (issue #12585). Run from this directory; see README.md.
set -eu
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
here=$(pwd)
cd "$work"
iverilog -o vcd.vvp "$here/activity.v"
iverilog -DFST -o fst.vvp "$here/activity.v"
iverilog -DDUMPOFF -o off_vcd.vvp "$here/activity.v"
iverilog -DDUMPOFF -DFST -o off_fst.vvp "$here/activity.v"
vvp -n vcd.vvp >/dev/null && cp activity.vcd "$here/activity.vcd"
vvp -n fst.vvp -fst >/dev/null && cp activity.fst "$here/activity.fst"
vvp -n fst.vvp -fst-space >/dev/null && cp activity.fst "$here/activity_wrapped.fst"
vvp -n off_vcd.vvp >/dev/null && cp activity.vcd "$here/activity_dumpoff.vcd"
vvp -n off_fst.vvp -fst >/dev/null && cp activity.fst "$here/activity_dumpoff.fst"
iverilog -DDUMPOFF -DDUMPALL -o all_vcd.vvp "$here/activity.v"
iverilog -DDUMPOFF -DDUMPALL -DFST -o all_fst.vvp "$here/activity.v"
vvp -n all_vcd.vvp >/dev/null && cp activity.vcd "$here/activity_dumpall.vcd"
vvp -n all_fst.vvp -fst >/dev/null && cp activity.fst "$here/activity_dumpall.fst"
iverilog -o top_vcd.vvp "$here/activity_top.v"
iverilog -DFST -o top_fst.vvp "$here/activity_top.v"
vvp -n top_vcd.vvp >/dev/null && cp activity_top.vcd "$here/activity_top.vcd"
vvp -n top_fst.vvp -fst >/dev/null && cp activity_top.fst "$here/activity_top.fst"
iverilog -o flush_vcd.vvp "$here/activity_flush.v"
iverilog -DFST -o flush_fst.vvp "$here/activity_flush.v"
vvp -n flush_vcd.vvp >/dev/null && cp activity_flush.vcd "$here/activity_flush.vcd"
vvp -n flush_fst.vvp -fst >/dev/null && cp activity_flush.fst "$here/activity_flush.fst"
