#!/bin/bash
# Runs the local InkyPi checkout in dev mode (mock display, port 8080) with this plugin installed.
cd "$(dirname "$0")/../_work/InkyPi" || exit 1
exec ../venv/bin/python -u src/inkypi.py --dev
