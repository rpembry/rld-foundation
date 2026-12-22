# Notifications

Open **Notifications** from the guest's application grid or run `rld-notices` in the guest. Search the inbox, mark a card read, or archive it. For older items use **Archive** or **All**. An update lights the refresh button without moving the page while you read. Archiving affects this history only. Use GNOME's calendar for a notification's live actions.

GNOME's Do Not Disturb setting starts on. Routine application banners stay quiet, and GNOME can still present critical banners. Lock-screen notifications start off. Applications determine their own urgency. This does not intercept app-specific popups, calls, browser dialogs, system OSDs or host notifications. Pushover delivery and its quiet hours are separate. The history has no network access requirement.

### From a guest script

Run as the guest desktop user. A local entry never sends a push, even when marked critical. Do not put secrets into a notice. The title appears in the process arguments. Pipe the body on standard input.

```bash
printf '%s\n' 'The export is ready to review.' |
  rld-notices add --source Jobs --title 'Export finished' --urgency normal
rld-notices list --search export --view all --json
```

Valid priorities are `low`, `normal`, `high`, and `critical`. List results default to the latest 40 inbox items. Use `--limit` and `--offset` for paging and `--view unread`, `--view archive`, or `--view all` for other views. Pass a numeric ID from the listing to `read`, `unread`, `archive`, `restore` or `delete`. Delete is permanent in this database.

### Scope and privacy

The GNOME Shell 51 extension observes notifications delivered to enabled tray sources and sends batches to a local helper over a pipe. It preserves source, time, urgency, title and plain text body. A transient notification keeps only source, time, urgency and a generic label. In-place updates replace the old text and reopen the card when content changes. No action callbacks or attachments are saved.

Standard notifications can contain sensitive text. The guest stores them until deletion in `$XDG_STATE_HOME/rld-notices/inbox.sqlite3`, normally `~/.local/state/rld-notices/inbox.sqlite3`. The directory is mode 0700 and the database is 0600. This is local plaintext, accessible to that account, guest root and anyone able to inspect its VM disk or snapshots. Keep it out of shared exports. No content is deliberately sent to the journal. A full disk, a disabled or incompatible extension, or abrupt shutdown before commit can lose events.

### Installation and checks

The guest provisioner runs `/opt/rld/desktop/install.sh` as root before first login. It uses Fedora's GNOME Shell, dconf, SQLite via Python, PyGObject and GTK 4. The defaults in `/etc/dconf/db/local.d/71-rld-notices` preserve the Fedora vendor extension list and remain user-adjustable. Existing per-user preferences can override the defaults.

In a graphical guest terminal, check the actual login with a synthetic message.

```bash
gnome-extensions info notices@rld.local
gsettings get org.gnome.desktop.notifications show-banners
notify-send -a Fixture 'Inbox check' 'An example with no private data'
rld-notices
```

Look for ACTIVE, false and a card searchable by Inbox check. To stop desktop ingestion run `gnome-extensions disable notices@rld.local`. Switch off Do Not Disturb in GNOME if you also want banners back. Re-enable the extension with `gnome-extensions enable notices@rld.local`. Existing history remains available either way.

From this source directory, `python3 test.py` exercises the CLI in a disposable state directory. `./test-shell` uses a separate headless GNOME 51 session, temporary home, software rendering and isolated bus. It checks native capture, replacement, bursts, transient redaction and GTK controls. It needs the GNOME tools, `dbus-run-session` and `notify-send`. Isolated desktop helper warnings can occur because there is no system bus, accessibility service, PipeWire or document portal in the fixture. The guest desktop keeps its normal services.
