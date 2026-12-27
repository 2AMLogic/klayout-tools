"""Inclusive database-unit limits for KLayout region booleans."""

# A box touching either signed 32-bit endpoint can stall Region.merged().
BOOLEAN_COORD_MIN = -(2**31) + 1
BOOLEAN_COORD_MAX = 2**31 - 2

# A span beyond the signed 32-bit maximum can raise an error.
BOOLEAN_SPAN_MAX = 2**31 - 1
