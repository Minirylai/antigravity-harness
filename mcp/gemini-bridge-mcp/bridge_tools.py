"""Static tool catalogue and narrowly scoped adapters for local data."""

from __future__ import annotations

import json
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from common import (
    REPLY_CHARS,
    BridgeError,
    capture,
    child_env,
    clean,
    executable,
    redact,
)
from downstream import ROUTES, Downstream
from sandbox import (
    MAX_FILE,
    checked,
    parts_for,
    read_bytes,
    read_handle,
    read_text,
)

SKILL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\Z")
FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)^---[ \t]*(?:\r?\n|\Z)", re.DOTALL | re.MULTILINE)


def text(description, maximum=1500, minimum=1, choices=None):
    field = {"type": "string", "description": description, "minLength": minimum, "maxLength": maximum}
    if choices is not None:
        field["enum"] = list(choices)
    return field


def integer(description, maximum, minimum=1):
    return {"type": "integer", "description": description, "minimum": minimum, "maximum": maximum}


def boolean(description):
    return {"type": "boolean", "description": description}


@dataclass(frozen=True)
class Tool:
    description: str
    fields: dict
    required: tuple = ()
    write: bool = False
    external: bool = False

    def schema(self, name):
        return {"name": name, "description": self.description,
                "inputSchema": {"type": "object", "properties": self.fields, "required": list(self.required),
                                "additionalProperties": False},
                "annotations": {"readOnlyHint": not self.write, "destructiveHint": self.write,
                                "idempotentHint": not self.write, "openWorldHint": self.external}}

    def validate(self, arguments):
        if not isinstance(arguments, dict) or any(
                key not in self.fields for key in arguments) or any(key not in arguments for key in self.required):
            raise BridgeError("Missing or unexpected tool arguments; use its advertised schema.")
        for key, value in arguments.items():
            spec = self.fields[key]
            if spec["type"] == "string":
                valid = (isinstance(value, str) and spec["minLength"] <= len(value) <= spec["maxLength"]
                         and "\0" not in value and not re.search(r"[\ud800-\udfff]", value)
                         and ("enum" not in spec or value in spec["enum"]))
            elif spec["type"] == "integer":
                valid = type(value) is int and spec["minimum"] <= value <= spec["maximum"]
            else:
                valid = type(value) is bool
            if not valid:
                raise BridgeError(f"Invalid value for {key}; use its advertised type and limits.")


ROOT = integer("Index of a configured workspace; defaults to 0.", 15, 0)
PATH = text("Relative path within that workspace; use '.' for the root.")
QUERY = text("Search query. For external providers, use public information only.", 3000)
REPO = text("Public GitHub repository in owner/repo form.", 160)
PAGE = integer("Maximum number of entries to return.", 150)

TOOLS = {
    "list_files": Tool("List approved roots or enumerate safe paths below one workspace directory.",
                       {"root": ROOT, "path": PATH, "limit": PAGE}),
    "read_file": Tool("Read bounded lines of a UTF-8 workspace file; line numbers start at 1.",
                      {"root": ROOT, "path": PATH, "start_line": integer("First line to return.", 500_000),
                       "end_line": integer("Last line to return, inclusive.", 500_000),
                       "max_chars": integer("Maximum returned text characters.", 32_000)}, ("path",)),
    "search_files": Tool("Find a literal string in approved UTF-8 files, with filenames and line numbers.",
                         {"root": ROOT, "path": PATH, "query": text("Literal text to find.", 250), "limit": PAGE,
                          "case_sensitive": boolean("Match letter case; defaults to false.")}, ("query",)),
    "git_status": Tool("Show safe paths changed in a Git checkout configured as a workspace root.", {"root": ROOT}),
    "git_diff": Tool("Show uncommitted Git changes for approved paths, with unsafe paths omitted.",
                     {"root": ROOT, "path": PATH, "staged": boolean("Show the index versus HEAD instead.")}),
    "list_skills": Tool("List the skills included in this public release by name and description.",
                        {"offset": integer("Zero-based catalogue offset.", 2000, 0), "limit": PAGE}),
    "read_skill": Tool("Read a listed skill's SKILL.md or a Markdown file under its references directory.",
                       {"name": text("Skill name from list_skills.", 100),
                        "reference": text("Optional path such as references/example.md.")}, ("name",)),
    "read_workstyle": Tool("Read the compact local harness workstyle rules.", {}),
    "web_exa_search": Tool("Search the public web with Exa.", {"query": QUERY, "num_results": integer("Result limit.", 10)}, ("query",), external=True),
    "web_tavily_search": Tool("Search the public web with Tavily.", {"query": QUERY, "max_results": integer("Result limit.", 10)}, ("query",), external=True),
    "web_openalex_search": Tool("Find scholarly works indexed by OpenAlex.", {"query": QUERY, "limit": integer("Result limit.", 15)}, ("query",), external=True),
    "context7_resolve": Tool("Resolve a public library name to a Context7 library ID.",
                            {"libraryName": text("Library's official name.", 200), "query": QUERY},
                            ("libraryName", "query"), external=True),
    "context7_query": Tool("Read public library documentation from Context7.",
                          {"libraryId": text("Exact Context7 library ID.", 250), "query": QUERY,
                           "language": text("Programming language.", 50), "version": text("Library version.", 50)},
                          ("libraryId", "query"), external=True),
    "deepwiki_structure": Tool("List wiki topics for a public GitHub repository.", {"repoName": REPO}, ("repoName",), external=True),
    "deepwiki_ask": Tool("Ask DeepWiki about a public GitHub repository.",
                         {"repoName": REPO, "question": QUERY}, ("repoName", "question"), external=True),
}


def limit_text(value, size, *, truncated=False):
    value = redact(value, truncated=truncated)
    return value if len(value) <= size else value[:size] + "\n[output truncated]"


def skill_meta(content):
    match = FRONTMATTER.match(content)
    if match is None:
        return None
    fields = {}
    for field in ("name", "description"):
        values = re.findall(rf"^{field}:[ \t]*(.*)((?:\n[ \t]+[^\n]*)*)", match[1], re.MULTILINE)
        if len(values) != 1:
            return None
        val, continuation = values[0]
        val = val.strip()
        if re.fullmatch(r"[|>][-+]?", val):
            val = " ".join(continuation.split())
        elif val.startswith('"') and val.endswith('"'):
            try:
                val = json.loads(val)
            except ValueError:
                val = val[1:-1]
        elif val.startswith("'") and val.endswith("'"):
            val = val[1:-1].replace("''", "'")
        elif continuation:
            val = " ".join((val + continuation).split())
        fields[field] = val
    if not SKILL_NAME.fullmatch(fields["name"]) or not fields["description"]:
        return None
    return fields


class BridgeTools:
    def __init__(self, sandbox, mode, home: Path, repo: Path, *, downstream=None):
        self.sandbox, self.mode, self.home, self.repo = sandbox, mode, home, repo
        self.downstream = downstream if downstream is not None else Downstream(home, sandbox.roots)
        self.env = child_env(home, sandbox.roots)
        self.git = executable("git", self.env, sandbox.roots)
        if mode != "readonly":
            raise BridgeError("The public Bridge is read-only.")
        self.catalogue = TOOLS

    def list_tools(self):
        return [tool.schema(name) for name, tool in self.catalogue.items()]

    def invoke(self, name, args, hide=""):
        tool = self.catalogue.get(name)
        if tool is None:
            raise BridgeError("Tool is unavailable in this mode.")
        tool.validate(args)
        try:
            if name in ROUTES:
                if "repoName" in args and not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args["repoName"]):
                    raise BridgeError("Use a public GitHub repository in owner/repo form.")
                if clean(args, hide) != args:
                    raise BridgeError("Remove credentials from the downstream query before retrying.")
                result = self.downstream.call(name, args)
                result["text"] = limit_text(clean(result["text"], hide), 30_000)
            else:
                result = getattr(self, name)(**args)
            result = clean(result, hide)
            output = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            if len(output) > REPLY_CHARS:
                output = json.dumps({"preview": output[:REPLY_CHARS - 128], "truncated": True}, ensure_ascii=False)
            return output
        except (OSError, UnicodeError, ValueError, RecursionError):
            raise BridgeError("The approved local data is unavailable or could not be decoded.") from None

    def list_files(self, root=None, path=".", limit=100):
        if root is None and path == ".":
            return {"roots": [{"index": i, "path": str(p)} for i, p in enumerate(self.sandbox.roots)]}
        root = 0 if root is None else root
        base = self.sandbox.root(root)
        files = []
        for candidate, directory in self.sandbox.walk(root, path):
            files.append({"path": candidate.relative_to(base).as_posix(), "directory": directory})
            if len(files) > limit:
                break
        return {"entries": files[:limit], "truncated": len(files) > limit, "scan_limit": 5000}

    def read_file(self, path, root=0, start_line=1, end_line=None, max_chars=16_000):
        if end_line is None:
            end_line = start_line + 399
        if not start_line <= end_line < start_line + 400:
            raise BridgeError("Request at most 400 consecutive lines.")
        data, truncated = read_text(self.sandbox.path(root, path))
        lines = redact(data, preserve_lines=True, truncated=truncated).splitlines(keepends=True)
        value = "".join(lines[start_line - 1:end_line])
        return {"path": path, "start_line": start_line, "end_line": min(end_line, len(lines)), "text": value[:max_chars],
                "truncated": truncated or end_line < len(lines) or len(value) > max_chars}

    def search_files(self, query, root=0, path=".", limit=40, case_sensitive=False):
        if not query.isprintable():
            raise BridgeError("Search needs a printable single-line literal.")
        query = query if case_sensitive else query.casefold()
        base = self.sandbox.root(root)
        partial = False
        found, byte_budget, deadline = [], 8 * 1024 * 1024, time.monotonic() + 5
        for candidate, directory in self.sandbox.walk(root, path):
            if directory:
                continue
            if byte_budget <= 0 or time.monotonic() >= deadline:
                return {"matches": found, "truncated": True}
            try:
                content, file_truncated = read_text(candidate, min(256 * 1024, byte_budget))
            except (OSError, BridgeError):
                continue
            byte_budget -= len(content.encode("utf-8"))
            partial |= file_truncated
            for line, value in enumerate(redact(content, preserve_lines=True, truncated=file_truncated).splitlines(), 1):
                if query in (value if case_sensitive else value.casefold()):
                    found.append({"path": candidate.relative_to(base).as_posix(), "line": line, "text": value[:700]})
                    if len(found) >= limit:
                        return {"matches": found, "truncated": True}
        return {"matches": found, "truncated": partial, "scan_limit": 5000}

    def _git_config(self, base):
        if self.git is None:
            raise BridgeError("Git is not available on the local PATH.")
        git_dir = base / ".git"
        if not stat.S_ISDIR(checked(git_dir, private=True).st_mode):
            raise BridgeError("Use a standalone Git checkout, not a linked worktree.")
        for part in ("HEAD", "config", "objects", "refs", "index", "packed-refs", "info/attributes"):
            checked(git_dir / part, missing=True, private=True)
        for part in ("commondir", "objects/info/alternates", "objects/info/http-alternates"):
            if checked(git_dir / part, missing=True, private=True) is not None:
                raise BridgeError("Git metadata refers outside the approved checkout.")
        env = dict(self.env, GIT_DIR=str(git_dir), GIT_WORK_TREE=str(base), GIT_OPTIONAL_LOCKS="0",
                   GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_SYSTEM=os.devnull, GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TERMINAL_PROMPT="0", GIT_ATTR_NOSYSTEM="1", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
                   GIT_LITERAL_PATHSPECS="1")
        argv = (self.git, "--no-pager", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
                "-c", f"core.attributesFile={os.devnull}", "-c", "maintenance.auto=false")
        code, config = capture((*argv, "config", "--local", "--no-includes", "--null", "--list"), cwd=self.home, env=env)
        if code:
            raise BridgeError("Git could not inspect this checkout.")
        for row in config.split(b"\x00"):
            key = row.partition(b"\n")[0].lower()
            if (key.startswith((b"include.", b"includeif.", b"filter.")) or key.endswith(b".promisor")
                    or key in (b"core.worktree", b"extensions.partialclone", b"extensions.worktreeconfig")):
                raise BridgeError("Git checkout uses includes, filters, or an external object source; inspect locally.")
        return argv, env

    def _git_path(self, root, raw):
        try:
            path = raw.decode("utf-8").replace("\\", "/") if os.name == "nt" else raw.decode("utf-8")
            candidate = self.sandbox.path(root, path, missing=True)
            info = checked(candidate, missing=True)
            if info and not stat.S_ISREG(info.st_mode):
                return None
            # Git pathspecs on POSIX would interpret a backslash literally, not as a separator.
            return path if "\\" not in path else None
        except (OSError, UnicodeError, BridgeError):
            return None

    def git_status(self, root=0):
        base = self.sandbox.root(root)
        argv, env = self._git_config(base)
        code, data = capture((*argv, "status", "--porcelain=v1", "-z", "--no-renames",
                              "--untracked-files=all", "--ignore-submodules=all"), cwd=self.home, env=env)
        if code:
            raise BridgeError("Git status failed in the approved checkout.")
        changed = [{"status": row[:2].decode("ascii"), "path": path} for row in data.split(b"\0") if len(row) >= 4
                   and (path := self._git_path(root, row[3:])) is not None]
        return {"changes": changed[:150], "truncated": len(changed) > 150}

    def git_diff(self, root=0, path=".", staged=False):
        base = self.sandbox.root(root)
        self.sandbox.path(root, path, missing=True)
        argv, env = self._git_config(base)
        args = (*argv, "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--ignore-submodules=all")
        if staged:
            args += ("--cached",)
        code, data = capture((*args, "--name-only", "-z", "--", *(() if path == "." else (path.replace("\\", "/"),))),
                             cwd=self.home, env=env)
        if code:
            raise BridgeError("Git diff failed in the approved checkout.")
        candidates = [raw for raw in data.split(b"\0") if raw]
        # Even literal Git pathspecs match descendants. Do not issue a patch for
        # a file-to-directory transition that could bring excluded descendants in.
        parents = {raw[:i].lower() for raw in candidates for i, char in enumerate(raw) if char == 47}
        safe = [name for raw in candidates if raw.lower() not in parents and (name := self._git_path(root, raw)) is not None]
        paths, budget = [], 8000
        for name in safe[:60]:
            budget -= len(name) + 4
            if budget < 0:
                break
            paths.append(name)
        if not paths:
            return {"diff": "", "truncated": bool(safe)}
        code, data = capture((*args, "--", *paths), cwd=self.home, env=env, cap=384_000)
        if code:
            raise BridgeError("Git could not read the approved changes.")
        value = redact(data.decode("utf-8", errors="replace"))
        return {"diff": value[:30_000], "truncated": len(value) > 30_000 or len(paths) < len(safe)}

    def _skill_entry(self, path, label):
        content, truncated = read_bytes(path)
        if truncated:
            return None
        content = content.decode("utf-8-sig")
        meta = skill_meta(content)
        if meta:
            return {**meta, "source": label}, content
        return None

    def _skills(self):
        skills = {}
        base = self.repo / "skills"
        checked(base)
        for folder in sorted(base.iterdir()):
            if not SKILL_NAME.fullmatch(folder.name):
                continue
            path = folder / "SKILL.md"
            try:
                entry = self._skill_entry(path, "release")
            except (OSError, BridgeError, ValueError):
                continue
            if entry and entry[0]["name"] == folder.name:
                skills[folder.name] = (entry[0], path)
        return skills

    def list_skills(self, offset=0, limit=80):
        skills = [meta for meta, _ in self._skills().values()]
        skills.sort(key=lambda item: item["name"])
        return {"skills": [{**meta, "description": limit_text(meta["description"], 420)} for meta in skills[offset:offset + limit]],
                "total": len(skills),
                "next_offset": offset + limit if offset + limit < len(skills) else None}

    def read_skill(self, name, reference=None):
        selected = self._skills().get(name)
        if not selected:
            raise BridgeError("Skill is unavailable; use a name returned by list_skills.")
        meta, entry = selected
        if not reference or reference == "SKILL.md":
            item = self._skill_entry(entry, meta["source"])
            if not item:
                raise BridgeError("The skill changed during the read; retry.")
            content, truncated = item[1], False
        else:
            parts = parts_for(reference)
            if len(parts) < 2 or parts[0] != "references" or not parts[-1].endswith(".md"):
                raise BridgeError("Only Markdown files under the skill's references directory are allowed.")
            content, truncated = read_text(entry.parent.joinpath(*parts))
        return {**meta, "file": reference or "SKILL.md", "text": limit_text(content, 30_000, truncated=truncated),
                "truncated": truncated or len(content) > 30_000}

    def read_workstyle(self):
        text, truncated = read_text(self.repo / "antigravity/rules/workstyle.md", 32_000)
        return {"text": limit_text(text, 30_000, truncated=truncated)}
