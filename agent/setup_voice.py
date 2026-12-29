#!/usr/bin/env python3
"""One-time universal setup for Nantu's voice window.

Works on macOS and Windows (Pinaki, Dec 28, 2026: universal program).
Creates .venv-voice in the project root and installs:
  faster-whisper (ears), sounddevice+scipy (microphone),
  pyttsx3 (mouth: SAPI5 on Windows, NSSpeechSynthesizer on macOS).

Run from project root:
  macOS:   python3 agent/setup_voice.py
  Windows: py agent\\setup_voice.py
Then launch:
  macOS:   .venv-voice/bin/python3 agent/voice.py
  Windows: .venv-voice\\Scripts\\python.exe agent\\voice.py
First Talk press: OS microphone permission popup - click yes/allow.
"""
import subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENV = ROOT / ".venv-voice"
PACKAGES = ["faster-whisper", "sounddevice", "scipy", "pyttsx3"]

def venv_python():
    if sys.platform.startswith("win"):
        return VENV / "Scripts" / "python.exe"
    return VENV / "bin" / "python3"

def main():
    if not venv_python().exists():
        print("Creating", VENV)
        subprocess.check_call([sys.executable, "-m", "venv", str(VENV)])
    py = str(venv_python())
    subprocess.check_call([py, "-m", "pip", "install", "--upgrade", "pip"])
    subprocess.check_call([py, "-m", "pip", "install", *PACKAGES])
    print("\nVoice installed (ears + mouth). Launch Nantu with:")
    if sys.platform.startswith("win"):
        print(r"  .venv-voice\Scripts\python.exe agent\voice.py")
    else:
        print("  .venv-voice/bin/python3 agent/voice.py")
    print("First Talk press: allow microphone permission when asked.")

if __name__ == "__main__":
    main()
