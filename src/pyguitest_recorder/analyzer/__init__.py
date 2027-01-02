"""Grouping raw input into canonical events, and inferring synchronization."""

from .normalize import (
    MODIFIERS,
    HeldModifiers,
    Normalizer,
    NormalizerOptions,
    canonical_key,
    chord_matches,
    modifier_of,
    parse_chord,
)
from .sync import SyncOptions, infer_synchronization, strip_inferred

__all__ = [
    "MODIFIERS",
    "HeldModifiers",
    "modifier_of",
    "Normalizer",
    "NormalizerOptions",
    "canonical_key",
    "chord_matches",
    "parse_chord",
    "SyncOptions",
    "infer_synchronization",
    "strip_inferred",
]
