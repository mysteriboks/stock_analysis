"""Declarative loader for the 9 preset scoring methodologies."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional

import yaml

from .schemas import ScoringModelSpec

_DEFAULT_PRESETS_PATH = (
    Path(__file__).resolve().parent.parent.parent / "config" / "scoring_presets.yaml"
)


def load_presets(path: Optional[Path] = None) -> Dict[str, ScoringModelSpec]:
    """Load and validate all preset models from ``config/scoring_presets.yaml``."""
    target = path or _DEFAULT_PRESETS_PATH
    raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    presets_raw = raw.get("presets") or {}
    out: Dict[str, ScoringModelSpec] = {}
    for preset_id, body in presets_raw.items():
        spec = ScoringModelSpec(id=str(preset_id), **body)
        out[str(preset_id)] = spec
    return out


def get_preset(preset_id: str, path: Optional[Path] = None) -> ScoringModelSpec:
    """Return a single preset model by ID, raising KeyError if unknown."""
    presets = load_presets(path)
    if preset_id not in presets:
        raise KeyError(f"Unknown scoring preset: {preset_id!r}")
    return presets[preset_id]
