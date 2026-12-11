#!/usr/bin/env python3
"""Collect a read-only review packet for a Git working tree (Python 3.12+)."""

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path


SCAN_LIMIT = 4 * 1024 * 1024
SUSPECT = re.compile(
    r"(?:\b(?:sk[-]|tvly[-]|gh[pousr][_]|github[_]pat[_]|xox[baprs][-])[\w-]{6,}"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bAIza[\w-]{35}\b"
    r"|-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE[ ]KEY-----"
    r"|\bBearer\s+[\w./+=-]{6,}"
    r"|(?<![A-Z0-9])(?:api[_-]?key|access[_-]?key|(?:client[_-]?)?secret|"
    r"secret[_-]?key|(?:auth|access|refresh)?[_-]?token|password|passwd)"
    r"""["']?\s*[:=]\s*["']?[^\s"'#,;}]+)""", re.I,
)
DIFF = ("--no-ext-diff", "--no-textconv", "--no-renames", "--no-relative",
        "--ignore-submodules=dirty", "--submodule=short")


class PacketError(Exception):
    """A diagnostic safe to include on stderr."""


class Git:
    def __init__(self, cwd):
        cwd = cwd.resolve(strict=True)
        root = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), None)
        if root is None or not cwd.is_dir():
            raise PacketError("Expected --cwd inside a Git working tree.")
        self.root = root
        exe = shutil.which("git.exe" if os.name == "nt" else "git")
        if not exe or Path(exe).resolve().is_relative_to(root):
            raise PacketError("Install Git on PATH outside the reviewed working tree.")
        self.argv = [str(Path(exe).resolve()), "--no-pager", "-C", str(root),
                     "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
                     "-c", f"core.hooksPath={os.devnull}", "-c", "diff.autoRefreshIndex=false"]
        os_keys = {"PATH", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "TMPDIR", "HOME", "USERPROFILE"}
        self.env = {k: v for k, v in os.environ.items() if k.upper() in os_keys}
        self.env.update(GIT_WORK_TREE=str(root), GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_NOSYSTEM="1",
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_ATTR_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="",
                        GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0")
        # Diff needs worktree bytes. Neutralize configured content drivers before it reads any.
        keys = self.read("config", "--null", "--name-only", "--list").split(b"\0")
        filters = sorted({key for key in keys if re.fullmatch(rb"filter\..*\.(clean|smudge|process|required)", key, re.S)})
        for key in filters:
            if not re.fullmatch(rb"filter\.[\w.-]+\.\w+", key):
                raise PacketError("Unsupported filter name; worktree comparison not run.")
            self.argv.extend(("-c", os.fsdecode(key) + ("=false" if key.endswith(b".required") else "=")))
        self.filters_disabled = bool(filters)

    def run(self, *args, capture=False):
        return subprocess.run([*self.argv, *args], cwd=Path(self.argv[0]).parent, env=self.env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=45)

    def read(self, *args):
        proc = self.run(*args, capture=True)
        if proc.returncode:
            raise PacketError(f"Git {args[0]} failed (exit {proc.returncode}); no complete packet.")
        return proc.stdout

    def commit(self, ref):
        return self.read("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip().decode("ascii")


def inventory(git, base):
    """One diff supplies modes/status and numstat for the very same comparison."""
    raw = git.read("diff", *DIFF, "--raw", "--no-abbrev", "--numstat", "-z", base, "--")
    fields = iter(raw.split(b"\0")[:-1])
    tracked = {}
    for field in fields:
        if field.startswith(b":"):
            _, after, _, after_oid, status = field[1:].split()
            name = next(fields)
            tracked[name] = dict(status=status.decode("ascii"), added=None, deleted=None)
            if after == b"160000":
                tracked[name]["submodule"] = True
                tracked[name]["gitlink_oid"] = after_oid
        else:
            plus, minus, name = field.split(b"\t", 2)
            if plus != b"-":
                tracked[name].update(added=int(plus), deleted=int(minus))
    other = git.read("ls-files", "--others", "--exclude-standard", "-z").split(b"\0")[:-1]
    entries = [*tracked.items(), *((p, dict(status="?", added=None, deleted=None)) for p in other)]
    stats = dict(tracked_files=len(tracked), untracked_files=len(other),
                 additions=sum(f["added"] or 0 for f in tracked.values()),
                 deletions=sum(f["deleted"] or 0 for f in tracked.values()))
    return sorted(entries, key=lambda item: item[0]), stats


def file_evidence(git, name, gitlink_oid):
    """Hash the worktree payload; retain scan bytes from that same read, up to SCAN_LIMIT."""
    rel = Path(name)
    if rel.anchor or not rel.parts or any(p.casefold() in {"..", ".git"} for p in rel.parts):
        raise PacketError("unsafe path")
    path = git.root
    for i, part in enumerate(rel.parts, 1):
        path /= part
        info = path.lstat()
        if i == len(rel.parts) and stat.S_ISLNK(info.st_mode):
            target = os.fsencode(os.readlink(path))
            return hashlib.sha256(target).hexdigest(), len(target), None, "link target not scanned"
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise PacketError("link/reparse point")
    if stat.S_ISDIR(info.st_mode) and (gitlink_oid is not None or name.endswith("/")):
        kind = "submodule" if gitlink_oid is not None else "embedded repository"
        # An unstaged gitlink has an all-zero after-OID; read its checked-out commit, not the index.
        if not gitlink_oid or not gitlink_oid.strip(b"0"):
            try:
                gitlink_oid = git.read("--git-dir", str(path / ".git"), "rev-parse", "--verify", "HEAD^{commit}").strip()
            except PacketError as exc:
                raise PacketError(f"{kind} has no readable checked-out commit") from exc
        payload = bytes.fromhex(gitlink_oid.decode("ascii"))
        return hashlib.sha256(payload).hexdigest(), len(payload), None, f"{kind} contents not scanned"
    if not stat.S_ISREG(info.st_mode):
        raise PacketError("not a regular file")
    with path.open("rb") as stream:
        data = stream.read(SCAN_LIMIT + 1)
        size = len(data)
        digest = hashlib.sha256(data)
        if size <= SCAN_LIMIT:
            return digest.hexdigest(), size, data, None
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size, None, "file exceeds the scan limit"


def decode_text(data):
    if data.startswith((b"\xff\xfe\0\0", b"\0\0\xfe\xff")):
        return data.decode("utf-32")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    if b"\0" in data:
        raise PacketError("binary file")
    return data.decode("utf-8-sig")


def collect(git, requirement, ref, probes):
    if not requirement.strip() or SUSPECT.search(requirement):
        raise PacketError("Supply a nonempty original requirement with credentials removed.")
    head = git.commit("HEAD")
    base = git.read("merge-base", head, git.commit(ref)).strip().decode("ascii") if ref else head
    entries, stats = inventory(git, base)
    untested = ["Project tests and runtime behavior: not executed."]
    if not probes:
        untested.append("Optional probes: none requested.")
    if git.filters_disabled:
        untested.append("External content filters: disabled; filtered checkout equivalence not tested.")
    packet = dict(requirement=requirement, base_commit=base, head_commit=head,
                  scope="Net working tree; tracked numstat, non-ignored untracked paths, current-file line numbers.",
                  diff_stat=stats,
                  files=[], credential_hits=[], middle_dot_hits=[], probes=[], untested=untested)
    candidate = hashlib.sha256()
    complete = True
    for i, (raw_name, entry) in enumerate(entries, 1):
        name = os.fsdecode(raw_name)
        label = f"[redacted path #{i}]" if SUSPECT.search(name) else name
        gitlink_oid = entry.pop("gitlink_oid", None)
        row = dict(path=label, **entry, content_sha256=None, bytes=None)
        packet["files"].append(row)
        # Inventory is byte-sorted. NUL frames raw paths (never their redacted labels), status and digest.
        candidate.update(raw_name + b"\0" + entry["status"].encode("ascii") + b"\0")
        if entry["status"] == "D":
            candidate.update(b"\0")
            continue
        try:
            row["content_sha256"], row["bytes"], data, skip = file_evidence(git, name, gitlink_oid)
            candidate.update(row["content_sha256"].encode("ascii") + b"\0")
            if skip:
                untested.append(f"{label}: {skip}.")
                continue
            content = decode_text(data)
        except (OSError, UnicodeError, PacketError) as exc:
            reason = str(exc) if isinstance(exc, PacketError) else "unreadable file or unsupported encoding"
            if row["content_sha256"] is None:
                complete = False
                reason = f"cannot fingerprint: {reason}"
            untested.append(f"{label}: {reason}.")
            continue
        for line, value in enumerate(io.StringIO(content, newline=None), 1):
            if SUSPECT.search(value):
                packet["credential_hits"].append(dict(path=label, line=line))
            if "\u00b7" in value:
                packet["middle_dot_hits"].append(dict(path=label, line=line))

    allowed = {"git diff --check": ("diff", *DIFF, "--check", base, "--"),
               "git status --short": ("status", "--short", "--no-renames", "--ignore-submodules=all"),
               "git --version": ("--version",)}
    for i, command in enumerate(probes, 1):
        code = None
        if command not in allowed:
            untested.append(f"Probe #{i}: not allowlisted; command withheld.")
            command = None
        else:
            try:
                code = git.run(*allowed[command]).returncode
            except (OSError, subprocess.TimeoutExpired):
                untested.append(f"Probe #{i}: did not finish.")
        packet["probes"].append(dict(number=i, command=command, exit_code=code))
    return {"candidate_sha256": candidate.hexdigest() if complete else None, **packet}


def render(packet, as_json):
    if as_json:
        return json.dumps(packet, ensure_ascii=False, indent=2)
    # Quote data in the text view too: paths may contain newlines or terminal escapes.
    lines = []
    for key, value in packet.items():
        if isinstance(value, list):
            lines.append(f"{key} ({len(value)}):")
            lines.extend("  " + json.dumps(item, ensure_ascii=False) for item in value)
        else:
            lines.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cwd", type=Path, default=Path.cwd(), help="reviewed checkout or a subdirectory")
    parser.add_argument("--base", help="compare the merge-base with HEAD to the working tree (default: HEAD)")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--requirement", help="original requirement only, without credentials")
    source.add_argument("--requirement-file", type=Path, help="UTF-8 file containing only the original requirement")
    parser.add_argument("--probe", action="append", default=[],
                        help="repeat: 'git diff --check', 'git status --short' or 'git --version'; others are skipped")
    parser.add_argument("--json", action="store_true", help="emit structured JSON instead of text")
    parser.add_argument("--out", type=Path, help="create a new packet file outside the reviewed checkout")
    args = parser.parse_args()
    try:
        git = Git(args.cwd)
        requirement = args.requirement if args.requirement_file is None else args.requirement_file.read_text("utf-8-sig")
        packet = collect(git, requirement, args.base, args.probe)
        output = (render(packet, args.json).replace("\u00b7", r"\u00b7") + "\n").encode("utf-8", "backslashreplace")
        if args.out is None:
            sys.stdout.buffer.write(output)
        else:
            out = args.out.parent.resolve(strict=True) / args.out.name
            protected = [git.root]
            for flag in ("--absolute-git-dir", "--git-common-dir"):
                raw = git.read("rev-parse", "--path-format=absolute", flag).removesuffix(b"\n")
                protected.append(Path(os.fsdecode(raw)).resolve())
            if any(out.is_relative_to(path) for path in protected):
                raise PacketError("--out must be outside the reviewed working tree and Git metadata.")
            with out.open("xb") as stream:
                stream.write(output)
    except PacketError as exc:
        parser.exit(2, f"review packet: {exc}\n")
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        parser.exit(2, "review packet: I/O failure or timeout. Check inputs and use a new --out path.\n")


if __name__ == "__main__":
    main()
