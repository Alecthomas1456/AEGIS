"""WiFi CSI presence-sensing layer (ESP32-S3 nodes).

See ``source.py`` for the hardware reality this is scoped around. Phase 1 is
fully demoable with ``MockSensorSource`` — no hardware required.
"""
from .source import SensorReading, SensorSource, build_sensor_source

__all__ = ["SensorReading", "SensorSource", "build_sensor_source"]
