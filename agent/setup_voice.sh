#!/bin/bash
# Thin wrapper — real setup is cross-platform setup_voice.py
# (macOS + Windows). Kept so old instructions still work.
set -e
cd "$(dirname "$0")/.."
exec python3 agent/setup_voice.py
