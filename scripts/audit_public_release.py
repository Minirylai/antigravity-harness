#!/usr/bin/env python3
"""Fail closed before sharing. Report locations and categories, never matching text."""

import argparse
import json
import os
import re
import stat
import subprocess
import sys
import tomllib
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit


MAX_FILE = 32 << 20
PATTERNS = {
    "credential-prefix": r"(?<![A-Za-z0-9])(?:" + "|".join(("s" "k-", "tv" "ly-", "gh" "p_", "github" "_pat_")) + ")",
    "encryption-material": "|".join((
        "AGE-SECRET" "-KEY", r"age1[a-z0-9]{50,}", r"BEGIN [^\r\n]*PRIVATE" r" KEY",
        r"ENC\[AES256", "so" "ps:",
    )),
    "personal-path": r"[a-z]:[\\/]+Users?[\\/]+[^\\/\s\"'`]+|(?<![\w.:])(?-i:/home|/Users)/[\w.-]+",
    "middle-dot": "\u00b7",
}
PATTERNS = {name: re.compile(pattern, re.IGNORECASE) for name, pattern in PATTERNS.items()}
BINARY = {
    ".pyc", ".pyo", ".zip", ".7z", ".gz", ".tar", ".whl", ".exe", ".dll", ".so", ".dylib",
    ".db", ".sqlite", ".sqlite3", ".bin", ".docx", ".xlsx", ".pptx", ".pdf", ".png", ".jpg",
    ".jpeg", ".webp", ".gif", ".ico", ".pfx", ".p12",
}

def license_violation(text):
    """Return the line of an explicit prohibition on distributing the materials."""
    action = r"(?:re[ -]?)?distribut(?:e|ed|ing|ion)"
    denial = r"(?:prohibited|forbidden|not (?:permitted|allowed|authorized))"
    patterns = (
        rf"\b(?:may|must|shall|can)\s+not\s+(?:(?:[a-z-]+,?\s+){{0,4}}){action}\b",
        rf"\b(?:cannot|do\s+not|no)\s+{action}\b",
        rf"\b{action}\b[^.;]{{0,150}}\b{denial}\b",
        rf"\b(?:{denial}\s+(?:from|to)|prohibits?)\s+{action}\b",
        r"(?:不得|禁止|不允许)[^。；\n]{0,35}(?:再分发|分发|向第三方转让)",
    )
    for pattern in patterns:
        if match := re.search(pattern, text, re.I):
            return text.count("\n", 0, match.start()) + 1
    for restriction in re.finditer(r"\b(?:may|must|shall)\s+not\s*:\s*(?=[-+*]|\d+[.)])(?P<items>[^\r\n]+(?:\r?\n(?![ \t]*\r?$)[^\r\n]+)*)", text, re.I | re.M):
        if match := re.search(rf"(?im)^\s*(?:[-*+]|\d+[.)])\s+{action}\b", restriction["items"]):
            return text.count("\n", 0, restriction.start("items") + match.start()) + 1
    return None
def official_release_sha256(item):
    repo, tag, assets = RELEASE_PINS[item["name"]]
    prefix = f"https://github.com/{repo}/releases/download/{tag}/"
    urls = [prefix + filename for filename in assets]
    if (item.get("repo") != repo or item.get("version") != tag or
            item.get("assets") != dict(zip(RELEASE_PLATFORMS, urls, strict=True))):
        raise ValueError("Unexpected official release or platform asset mapping")
    return dict(zip(RELEASE_PLATFORMS, assets.values(), strict=True))


CREDENTIAL_NAME = re.compile(
    r"(?:^|_)(?:tokens?|secrets?|keys?|api_?keys?|private_?keys?|access_?keys?|password|passwd|authorization|credentials?)$"
)
PLACEHOLDER = re.compile(
    r"(?:REPLACE(?:_WITH)?_[A-Z0-9_]+|(?:YOUR|EXAMPLE|DUMMY|INSERT)_[A-Z0-9_]+|"
    r"(?:REDACTED|PLACEHOLDER|CHANGEME)|\$\{[A-Z_][A-Z0-9_]*\}|\{\{[A-Z_][A-Z0-9_]*\}\}|"
    r"<(?:YOUR|REPLACE|INSERT|API|EXA|TAVILY|TOKEN|SECRET)[A-Z0-9_ -]*>|\[REDACTED\])",
    re.I,
)
QUOTED = r"\"(?:\\.|[^\"\\])*\"|'(?:''|[^'])*'"


def credential_field(key):
    normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)
    normalized = re.sub(r"[^a-z0-9]+", "_", normalized.lower()).strip("_")
    return (normalized in {"key", "keys", "exa", "exa_keys", "tavily", "tavily_keys", "auth", "bearer"}
            or CREDENTIAL_NAME.search(normalized))


def credential_value(value):
    if isinstance(value, str):
        return bool(value.strip()) and not PLACEHOLDER.fullmatch(value.strip())
    if isinstance(value, dict):
        return any(credential_value(v) for v in value.values())
    if isinstance(value, list):
        return any(map(credential_value, value))
    return value is not None and not isinstance(value, bool)


def json_credentials(location, content):
    # Parse each property independently so duplicate and escaped names are checked too.
    decoder = json.JSONDecoder()
    for m in re.finditer(r'("(?:\\.|[^"\\])*")\s*(:)?', content):
        if not m[2] or not credential_field(json.loads(m[1])):
            continue
        start = re.compile(r"\s*").match(content, m.end()).end()
        value, _ = decoder.raw_decode(content, start)
        if credential_value(value):
            raise Finding(location, content.count("\n", 0, m.start()) + 1, "credential-field-value")


def toml_credentials(location, content):
    def contains_credentials(node):
        if isinstance(node, dict):
            return any((credential_field(key) and credential_value(value)) or contains_credentials(value)
                       for key, value in node.items())
        return isinstance(node, list) and any(map(contains_credentials, node))

    if contains_credentials(tomllib.loads(content)):
        # tomllib returns values without source positions; report the document, not the value.
        raise Finding(location, 1, "credential-field-value")


YAML_KEY = re.compile(r"(?:^|[{,])\s*(?:-\s+)?(?P<key>" + QUOTED + r"|[\w.-]+(?:[ \t]+[\w.-]+)*?)\s*:")
YAML_TOKEN = re.compile(QUOTED + r"|(?P<comment>(?:^|(?<=\s))#.*$)")


def yaml_unquote(value):
    if value.startswith("'") and value.endswith("'"):
        return value[1:-1].replace("''", "'")
    if value.startswith('"'):
        # JSON escapes plus the YAML-specific hexadecimal escapes used in keys.
        return json.loads(re.sub(r"(?<!\\)\\x([a-fA-F0-9]{2})", r"\\u00\1", value))
    return value


def yaml_value(value):
    value = value.strip()
    if value in {"", "[]", "{}", "~"} or value.lower() in {"null", "true", "false"}:
        return False
    if value.startswith("[") and value.endswith("]"):
        # Flat placeholder arrays are supported. Complex values under a credential field fail closed.
        return any(yaml_value(part) for part in value[1:-1].split(","))
    try:
        return credential_value(yaml_unquote(value))
    except ValueError:
        return True


def yaml_credentials(location, content):
    lines = []
    for raw in content.splitlines():
        comment = next((m for m in YAML_TOKEN.finditer(raw) if m["comment"]), None)
        lines.append(raw[:comment.start()] if comment else raw)
    for i, line in enumerate(lines):
        # Avoid resolving aliases/tags or executable constructors in a release audit.
        unquoted = re.sub(QUOTED, '""', line)
        if re.search(r"(?:^|[\s[{,:])(?:[&*!][\w!<]|<<\s*:|\?\s+)", unquoted):
            raise Finding(location, i + 1, "unsupported-yaml-indirection")
        for m in YAML_KEY.finditer(line):
            try:
                key = yaml_unquote(m["key"])
            except ValueError:
                raise Finding(location, i + 1, "unsupported-yaml-key") from None
            if not credential_field(key):
                continue
            value = line[m.end():].strip()
            if m[0].lstrip().startswith(("{", ",")):
                # Trim the closing mapping brace, not nested placeholder or value braces.
                value = value.removesuffix("}").rstrip()
            indent = len(line) - len(line.lstrip())
            if not value or re.fullmatch(r"[|>][+\-0-9]*", value):
                following = []
                for subsequent in lines[i + 1:]:
                    stripped = subsequent.lstrip()
                    if not stripped:
                        continue
                    depth = len(subsequent) - len(stripped)
                    if depth < indent or (depth == indent and not stripped.startswith("- ")):
                        break
                    following.append(stripped.removeprefix("- "))
                if any(yaml_value(part) for part in following):
                    raise Finding(location, i + 1, "credential-field-value")
            elif yaml_value(value):
                raise Finding(location, i + 1, "credential-field-value")


def check_payload(location, content, filename):
    name = filename.casefold()
    if name.startswith("license") and (line := license_violation(content)):
        raise Finding(location, line, "license-redistribution-prohibited")
    if name.endswith((".json", ".toml")):
        try:
            detector = toml_credentials if name.endswith(".toml") else json_credentials
            detector(location, content)
        except ValueError as exc:
            raise Finding(location, getattr(exc, "lineno", 1), "invalid-starter-file") from None
    elif name.endswith((".yaml", ".yml")):
        yaml_credentials(location, content)


class Finding(Exception):
    def __init__(self, location, line, category):
        self.location, self.line, self.category = location, line, category

    def __str__(self):
        # A suspicious basename is itself sensitive. Keep its parent when possible.
        parts = [part if not (any(p.search(part) for p in PATTERNS.values()) or
                              any(ord(c) < 32 for c in part)) else "[redacted]"
                 for part in self.location.split("/")]
        return f"{'/'.join(parts)}:{self.line}: {self.category}"


def check_text(location, content):
    if isinstance(content, bytes):
        try:
            content = content.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError as exc:
            raise Finding(location, content.count(b"\n", 0, exc.start) + 1, "binary-or-non-UTF8") from None
    if control := re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", content):
        raise Finding(location, content.count("\n", 0, control.start()) + 1, "binary-control-character")
    for category, pattern in PATTERNS.items():
        if match := pattern.search(content):
            raise Finding(location, content.count("\n", 0, match.start()) + 1, category)
    return content


def check_name(location):
    check_text(location, location)
    parts = PurePosixPath(location).parts
    name = parts[-1].lower()
    if name == ".git":
        raise Finding(location, 1, "git-metadata-not-allowed")
    if name == "__pycache__" or PurePosixPath(name).suffix in BINARY:
        raise Finding(location, 1, "binary-or-build-artifact")
    if name in {"memory", "keys.json", "auth.json", "secret" "s", ".so" "ps.yaml", ".env", ".venv", ".gitmodules"} or name.startswith(".env."):
        raise Finding(location, 1, "private-file-or-state")


def info(path, location):
    meta = path.lstat()
    if stat.S_ISLNK(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & 0x400:
        raise Finding(location, 1, "link-or-reparse-point")
    if not (stat.S_ISREG(meta.st_mode) or stat.S_ISDIR(meta.st_mode)):
        raise Finding(location, 1, "not-a-regular-file")
    return meta


def scan_file(path, location, meta):
    if meta.st_size > MAX_FILE:
        raise Finding(location, 1, "oversize-file")
    try:
        raw = path.read_bytes()
        content = check_text(location, raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n"))
        check_payload(location, content, path.name)
    except (OSError, ValueError, RecursionError):
        raise Finding(location, 1, "unable-to-audit") from None
    return raw, content


def worktree_files(root, directory=None, *, allow_git=False):
    for child in sorted((directory or root).iterdir()):
        location = child.relative_to(root).as_posix()
        if location == ".git" and allow_git:
            continue
        check_name(location)
        meta = info(child, location)
        if stat.S_ISDIR(meta.st_mode):
            yield from worktree_files(root, child, allow_git=allow_git)
        else:
            yield location, *scan_file(child, location, meta)


def scan_git(root):
    git = root / ".git"
    if not os.path.lexists(git):
        raise Finding(".git", 1, "git-history-not-present")
    if not stat.S_ISDIR(info(git, ".git").st_mode):
        raise Finding(".git", 1, "git-indirection")
    for folder, dirs, files in os.walk(git):
        for name in sorted(dirs + files):
            path = Path(folder) / name
            rel = path.relative_to(root).as_posix()
            meta = info(path, rel)
            if rel in {".git/commondir", ".git/shallow", ".git/objects/info/alternates", ".git/objects/info/http-alternates"} or name.endswith(".promisor"):
                raise Finding(rel, 1, "incomplete-or-external-git-storage")
            if name in dirs or rel == ".git/index" or rel.startswith(".git/objects/"):
                continue
            check_name(rel)
            _, content = scan_file(path, rel, meta)
            if rel in {".git/config", ".git/config.worktree"} and re.search(r"(?im)^\s*\[\s*(?:include(?:If)?\b|extensions\b)", content):
                raise Finding(rel, 1, "unsupported-git-config-indirection")

    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1")
    base = ["git", "--git-dir=.git", "--work-tree=.", "-c", "core.fsmonitor=false"]

    def run(*args):
        return subprocess.run(base + list(args), cwd=root, env=env, check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60).stdout

    try:
        check_text(".git/refs", run("for-each-ref", "--format=%(refname)"))
        named_blobs = {}

        def record_name(oid, name):
            lower = name.casefold()
            if lower.startswith("license") or lower.endswith((".json", ".toml", ".yaml", ".yml")):
                named_blobs.setdefault(oid, set()).add(name)

        for entry in run("ls-files", "--stage", "-z").split(b"\x00"):
            if entry:
                metadata, filename = entry.split(b"\t", 1)
                name = check_text(".git/index", filename)
                check_name("git/index/" + name)
                if not metadata.startswith((b"100644 ", b"100755 ")):
                    raise Finding("git/index/" + name, 1, "git-link-or-submodule")
                record_name(metadata.split()[1].decode("ascii"), PurePosixPath(name).name)
        # Include staged, reachable and dangling objects, with commit/tag metadata.
        # Read trees first so historical licenses and structured files retain their filename context.
        objects = [line.split() for line in run("cat-file", "--batch-all-objects", "--batch-check").decode("ascii").splitlines()]
        with subprocess.Popen(base + ["cat-file", "--batch"], cwd=root, env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                stream = proc.stdout
                for oid, kind, size in sorted(objects, key=lambda row: row[1] != "tree"):
                    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", oid):
                        raise ValueError("Invalid object ID")
                    location = f"git/{kind}/{oid}"
                    if not 0 <= int(size) <= MAX_FILE:
                        raise Finding(location, 1, "oversize-git-object")
                    proc.stdin.write(oid.encode("ascii") + b"\n")
                    proc.stdin.flush()
                    if stream.readline().decode("ascii").split() != [oid, kind, size]:
                        raise ValueError("Unreadable Git object")
                    raw = stream.read(int(size))
                    if len(raw) != int(size) or stream.read(1) != b"\n":
                        raise ValueError("Truncated Git object")
                    if kind == "tree":
                        pos = 0
                        while pos < len(raw):
                            end = raw.index(b"\x00", pos)
                            mode, filename = raw[pos:end].split(b" ", 1)
                            name = check_text(location, filename)
                            check_name(f"{location}/{name}")
                            if mode not in (b"40000", b"100644", b"100755"):
                                raise Finding(f"{location}/{name}", 1, "git-link-or-submodule")
                            pos = end + 1 + len(oid) // 2
                            if mode != b"40000":
                                record_name(raw[end + 1:pos].hex(), name)
                        if pos != len(raw):
                            raise ValueError("Invalid tree record")
                    elif kind in {"blob", "commit", "tag"}:
                        content = check_text(location, raw)
                        for name in sorted(named_blobs.get(oid, ())):
                            check_payload(location, content, name)
                    else:
                        raise ValueError("Unknown Git object")
                proc.stdin.close()
                if proc.wait(timeout=60):
                    raise ValueError("Unreadable Git objects")
            except BaseException:
                proc.kill()
                raise
    except (OSError, ValueError, subprocess.SubprocessError):
        raise Finding(".git", 1, "git-history-not-readable") from None


LINK = re.compile(r"\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|([^()\s]+))[^)\n]*\)")


def check_links(found):
    for rel, body in found.items():
        if not rel.endswith(".md"):
            continue
        markdown = re.sub(r"(?ms)^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?^[ \t]*\1[^\n]*", lambda m: "\n" * m[0].count("\n"), body)
        markdown = re.sub(r"`[^`\n]*`", "", markdown)
        for m in LINK.finditer(markdown):
            try:
                target = urlsplit(m[1] or m[2])
            except ValueError:
                raise Finding(rel, markdown.count("\n", 0, m.start()) + 1, "invalid-link") from None
            if target.scheme or target.netloc or not target.path or target.path.startswith("/"):
                continue
            resolved = str(PurePosixPath(rel).parent / unquote(target.path))
            normalized = os.path.normpath(resolved).replace("\\", "/")
            if normalized == "." or normalized in found or any(f.startswith(normalized + "/") for f in found):
                continue
            raise Finding(rel, markdown.count("\n", 0, m.start()) + 1, "broken-local-reference")


def check_structure(found, expected):
    if missing := sorted(set(expected) - found.keys()):
        raise Finding(missing[0], 1, "missing-starter-file")
    if extra := sorted(found.keys() - set(expected)):
        raise Finding(extra[0], 1, "unexpected-starter-file")
    for rel in found:
        try:
            if rel.endswith(".json"):
                json.loads(found[rel])
            elif rel.endswith(".py"):
                compile(found[rel], rel, "exec")
        except (ValueError, SyntaxError):
            raise Finding(rel, 1, "invalid-starter-file") from None
    tools = json.loads(found["manifest/tools.json"])
    try:
        groups = {group: [tool.get("name", tool.get("package")) for tool in entries]
                  for group, entries in tools.items() if group != "schema_version"}
    except (AttributeError, TypeError):
        raise Finding("manifest/tools.json", 1, "invalid-tool-manifest") from None
    if tools.get("schema_version") != 2 or groups != TOOL_CONTRACT:
        raise Finding("manifest/tools.json", 1, "invalid-tool-manifest")
    try:
        for item in tools["github_binaries"]:
            if item.get("sha256") != official_release_sha256(item):
                raise ValueError("Missing or modified release digest")
    except (KeyError, ValueError, TypeError):
        raise Finding("manifest/tools.json", 1, "invalid-release-sha256") from None
    skills = json.loads(found["antigravity/skills.json"])
    if skills != {"entries": [{"path": "~/.agents/skills", "include_only": SKILL_CONTRACT}]} or {
        path.split("/")[1] for path in found if path.startswith("skills/") and path.count("/") == 2 and path.endswith("/SKILL.md")
    } != set(SKILL_CONTRACT):
        raise Finding("antigravity/skills.json", 1, "invalid-skill-list")
    check_links(found)


def audit(root, expected, *, scan_git_history=False, matches_source=None):
    found = {}
    changed = []
    location = "."
    try:
        if not stat.S_ISDIR(info(root, location).st_mode):
            raise Finding(location, 1, "expected-directory")
        for rel, raw, content in worktree_files(root, allow_git=scan_git_history):
            found[rel] = content
            if matches_source is not None and not matches_source(rel, raw):
                changed.append(rel)
        if scan_git_history:
            scan_git(root)
        if "scripts/audit_public_release.py" in changed:
            raise Finding("scripts/audit_public_release.py", 1, "unrecognized-release-auditor")
        for rel in changed:
            print(f"FAIL {Finding(rel, 1, 'content-drift')}", file=sys.stderr)
        check_structure(found, expected)
        if changed:
            return 1
    except Finding as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, RecursionError):
        print(f"FAIL {location}:1: unable-to-audit", file=sys.stderr)
        return 1
    mode = "local Git history and refs checked" if scan_git_history else "no Git metadata; forwarding directory"
    source = "; file contents match source templates" if matches_source is not None else ""
    print(f"PASS: {len(found)} files; exact inventory, disclosure and licenses checked{source}; {mode}.")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--scan-git-history", action="store_true", help="Audit a local repository for leaks; do not use it to approve a forwarding directory")
    args = parser.parse_args()
    return audit(args.root.absolute(), EXPECTED, scan_git_history=args.scan_git_history)


TOOL_CONTRACT = {'prerequisites': ['node', 'uv', 'python', 'git'], 'github_binaries': ['rtk', 'ast-grep'], 'npm_global': ['fastctx'], 'uv_tools': ['ruff', 'markitdown-mcp', 'serena-agent'], 'npm_prefix_mcps': ['context7', 'chrome-devtools'], 'npx_on_demand_mcps': ['deepwiki'], 'custom_local_mcps': ['web-research-mcp']}
SKILL_CONTRACT = ['academic-office', 'citation-verification', 'code-review', 'diagnosing-bugs', 'en-zh-translation-polish', 'experiment-design', 'frontend-benchmark', 'humanizer-zh-next', 'impeccable', 'modern-python', 'pandoc-docx-template', 'paper-reading-tutor', 'playwright-best-practices', 'project-handoff', 'python-testing-patterns', 'research-writing', 'scientific-computing', 'sciwrite', 'tdd', 'vercel-react-best-practices', 'verify-claims', 'vitest', 'web-design-guidelines']
RELEASE_PINS = {'rtk': ('rtk-ai/rtk', 'v1.3.0', {'rtk-x86_64-unknown-linux-musl.tar.gz': 'cdef84131115926a1a9c42aa4ec24cdadfac430d757f90424d3c07876aa83163', 'rtk-aarch64-unknown-linux-musl.tar.gz': '82c3f2e3e60dc11f7e2c55656ca262fd52108ebe521f5cd3cae90c6a17691dc9', 'rtk-x86_64-apple-darwin.tar.gz': 'c60a043078b119053d9ddad781778007f1483e78e567900a3218dc5a48b6ee2f', 'rtk-aarch64-apple-darwin.tar.gz': 'f815ede4d19294150fb4d5cd6be337a2007ac621b8d3f669f5c9dce7996ef134', 'rtk-x86_64-pc-windows-msvc.zip': '350863b6a2ad31f6a359b4ce63a644e3fe859be6fd070dd0ea971b2bd4c0b971'}), 'ast-grep': ('ast-grep/ast-grep', '0.51.3', {'app-x86_64-unknown-linux-gnu.zip': '22803eb0c5bf83164fb7fd76d4721d355ecf0c8466ef47342c1ec7d80897ca47', 'app-aarch64-unknown-linux-gnu.zip': '5b44fd68e78744934b359b07badce347d4197ed50b341d50f1f99d056ecedb08', 'app-x86_64-apple-darwin.zip': 'af04ed50179e51316a0139b8bb39502a3841d6c8e9fd9a4bac40987a8c7c3acd', 'app-aarch64-apple-darwin.zip': '7954eab1e2803d1485f263377be7f359db6d3915312b5d773cd575eb009330b1', 'app-x86_64-pc-windows-msvc.zip': '1f27ff60ee033bdfe5d7ea781a869e410b2d882d6c84a6afea8280fc4bbf0716'})}
RELEASE_PLATFORMS = ('linux/amd64', 'linux/arm64', 'darwin/amd64', 'darwin/arm64', 'windows/amd64')

EXPECTED = (
    '.gitignore',
    'README.md',
    'antigravity/hooks/context-guardian.py',
    'antigravity/hooks/transient-error-resume.py',
    'antigravity/mcp_config.template.json',
    'antigravity/rules/workstyle.md',
    'antigravity/skills.json',
    'docs/AI_SETUP_PROMPT.md',
    'docs/API_GUIDE.md',
    'manifest/plugins.json',
    'manifest/tools.json',
    'mcp/gemini-bridge-mcp/README.md',
    'mcp/gemini-bridge-mcp/bridge_tools.py',
    'mcp/gemini-bridge-mcp/common.py',
    'mcp/gemini-bridge-mcp/downstream.py',
    'mcp/gemini-bridge-mcp/oauth.py',
    'mcp/gemini-bridge-mcp/sandbox.py',
    'mcp/gemini-bridge-mcp/server.py',
    'mcp/web-research-mcp/README.md',
    'mcp/web-research-mcp/pyproject.toml',
    'mcp/web-research-mcp/server.py',
    'scripts/agy_plugins.py',
    'scripts/agy_powertools.py',
    'scripts/audit_public_release.py',
    'scripts/configure_api.py',
    'scripts/gemini_bridge.py',
    'scripts/install.ps1',
    'scripts/install.sh',
    'scripts/install_tools.py',
    'scripts/render_starter_configs.py',
    'scripts/starter_common.py',
    'scripts/verify_starter.py',
    'skills/academic-office/SKILL.md',
    'skills/academic-office/references/report-structure.md',
    'skills/academic-office/references/thesis-defense-pptx/requirements.txt',
    'skills/academic-office/references/thesis-defense-pptx/scripts/clone_template_deck.ps1',
    'skills/academic-office/references/thesis-defense-pptx/scripts/dump_pptx_content.py',
    'skills/academic-office/references/thesis-defense-pptx/scripts/export_pptx_png.ps1',
    'skills/academic-office/references/thesis-defense-pptx/scripts/extract_thesis_context.py',
    'skills/academic-office/references/thesis-defense-pptx/scripts/inspect_pptx_overflow.ps1',
    'skills/academic-office/references/thesis-defense-pptx/scripts/make_contact_sheet.py',
    'skills/academic-office/references/thesis-defense-pptx/scripts/pptx_template_tools.py',
    'skills/academic-office/references/thesis-defense-pptx/scripts/scan_pptx_text.py',
    'skills/citation-verification/SKILL.md',
    'skills/citation-verification/references/README.md',
    'skills/citation-verification/references/api-usage.md',
    'skills/citation-verification/references/common-errors.md',
    'skills/citation-verification/references/verification-rules.md',
    'skills/citation-verification/scripts/README.md',
    'skills/citation-verification/scripts/api-clients.py',
    'skills/citation-verification/scripts/format-checker.py',
    'skills/citation-verification/scripts/verify-citations.py',
    'skills/code-review/SKILL.md',
    'skills/code-review/scripts/review_packet.py',
    'skills/diagnosing-bugs/SKILL.md',
    'skills/diagnosing-bugs/scripts/hitl-loop.template.sh',
    'skills/en-zh-translation-polish/LICENSE',
    'skills/en-zh-translation-polish/SKILL.md',
    'skills/en-zh-translation-polish/reference/techniques.md',
    'skills/en-zh-translation-polish/reference/text-analysis-and-qa.md',
    'skills/en-zh-translation-polish/reference/translationese-symptoms.md',
    'skills/experiment-design/SKILL.md',
    'skills/experiment-design/references/ablation-design.md',
    'skills/experiment-design/references/baseline-selection.md',
    'skills/experiment-design/references/experiment-planning.md',
    'skills/experiment-design/references/reproducibility-checklist.md',
    'skills/experiment-design/templates/experiment-plan.md',
    'skills/frontend-benchmark/SKILL.md',
    'skills/frontend-benchmark/references/ai-agentic-ui.md',
    'skills/frontend-benchmark/references/commercial-benchmarks.md',
    'skills/frontend-benchmark/references/web-ui-stacks.md',
    'skills/humanizer-zh-next/LICENSE',
    'skills/humanizer-zh-next/SKILL.md',
    'skills/humanizer-zh-next/THIRD_PARTY_NOTICES.md',
    'skills/humanizer-zh-next/docs/upstream-sources.md',
    'skills/humanizer-zh-next/docs/upstreams.json',
    'skills/humanizer-zh-next/references/academic-writing.md',
    'skills/humanizer-zh-next/references/chinese-expression.md',
    'skills/humanizer-zh-next/references/commercial-editing.md',
    'skills/humanizer-zh-next/references/content-and-language.md',
    'skills/humanizer-zh-next/references/file-editing.md',
    'skills/humanizer-zh-next/references/grant-proposals.md',
    'skills/humanizer-zh-next/references/style-and-structure.md',
    'skills/humanizer-zh-next/references/voice-and-examples.md',
    'skills/humanizer-zh-next/scripts/check_structure.py',
    'skills/humanizer-zh-next/scripts/validate_package.py',
    'skills/impeccable/SKILL.md',
    'skills/impeccable/reference/clarify.md',
    'skills/impeccable/reference/craft-floor.md',
    'skills/impeccable/reference/distill.md',
    'skills/impeccable/reference/harden.md',
    'skills/impeccable/reference/operate.md',
    'skills/impeccable/reference/optimize.md',
    'skills/modern-python/SKILL.md',
    'skills/modern-python/assets/trail-of-bits-mark.svg',
    'skills/modern-python/references/dependabot.md',
    'skills/modern-python/references/migration-checklist.md',
    'skills/modern-python/references/pep723-scripts.md',
    'skills/modern-python/references/prek.md',
    'skills/modern-python/references/pyproject.md',
    'skills/modern-python/references/ruff-config.md',
    'skills/modern-python/references/security-setup.md',
    'skills/modern-python/references/testing.md',
    'skills/modern-python/references/uv-commands.md',
    'skills/modern-python/templates/dependabot.yml',
    'skills/modern-python/templates/pre-commit-config.yaml',
    'skills/pandoc-docx-template/SKILL.md',
    'skills/pandoc-docx-template/lua/add-inline-code.lua',
    'skills/pandoc-docx-template/lua/image-title-to-caption-add-number.lua',
    'skills/pandoc-docx-template/lua/image-title-to-caption.lua',
    'skills/pandoc-docx-template/lua/markdown-html-recognition.lua',
    'skills/pandoc-docx-template/lua/preserve_font_color.lua',
    'skills/pandoc-docx-template/markdown-to-docx.lua',
    'skills/pandoc-docx-template/scripts/docx2md.py',
    'skills/pandoc-docx-template/scripts/md2docx.py',
    'skills/paper-reading-tutor/SKILL.md',
    'skills/paper-reading-tutor/references/figures-formulas-and-evidence.md',
    'skills/paper-reading-tutor/references/final-synthesis.md',
    'skills/paper-reading-tutor/references/guided-reading.md',
    'skills/paper-reading-tutor/references/interaction-notes.md',
    'skills/paper-reading-tutor/references/sources-and-triage.md',
    'skills/playwright-best-practices/SKILL.md',
    'skills/playwright-best-practices/advanced/authentication-flows.md',
    'skills/playwright-best-practices/advanced/authentication.md',
    'skills/playwright-best-practices/advanced/clock-mocking.md',
    'skills/playwright-best-practices/advanced/mobile-testing.md',
    'skills/playwright-best-practices/advanced/multi-context.md',
    'skills/playwright-best-practices/advanced/multi-user.md',
    'skills/playwright-best-practices/advanced/network-advanced.md',
    'skills/playwright-best-practices/advanced/third-party.md',
    'skills/playwright-best-practices/architecture/pom-vs-fixtures.md',
    'skills/playwright-best-practices/architecture/test-architecture.md',
    'skills/playwright-best-practices/architecture/when-to-mock.md',
    'skills/playwright-best-practices/browser-apis/browser-apis.md',
    'skills/playwright-best-practices/browser-apis/iframes.md',
    'skills/playwright-best-practices/browser-apis/service-workers.md',
    'skills/playwright-best-practices/browser-apis/websockets.md',
    'skills/playwright-best-practices/core/annotations.md',
    'skills/playwright-best-practices/core/assertions-waiting.md',
    'skills/playwright-best-practices/core/configuration.md',
    'skills/playwright-best-practices/core/fixtures-hooks.md',
    'skills/playwright-best-practices/core/global-setup.md',
    'skills/playwright-best-practices/core/locators.md',
    'skills/playwright-best-practices/core/page-object-model.md',
    'skills/playwright-best-practices/core/projects-dependencies.md',
    'skills/playwright-best-practices/core/test-data.md',
    'skills/playwright-best-practices/core/test-suite-structure.md',
    'skills/playwright-best-practices/core/test-tags.md',
    'skills/playwright-best-practices/debugging/console-errors.md',
    'skills/playwright-best-practices/debugging/debugging.md',
    'skills/playwright-best-practices/debugging/error-testing.md',
    'skills/playwright-best-practices/debugging/flaky-tests.md',
    'skills/playwright-best-practices/frameworks/angular.md',
    'skills/playwright-best-practices/frameworks/nextjs.md',
    'skills/playwright-best-practices/frameworks/react.md',
    'skills/playwright-best-practices/frameworks/vue.md',
    'skills/playwright-best-practices/infrastructure-ci-cd/ci-cd.md',
    'skills/playwright-best-practices/infrastructure-ci-cd/docker.md',
    'skills/playwright-best-practices/infrastructure-ci-cd/github-actions.md',
    'skills/playwright-best-practices/infrastructure-ci-cd/gitlab.md',
    'skills/playwright-best-practices/infrastructure-ci-cd/other-providers.md',
    'skills/playwright-best-practices/infrastructure-ci-cd/parallel-sharding.md',
    'skills/playwright-best-practices/infrastructure-ci-cd/performance.md',
    'skills/playwright-best-practices/infrastructure-ci-cd/reporting.md',
    'skills/playwright-best-practices/infrastructure-ci-cd/test-coverage.md',
    'skills/playwright-best-practices/testing-patterns/accessibility.md',
    'skills/playwright-best-practices/testing-patterns/api-testing.md',
    'skills/playwright-best-practices/testing-patterns/browser-extensions.md',
    'skills/playwright-best-practices/testing-patterns/canvas-webgl.md',
    'skills/playwright-best-practices/testing-patterns/component-testing.md',
    'skills/playwright-best-practices/testing-patterns/drag-drop.md',
    'skills/playwright-best-practices/testing-patterns/electron.md',
    'skills/playwright-best-practices/testing-patterns/file-operations.md',
    'skills/playwright-best-practices/testing-patterns/file-upload-download.md',
    'skills/playwright-best-practices/testing-patterns/forms-validation.md',
    'skills/playwright-best-practices/testing-patterns/graphql-testing.md',
    'skills/playwright-best-practices/testing-patterns/i18n.md',
    'skills/playwright-best-practices/testing-patterns/performance-testing.md',
    'skills/playwright-best-practices/testing-patterns/security-testing.md',
    'skills/playwright-best-practices/testing-patterns/visual-regression.md',
    'skills/project-handoff/SKILL.md',
    'skills/python-testing-patterns/SKILL.md',
    'skills/python-testing-patterns/references/advanced-patterns.md',
    'skills/python-testing-patterns/references/details.md',
    'skills/research-writing/SKILL.md',
    'skills/research-writing/references/paper-writing/author_profile/compression_patterns.md',
    'skills/research-writing/references/paper-writing/author_profile/editorial_principles.md',
    'skills/research-writing/references/paper-writing/author_profile/intervention_types.md',
    'skills/research-writing/references/paper-writing/author_profile/rhetorical_moves.md',
    'skills/research-writing/references/paper-writing/author_profile/voice_profile.md',
    'skills/research-writing/references/paper-writing/brainstorming_guide.md',
    'skills/research-writing/references/paper-writing/figure_synthesis_guide.md',
    'skills/research-writing/references/paper-writing/figure_templates/figure_spec_template.md',
    'skills/research-writing/references/paper-writing/figure_templates/prompt_templates.md',
    'skills/research-writing/references/paper-writing/figure_templates/tikz_skeletons.md',
    'skills/research-writing/references/paper-writing/figure_templates/venue_styles.md',
    'skills/research-writing/references/paper-writing/section_rhetorical_moves/design.md',
    'skills/research-writing/references/paper-writing/section_rhetorical_moves/evaluation.md',
    'skills/research-writing/references/paper-writing/section_rhetorical_moves/introduction.md',
    'skills/research-writing/references/paper-writing/section_rhetorical_moves/related_work.md',
    'skills/research-writing/references/paper-writing/writing_checklists/design_questions.md',
    'skills/research-writing/references/paper-writing/writing_checklists/evaluation_questions.md',
    'skills/research-writing/references/paper-writing/writing_checklists/intro_questions.md',
    'skills/research-writing/references/paper-writing/writing_checklists/related_work_questions.md',
    'skills/scientific-computing/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/astropy/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/astropy/references/coordinates.md',
    'skills/scientific-computing/references/scientific-skills/astropy/references/cosmology.md',
    'skills/scientific-computing/references/scientific-skills/astropy/references/fits.md',
    'skills/scientific-computing/references/scientific-skills/astropy/references/tables.md',
    'skills/scientific-computing/references/scientific-skills/astropy/references/time.md',
    'skills/scientific-computing/references/scientific-skills/astropy/references/units.md',
    'skills/scientific-computing/references/scientific-skills/astropy/references/wcs_and_other_modules.md',
    'skills/scientific-computing/references/scientific-skills/citation-management/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/citation-management/assets/bibtex_template.bib',
    'skills/scientific-computing/references/scientific-skills/citation-management/assets/citation_checklist.md',
    'skills/scientific-computing/references/scientific-skills/citation-management/references/bibtex_formatting.md',
    'skills/scientific-computing/references/scientific-skills/citation-management/references/citation_validation.md',
    'skills/scientific-computing/references/scientific-skills/citation-management/references/google_scholar_search.md',
    'skills/scientific-computing/references/scientific-skills/citation-management/references/metadata_extraction.md',
    'skills/scientific-computing/references/scientific-skills/citation-management/references/pubmed_search.md',
    'skills/scientific-computing/references/scientific-skills/citation-management/scripts/doi_to_bibtex.py',
    'skills/scientific-computing/references/scientific-skills/citation-management/scripts/extract_metadata.py',
    'skills/scientific-computing/references/scientific-skills/citation-management/scripts/format_bibtex.py',
    'skills/scientific-computing/references/scientific-skills/citation-management/scripts/search_google_scholar.py',
    'skills/scientific-computing/references/scientific-skills/citation-management/scripts/search_pubmed.py',
    'skills/scientific-computing/references/scientific-skills/citation-management/scripts/validate_citations.py',
    'skills/scientific-computing/references/scientific-skills/exploratory-data-analysis/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/exploratory-data-analysis/assets/report_template.md',
    'skills/scientific-computing/references/scientific-skills/exploratory-data-analysis/references/bioinformatics_genomics_formats.md',
    'skills/scientific-computing/references/scientific-skills/exploratory-data-analysis/references/chemistry_molecular_formats.md',
    'skills/scientific-computing/references/scientific-skills/exploratory-data-analysis/references/general_scientific_formats.md',
    'skills/scientific-computing/references/scientific-skills/exploratory-data-analysis/references/microscopy_imaging_formats.md',
    'skills/scientific-computing/references/scientific-skills/exploratory-data-analysis/references/proteomics_metabolomics_formats.md',
    'skills/scientific-computing/references/scientific-skills/exploratory-data-analysis/references/spectroscopy_analytical_formats.md',
    'skills/scientific-computing/references/scientific-skills/exploratory-data-analysis/scripts/eda_analyzer.py',
    'skills/scientific-computing/references/scientific-skills/literature-review/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/literature-review/assets/review_template.md',
    'skills/scientific-computing/references/scientific-skills/literature-review/references/citation_styles.md',
    'skills/scientific-computing/references/scientific-skills/literature-review/references/database_strategies.md',
    'skills/scientific-computing/references/scientific-skills/literature-review/scripts/generate_pdf.py',
    'skills/scientific-computing/references/scientific-skills/literature-review/scripts/search_databases.py',
    'skills/scientific-computing/references/scientific-skills/literature-review/scripts/verify_citations.py',
    'skills/scientific-computing/references/scientific-skills/matlab/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/matlab/references/data-import-export.md',
    'skills/scientific-computing/references/scientific-skills/matlab/references/executing-scripts.md',
    'skills/scientific-computing/references/scientific-skills/matlab/references/graphics-visualization.md',
    'skills/scientific-computing/references/scientific-skills/matlab/references/mathematics.md',
    'skills/scientific-computing/references/scientific-skills/matlab/references/matrices-arrays.md',
    'skills/scientific-computing/references/scientific-skills/matlab/references/octave-compatibility.md',
    'skills/scientific-computing/references/scientific-skills/matlab/references/programming.md',
    'skills/scientific-computing/references/scientific-skills/matlab/references/python-integration.md',
    'skills/scientific-computing/references/scientific-skills/matplotlib/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/matplotlib/references/api_reference.md',
    'skills/scientific-computing/references/scientific-skills/matplotlib/references/common_issues.md',
    'skills/scientific-computing/references/scientific-skills/matplotlib/references/plot_types.md',
    'skills/scientific-computing/references/scientific-skills/matplotlib/references/styling_guide.md',
    'skills/scientific-computing/references/scientific-skills/matplotlib/scripts/plot_template.py',
    'skills/scientific-computing/references/scientific-skills/matplotlib/scripts/style_configurator.py',
    'skills/scientific-computing/references/scientific-skills/networkx/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/networkx/references/algorithms.md',
    'skills/scientific-computing/references/scientific-skills/networkx/references/generators.md',
    'skills/scientific-computing/references/scientific-skills/networkx/references/graph-basics.md',
    'skills/scientific-computing/references/scientific-skills/networkx/references/io.md',
    'skills/scientific-computing/references/scientific-skills/networkx/references/visualization.md',
    'skills/scientific-computing/references/scientific-skills/paper-lookup/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/paper-lookup/references/arxiv.md',
    'skills/scientific-computing/references/scientific-skills/paper-lookup/references/biorxiv.md',
    'skills/scientific-computing/references/scientific-skills/paper-lookup/references/core.md',
    'skills/scientific-computing/references/scientific-skills/paper-lookup/references/crossref.md',
    'skills/scientific-computing/references/scientific-skills/paper-lookup/references/medrxiv.md',
    'skills/scientific-computing/references/scientific-skills/paper-lookup/references/openalex.md',
    'skills/scientific-computing/references/scientific-skills/paper-lookup/references/pmc.md',
    'skills/scientific-computing/references/scientific-skills/paper-lookup/references/pubmed.md',
    'skills/scientific-computing/references/scientific-skills/paper-lookup/references/semantic-scholar.md',
    'skills/scientific-computing/references/scientific-skills/paper-lookup/references/unpaywall.md',
    'skills/scientific-computing/references/scientific-skills/pymatgen/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/pymatgen/references/analysis_modules.md',
    'skills/scientific-computing/references/scientific-skills/pymatgen/references/core_classes.md',
    'skills/scientific-computing/references/scientific-skills/pymatgen/references/io_formats.md',
    'skills/scientific-computing/references/scientific-skills/pymatgen/references/materials_project_api.md',
    'skills/scientific-computing/references/scientific-skills/pymatgen/references/transformations_workflows.md',
    'skills/scientific-computing/references/scientific-skills/pymatgen/scripts/phase_diagram_generator.py',
    'skills/scientific-computing/references/scientific-skills/pymatgen/scripts/structure_analyzer.py',
    'skills/scientific-computing/references/scientific-skills/pymatgen/scripts/structure_converter.py',
    'skills/scientific-computing/references/scientific-skills/pymoo/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/pymoo/references/algorithms.md',
    'skills/scientific-computing/references/scientific-skills/pymoo/references/constraints_mcdm.md',
    'skills/scientific-computing/references/scientific-skills/pymoo/references/operators.md',
    'skills/scientific-computing/references/scientific-skills/pymoo/references/problems.md',
    'skills/scientific-computing/references/scientific-skills/pymoo/references/visualization.md',
    'skills/scientific-computing/references/scientific-skills/pymoo/scripts/custom_problem_example.py',
    'skills/scientific-computing/references/scientific-skills/pymoo/scripts/decision_making_example.py',
    'skills/scientific-computing/references/scientific-skills/pymoo/scripts/many_objective_example.py',
    'skills/scientific-computing/references/scientific-skills/pymoo/scripts/multi_objective_example.py',
    'skills/scientific-computing/references/scientific-skills/pymoo/scripts/single_objective_example.py',
    'skills/scientific-computing/references/scientific-skills/qutip/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/qutip/references/advanced.md',
    'skills/scientific-computing/references/scientific-skills/qutip/references/analysis.md',
    'skills/scientific-computing/references/scientific-skills/qutip/references/core_concepts.md',
    'skills/scientific-computing/references/scientific-skills/qutip/references/time_evolution.md',
    'skills/scientific-computing/references/scientific-skills/qutip/references/visualization.md',
    'skills/scientific-computing/references/scientific-skills/scientific-visualization/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/scientific-visualization/assets/color_palettes.py',
    'skills/scientific-computing/references/scientific-skills/scientific-visualization/assets/nature.mplstyle',
    'skills/scientific-computing/references/scientific-skills/scientific-visualization/assets/presentation.mplstyle',
    'skills/scientific-computing/references/scientific-skills/scientific-visualization/assets/publication.mplstyle',
    'skills/scientific-computing/references/scientific-skills/scientific-visualization/references/color_palettes.md',
    'skills/scientific-computing/references/scientific-skills/scientific-visualization/references/journal_requirements.md',
    'skills/scientific-computing/references/scientific-skills/scientific-visualization/references/matplotlib_examples.md',
    'skills/scientific-computing/references/scientific-skills/scientific-visualization/references/publication_guidelines.md',
    'skills/scientific-computing/references/scientific-skills/scientific-visualization/scripts/figure_export.py',
    'skills/scientific-computing/references/scientific-skills/scientific-visualization/scripts/style_presets.py',
    'skills/scientific-computing/references/scientific-skills/scikit-learn/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/scikit-learn/references/model_evaluation.md',
    'skills/scientific-computing/references/scientific-skills/scikit-learn/references/pipelines_and_composition.md',
    'skills/scientific-computing/references/scientific-skills/scikit-learn/references/preprocessing.md',
    'skills/scientific-computing/references/scientific-skills/scikit-learn/references/quick_reference.md',
    'skills/scientific-computing/references/scientific-skills/scikit-learn/references/supervised_learning.md',
    'skills/scientific-computing/references/scientific-skills/scikit-learn/references/unsupervised_learning.md',
    'skills/scientific-computing/references/scientific-skills/scikit-learn/scripts/classification_pipeline.py',
    'skills/scientific-computing/references/scientific-skills/scikit-learn/scripts/clustering_analysis.py',
    'skills/scientific-computing/references/scientific-skills/seaborn/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/seaborn/references/examples.md',
    'skills/scientific-computing/references/scientific-skills/seaborn/references/function_reference.md',
    'skills/scientific-computing/references/scientific-skills/seaborn/references/objects_interface.md',
    'skills/scientific-computing/references/scientific-skills/simpy/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/simpy/references/events.md',
    'skills/scientific-computing/references/scientific-skills/simpy/references/monitoring.md',
    'skills/scientific-computing/references/scientific-skills/simpy/references/process-interaction.md',
    'skills/scientific-computing/references/scientific-skills/simpy/references/real-time.md',
    'skills/scientific-computing/references/scientific-skills/simpy/references/resources.md',
    'skills/scientific-computing/references/scientific-skills/simpy/scripts/basic_simulation_template.py',
    'skills/scientific-computing/references/scientific-skills/simpy/scripts/resource_monitor.py',
    'skills/scientific-computing/references/scientific-skills/statistical-analysis/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/statistical-analysis/references/assumptions_and_diagnostics.md',
    'skills/scientific-computing/references/scientific-skills/statistical-analysis/references/bayesian_statistics.md',
    'skills/scientific-computing/references/scientific-skills/statistical-analysis/references/effect_sizes_and_power.md',
    'skills/scientific-computing/references/scientific-skills/statistical-analysis/references/reporting_standards.md',
    'skills/scientific-computing/references/scientific-skills/statistical-analysis/references/test_selection_guide.md',
    'skills/scientific-computing/references/scientific-skills/statistical-analysis/scripts/assumption_checks.py',
    'skills/scientific-computing/references/scientific-skills/statsmodels/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/statsmodels/references/discrete_choice.md',
    'skills/scientific-computing/references/scientific-skills/statsmodels/references/glm.md',
    'skills/scientific-computing/references/scientific-skills/statsmodels/references/linear_models.md',
    'skills/scientific-computing/references/scientific-skills/statsmodels/references/stats_diagnostics.md',
    'skills/scientific-computing/references/scientific-skills/statsmodels/references/time_series.md',
    'skills/scientific-computing/references/scientific-skills/sympy/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/sympy/references/advanced-topics.md',
    'skills/scientific-computing/references/scientific-skills/sympy/references/code-generation-printing.md',
    'skills/scientific-computing/references/scientific-skills/sympy/references/core-capabilities.md',
    'skills/scientific-computing/references/scientific-skills/sympy/references/matrices-linear-algebra.md',
    'skills/scientific-computing/references/scientific-skills/sympy/references/physics-mechanics.md',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/SKILL.md',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/anomaly-detection/detect_anomalies.py',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/anomaly-detection/output/anomaly_detection.json',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/covariates-forecasting/demo_covariates.py',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/covariates-forecasting/output/covariates_metadata.json',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/covariates-forecasting/output/sales_with_covariates.csv',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/global-temperature/README.md',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/global-temperature/generate_animation_data.py',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/global-temperature/generate_gif.py',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/global-temperature/generate_html.py',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/global-temperature/output/animation_data.json',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/global-temperature/output/forecast_output.csv',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/global-temperature/output/forecast_output.json',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/global-temperature/output/interactive_forecast.html',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/global-temperature/run_example.sh',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/global-temperature/run_forecast.py',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/global-temperature/temperature_anomaly.csv',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/examples/global-temperature/visualize_forecast.py',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/references/api_reference.md',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/references/data_preparation.md',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/references/system_requirements.md',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/scripts/check_system.py',
    'skills/scientific-computing/references/scientific-skills/timesfm-forecasting/scripts/forecast_csv.py',
    'skills/sciwrite/SKILL.md',
    'skills/sciwrite/references/section-guidance.md',
    'skills/sciwrite/references/summary-paragraph.md',
    'skills/tdd/SKILL.md',
    'skills/tdd/mocking.md',
    'skills/tdd/tests.md',
    'skills/vercel-react-best-practices/AGENTS.md',
    'skills/vercel-react-best-practices/README.md',
    'skills/vercel-react-best-practices/SKILL.md',
    'skills/vercel-react-best-practices/rules/_sections.md',
    'skills/vercel-react-best-practices/rules/_template.md',
    'skills/vercel-react-best-practices/rules/advanced-effect-event-deps.md',
    'skills/vercel-react-best-practices/rules/advanced-event-handler-refs.md',
    'skills/vercel-react-best-practices/rules/advanced-init-once.md',
    'skills/vercel-react-best-practices/rules/advanced-use-latest.md',
    'skills/vercel-react-best-practices/rules/async-api-routes.md',
    'skills/vercel-react-best-practices/rules/async-cheap-condition-before-await.md',
    'skills/vercel-react-best-practices/rules/async-defer-await.md',
    'skills/vercel-react-best-practices/rules/async-dependencies.md',
    'skills/vercel-react-best-practices/rules/async-parallel.md',
    'skills/vercel-react-best-practices/rules/async-suspense-boundaries.md',
    'skills/vercel-react-best-practices/rules/bundle-analyzable-paths.md',
    'skills/vercel-react-best-practices/rules/bundle-barrel-imports.md',
    'skills/vercel-react-best-practices/rules/bundle-conditional.md',
    'skills/vercel-react-best-practices/rules/bundle-defer-third-party.md',
    'skills/vercel-react-best-practices/rules/bundle-dynamic-imports.md',
    'skills/vercel-react-best-practices/rules/bundle-preload.md',
    'skills/vercel-react-best-practices/rules/client-event-listeners.md',
    'skills/vercel-react-best-practices/rules/client-localstorage-schema.md',
    'skills/vercel-react-best-practices/rules/client-passive-event-listeners.md',
    'skills/vercel-react-best-practices/rules/client-swr-dedup.md',
    'skills/vercel-react-best-practices/rules/js-batch-dom-css.md',
    'skills/vercel-react-best-practices/rules/js-cache-function-results.md',
    'skills/vercel-react-best-practices/rules/js-cache-property-access.md',
    'skills/vercel-react-best-practices/rules/js-cache-storage.md',
    'skills/vercel-react-best-practices/rules/js-combine-iterations.md',
    'skills/vercel-react-best-practices/rules/js-early-exit.md',
    'skills/vercel-react-best-practices/rules/js-flatmap-filter.md',
    'skills/vercel-react-best-practices/rules/js-hoist-regexp.md',
    'skills/vercel-react-best-practices/rules/js-index-maps.md',
    'skills/vercel-react-best-practices/rules/js-length-check-first.md',
    'skills/vercel-react-best-practices/rules/js-min-max-loop.md',
    'skills/vercel-react-best-practices/rules/js-request-idle-callback.md',
    'skills/vercel-react-best-practices/rules/js-set-map-lookups.md',
    'skills/vercel-react-best-practices/rules/js-tosorted-immutable.md',
    'skills/vercel-react-best-practices/rules/rendering-activity.md',
    'skills/vercel-react-best-practices/rules/rendering-animate-svg-wrapper.md',
    'skills/vercel-react-best-practices/rules/rendering-conditional-render.md',
    'skills/vercel-react-best-practices/rules/rendering-content-visibility.md',
    'skills/vercel-react-best-practices/rules/rendering-hoist-jsx.md',
    'skills/vercel-react-best-practices/rules/rendering-hydration-no-flicker.md',
    'skills/vercel-react-best-practices/rules/rendering-hydration-suppress-warning.md',
    'skills/vercel-react-best-practices/rules/rendering-resource-hints.md',
    'skills/vercel-react-best-practices/rules/rendering-script-defer-async.md',
    'skills/vercel-react-best-practices/rules/rendering-svg-precision.md',
    'skills/vercel-react-best-practices/rules/rendering-usetransition-loading.md',
    'skills/vercel-react-best-practices/rules/rerender-defer-reads.md',
    'skills/vercel-react-best-practices/rules/rerender-dependencies.md',
    'skills/vercel-react-best-practices/rules/rerender-derived-state-no-effect.md',
    'skills/vercel-react-best-practices/rules/rerender-derived-state.md',
    'skills/vercel-react-best-practices/rules/rerender-functional-setstate.md',
    'skills/vercel-react-best-practices/rules/rerender-lazy-state-init.md',
    'skills/vercel-react-best-practices/rules/rerender-memo-with-default-value.md',
    'skills/vercel-react-best-practices/rules/rerender-memo.md',
    'skills/vercel-react-best-practices/rules/rerender-move-effect-to-event.md',
    'skills/vercel-react-best-practices/rules/rerender-no-inline-components.md',
    'skills/vercel-react-best-practices/rules/rerender-simple-expression-in-memo.md',
    'skills/vercel-react-best-practices/rules/rerender-split-combined-hooks.md',
    'skills/vercel-react-best-practices/rules/rerender-transitions.md',
    'skills/vercel-react-best-practices/rules/rerender-use-deferred-value.md',
    'skills/vercel-react-best-practices/rules/rerender-use-ref-transient-values.md',
    'skills/vercel-react-best-practices/rules/server-after-nonblocking.md',
    'skills/vercel-react-best-practices/rules/server-auth-actions.md',
    'skills/vercel-react-best-practices/rules/server-cache-lru.md',
    'skills/vercel-react-best-practices/rules/server-cache-react.md',
    'skills/vercel-react-best-practices/rules/server-dedup-props.md',
    'skills/vercel-react-best-practices/rules/server-hoist-static-io.md',
    'skills/vercel-react-best-practices/rules/server-no-shared-module-state.md',
    'skills/vercel-react-best-practices/rules/server-parallel-fetching.md',
    'skills/vercel-react-best-practices/rules/server-parallel-nested-fetching.md',
    'skills/vercel-react-best-practices/rules/server-serialization.md',
    'skills/verify-claims/SKILL.md',
    'skills/verify-claims/references/claim-taxonomy.md',
    'skills/verify-claims/references/overclaiming-rules.md',
    'skills/verify-claims/scripts/claim_audit.py',
    'skills/vitest/SKILL.md',
    'skills/vitest/references/advanced-environments.md',
    'skills/vitest/references/advanced-projects.md',
    'skills/vitest/references/advanced-type-testing.md',
    'skills/vitest/references/advanced-vi.md',
    'skills/vitest/references/core-cli.md',
    'skills/vitest/references/core-config.md',
    'skills/vitest/references/core-describe.md',
    'skills/vitest/references/core-expect.md',
    'skills/vitest/references/core-hooks.md',
    'skills/vitest/references/core-test-api.md',
    'skills/vitest/references/features-benchmarking.md',
    'skills/vitest/references/features-concurrency.md',
    'skills/vitest/references/features-context.md',
    'skills/vitest/references/features-coverage.md',
    'skills/vitest/references/features-filtering.md',
    'skills/vitest/references/features-mocking.md',
    'skills/vitest/references/features-reporters.md',
    'skills/vitest/references/features-snapshots.md',
    'skills/vitest/references/features-test-tags.md',
    'skills/web-design-guidelines/SKILL.md',
    'templates/web-research-keys.example.json',
)

if __name__ == "__main__":
    raise SystemExit(main())
