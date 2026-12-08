"""MCP Skills extension (SEP-2640, `io.modelcontextprotocol/skills`).

Serves bundled skill folders read-only: `skills/list`, `skills/get`, and each
file as a `skill://<name>/<path>` resource. Wire format follows the official
TypeScript SDK (`@modelcontextprotocol/server` `ext/skills`).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib import resources as pkg_resources
from typing import Any

from mcp.server.extension import Extension, MethodBinding, ResourceBinding
from mcp.server.mcpserver.resources import TextResource
from mcp.shared.exceptions import MCPError
from mcp_types import RequestParams

SKILLS_EXTENSION_ID = "io.modelcontextprotocol/skills"
INVALID_PARAMS = -32602
_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_MIME = {".md": "text/markdown", ".txt": "text/plain", ".json": "application/json"}


class ListSkillsParams(RequestParams):
    cursor: str | None = None


class GetSkillParams(RequestParams):
    uri: str


@dataclass(frozen=True)
class _Skill:
    entry: dict[str, Any]
    files: dict[str, tuple[str, str]]  # uri -> (text, mime)


def _frontmatter(text: str) -> dict[str, str]:
    """Parse the flat `key: value` frontmatter our bundled skills use."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n")
    if not text.startswith("---\n"):
        raise ValueError("SKILL.md must start with a --- frontmatter block")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ValueError("SKILL.md frontmatter is not closed")
    out: dict[str, str] = {}
    for line in text[4:end].split("\n"):
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        if not sep or not key.strip() or key != key.strip():
            raise ValueError(f"unsupported frontmatter line: {line!r}")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key in out:
            raise ValueError(f"duplicate frontmatter key: {key}")
        out[key] = value
    return out


def _build(name: str, files: Mapping[str, str]) -> _Skill:
    if not _NAME.fullmatch(name) or len(name) > 64:
        raise ValueError(f"invalid skill name: {name!r}")
    if "SKILL.md" not in files:
        raise ValueError(f"{name}: SKILL.md missing")
    fm = _frontmatter(files["SKILL.md"])
    if fm.get("name") != name:
        raise ValueError(f"{name}: frontmatter name must equal the folder name")
    desc = fm.get("description", "")
    if not desc or len(desc) > 1024:
        raise ValueError(f"{name}: description must be 1-1024 characters")
    base = f"skill://{name}/"
    served: dict[str, tuple[str, str]] = {}
    resources = []
    for path in sorted(files):
        if path.startswith(".") or "/." in path or ".." in path.split("/"):
            continue
        uri = base + path
        raw = files[path].encode()
        mime = _MIME.get(path[path.rfind(".") :], "text/plain")
        served[uri] = (files[path], mime)
        resources.append(
            {"uri": uri, "digest": "sha256:" + hashlib.sha256(raw).hexdigest(), "size": len(raw)}
        )
    resources.sort(key=lambda r: r["uri"])
    entry = {"uri": base + "SKILL.md", "frontmatter": fm, "resources": resources}
    return _Skill(entry=entry, files=served)


def load_package_skills(package: str, names: Sequence[str]) -> dict[str, dict[str, str]]:
    """Read `<package>/skill_data/<name>/**` text files (`_MIME` extensions) shipped in the wheel.

    Symlinks and dotfiles are skipped; bytes are decoded as UTF-8 without newline translation so
    published digests match the files on disk.
    """
    out: dict[str, dict[str, str]] = {}
    root = pkg_resources.files(package).joinpath("skill_data")
    for name in names:
        files: dict[str, str] = {}
        stack = [(root.joinpath(name), "")]
        while stack:
            node, prefix = stack.pop()
            for child in node.iterdir():
                rel = prefix + child.name
                if child.name.startswith(".") or getattr(child, "is_symlink", lambda: False)():
                    continue
                if child.is_dir():
                    stack.append((child, rel + "/"))
                elif child.is_file() and child.name[child.name.rfind(".") :] in _MIME:
                    files[rel] = child.read_bytes().decode("utf-8")
        out[name] = files
    return out


class SkillsExtension(Extension):
    """Static, bundled skills served over SEP-2640."""

    identifier = SKILLS_EXTENSION_ID

    def __init__(self, skills: Mapping[str, Mapping[str, str]]) -> None:
        self._skills = {
            s.entry["uri"]: s for s in (_build(n, f) for n, f in sorted(skills.items()))
        }

    @property
    def entries(self) -> list[dict[str, Any]]:
        return [s.entry for s in self._skills.values()]

    def resources(self) -> Sequence[ResourceBinding]:
        out = []
        for skill in self._skills.values():
            fm = skill.entry["frontmatter"]
            for uri, (text, mime) in skill.files.items():
                is_main = uri == skill.entry["uri"]
                out.append(
                    ResourceBinding(
                        TextResource(
                            uri=uri,
                            name=fm["name"] if is_main else uri.removeprefix("skill://"),
                            description=fm["description"] if is_main else None,
                            mime_type=mime,
                            text=text,
                        )
                    )
                )
        return out

    def methods(self) -> Sequence[MethodBinding]:
        return (
            MethodBinding("skills/list", ListSkillsParams, self._list),
            MethodBinding("skills/get", GetSkillParams, self._get),
        )

    async def _list(self, _ctx: Any, params: ListSkillsParams) -> dict[str, Any]:
        if params.cursor:
            raise MCPError(INVALID_PARAMS, "Invalid cursor")
        return {"skills": self.entries, "ttlMs": 0, "cacheScope": "private"}

    async def _get(self, _ctx: Any, params: GetSkillParams) -> dict[str, Any]:
        skill = self._skills.get(params.uri)
        if skill is None:
            raise MCPError(INVALID_PARAMS, f"No skill is served at {params.uri}")
        return {"skill": skill.entry, "ttlMs": 0, "cacheScope": "private"}
