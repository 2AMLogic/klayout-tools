- **The ASAP7 BSIM-CMG adapter reads an `M` card's `+` continuation lines**
  (#11203). A refused parameter such as `NF=` on a continuation line now fails
  the run instead of passing through and scaling the current, and a long card
  that KLayout's writer wrapped now adapts instead of being refused.
