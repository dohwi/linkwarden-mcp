"""MCP Skills extension (SEP-2640) served by linkwarden-mcp."""

from __future__ import annotations

import hashlib
from typing import Any, Literal

import pytest
from mcp.client import Client
from mcp.shared.exceptions import MCPError
from mcp_types import RequestParams
from mcp_types._types import Request
from pydantic import TypeAdapter

from linkwarden_mcp.client import Settings
from linkwarden_mcp.server import build_server
from linkwarden_mcp.skills import SKILLS_EXTENSION_ID, SkillsExtension

URI = "skill://linkwarden/SKILL.md"
_ANY = TypeAdapter(dict[str, Any])


class _Params(RequestParams):
    uri: str | None = None
    cursor: str | None = None


class _ListReq(Request[_Params, Literal["skills/list"]]):
    method: Literal["skills/list"] = "skills/list"


class _GetReq(Request[_Params, Literal["skills/get"]]):
    method: Literal["skills/get"] = "skills/get"


def _settings() -> Settings:
    return Settings(base_url="http://lw.test", api_token="t", public_url="https://bookmarks.example.com")


async def _call(client: Client, req: Request[Any, Any]) -> dict[str, Any]:
    return await client.session.send_request(req, _ANY)


async def test_capability_advertised_on_modern_protocol():
    async with Client(build_server(_settings())) as client:
        assert client.server_capabilities.extensions == {SKILLS_EXTENSION_ID: {}}


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_skill_catalog_and_reads_round_trip(mode):
    async with Client(build_server(_settings()), mode=mode) as client:
        assert URI in (client.instructions or "")

        listed = await _call(client, _ListReq(params=_Params()))
        assert listed["cacheScope"] == "private" and listed["ttlMs"] == 0
        assert [s["uri"] for s in listed["skills"]] == [URI]
        skill = listed["skills"][0]
        assert skill["frontmatter"]["name"] == "linkwarden"
        assert 0 < len(skill["frontmatter"]["description"]) <= 1024

        read = await client.read_resource(URI)
        text = read.contents[0].text
        assert read.contents[0].mime_type == "text/markdown"
        raw = text.encode()
        (res,) = [r for r in skill["resources"] if r["uri"] == URI]
        assert res == {"uri": URI, "digest": "sha256:" + hashlib.sha256(raw).hexdigest(), "size": len(raw)}
        assert "tags` replaces the entire tag list" in text

        got = await _call(client, _GetReq(params=_Params(uri=URI)))
        assert got["skill"] == skill

        listed_resources = await client.list_resources()
        assert URI in [str(r.uri) for r in listed_resources.resources]


async def test_unknown_skill_and_cursor_are_invalid_params():
    async with Client(build_server(_settings()), mode="legacy") as client:
        with pytest.raises(MCPError) as err:
            await _call(client, _GetReq(params=_Params(uri="skill://nope/SKILL.md")))
        assert err.value.code == -32602
        with pytest.raises(MCPError) as err:
            await _call(client, _ListReq(params=_Params(cursor="x")))
        assert err.value.code == -32602


@pytest.mark.parametrize(
    "files",
    [
        {"SKILL.md": "no frontmatter"},
        {"SKILL.md": "---\nname: other\ndescription: d\n---\n"},
        {"SKILL.md": "---\nname: ok\n---\n"},
        {"README.md": "x"},
    ],
)
def test_invalid_skills_are_rejected(files):
    with pytest.raises(ValueError):
        SkillsExtension({"ok": files})


def test_resources_include_every_file_sorted_and_skip_dotfiles():
    ext = SkillsExtension(
        {"ok": {"SKILL.md": "---\nname: ok\ndescription: d\n---\nbody", "references/a.md": "a", ".hidden": "h"}}
    )
    uris = [r["uri"] for r in ext.entries[0]["resources"]]
    assert uris == ["skill://ok/SKILL.md", "skill://ok/references/a.md"]
