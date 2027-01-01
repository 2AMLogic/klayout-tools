"""The refusal type shared by `scripts/ingest-canary.py` and its helpers."""

from __future__ import annotations


class IngestError(Exception):
    """Raised for any refusal/failure that must abort before writing files."""
