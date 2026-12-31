- **SG13G2 OSDI models are built for a generic CPU** (#12322):
  `scripts/fetch-sg13g2-sim-toolchain.sh` no longer targets the build host's
  own CPU, which could abort ngspice with `illegal instruction` on a host
  without the same extensions. Re-run it to rebuild an existing installation.
