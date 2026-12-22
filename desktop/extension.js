// GNOME 51. Observe Shell's tray after application policy, before its eviction
// limit. Do not take over org.freedesktop.Notifications or steal app actions.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const urgencyNames = ['low', 'normal', 'high', 'critical'];

export default class Notices extends Extension {
    enable() {
        this._sources = new Map();
        this._events = new Map();
        this._pending ??= new Map();
        const tray = Main.messageTray;
        this._added = tray.connect('source-added', (_, s) => this._watch(s));
        this._removed = tray.connect('source-removed', (_, s) => this._forget(s));
        for (const s of tray.getSources())
            this._watch(s);
    }

    disable() {
        Main.messageTray.disconnect(this._added);
        Main.messageTray.disconnect(this._removed);
        for (const source of this._sources.keys())
            this._forget(source);
        // Finish sending events already queued, even if disabled mid-batch.
    }

    _watch(source) {
        const add = source.connect('notification-added', (_, n) => this._track(n));
        const remove = source.connect('notification-removed', (_, n) => this._untrack(n));
        this._sources.set(source, [add, remove]);
        // GNOME may restore acknowledged GTK notifications at login.
        for (const n of source.notifications)
            this._track(n, !n.acknowledged);
    }

    _forget(source) {
        for (const id of this._sources.get(source) ?? [])
            source.disconnect(id);
        this._sources.delete(source);
        for (const n of source.notifications)
            this._untrack(n);
    }

    _track(n, save = true) {
        const key = GLib.uuid_string_random();
        // In-place updates to FDO notifications change datetime in Shell 51.
        const id = n.connect('notify::datetime', () => this._record(n, key));
        this._events.set(n, id);
        if (save)
            this._record(n, key);
    }

    _untrack(n) {
        const id = this._events.get(n);
        if (id)
            n.disconnect(id);
        this._events.delete(n);
    }

    _record(n, key) {
        const transient = n.isTransient;
        this._pending.set(key, {
            key,
            source: n.source.title || 'Desktop',
            title: transient ? 'Transient notification' : n.title || 'Notification',
            body: transient ? '' : n.body || '',
            markup: Boolean(n.useBodyMarkup),
            urgency: urgencyNames[n.urgency] || 'normal',
        });
        this._flush();
    }

    _flush() {
        if (this._writing || !this._pending.size)
            return;
        this._writing = true;
        const batch = [...this._pending.values()];
        this._pending.clear();
        try {
            // A single asynchronous writer drains bursts. Message text never
            // enters the command line, environment, journal or a shell command.
            const child = Gio.Subprocess.new(['/usr/local/bin/rld-notices', '_ingest'],
                Gio.SubprocessFlags.STDIN_PIPE | Gio.SubprocessFlags.STDERR_SILENCE);
            child.communicate_utf8_async(JSON.stringify(batch), null, (proc, result) => {
                try {
                    proc.communicate_utf8_finish(result);
                    if (!proc.get_successful())
                        console.error('Notification history write failed');
                } catch {
                    console.error('Notification history transfer failed');
                } finally {
                    this._writing = false;
                    this._flush();
                }
            });
        } catch {
            this._writing = false;
            console.error('Notification history helper unavailable');
        }
    }
}
