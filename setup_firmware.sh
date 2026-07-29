#!/usr/bin/env bash
#
# One-time toolchain setup for flashing the AEGIS WiFi sensor nodes (ESP32-S3).
# After this runs, the Signals tab → "Connect hardware" wizard can compile and
# upload firmware to a board over USB with no further setup.
#
# Installs:
#   - arduino-cli            (into .tools/ if not already on PATH)
#   - esp32 board core 2.0.x (its CSI config struct matches our firmware)
#   - ArduinoWebsockets lib  (the node's WebSocket client)
#
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOOLS="$ROOT/.tools"
mkdir -p "$TOOLS"

# Pinned esp32 core: 2.0.17 uses ESP-IDF 4.4, whose wifi_csi_config_t matches
# the field names in aegis_csi_node.ino (lltf_en/htltf_en/…). Core 3.x changed
# this struct, so we pin to avoid a compile break.
ESP32_CORE_VERSION="2.0.17"

# --- locate or install arduino-cli ------------------------------------------
if command -v arduino-cli >/dev/null 2>&1; then
  CLI="$(command -v arduino-cli)"
elif [ -x "$TOOLS/arduino-cli" ]; then
  CLI="$TOOLS/arduino-cli"
else
  echo ">>> Installing arduino-cli into $TOOLS"
  # Official installer; BINDIR controls where the binary lands.
  curl -fsSL https://raw.githubusercontent.com/arduino/arduino-cli/master/install.sh \
    | BINDIR="$TOOLS" sh
  CLI="$TOOLS/arduino-cli"
fi
echo ">>> arduino-cli: $CLI"
"$CLI" version

# --- board core --------------------------------------------------------------
echo ">>> Configuring ESP32 board index"
"$CLI" config init --overwrite >/dev/null 2>&1 || true
"$CLI" config add board_manager.additional_urls \
  https://raw.githubusercontent.com/espressif/arduino-esp32/gh-pages/package_esp32_index.json \
  >/dev/null 2>&1 || true
"$CLI" core update-index
echo ">>> Installing esp32:esp32@$ESP32_CORE_VERSION (this is a large download, be patient)"
"$CLI" core install "esp32:esp32@$ESP32_CORE_VERSION"

# --- library -----------------------------------------------------------------
echo ">>> Installing ArduinoWebsockets library"
"$CLI" lib install "ArduinoWebsockets"

echo ""
echo "✅ Firmware toolchain ready."
echo "   Open AEGIS → Signals → Connect hardware, plug in an ESP32-S3, and flash."
if ! command -v arduino-cli >/dev/null 2>&1; then
  echo "   (arduino-cli was installed to $TOOLS — AEGIS finds it there automatically.)"
fi
