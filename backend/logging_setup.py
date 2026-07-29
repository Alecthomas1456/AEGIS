"""Tiny logging helper - keep messages readable in the console."""
from __future__ import annotations

import logging
import os
import sys
import warnings


def quiet_third_party_noise() -> None:
    """Silence harmless, scary-looking deprecation spam from ML libs so the
    AEGIS console shows our logs, not protobuf/insightface/mediapipe chatter.
    Call this as early as possible, before those libraries are imported."""
    # protobuf: "SymbolDatabase.GetPrototype() is deprecated"
    warnings.filterwarnings(
        "ignore", category=UserWarning, module=r"google\.protobuf.*"
    )
    # insightface: "estimate is deprecated since version 0.26"
    warnings.filterwarnings(
        "ignore", category=FutureWarning, module=r"insightface.*"
    )
    warnings.filterwarnings("ignore", category=DeprecationWarning)
    # MediaPipe / absl / TF-Lite write a wall of C++ INFO lines to stderr.
    # These env vars quiet them; harmless if the libs aren't present.
    os.environ.setdefault("GLOG_minloglevel", "2")     # absl/glog: warnings+ only
    os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")  # TF-Lite: errors only


def setup_logging(level: str = "INFO") -> None:
    quiet_third_party_noise()
    fmt = "%(asctime)s.%(msecs)03d %(levelname)-5s [%(name)s] %(message)s"
    logging.basicConfig(
        level=level,
        format=fmt,
        datefmt="%H:%M:%S",
        stream=sys.stdout,
        force=True,
    )
    # Tame noisy libs
    for noisy in ("httpx", "websockets", "google", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
