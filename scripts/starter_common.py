"""Starter installation paths and private, non-destructive file updates."""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESEARCH_FILES = ("server.py", "pyproject.toml")
HOOK_NAMES = {"starter-context-guardian": ("PreInvocation", "context-guardian.py", 10),
              "starter-transient-resume": ("Stop", "transient-error-resume.py", 15)}


class ConfigError(ValueError):
    pass


def json_object(path, default=None):
    try:
        with path.open(encoding="utf-8-sig") as f:
            result = json.load(f)
    except FileNotFoundError:
        if default is not None:
            return default
        raise
    except (ValueError, UnicodeError):
        raise ConfigError(f"Invalid JSON: {path.name}") from None
    if not isinstance(result, dict):
        raise ConfigError(f"Expected a JSON object: {path.name}")
    return result


def json_data(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def checked_path(boundary, target):
    """Refuse redirects below the chosen home rather than writing through them."""
    path = boundary
    for part in target.relative_to(boundary).parts:
        path /= part
        try:
            meta = path.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & 0x400:
            raise ConfigError(f"Refusing linked install path: {path.relative_to(boundary)}")
        if not (stat.S_ISDIR(meta.st_mode) or stat.S_ISREG(meta.st_mode)):
            raise ConfigError(f"Unexpected install path type: {path.relative_to(boundary)}")
    return target


ACL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$path = $env:STARTER_PRIVATE_FILE
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
if ($env:STARTER_PRIVATE_MODE -eq 'set') {
    $acl = New-Object Security.AccessControl.FileSecurity
    $acl.SetAccessRuleProtection($true, $false)
    $rule = New-Object Security.AccessControl.FileSystemAccessRule($sid, 'FullControl', 'Allow')
    $acl.SetAccessRule($rule)
    Set-Acl -LiteralPath $path -AclObject $acl
} else {
    $acl = Get-Acl -LiteralPath $path
    $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
    if (!$acl.AreAccessRulesProtected -or $rules.Count -ne 1 -or
        $rules[0].IdentityReference.Value -ne $sid.Value -or $rules[0].AccessControlType -ne 'Allow') { exit 1 }
}
"""


def windows_acl(path, action):
    env = os.environ.copy()
    env.update(STARTER_PRIVATE_FILE=str(path), STARTER_PRIVATE_MODE=action)
    return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ACL_SCRIPT],
                          env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30).returncode == 0


def owner_only(path):
    if os.name == "nt":
        return windows_acl(path, "check")
    return stat.S_IMODE(path.stat().st_mode) == 0o600


def protect(path):
    if os.name == "nt":
        if not windows_acl(path, "set"):
            raise ConfigError(f"Cannot set owner-only ACL: {path.name}")
    else:
        path.chmod(0o600)


def stage_file(path, data, *, private):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".starter-", dir=path.parent)
    os.close(fd)
    temp = Path(temp_name)
    try:
        if private:
            protect(temp)
        elif os.name != "nt":
            temp.chmod(0o644)
        with temp.open("wb") as f:
            f.write(data)
            f.flush()
            if private:
                os.fsync(f.fileno())
    except BaseException:
        temp.unlink()
        raise
    return temp


def backup(path):
    old = path.read_bytes()
    temp = stage_file(path, old, private=True)
    saved = path.with_name(path.name + temp.name + ".bak")
    try:
        temp.rename(saved)
    finally:
        temp.unlink(missing_ok=True)
    return old


def update_file(path, data, *, private=False, create_only=False):
    if path.exists():
        if create_only or path.read_bytes() == data:
            if private and not owner_only(path):
                protect(path)
            return
        if private:
            backup(path)
    temp = stage_file(path, data, private=private)
    try:
        if create_only:
            # Publish only into an absent slot; keep a concurrently created file.
            try:
                os.link(temp, path)
            except FileExistsError:
                if not path.is_file() or path.is_symlink():
                    raise ConfigError(f"Invalid destination: {path.name}") from None
                if private:
                    protect(path)
        else:
            temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def keys_update_lock(path, *, timeout=10):
    """Serialize local key writers without a platform-specific dependency."""
    lock = path.with_name(path.name + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise ConfigError("keys.json is busy; close other installers or wizards and retry") from None
            time.sleep(0.05)
    try:
        os.close(fd)
        yield
    finally:
        lock.unlink()


class Layout:
    def __init__(self, home=None):
        self.home = (home or Path.home()).expanduser().resolve()
        self.agy = self.home / ".gemini/config"
        self.shared = self.home / ".agents/skills"
        self.data = self.home / ".local/share/agent-harness-starter"
        self.research = self.data / "web-research-mcp"
        self.hooks = self.agy / "hooks/agent-harness-starter"
        self.keys = self.home / ".config/web-research-mcp/keys.json"
        self.bin = self.data / "bin"
        self.tools = json_object(ROOT / "manifest/tools.json")

    def checked(self, path):
        if path.is_relative_to(self.home):
            return checked_path(self.home, path)
        raise ConfigError("Install target outside its configured root")

    @property
    def research_python(self):
        return self.research / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

    def npm_prefix(self, item):
        return self.home / item["install_dir"].removeprefix("~/")

    def npm_entry(self, item):
        return self.npm_prefix(item) / item["entrypoint"]

    def executable(self, name):
        return self.bin / (name + (".exe" if os.name == "nt" else ""))

    def skill_files(self, name):
        source = ROOT / "skills" / name
        for bundled in sorted(source.rglob("*")):
            if bundled.is_file():
                relative = bundled.relative_to(ROOT / "skills")
                dest = self.checked(self.shared / relative)
                if dest.is_dir():
                    raise ConfigError(f"Directory in place of skill file: {relative.as_posix()}")
                yield bundled, dest

    def template_values(self):
        npm = {item.get("name") or item["binary"]: self.npm_entry(item)
               for group in ("npm_global", "npm_prefix_mcps") for item in self.tools[group]}
        return {"NODE": shutil.which("node") or "node", "CONTEXT7": str(npm["context7"]),
                "CHROME": str(npm["chrome-devtools"]), "FASTCTX": str(npm["fastctx"]),
                "SERENA": str(self.executable("serena")), "MARKITDOWN": str(self.executable("markitdown-mcp")),
                "WEB_PYTHON": str(self.research_python), "WEB_SERVER": str(self.research / "server.py"),
                "KEYS": str(self.keys), "WEB_STATE": str(self.data / "research-cache")}


def setup_failure(exc):
    # Do not display arbitrary parser/provider errors or the contents of existing files.
    print(f"FAIL: {exc if isinstance(exc, ConfigError) else type(exc).__name__}", file=sys.stderr)
    return 1
