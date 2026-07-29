"""Advertise the AEGIS backend on the LAN via mDNS/Bonjour.

ESP32-S3 sensor nodes browse for the ``_aegis-csi._tcp`` service and connect to
whatever IP+port it currently resolves to — so the board never depends on a
hardcoded IP. When the Mac's address changes (common on mesh/DHCP networks),
the node simply re-discovers it and reconnects. This is what makes the whole
system survive real-home network conditions without the user touching anything.

Best-effort: if zeroconf isn't installed or registration fails, AEGIS still
works — boards fall back to the IP baked in at flash time.
"""
from __future__ import annotations

import logging
import socket

log = logging.getLogger("aegis.sensors.discovery")

SERVICE_TYPE = "_aegis-csi._tcp.local."
SERVICE_NAME = "AEGIS._aegis-csi._tcp.local."


class MDNSAdvertiser:
    def __init__(self, ip: str, port: int):
        self.ip = ip
        self.port = port
        self._zc = None
        self._info = None

    def start(self) -> None:
        try:
            from zeroconf import ServiceInfo, Zeroconf

            self._zc = Zeroconf()
            self._info = ServiceInfo(
                SERVICE_TYPE,
                SERVICE_NAME,
                addresses=[socket.inet_aton(self.ip)],
                port=self.port,
                properties={"v": "1", "role": "csi-sink"},
                server="aegis.local.",
            )
            self._zc.register_service(self._info)
            log.info("mDNS advertising AEGIS at %s:%d (%s)", self.ip, self.port, SERVICE_TYPE)
        except Exception as e:  # noqa: BLE001
            log.warning("mDNS advertise unavailable (%s) — boards use baked-in IP", e)
            self._zc = None

    def stop(self) -> None:
        try:
            if self._zc and self._info:
                self._zc.unregister_service(self._info)
            if self._zc:
                self._zc.close()
        except Exception as e:  # noqa: BLE001
            log.debug("mDNS stop: %s", e)
        finally:
            self._zc = None
            self._info = None
