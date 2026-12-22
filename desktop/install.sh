#!/bin/bash
# Fresh guest only. Run before the first graphical login.
set -euo pipefail
cd /opt/rld/desktop
/usr/bin/python3 -c 'import sqlite3, gi; gi.require_version("Gtk", "4.0"); from gi.repository import Gtk'
extension=/usr/share/gnome-shell/extensions/notices@rld.local
install -d -m 0755 "$extension" /usr/local/bin /etc/dconf/db/local.d
install -m 0644 metadata.json extension.js "$extension/"
install -m 0644 dev.rld.Notices.desktop /usr/share/applications/
install -m 0755 rld-notices /usr/local/bin/rld-notices
# Preserve Fedora's default Shell extensions on this particular build.
enabled=$(GSETTINGS_BACKEND=memory /usr/bin/python3 - <<'PY'
from gi.repository import Gio, GLib
settings = Gio.Settings.new('org.gnome.shell')
extensions = list(dict.fromkeys([*settings.get_strv('enabled-extensions'), 'notices@rld.local']))
print(GLib.Variant('as', extensions).print_(False))
PY
)
cat > /etc/dconf/db/local.d/71-rld-notices <<CONF
[org/gnome/shell]
enabled-extensions=$enabled

[org/gnome/desktop/notifications]
show-banners=false
show-in-lock-screen=false
CONF
dconf update
