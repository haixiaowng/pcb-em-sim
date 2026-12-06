"""Safe extraction of user archives (zip, tar/tgz).

Rejects absolute paths, ``..`` components, links and device files, and enforces limits on the number
of members, the size of each member and the total uncompressed size (zip-bomb guard).
"""
from __future__ import annotations

import os
import stat
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

from ..errors import InputFileError

MAX_MEMBERS = 5000
MAX_MEMBER_BYTES = 300 * 1024 * 1024
MAX_TOTAL_BYTES = 1024 * 1024 * 1024
MAX_RATIO = 200  # compression ratio above which a member is treated as a bomb


def _check_name(archive: Path, name: str) -> PurePosixPath:
    n = name.replace("\\", "/")
    p = PurePosixPath(n)
    if n.startswith("/") or (len(n) > 1 and n[1] == ":") or p.is_absolute():
        raise InputFileError(archive, f"unsafe archive member {name!r}: absolute path",
                             "re-create the archive with relative paths")
    if any(part == ".." for part in p.parts):
        raise InputFileError(archive, f"unsafe archive member {name!r}: contains '..' (path traversal)",
                             "re-create the archive without parent-directory references")
    return p


def extract_zip(archive: str | Path, dest: str | Path) -> Path:
    """Extract ``archive`` into ``dest`` after validating every member. Returns ``dest``."""
    archive, dest = Path(archive), Path(dest)
    try:
        zf = zipfile.ZipFile(archive)
    except (zipfile.BadZipFile, OSError) as e:
        raise InputFileError(archive, f"not a valid zip archive ({e})") from None
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_MEMBERS:
            raise InputFileError(archive, f"archive has {len(infos)} members (limit {MAX_MEMBERS})")
        total = 0
        for i in infos:
            p = _check_name(archive, i.filename)
            mode = (i.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise InputFileError(archive, f"unsafe archive member {i.filename!r}: symbolic link")
            if i.file_size > MAX_MEMBER_BYTES:
                raise InputFileError(archive, f"member {i.filename!r} is {i.file_size / 1e6:.0f} MB "
                                     f"(limit {MAX_MEMBER_BYTES / 1e6:.0f} MB)")
            if i.compress_size and i.file_size / max(i.compress_size, 1) > MAX_RATIO and i.file_size > 10e6:
                raise InputFileError(archive, f"member {i.filename!r} has a suspicious compression ratio (zip bomb?)")
            total += i.file_size
            if total > MAX_TOTAL_BYTES:
                raise InputFileError(archive, f"archive expands to more than {MAX_TOTAL_BYTES / 1e9:.1f} GB")
            del p
        dest.mkdir(parents=True, exist_ok=True)
        root = dest.resolve()
        for i in infos:
            target = (dest / _check_name(archive, i.filename)).resolve()
            if root != target and root not in target.parents:
                raise InputFileError(archive, f"unsafe archive member {i.filename!r}: escapes the extraction folder")
            if i.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(i) as src, open(target, "wb") as out:
                n = 0
                while True:
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    n += len(chunk)
                    if n > MAX_MEMBER_BYTES:
                        raise InputFileError(archive, f"member {i.filename!r} is larger than declared")
                    out.write(chunk)
    return dest


def extract_tar(archive: str | Path, dest: str | Path) -> Path:
    """Extract a tar / tar.gz / tgz archive safely (regular files and directories only).

    Every member is validated before anything is written (absolute paths, ``..``, symbolic and hard
    links, devices and FIFOs are rejected; member count, member size and total size are limited), then
    regular files are streamed to disk in 1 MB chunks with the byte count re-checked while copying.
    """
    archive, dest = Path(archive), Path(dest)
    try:
        tf = tarfile.open(archive)
    except (tarfile.TarError, OSError) as e:
        raise InputFileError(archive, f"not a valid tar archive ({e})") from None
    with tf:
        members = []
        total = 0
        try:
            for m in tf:  # lazy: stops at the member limit instead of indexing a huge archive first
                members.append(m)
                if len(members) > MAX_MEMBERS:
                    raise InputFileError(archive, f"archive has more than {MAX_MEMBERS} members")
                _check_name(archive, m.name)
                if m.issym() or m.islnk():
                    raise InputFileError(archive, f"unsafe archive member {m.name!r}: links are not allowed "
                                         f"(points to {m.linkname!r})")
                if not (m.isfile() or m.isdir()):
                    raise InputFileError(archive, f"unsafe archive member {m.name!r}: devices and FIFOs are not allowed")
                if m.size > MAX_MEMBER_BYTES:
                    raise InputFileError(archive, f"member {m.name!r} is {m.size / 1e6:.0f} MB "
                                         f"(limit {MAX_MEMBER_BYTES / 1e6:.0f} MB)")
                total += m.size
                if total > MAX_TOTAL_BYTES:
                    raise InputFileError(archive, f"archive expands to more than {MAX_TOTAL_BYTES / 1e9:.1f} GB")
        except (tarfile.TarError, EOFError, OSError) as e:
            raise InputFileError(archive, f"corrupt tar archive ({e})") from None
        dest.mkdir(parents=True, exist_ok=True)
        root = dest.resolve()
        for m in members:
            target = (dest / _check_name(archive, m.name)).resolve()
            if root != target and root not in target.parents:
                raise InputFileError(archive, f"unsafe archive member {m.name!r}: escapes the extraction folder")
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(m)
            if src is None:
                continue
            with src, open(target, "wb") as out:
                n = 0
                while True:
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    n += len(chunk)
                    if n > MAX_MEMBER_BYTES:
                        raise InputFileError(archive, f"member {m.name!r} is larger than declared")
                    out.write(chunk)
            os.chmod(target, 0o644)
    return dest
