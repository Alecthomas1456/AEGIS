#!/usr/bin/env bash
#
# Fetch the RuView ESP32-S3 CSI firmware that AEGIS flashes onto its WiFi
# sensing nodes, and apply the AEGIS modifications.
#
# RuView (https://github.com/ruvnet/RuView) is MIT-licensed and ~900 MB. AEGIS
# uses one directory of it, so this does a shallow, sparse, blobless clone of
# just firmware/esp32-csi-node at a pinned commit. The clone lands in RuView/
# at the repo root, which is git-ignored — it is not part of this repository.
#
# Safe to re-run. Skips the clone if RuView/ already exists, and skips the
# patch if it is already applied.
#
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="$ROOT/RuView"
PATCH="$ROOT/third_party/ruview/aegis-firmware.patch"

# Pinned so a fresh checkout reproduces the firmware AEGIS was tested against.
# Bumping this means re-testing the patch and the flasher on real hardware.
REPO="https://github.com/ruvnet/RuView.git"
COMMIT="f850d46e9a92d3af50f1c2415c7c61d87f51c882"   # tag v1528
SUBDIR="firmware/esp32-csi-node"

echo ">>> AEGIS WiFi-sensing firmware setup"
echo "    upstream: $REPO @ ${COMMIT:0:12}"
echo "    subtree:  $SUBDIR"
echo "    dest:     $DEST"
echo ""

if ! command -v git >/dev/null 2>&1; then
  echo "!! git not found — install git and re-run." >&2
  exit 1
fi

if [ ! -d "$DEST/.git" ]; then
  if [ -e "$DEST" ]; then
    echo "!! $DEST exists but is not a git clone. Move it aside and re-run." >&2
    exit 1
  fi
  echo ">>> Cloning (blobless + sparse, no history)…"
  git clone --filter=blob:none --no-checkout --sparse "$REPO" "$DEST"
  git -C "$DEST" sparse-checkout set --no-cone "$SUBDIR"
  git -C "$DEST" checkout --detach "$COMMIT"
else
  echo ">>> RuView/ already present — checking the pinned commit is available…"
  if ! git -C "$DEST" cat-file -e "${COMMIT}^{commit}" 2>/dev/null; then
    git -C "$DEST" fetch --filter=blob:none origin "$COMMIT"
  fi
  have="$(git -C "$DEST" rev-parse HEAD)"
  if [ "$have" != "$COMMIT" ]; then
    echo "    HEAD is $have, expected $COMMIT."
    echo "    Leaving it alone — check out the pinned commit yourself if you"
    echo "    want the tested firmware:  git -C RuView checkout --detach $COMMIT"
  fi
fi

# --- AEGIS firmware modifications -------------------------------------------
# See third_party/ruview/README.md for what these change and why.
if [ ! -f "$PATCH" ]; then
  echo "!! Patch missing: $PATCH" >&2
  exit 1
fi

if git -C "$DEST" apply --reverse --check "$PATCH" >/dev/null 2>&1; then
  echo ">>> AEGIS firmware patch already applied."
elif git -C "$DEST" apply --check "$PATCH" >/dev/null 2>&1; then
  echo ">>> Applying AEGIS firmware patch…"
  git -C "$DEST" apply "$PATCH"
  echo "    applied."
else
  echo "!! The AEGIS firmware patch does not apply cleanly to this checkout." >&2
  echo "   Expected upstream commit $COMMIT." >&2
  echo "   Resolve by hand, or re-clone:  rm -rf RuView && $0" >&2
  exit 1
fi

# --- Verify the flasher has what it needs -----------------------------------
FW="$DEST/$SUBDIR"
missing=0
for f in \
  "$FW/release_bins/s3-adr110/esp32-csi-node.bin" \
  "$FW/release_bins/s3-adr110/bootloader.bin" \
  "$FW/release_bins/s3-adr110/partition-table.bin" \
  "$FW/release_bins/ota_data_initial.bin" \
  "$FW/provision.py" ; do
  if [ -f "$f" ]; then
    echo "    ✓ ${f#"$ROOT/"}"
  else
    echo "    ✗ ${f#"$ROOT/"}  (MISSING)"
    missing=1
  fi
done

echo ""
if [ "$missing" = "0" ]; then
  echo ">>> Done. AEGIS → Signals → Connect hardware can now flash an ESP32-S3."
else
  echo "!! Some firmware files are missing — the flash wizard will refuse to run." >&2
  exit 1
fi
