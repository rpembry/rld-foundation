"""Private, bounded local history; never changes notification retry/delivery policy."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
import uuid

MAX_BYTES = 1_048_576
BACKUPS = 5


def sanitized(value, secrets=(), limit=2000):
    text = str(value)
    for secret in secrets:
        if secret:
            text = text.replace(str(secret), '[REDACTED]')
    text = re.sub(r'(?i)(bearer\s+)\S+', r'\1[REDACTED]', text)
    text = re.sub(r'''(?ix)(["']?(?:api[_-]?key|token|user[_-]?key|password|secret|authorization)["']?\s*[:=]\s*["']?)[^\s,"'&;]+''', r'\1[REDACTED]', text)
    text = re.sub(r'\x1b\][^\x07]*(?:\x07|$)|\x1b\[[0-?]*[ -/]*[@-~]', '', text)
    text = ''.join(c for c in text if c in '\n\t' or 32 <= ord(c) != 127)
    return text[:limit]


def _private_file(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        os.close(fd)
        raise ValueError('unsafe notification history file')
    return fd


def append(record, directory=None):
    root = Path(directory) if directory else Path.home()/'.local/state/rld/pushover'
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('unsafe notification history directory')
    data = (json.dumps(record, ensure_ascii=True, separators=(',', ':'))+'\n').encode()
    lock = _private_file(root/'history.lock', os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = root/'notifications.jsonl'
        fd = _private_file(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY)
        if os.fstat(fd).st_size + len(data) > MAX_BYTES:
            os.close(fd)
            for number in range(BACKUPS, 0, -1):
                target = root/f'notifications.jsonl.{number}'
                source = path if number == 1 else root/f'notifications.jsonl.{number-1}'
                if target.is_symlink() or source.is_symlink():
                    raise ValueError('unsafe notification history rotation')
                if number == BACKUPS and target.exists():
                    target.unlink()
                if source.exists():
                    os.replace(source, target)
            fd = _private_file(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY)
        with os.fdopen(fd, 'ab') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(lock)


def _record(record, directory=None):
    try:
        append(dict(timestamp=datetime.now(timezone.utc).isoformat(), **record), directory)
    except Exception:
        # Logging failure must neither prevent delivery nor cause a second send.
        print('Pushover local history unavailable; delivery policy unchanged.', file=sys.stderr)


@contextmanager
def notification(source, title, body, *, secrets=(), directory=None):
    record = dict(schema=1, notification_id=uuid.uuid4().hex,
                  source=sanitized(source, secrets, 120),
                  title=sanitized(title, secrets, 80), body=sanitized(body, secrets, 2000))
    receipt = {}
    _record(dict(record, status='attempted'), directory)
    try:
        yield receipt
    except Exception as error:
        _record(dict(record, status='failed', error_type=type(error).__name__), directory)
        raise
    else:
        reference = receipt.get('reference')
        safe_reference = reference if (isinstance(reference, str) and
            re.fullmatch(r'[A-Za-z0-9_-]{1,128}', reference) and
            not any(str(secret) in reference for secret in secrets if secret)) else None
        status = receipt.get('status', 'delivered')
        if status not in {'delivered','http_accepted','rejected'}:
            status='http_accepted'
        _record(dict(record, status=status, reference=safe_reference), directory)
