# RLD Foundation

Build a personal Fedora 45 workstation in a VM, give it a screen, and keep the host available. The guest has its own home, a quiet desktop inbox and a reusable job runner. A read-only view of selected host folders and a host-side Pushover broker are optional.

This is an experimental recipe for a single trusted desktop owner. The goal is to make each change easy to inspect, reproduce and undo. The [companion example](https://github.com/rpembry/rld-example) shows choices you can change for your own installation. This repository works independently.

## How it fits together

| Component | What it does | Where to adapt it |
| --- | --- | --- |
| Image | Verifies Fedora media and builds a new disk in an isolated installer with networking disabled | [build](build) and [guest installer](guest/install) |
| Display | Connects a GTK viewer to QEMU over a private SPICE socket | [viewer](host/viewer) and [VM devices](host/start) |
| Files | Serves only selected folders through read-only bind mounts and virtiofsd | [export](host/export) and [folder list](host/home.folders) |
| Inbox | Saves GNOME notifications in the guest so they can be searched and archived | [desktop guide](desktop/README.md) |
| Jobs | Runs a Python job in an offline rootless container, with a lock, deadline, state and history | [script guide](lib/README.md) |
| Alerts | Accepts explicit guest requests over a virtual serial channel and queues them on the host | [notification guide](notify/README.md) |

The VM starts on demand. A separate user service can deliver queued alerts after the guest powers down. Each part can be reviewed before running the installer.

## Before you build

Use a Fedora 45 x86-64 GNOME host with working KVM, user systemd, unprivileged user namespaces, SELinux enforcing and a desktop owner with UID 1000. This version assumes one VM per desktop owner, a US keyboard, 4 vCPUs, 6 GiB of guest RAM and a 64 GiB sparse disk. Allow about 12 GiB initially for the installed guest and media, plus space for disk growth and independent rebuilds. Reserve loopback port 45222 for SSH and 45223 for a second build.

Check for the following Fedora packages and their dependencies before starting.

```sh
rpm -q qemu-system-x86 qemu-img qemu-audio-spice qemu-char-spice \
  qemu-ui-spice-core qemu-device-display-virtio-vga seabios-bin virtiofsd \
  bubblewrap spice-gtk3 python3-gobject gtk3 genisoimage gnupg2 gnupg2-verify \
  distribution-gpg-keys openssh-clients openssl curl desktop-file-utils tar
id -u
test -r /dev/kvm && test -w /dev/kvm && echo 'KVM accessible'
```

Use a permanent checkout in a path with only letters, digits, slash, period, hyphen or underscore. Run the following commands from its root as your ordinary desktop user. Review the source first. The host installer writes three user service definitions, a desktop entry and a launcher, so check for existing files named `rld-*.service`, `dev.rld.Viewer.desktop` and `~/.local/bin/rld` if you have used RLD before.

**Never run `guest/install` directly on your host.** It formats the blank virtual drive passed to the installer. The build checks the seed label, disk serial, capacity and empty signature table before partitioning. No host disk is attached to the installer.

## Try it

```sh
./check-offline
./create /path/to/Fedora-Workstation-Live-45-1.4.x86_64.iso
~/.local/bin/rld window
```

You can omit the ISO path to try the Fedora release download. Keep a verified copy for later builds, since release URLs can move. The public verification key comes from the host's `distribution-gpg-keys` package. The build checks the [signed checksum](media/Fedora-Workstation-45-1.4-x86_64-CHECKSUM) against fingerprint `4F50A6114CD5C6976A7F1179655A4B02F577861E` and verifies the image's SHA-256.

The installer defaults to the host login name and UTC. For a different guest name or clock, set the options before the initial build, for example `RLD_USER=desktop RLD_TIMEZONE=Europe/Paris ./create /path/to/ISO`. The user must be new to the guest. The job image defaults to UTC. Notification quiet hours have their own clock.

`./create` builds the disk, installs the user services, starts the VM, provisions the guest, builds the job image and checks first login. SELinux relabeling can take a few minutes. If interrupted, the builder preserves an existing disk. Check the last successful stage in [create](create) and resume with the remaining commands.

### Using the desktop

- Open **RLD Workstation** in Applications or run `rld` to use a secondary 1920 × 1080 display. With no matching second display it opens a window. Use `rld window` for the first input check.
- Click inside the viewer. Try ordinary text and shifted punctuation in a guest editor before relying on shortcuts. The VM uses the emulated PS/2 keyboard and a USB tablet. A second USB keyboard is omitted to avoid duplicate input paths. Physical devices and the clipboard remain on the host.
- Left Ctrl + left Alt releases input. Ctrl + Alt + F toggles full screen. Ctrl + Alt + G closes the viewer. Host shortcuts may take precedence. `rld leave` on the host closes the viewer independently of guest focus.
- The guest logs in automatically and retains its own lock screen. On the host, `rld password` in a private interactive terminal displays the generated initial password for the guest lock screen and sudo. Changing the password inside the guest does not update that file.
- In the guest, open **Notifications** to search and archive ordinary GNOME notices. Routine banners and lock-screen previews start disabled. Critical notifications can still appear. Try `rld-script run demo` twice and `rld-script history demo` to see a job carry state across runs.
- Host commands include `rld start`, `rld status`, `rld shell` and `rld admin`. The last one opens a guest root shell through pinned, key-only SSH. Run `rld stop` to shut down. Wait for `systemctl --user is-active rld-vm` to report inactive before copying the disk.

### Share one folder

The default [folder list](host/home.folders) is empty. With the VM stopped, start with a new, non-sensitive directory. Add one simple top-level directory name per line. For example, add `VMShare` for `~/VMShare`. The exporter accepts letters, digits, underscores and hyphens. Blank lines and comments starting with `#` are ignored. Missing paths, symlink roots and directories with external or nested mounts at startup are skipped.

Start the VM and look for **Host Home (read-only)** in Files, `~/Host` in Terminal or `/mnt/host`. Save edits to the guest home. **The guest can read and copy the contents of every shared tree, including nested dotfiles.** Avoid credentials, account stores, browser profiles, keys and private backups. The guest has network access through NAT. A read-only mount only prevents changes through that mount.

### Enable phone delivery when ready

Local desktop notices stay in the guest. Pushover needs separate owner-only configuration on the host. Put the policy in `~/.config/rld/notifications.json` and the two environment assignments for `PUSHOVER_API_TOKEN` and `PUSHOVER_USER_KEY` in `~/.config/rld/pushover.env`. Use a private directory with mode 0700 and regular files with mode 0600. Keep both files outside version control.

Here is an example policy with delivery initially disabled.

```json
{"enabled":false,"min_interval_seconds":300,"quiet_hours":{"timezone":"UTC","start":"22:00","end":"07:00"}}
```

Review `rld queue` before enabling the policy. A missing or disabled policy holds pending requests. Enabling it can release them. Explicit essential requests with a reason can bypass quiet hours. Any program able to access the guest's owner-only serial port can request this, so use only trusted applications. See the [broker guide](notify/README.md) for deferrals, testing and ambiguous delivery results.

## Independent rebuild

For a running installation use `rld admin 'bash /opt/rld/guest/check'` to check the guest and broker without sending a push. For a second build, allocate a separate disk and extra memory. From the checkout, run the following after the first installation.

```sh
(
  set -eu
  export RLD_DATA="$(mktemp -d "$HOME/.local/share/rld/check.XXXXXXXX")"
  echo "$RLD_DATA"
  ./build "$HOME/.local/share/rld/install/Fedora-Workstation-Live-45-1.4.x86_64.iso"
  ./verify-rebuild "$RLD_DATA"
)
```

The verifier uses restricted networking, a simulated broker and the current read-only folder list. It compares the installed package inventory and normalized job runtime layer against [two baseline hashes](media/baseline), runs a real container job and powers down. The test directory contains a disk and fresh keys. Protect it until you confirm shutdown and retire it.

### Evidence and limits

The original machine-specific build booted unattended and matched both hashes on two further clean installations. Tests included a blocked write through the share, a desktop notification surviving a reboot, a container job and simulated quiet-hour delivery. A physical keyboard issue was reported on the first desktop, so check input on your own setup. The portable version generalizes account creation, file sharing and notification policy. Its offline tests verify the Fedora signature, template rendering, job runner, broker and inbox. The generalized build also booted with an alternate username, UTC and no exported folders. Both baseline hashes matched. The notification check used a simulated worker. Live phone receipt remains untested.

For an optional input regression check, run `tests/keyboard` from the source tree. It needs GNU binutils, QEMU with TCG and a headless GNOME Shell. A separate compositor and disposable boot sector test 67 fixed characters through the viewer, including repeats and shifted symbols. In local tests the additional USB keyboard dropped input at short intervals, while the PS/2 configuration passed. This covers synthetic input through the viewer and virtual keyboard. Check your own physical keyboard separately. No input from the active desktop is needed.

Treat this as a pinned starting point. It contains Fedora's release packages, without later updates. Apply security updates before using the guest for real work. Retest GNOME Shell integration on major upgrades. Changes to packages or the runtime can require a new reviewed baseline.

### Recovery

The host stores the disk, keys, install media and console under `~/.local/share/rld/` and the broker queue under `~/.local/state/rld/notify/`. The guest stores its own files, script ledger and notification database. There is no separate guest disk encryption or scheduled backup. Regeneration produces fresh identities and credentials. Back up the stopped disk and keys together and stop the broker before copying queue state.

Inspect `journalctl --user -u rld-vm -u rld-home -u rld-notify` if boot fails. Check the saved GRUB entry and the actual kernel paths inside the installed guest. When retiring the VM, close the viewer, power it off cleanly, verify the services are inactive and use `systemctl --user disable --now rld-notify.service`. Preserve the data before removing launchers, user units or the checkout.
