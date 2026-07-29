"""Hardware onboarding: detect, flash and provision real ESP32-S3 nodes.

The flasher generates a per-board ``secrets.h`` (WiFi creds + backend host +
node id + auth token), compiles the firmware with ``arduino-cli`` and uploads it
over USB. The WiFi password lives only in a temporary build dir that is wiped
afterward — it is never persisted to AEGIS config or logs.
"""
from .flasher import (
    Flasher,
    PortInfo,
    detect_ports,
    toolchain_status,
)

__all__ = ["Flasher", "PortInfo", "detect_ports", "toolchain_status"]
