- **The ASAP7 BSIM-CMG OSDI module is built for a generic CPU** (#12325):
  `scripts/fetch-asap7-sim-toolchain.sh` no longer targets the build host's
  own CPU, which could abort ngspice with `illegal instruction` on a host
  without the same extensions. Re-run it to rebuild an existing installation.
