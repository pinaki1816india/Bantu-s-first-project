#!/usr/bin/env python3
"""Harmless demo script: prints a greeting and lists project files. Writes nothing."""
import os
import platform
from datetime import datetime
from pathlib import Path

root = Path(__file__).resolve().parent.parent
print("Hello from the local agent demo!")
print("Time:", datetime.now().astimezone().isoformat(timespec="seconds"))
print("Python:", platform.python_version())
print("Project files:", ", ".join(sorted(os.listdir(root))))
