v {xschem version=3.4.7 file_version=1.2}
G {}
K {type=subcircuit
format="@name @pinlist @symname"
template="name=x1"}
V {}
S {}
E {}
N 100 0 280 0 {lab=VIN}
C {devices/ipin.sym} 100 0 0 0 {name=p1 lab=VIN}
C {devices/lab_wire.sym} 200 0 0 0 {name=l1 lab=VIN}
C {badge.sym} 300 0 3 1 {name=R9 value=9k1}
C {devices/opin.sym} 500 0 2 0 {name=p2 lab=VOUT}
N 320 0 500 0 {lab=VOUT}
