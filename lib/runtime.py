"""Assemble a deterministic, offline x86-64 Python layer from Fedora packages."""

import hashlib
import io
import os
from pathlib import Path
import platform
import re
import subprocess
import sysconfig
import tarfile

ROOT = Path(__file__).resolve().parent


def packaged(*packages):
    output = subprocess.check_output(["rpm", "-ql", *packages], text=True, timeout=30)
    return [Path(item) for item in output.splitlines() if item.startswith("/")]


def libraries(binaries):
    environment = {"LC_ALL": "C", "PATH": "/usr/bin:/bin"}
    result = subprocess.check_output(["/usr/bin/ldd", *map(str, sorted(binaries))],
                                     text=True, timeout=120, env=environment)
    if "not found" in result:
        raise RuntimeError("Unresolved Python library dependency")
    return {Path(item) for item in re.findall(r"(/(?:usr/)?lib64/[^\s]+) \(", result)}


def layer_files():
    if platform.machine() != "x86_64":
        raise RuntimeError("This Fedora image targets x86-64")
    python = Path("/usr/bin/python3")
    stdlib = Path(sysconfig.get_path("stdlib"))
    files = {p for p in packaged("python3-libs")
             if p.is_relative_to(stdlib) and p.is_file()
             and "__pycache__" not in p.parts and "site-packages" not in p.parts}
    if stdlib / "encodings/__init__.py" not in files:
        raise RuntimeError("Guest Python must match Fedora python3-libs")
    files |= libraries({python, *(p for p in files if p.suffix == ".so")})
    files.add(python)
    # Include time zone definitions for quiet hours and local schedules.
    files.update(p for p in packaged("tzdata") if p.is_relative_to("/usr/share/zoneinfo")
                 and p.is_file() and not ({"right", "posix"} & set(p.parts)))
    result = {str(p).lstrip("/"): p for p in files}
    result["opt/rld/rld.py"] = ROOT / "rld.py"
    return result


def build_layer(destination):
    files = layer_files()
    with tarfile.open(destination, "w", format=tarfile.PAX_FORMAT) as archive:
        for name, path in sorted(files.items()):
            member = tarfile.TarInfo(name)
            member.mode = 0o755 if os.access(path, os.X_OK) else 0o644
            with path.open("rb") as stream:
                member.size = os.fstat(stream.fileno()).st_size
                archive.addfile(member, stream)
        for name, content in (
            ("etc/passwd", b"runner:x:1000:1000:Script runner:/tmp:/sbin/nologin\n"),
            ("etc/group", b"runner:x:1000:\n"),
        ):
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    with destination.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()
