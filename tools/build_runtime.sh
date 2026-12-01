#!/bin/sh
# Builds runtime/: a self-contained ARM (armhf) Python 3.12 with Google Bumble
# for the Kindle, from Ubuntu 24.04 armhf packages and PyPI wheels.
#
# Needs an Ubuntu 24.04 host with armhf in its package sources:
#   dpkg --add-architecture armhf  (+ ports.ubuntu.com for armhf), apt-get update
# Usage: tools/build_runtime.sh <work-dir> <plugin-dir>
#
# Layout (the Kindle's /mnt/us is FAT32: no symlinks, so files are copied):
#   runtime/lib/                  every shared library + ld-linux-armhf.so.3
#   runtime/usr/bin/python3.12
#   runtime/usr/lib/python3.12/   standard library (trimmed)
#   runtime/usr/lib/python3/dist-packages/   bumble, cryptography, cffi, ...
set -eu
TOOLS="$(cd "$(dirname "$0")" && pwd)"
WORK="$1"
OUT="$(cd "$2" && pwd)/runtime"
PKGS="python3.12-minimal libpython3.12-minimal libpython3.12-stdlib libc6 libssl3t64 libffi8
  zlib1g libexpat1 libbz2-1.0 liblzma5 libgcc-s1 libstdc++6 python3-cffi-backend libuuid1 libzstd1"

mkdir -p "$WORK/debs" "$WORK/root"
cd "$WORK/debs"
for p in $PKGS; do apt-get download "$p:armhf"; done
for d in *.deb; do dpkg-deb -x "$d" "$WORK/root"; done
R="$WORK/root"

# Python packages: Bumble without its USB/websocket transports (not needed
# for /dev/stpbt), cryptography as an armv7 wheel, cffi matching Ubuntu's backend
DP="$R/usr/lib/python3/dist-packages"
mkdir -p "$DP"
pip install -q --target "$DP" --no-deps --only-binary=:all: --platform manylinux_2_31_armv7l \
  --python-version 3.12 --implementation cp "cryptography==50.0.2"
# the versions tested on the Kindle
pip install -q --target "$DP" --no-deps "bumble==0.0.236" "cffi==1.16.0" "pycparser==3.12" "pyee==16.1.0" \
  "typing_extensions==4.16.0" "platformdirs==4.14.9"
find "$DP" -name "*x86_64*" -delete    # pip's host copy of _cffi_backend
cp "$R"/usr/lib/python3/dist-packages/_cffi_backend.cpython-312-arm-linux-gnueabihf.so "$DP"/ 2>/dev/null || true

rm -rf "$OUT"
mkdir -p "$OUT/lib" "$OUT/usr/bin" "$OUT/usr/lib"
cp -L "$R"/usr/lib/arm-linux-gnueabihf/*.so* "$OUT/lib/" 2>/dev/null || true
cp -L "$R/usr/lib/arm-linux-gnueabihf/ld-linux-armhf.so.3" "$OUT/lib/"
cp -L "$R/usr/bin/python3.12" "$OUT/usr/bin/"
cp -rL "$R/usr/lib/python3.12" "$OUT/usr/lib/"
mkdir -p "$OUT/usr/lib/python3"
cp -rL "$DP" "$OUT/usr/lib/python3/"

# trim what a Bluetooth service never uses
S="$OUT/usr/lib/python3.12"
rm -rf "$S/test" "$S/idlelib" "$S/tkinter" "$S/turtledemo" "$S/ensurepip" "$S/lib2to3" \
  "$S/pydoc_data" "$S/config-3.12-arm-linux-gnueabihf" "$S/venv" "$S/turtle.py"
find "$OUT" -name "__pycache__" -type d -prune -exec rm -rf {} +
find "$OUT" -name "tests" -type d -path "*dist-packages*" -prune -exec rm -rf {} +
rm -rf "$OUT/usr/lib/python3/dist-packages/bumble/apps" "$OUT/usr/lib/python3/dist-packages/bin"
du -sh "$OUT"

# Pack the pure-Python code into two zips (python312.zip is on Python's default
# path; packages.zip is added by run.sh), compiled by the target Python itself
# (under qemu-arm when building on x86). Far fewer files survive copying to the
# Kindle better: file managers have been seen dropping folders.
PY="qemu-arm -L $OUT $OUT/usr/bin/python3.12"
[ "$(uname -m)" = "armv7l" ] && PY="$OUT/usr/bin/python3.12"
PYTHONHOME="$OUT/usr" $PY "$TOOLS/pack_runtime.py" "$OUT"
find "$OUT" -type f | wc -l
du -sh "$OUT"
