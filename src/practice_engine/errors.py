from __future__ import annotations


class EngineError(Exception):
    """The model could not produce a usable answer (refusal, bad output after retries, upstream failure)."""
