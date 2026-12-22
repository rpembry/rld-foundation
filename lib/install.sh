#!/bin/sh
set -eu
# Reinstall after updating the payload at /opt/rld/lib.
cd /opt/rld/lib
test -f rld.py && test -f runner.py && test -f runtime.py
install -d -m 0755 /usr/local/bin
chmod 0755 runner.py
ln -sfn /opt/rld/lib/runner.py /usr/local/bin/rld-script
