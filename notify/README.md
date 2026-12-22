# Pushover for the private Fedora VM

The host user service owns the queue and HTTPS connection. A guest program
can request a notification through a private virtual serial port. It has no need
for the host's credentials, shared history file or Pushover account settings.

## Host commands

Run these commands from this directory as the desktop owner. The normal service
uses the first command with the absolute path to `notify.py`.

```sh
/usr/bin/python3 -IB notify.py serve
/usr/bin/python3 -IB notify.py status
/usr/bin/python3 -IB notify.py status --details
```

The status command prints recent queue records and the current host policy.
Times in the queue are Unix seconds. The detailed view also shows the sanitized
messages and the reason for each essential request. Keep this output private.
The foreground server can send real notifications, including pending ones.
Stop it to pause delivery. Restarting it preserves pending requests. A stopped
server cannot accept new submissions.

## Offline verification

```sh
/usr/bin/python3 -IB test_notify.py
/usr/bin/python3 -IB notify.py status --dry-run
```

For an isolated foreground simulation, use
`XDG_RUNTIME_DIR="$(mktemp -d)" /usr/bin/python3 -IB notify.py serve --dry-run`.
Point the test client at the same temporary runtime directory. Dry mode uses
`dry-run.sqlite3` and marks eligible requests `simulated`. The real worker
never opens that queue. No Pushover key or network access is needed. Use one
worker per mode. Running two processes with the same runtime directory is
blocked by a lock.

## Quiet hours and exceptions

The broker checks the owner-only policy at
`~/.config/rld/notifications.json` on submission and again
before delivery. Quiet hours use the configured local time zone. The worker holds
ordinary requests until that window closes. An explicitly disabled, absent or invalid policy
holds all requests, including essential ones. An explicit JSON null for the
quiet window turns off the time restriction.

An essential request requires `essential: true` and a nonblank reason. It
bypasses the quiet window at [Pushover priority 1](https://pushover.net/api#priority)
without emergency repeats. The reason stays local. The two priority classes
independently observe the host's minimum interval, five minutes by default,
so a routine alert cannot delay a first essential alert. This limit is local
to this worker. Other host senders keep their existing behavior.

Access to the port grants permission to send a push, including an essential
push. Reserve the virtual serial device for the trusted owner and root. Do
not expose it to untrusted programs, other guests or network listeners.
Keep the host code, its imported libraries and queue outside guest-writable
folders.

## Transport contract

Connect to `$XDG_RUNTIME_DIR/rld/notify.sock` with an AF_UNIX stream socket.
The directory is private, the socket is mode 0600 and the worker checks the
peer UID. Send one UTF-8 JSON object per line, up to 8192 bytes before the
newline. Each line gets one JSON reply. A separate `{"action":"health"}` query checks connectivity and policy status without scheduling a push. The connection can stay open and idle.
After a disconnect retry the same payload with the same key.

```json
{"title":"Guest storage","message":"Low capacity","source":"capacity","essential":false,"reason":"","key":"sample-event-1"}
```

Only `message` is required. The default title is `RLD Workstation`. The default
source is `guest`. Use 1–64 letters, digits, dots, underscores or hyphens for
source. Limits are 80 characters for title, 1024 for message, 256 for reason
and 128 for key. Keep each source stable. Use one key per event. An omitted
or empty key uses a fingerprint of the sanitized request.

- `ok: true` means the host stored or recognized the request. Status is
  `queued`, `deferred_quiet_hours`, `deferred_rate_limit`, `held_policy` or
  `duplicate`. The reply includes a local ID. A reported opening time is
  advisory because the host checks policy and backlog again.
- A duplicate returns the existing state. Pending keys stay reserved.
  Completed keys are available for reuse 24 hours after the last attempt.
  Reusing a source and key for a changed message returns `key_conflict`.
- `ok: false` means submission failed. Fix an `invalid_request` or
  `key_conflict` before retrying. For `queue_full` or `unavailable`, check
  the service and its policy. The worker holds at most 128 outstanding items.

## Delivery and recovery

The queue lives in `~/.local/state/rld/notify/queue.sqlite3`. Completed
entries older than a day are removed on the next submission. Delivery reads
the owner-only mode 0600 file `~/.config/rld/pushover.env` and uses
the included `pushover_history.py` helper. Actual
attempts appear in `~/.local/state/rld/pushover/notifications.jsonl`. Messages
are sanitized for common secret assignments and control characters. Only
submit content suitable for Pushover and the phone lock screen. Automated
filtering cannot identify all sensitive text.

The worker retries only failed connections before submission, up to four
attempts per item with backoff. `accepted` means Pushover confirmed the API
request. Handset receipt and reading are unverified. A rejection, exhausted
retry budget or configuration error needs attention. An interrupted send,
ambiguous response or lost acknowledgement becomes `unknown`. No automatic
resubmission occurs in these cases. Check the private history and device
before deliberately submitting another event with a new key.
