#!/bin/bash
# Build AirMan for Linux (the machine's own processor: x64 or arm64).
#
# Works on any Linux and in WSL on Windows. Needs curl and binutils
# (sudo apt install binutils). Python 3.12 comes from uv, so the system Python
# does not matter; an old distribution (WSL Ubuntu 18.04, glibc 2.27) gives a
# program that runs on almost every Linux.
#
#   bash scripts/build-linux.sh          -> dist/AirMan-linux-<arch>.tar.gz
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="${AIRMAN_BUILD_DIR:-$HOME/.airman-build}"
UV_VERSION="0.13.2"
# SHA-256 of the uv download, from the uv release (checked before it runs).
case "$(uname -m)" in
  x86_64) ARCH=x64; UV_ARCH=x86_64
    UV_SHA256="aba5d9e0af3662ee85772c5da147c3824cd6728a50bce6c507ae20672df7e83e" ;;
  aarch64|arm64) ARCH=arm64; UV_ARCH=aarch64
    UV_SHA256="b7444ae484d951d856b1ea0bae8224bf0ea856e9cefe8bd67c6d3f5d98375c78" ;;
  *) echo "Unsupported processor: $(uname -m)" >&2; exit 1 ;;
esac
command -v objdump > /dev/null || { echo "Please install binutils first (sudo apt install binutils)" >&2; exit 1; }

mkdir -p "$WORK"
cd "$WORK"
if [ ! -x ./uv ]; then
  curl -LsSf -o uv.tar.gz \
    "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$UV_ARCH-unknown-linux-musl.tar.gz"
  echo "$UV_SHA256  uv.tar.gz" | sha256sum -c --quiet - \
    || { echo "uv download does not match its checksum" >&2; rm -f uv.tar.gz; exit 1; }
  tar xzf uv.tar.gz --strip-components=1
  rm uv.tar.gz
fi
[ -d venv ] || ./uv venv --python 3.12 venv -q

# Build from a copy on the Linux file system (faster and no Windows permissions in WSL).
rm -rf src
mkdir src
for f in airman tests airman_app.py build.py airman-icons requirements-build.txt; do
  cp -r "$REPO/$f" src/
done
find src -name __pycache__ -prune -exec rm -rf {} +
./uv pip install -q --python venv/bin/python --require-hashes -r src/requirements-build.txt

cd src
../venv/bin/python -m unittest discover -s tests
../venv/bin/python build.py
mkdir -p "$REPO/dist"
tar -czf "$REPO/dist/AirMan-linux-$ARCH.tar.gz" -C dist AirMan
echo "Built $REPO/dist/AirMan-linux-$ARCH.tar.gz"
