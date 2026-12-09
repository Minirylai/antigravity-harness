"""Approved local roots, portable Windows name rules, and bounded file I/O."""

from __future__ import annotations

import os
import re
import stat
from contextlib import contextmanager
from fnmatch import fnmatchcase
from pathlib import Path, PureWindowsPath

from common import BridgeError

MAX_FILE = 512 * 1024
DEVICE = re.compile(r"(?:con|prn|aux|nul|clock\$|conin\$|conout\$|(?:com|lpt)[1-9¹²³])\Z", re.IGNORECASE)
FORBIDDEN = re.compile(r'[\x00-\x1f\x7f<>:"|?*]')
BLOCKED = frozenset({"secrets", ".ssh", ".git", ".gnupg", "r" "clone.conf", "keys.json", "auth.json",
                     "oauth_creds.json", "google_accounts.json", "credentials.json"})
BLOCKED_GLOBS = (".env*", "*.enc.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*", "gemini-bridge*", ".bridge-write-*")


def check_name(name: str, *, private=False):
    if (not name or name in {".", ".."} or name[-1] in " ." or FORBIDDEN.search(name)
            or DEVICE.fullmatch(name.split(".", 1)[0].rstrip(" ")) or re.search(r"~[0-9]", name)):
        raise BridgeError("Unsafe path component.")
    folded = name.casefold()
    if not private and (folded in BLOCKED or any(fnmatchcase(folded, rule) for rule in BLOCKED_GLOBS)):
        raise BridgeError("Sensitive path is blocked.")


def parts_for(relative: str) -> list[str]:
    if relative == ".":
        return []
    if len(relative) > 1500 or PureWindowsPath(relative).drive:
        raise BridgeError("Use a relative path inside the selected root.")
    parts = relative.replace("\\", "/").split("/")
    for part in parts:
        check_name(part)
    return parts


def plain(info: os.stat_result):
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise BridgeError("Symbolic links and reparse points are blocked.")
    if not stat.S_ISDIR(info.st_mode) and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise BridgeError("Special files and hard links are blocked.")


def checked(path: Path, *, missing=False, private=False) -> os.stat_result | None:
    """Validate both spellings and every ancestor, including Windows junctions."""
    if not path.is_absolute() or str(path.anchor).startswith("\\\\"):
        raise BridgeError("Only absolute local filesystem roots are supported.")
    current = Path(path.anchor)
    parts = path.parts[1:]
    info = current.lstat()
    plain(info)
    for index, name in enumerate(parts):
        check_name(name, private=private)
        if not stat.S_ISDIR(info.st_mode):
            raise BridgeError("A path parent is not a directory.")
        current /= name
        try:
            info = current.lstat()
        except FileNotFoundError:
            if not missing or index != len(parts) - 1:
                raise
            info = None
            break
        plain(info)
    real = Path(os.path.realpath(path if info else path.parent, strict=True))
    if not info:
        real /= path.name
    if real != path:
        raise BridgeError("The resolved path differs from the approved spelling.")
    return info


def guard_root(raw: str | Path, home: Path) -> Path:
    path = Path(raw).expanduser()
    if path.drive and not path.is_absolute() or str(path).startswith("\\\\"):
        raise BridgeError("Use a local directory, not a drive-relative, UNC, or device path.")
    if ".." in path.parts:
        raise BridgeError("Parent traversal in roots is blocked.")
    # Resolve OS-provided aliases such as macOS /var -> /private/var only if the
    # operator selects the canonical spelling explicitly, just like any other link.
    path = Path(os.path.abspath(path))
    home = Path(os.path.realpath(home))
    protected = [home / suffix for suffix in (".ssh", ".co" "dex", ".gemini", ".agents", ".config", ".cache", ".local")]
    if os.name == "nt":
        drive = Path(path.anchor)
        protected += [drive / name for name in ("Windows", "Program Files", "Program Files (x86)", "ProgramData",
                                                "$Recycle.Bin", "System Volume Information")]
        protected += [Path(os.environ[key]) for key in ("SystemRoot", "ProgramFiles", "ProgramData") if key in os.environ]
    else:
        protected += list(map(Path, ("/etc", "/dev", "/proc", "/sys", "/root", "/bin", "/sbin", "/usr",
                                     "/System", "/Library", "/private/etc", "/private/var/db")))
    if path == Path(path.anchor) or home.is_relative_to(path) or any(path.is_relative_to(root) for root in protected):
        raise BridgeError("A drive root, system directory, home, or protected home subtree is not a workspace.")
    info = checked(path)
    if not stat.S_ISDIR(info.st_mode):
        raise BridgeError("Allowed roots must be existing directories.")
    return path


def same_object(left: os.stat_result, right: os.stat_result) -> bool:
    return (left.st_dev, left.st_ino, stat.S_IFMT(left.st_mode)) == (right.st_dev, right.st_ino, stat.S_IFMT(right.st_mode))


@contextmanager
def read_handle(path: Path, *, private=False):
    before = checked(path, private=private)
    if not stat.S_ISREG(before.st_mode):
        raise BridgeError("Expected a regular file.")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                 | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(stream.fileno())
        plain(opened)
        if not same_object(before, opened) or not same_object(opened, checked(path, private=private)):
            raise BridgeError("The file changed during path validation; retry.")
        yield stream


def read_bytes(path: Path, limit: int = MAX_FILE, *, private=False) -> tuple[bytes, bool]:
    with read_handle(path, private=private) as stream:
        data = stream.read(limit + 1)
    return data[:limit], len(data) > limit


def read_text(path: Path, limit: int = MAX_FILE, *, private=False) -> tuple[str, bool]:
    """Read a bounded UTF-8 prefix; consumers must carry the byte-cut flag into redaction."""
    data, truncated = read_bytes(path, limit, private=private)
    if b"\0" in data:
        raise BridgeError("Expected a UTF-8 text file.")
    try:
        # A capped UTF-8 prefix can end mid-character. Strictly reject all other decode errors.
        import codecs
        text = codecs.getincrementaldecoder("utf-8-sig")().decode(data, final=not truncated)
    except UnicodeError:
        raise BridgeError("Expected a UTF-8 text file.") from None
    return text, truncated


class Sandbox:
    def __init__(self, roots: list[str | Path], home: Path):
        if not 1 <= len(roots) <= 16:
            raise BridgeError("Configure 1 to 16 allowed roots with --root.")
        self.roots = tuple(dict.fromkeys(guard_root(root, home) for root in roots))

    def root(self, index: int) -> Path:
        if type(index) is not int or not 0 <= index < len(self.roots):
            raise BridgeError("Unknown root index; use list_files to view configured roots.")
        return self.roots[index]

    def path(self, index: int, relative: str, *, missing=False) -> Path:
        base = self.root(index)
        candidate = base.joinpath(*parts_for(relative))
        checked(candidate, missing=missing)
        return candidate

    def walk(self, index: int, relative: str, budget: int = 5000):
        base = self.root(index)
        first = self.path(index, relative)
        pending = [first]
        while pending and budget > 0:
            path = pending.pop()
            try:
                info = checked(path)
                directory = stat.S_ISDIR(info.st_mode)
                if path != base:
                    yield path, directory
                if directory:
                    with os.scandir(path) as entries:
                        for entry in entries:
                            if budget <= 0:
                                break
                            budget -= 1
                            try:
                                check_name(entry.name)
                            except BridgeError:
                                continue
                            pending.append(path / entry.name)
            except (OSError, BridgeError):
                continue
        # Finish already-budgeted entries, never expand more directories.
        for path in reversed(pending):
            try:
                yield path, stat.S_ISDIR(checked(path).st_mode)
            except (OSError, BridgeError):
                continue
