"""AEGIS v2 intelligence layer.

Six subsystems over one SQLite database:

===============  ===========================================================
``store``        async accessors for the v2 tables (incidents, transcripts,
                 name evidence, appearance, vehicles, face views, modes)
``attributes``   clothing colour, face-covering, height, accessories
``audio``        mic capture → VAD → local transcription → name learning
``dossier``      everything known about one person, pure SQL
``plates``       plate region detection + OCR (RapidOCR / macOS Vision)
``face3d``       multi-view face aggregation, coverage, texture atlas
``vehicles``     vehicle records, colour, body type, plate linkage
===============  ===========================================================

:func:`capabilities` reports, per subsystem, whether it can actually run on
this machine and what to install if not — so the UI and the MCP server can
show the truth rather than a feature list.
"""
from __future__ import annotations

from typing import Any, Callable

from . import attributes as _attributes
from . import audio as _audio
from . import dossier as _dossier
from . import face3d as _face3d
from . import plates as _plates
from . import vehicles as _vehicles
from .attributes import AttributeExtractor, CoveringThresholds
from .audio import (
    AudioListener,
    AudioStatus,
    EnergyVad,
    NameSuggestion,
    Utterance,
    extract_names,
    is_plausible_name,
)
from .colors import describe_lab, name_for_lab
from .dossier import DossierBuilder
from .face3d import FaceModelBuilder, bin_for_pose, estimate_pose
from .plates import PlateReader, get_plate_reader, normalise_plate
from .store import IntelStore, new_incident_id, new_vehicle_id
from .vehicles import VehicleTracker

__all__ = [
    "AttributeExtractor",
    "AudioListener",
    "AudioStatus",
    "CoveringThresholds",
    "DossierBuilder",
    "EnergyVad",
    "FaceModelBuilder",
    "IntelStore",
    "NameSuggestion",
    "PlateReader",
    "Utterance",
    "VehicleTracker",
    "bin_for_pose",
    "capabilities",
    "describe_lab",
    "estimate_pose",
    "extract_names",
    "get_plate_reader",
    "is_plausible_name",
    "name_for_lab",
    "new_incident_id",
    "new_vehicle_id",
    "normalise_plate",
]

_SUBSYSTEMS: tuple[tuple[str, Callable[[], dict]], ...] = (
    ("store", lambda: {"available": True, "reason": None, "hint": None}),
    ("dossier", _dossier.capability),
    ("attributes", _attributes.capability),
    ("audio", _audio.capability),
    ("plates", _plates.capability),
    ("face3d", _face3d.capability),
    ("vehicles", _vehicles.capability),
)


def capabilities() -> dict[str, dict[str, Any]]:
    """``{subsystem: {available, reason, hint}}`` for every intel subsystem.

    Never raises: a subsystem whose probe itself blows up is reported as
    unavailable with the exception text, because an unanswered capability
    question must not take down the caller.
    """
    out: dict[str, dict[str, Any]] = {}
    for name, probe in _SUBSYSTEMS:
        try:
            result = probe()
        except Exception as exc:  # noqa: BLE001 - reported, not hidden
            result = {
                "available": False,
                "reason": f"capability probe raised {type(exc).__name__}: {exc}",
                "hint": None,
            }
        result.setdefault("available", False)
        result.setdefault("reason", None)
        result.setdefault("hint", None)
        out[name] = result
    return out
