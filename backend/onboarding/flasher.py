"""Detect, compile and flash ESP32-S3 boards over USB via arduino-cli.

Design choice: instead of a generic prebuilt binary + a serial provisioning
handshake, we *generate-compile-upload per board* — each node gets its WiFi
creds, backend host, node id and auth token baked into a generated secrets.h at
flash time. That removes the fragile second serial protocol entirely and means
the WiFi password only ever exists in a temp build dir that we wipe afterward.

All of this is blocking (subprocess + serial), so the API layer runs it in a
thread executor and streams ``progress_cb(stage, pct, msg)`` to the wizard.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("aegis.onboarding.flasher")

FIRMWARE_DIR = Path(__file__).parent / "firmware" / "aegis_csi_node"
FQBN = "esp32:esp32:esp32s3"
# RuView's proven prebuilt firmware (cloned into the repo). We flash its ESP32-S3
# release binaries with esptool — no build needed — then run its provision.py to
# set WiFi + the AEGIS sink IP/port. The board then streams on-device vitals.
_REPO_ROOT = Path(__file__).resolve().parents[2]
RUVIEW_FW_DIR = _REPO_ROOT / "RuView" / "firmware" / "esp32-csi-node"
RUVIEW_BINS = RUVIEW_FW_DIR / "release_bins" / "s3-adr110"
RUVIEW_OTADATA = RUVIEW_FW_DIR / "release_bins" / "ota_data_initial.bin"
RUVIEW_BUILD_BIN = RUVIEW_FW_DIR / "build" / "esp32-csi-node.bin"


def ruview_available() -> bool:
    return (
        (RUVIEW_BINS / "esp32-csi-node.bin").exists()
        and (RUVIEW_BINS / "bootloader.bin").exists()
        and (RUVIEW_FW_DIR / "provision.py").exists()
    )


def current_ruview_app_bin() -> Path:
    """App image to push for RuView OTA updates.

    OTA updates replace only the app partition, so prefer the repo-local ESP-IDF
    build when present. That lets field updates carry local firmware edits
    without disturbing the known-good bootloader, partition table, or NVS.
    """
    if RUVIEW_BUILD_BIN.exists():
        return RUVIEW_BUILD_BIN
    return RUVIEW_BINS / "esp32-csi-node.bin"
# The firmware version this build of AEGIS ships. Boards reporting an older
# version (via heartbeat) are prompted to update — older firmware lacks the
# steady-CSI / power-save / mDNS / self-heal fixes needed for live sensing.
CURRENT_FW = "esp32s3-1.7"
# ESP32-S3 flash layout (arduino-esp32 2.0.x): bootloader at 0x0 (not 0x1000
# like the classic ESP32), partition table 0x8000, boot_app0 0xe000, app 0x10000.
_BOOTLOADER_ADDR = "0x0"


def _arduino_data_dir() -> Path | None:
    for cand in (
        Path.home() / "Library" / "Arduino15",   # macOS
        Path.home() / ".arduino15",               # Linux
        Path.home() / ".config" / "arduino15",
    ):
        if (cand / "packages" / "esp32").exists():
            return cand
    return None


def _locate_esptool() -> str | None:
    data = _arduino_data_dir()
    if not data:
        return None
    hits = sorted((data / "packages" / "esp32" / "tools" / "esptool_py").glob("*/esptool"))
    return str(hits[-1]) if hits else None


def _locate_boot_app0() -> str | None:
    data = _arduino_data_dir()
    if not data:
        return None
    hits = sorted(
        (data / "packages" / "esp32" / "hardware" / "esp32").glob(
            "*/tools/partitions/boot_app0.bin"
        )
    )
    return str(hits[-1]) if hits else None

# USB vendor IDs commonly seen on ESP32-S3 dev boards: Espressif native-USB,
# Silicon Labs CP210x, WCH CH34x, FTDI.
_ESP_VIDS = {0x303A, 0x10C4, 0x1A86, 0x0403}

ProgressCb = Callable[[str, int, str], None]


@dataclass
class PortInfo:
    device: str
    description: str
    likely_esp32: bool


def _arduino_cli() -> Optional[str]:
    """Locate arduino-cli on PATH or in the repo-local tools dir.

    setup_firmware.sh installs it to ``<repo_root>/.tools/arduino-cli``. This
    file lives at ``<repo_root>/backend/onboarding/flasher.py`` so the repo root
    is parents[2]. We also probe the current working dir (the backend is usually
    launched from the repo root) and common system locations."""
    found = shutil.which("arduino-cli")
    if found:
        return found
    repo_root = Path(__file__).resolve().parents[2]
    candidates = [
        repo_root / ".tools" / "arduino-cli",
        Path.cwd() / ".tools" / "arduino-cli",
        Path.home() / ".local" / "bin" / "arduino-cli",
        Path("/opt/homebrew/bin/arduino-cli"),
        Path("/usr/local/bin/arduino-cli"),
    ]
    for cand in candidates:
        if cand.exists() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def detect_ports() -> list[PortInfo]:
    """List serial ports, flagging the ones that look like an ESP32 board."""
    try:
        from serial.tools import list_ports
    except Exception as e:  # noqa: BLE001
        log.warning("pyserial not available: %s", e)
        return []
    out: list[PortInfo] = []
    for p in list_ports.comports():
        vid = getattr(p, "vid", None)
        dev = p.device or ""
        # Skip obvious non-device pseudo-ports on macOS.
        if dev.startswith("/dev/cu.Bluetooth") or "debug-console" in dev:
            continue
        likely = (vid in _ESP_VIDS) or ("usbmodem" in dev) or ("usbserial" in dev)
        out.append(
            PortInfo(device=dev, description=p.description or "serial port", likely_esp32=bool(likely))
        )
    # ESP-looking ports first.
    out.sort(key=lambda x: (not x.likely_esp32, x.device))
    return out


def toolchain_status() -> dict:
    """What's installed — drives the wizard's 'run setup_firmware.sh' hint."""
    cli = _arduino_cli()
    core = False
    lib = False
    if cli:
        try:
            r = subprocess.run([cli, "core", "list"], capture_output=True, text=True, timeout=20)
            core = "esp32:esp32" in (r.stdout or "")
        except Exception:  # noqa: BLE001
            pass
        try:
            r = subprocess.run([cli, "lib", "list"], capture_output=True, text=True, timeout=20)
            lib = "ArduinoWebsockets" in (r.stdout or "")
        except Exception:  # noqa: BLE001
            pass
    try:
        import serial.tools.list_ports  # noqa: F401
        pyserial = True
    except Exception:  # noqa: BLE001
        pyserial = False
    try:
        import esptool  # noqa: F401
        esptool_ok = True
    except Exception:  # noqa: BLE001
        esptool_ok = False
    rv = ruview_available()
    return {
        "arduino_cli": bool(cli),
        "esp32_core": core,
        "lib_websockets": lib,
        "pyserial": pyserial,
        "ready": bool(cli and core and lib and pyserial),
        "firmware_present": FIRMWARE_DIR.exists(),
        # RuView (default) path: just needs its prebuilt bins + esptool + pyserial.
        "ruview_present": rv,
        "esptool": esptool_ok,
        "ruview_ready": bool(rv and esptool_ok and pyserial),
    }


class Flasher:
    def __init__(self):
        self.cli = _arduino_cli()

    def _write_secrets(self, build_dir: Path, creds: dict) -> None:
        tmpl = (FIRMWARE_DIR / "secrets.h.template").read_text()
        text = (
            tmpl.replace("{{SSID}}", _esc(creds["ssid"]))
            .replace("{{PASS}}", _esc(creds["password"]))
            .replace("{{HOST}}", _esc(creds["host"]))
            .replace("{{PORT}}", str(creds["port"]))
            .replace("{{NODE_ID}}", _esc(creds["node_id"]))
            .replace("{{TOKEN}}", _esc(creds["token"]))
            .replace("{{FW_VERSION}}", _esc(creds.get("fw_version", "esp32s3-1.0")))
        )
        (build_dir / "secrets.h").write_text(text)

    def _run(self, args: list[str], stage: str, base_pct: int, span: int, cb: ProgressCb) -> None:
        """Run a subprocess, forwarding output lines as progress."""
        log.info("flash %s: %s", stage, " ".join(args))
        proc = subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
        )
        seen = 0
        tail: list[str] = []
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            seen += 1
            tail.append(line)
            if len(tail) > 12:
                tail.pop(0)
            # Coarse progress: creep across the stage's span as output flows.
            pct = base_pct + min(span - 1, seen // 3)
            # Surface writer percentages from esptool if present.
            m = re.search(r"\((\d+)\s*%\)", line)
            if m and stage == "upload":
                pct = base_pct + int(int(m.group(1)) / 100 * span)
            cb(stage, min(99, pct), line[:160])
        proc.wait(timeout=5)
        if proc.returncode != 0:
            # Surface the actual tool error (e.g. esptool's "No serial data
            # received") instead of a bare exit code — the UI shows this.
            detail = _summarize_error("\n".join(tail), stage)
            raise RuntimeError(detail)

    def flash(self, port: str, creds: dict, cb: ProgressCb, download_mode: bool = False) -> None:
        """Compile firmware with baked-in creds and flash it to ``port``.

        We compile with arduino-cli, then flash with esptool DIRECTLY (rather
        than ``arduino-cli upload``) so we control the reset behaviour:

        - normal: ``--before default_reset`` (auto-enter download mode; works on
          the UART port and sometimes the native USB port)
        - download_mode=True: ``--before no_reset`` — the user has already put
          the board in download mode (hold BOOT, tap RESET, release BOOT), so we
          must NOT reset it (that's the bug in arduino-cli's upload: its
          default_reset kicked the board back out of download mode).

        Raises on failure; the API wrapper turns that into a progress error.
        """
        if not self.cli:
            raise RuntimeError(
                "arduino-cli not found — run ./setup_firmware.sh once to install the toolchain"
            )
        esptool = _locate_esptool()
        boot_app0 = _locate_boot_app0()
        if not esptool or not boot_app0:
            raise RuntimeError(
                "ESP32 flash tools missing — re-run ./setup_firmware.sh"
            )
        cb("prepare", 2, "Preparing firmware build…")
        build_dir = Path(tempfile.mkdtemp(prefix="aegis-fw-"))
        sketch_dir = build_dir / "aegis_csi_node"
        out_dir = build_dir / "out"
        try:
            # Copy the sketch into a temp dir so the generated secrets.h (with
            # the WiFi password) never lands in the repo.
            shutil.copytree(FIRMWARE_DIR, sketch_dir)
            self._write_secrets(sketch_dir, creds)
            cb("compile", 8, "Compiling firmware (first build can take a minute)…")
            self._run(
                [self.cli, "compile", "--fqbn", FQBN, "--output-dir",
                 str(out_dir), str(sketch_dir)],
                "compile", 8, 52, cb,
            )
            # Locate the three build artifacts (names follow the sketch).
            def _one(suffix: str) -> str:
                hits = list(out_dir.glob(f"*{suffix}"))
                if not hits:
                    raise RuntimeError(f"build output missing {suffix}")
                return str(hits[0])

            app = _one(".ino.bin")
            bootloader = _one(".ino.bootloader.bin")
            partitions = _one(".ino.partitions.bin")

            reset = "no_reset" if download_mode else "default_reset"
            # A slower baud is far more reliable than arduino's 921600 default,
            # especially on the native USB-Serial-JTAG port.
            baud = "115200"

            def esptool_args(p: str) -> list[str]:
                return [
                    esptool, "--chip", "esp32s3", "--port", p, "--baud", baud,
                    "--before", reset, "--after", "hard_reset",
                    "--connect-attempts", "5",
                    "write_flash", "-z",
                    "--flash_mode", "keep", "--flash_freq", "keep", "--flash_size", "keep",
                    _BOOTLOADER_ADDR, bootloader,
                    "0x8000", partitions,
                    "0xe000", boot_app0,
                    "0x10000", app,
                ]

            # The native USB-Serial-JTAG port re-enumerates when the board
            # enters download mode — the originally-selected /dev path can go
            # stale or briefly busy. So on an open/connect failure we re-scan for
            # the current board port and retry a couple of times.
            last_err: Exception | None = None
            cur_port = port
            for attempt in range(3):
                if attempt > 0:
                    time.sleep(1.5)
                    cands = [p.device for p in detect_ports() if p.likely_esp32] or [
                        p.device for p in detect_ports()
                    ]
                    if cands:
                        cur_port = cands[0]
                    cb("upload", 62, f"Re-detecting board on {cur_port}…")
                else:
                    cb("upload", 60,
                       "Flashing (download mode)…" if download_mode else f"Flashing {cur_port}…")
                try:
                    self._run(esptool_args(cur_port), "upload", 60, 38, cb)
                    last_err = None
                    break
                except RuntimeError as e:
                    last_err = e
                    m = str(e).lower()
                    # Retry only the transient port problems (re-enumeration /
                    # busy). A genuine "no download mode" needs user action.
                    if "serial port" in m or "could not open" in m or "busy" in m:
                        continue
                    raise
            if last_err is not None:
                raise last_err
            cb("done", 100, "Flashed — unplug and power it from any USB charger.")
        finally:
            # Wipe the build dir (and the password inside secrets.h) no matter what.
            shutil.rmtree(build_dir, ignore_errors=True)

    def flash_ruview(self, port: str, creds: dict, cb: ProgressCb, download_mode: bool = False) -> None:
        """Flash RuView's prebuilt ESP32-S3 firmware + provision it to AEGIS.

        Two steps, both via the venv's esptool (which provision.py also uses):
          1. write_flash the release binaries (bootloader/partition/ota/app)
          2. run RuView's provision.py to write WiFi + AEGIS sink IP/port/node-id
             into NVS (edge-tier 2 = on-device presence/breathing/heart/fall).
        The WiFi password is passed to provision.py and never stored by AEGIS.
        """
        import sys

        if not ruview_available():
            raise RuntimeError(
                "RuView firmware not found — expected RuView/firmware/esp32-csi-node/release_bins/"
            )
        py = sys.executable
        reset = "no-reset" if download_mode else "default-reset"
        cb("compile", 10, "Using RuView prebuilt firmware (no build needed)…")
        cb("upload", 18, f"Flashing RuView firmware to {port}…")
        self._run(
            [
                py, "-m", "esptool", "--chip", "esp32s3", "--port", port,
                "--baud", "460800", "--before", reset, "--after", "hard-reset",
                "--connect-attempts", "5", "write_flash",
                "0x0", str(RUVIEW_BINS / "bootloader.bin"),
                "0x8000", str(RUVIEW_BINS / "partition-table.bin"),
                "0xf000", str(RUVIEW_OTADATA),
                "0x20000", str(RUVIEW_BINS / "esp32-csi-node.bin"),
            ],
            "upload", 18, 50, cb,
        )
        cb("provision", 70, "Provisioning WiFi + AEGIS address…")
        prov = [
            py, str(RUVIEW_FW_DIR / "provision.py"),
            "--port", port, "--baud", "460800",
            "--ssid", creds["ssid"], "--password", creds.get("password", ""),
            "--target-ip", creds["host"],
            "--target-port", str(creds.get("ruview_port", 5005)),
            "--node-id", str(creds.get("ruview_node_id", 1)),
            "--edge-tier", "2",
        ]
        # Bake the OTA pre-shared key so future updates can go over WiFi (no USB).
        if creds.get("ota_psk"):
            prov += ["--ota-psk", creds["ota_psk"]]
        self._run(prov, "provision", 70, 28, cb)
        cb("done", 100, "Flashed RuView firmware — unplug and power it on the wall.")


def _esc(s: str) -> str:
    """Escape a value for safe inclusion in a C string literal."""
    return str(s).replace("\\", "\\\\").replace('"', '\\"')


def _summarize_error(output: str, stage: str) -> str:
    """Turn raw tool output into a short, actionable message for the UI."""
    low = output.lower()
    if stage == "upload" and (
        "no serial data received" in low
        or "failed to connect" in low
        or "wrong boot mode" in low
    ):
        return (
            "Board didn't enter download mode. Put it in flashing mode: hold the "
            "BOOT button, tap RESET (or EN) once, then release BOOT — and try "
            "again. If it still fails, plug the USB-C cable into the board's "
            "other port (the UART port)."
        )
    if "permission denied" in low or "could not open" in low or "busy" in low:
        return (
            "Can't open the serial port — close the Arduino IDE / any serial "
            "monitor using it, then try again."
        )
    if "no such file" in low and "port" in low:
        return "That serial port disappeared — re-scan and pick the board again."
    # Fall back to the last meaningful line of tool output.
    lines = [l for l in output.splitlines() if l.strip()]
    return lines[-1] if lines else f"{stage} failed"
