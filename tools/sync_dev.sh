#!/bin/bash
# Copies the plugin into the local InkyPi checkout (what "inkypi plugin install" does, without git).
cd "$(dirname "$0")/.." || exit 1
rsync -a --delete --exclude .git --exclude __pycache__ clipcloud_image/ _work/InkyPi/src/plugins/clipcloud_image/
