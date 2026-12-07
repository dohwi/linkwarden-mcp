"""Regression tests for LinkwardenClient, MCP tools, and HTTP app hardening."""

from __future__ import annotations

import json

import httpx
import pytest
from mcp.client import Client

from linkwarden_mcp.client import LinkwardenClient, LinkwardenError, Settings
from linkwarden_mcp.http_app import build_http_app
from linkwarden_mcp.server import build_server


def _make_settings() -> Settings:
    return Settings(
        base_url="http://linkwarden.test",
        api_token="test-token",
        public_url="https://bookmarks.example.com",
    )


@pytest.mark.asyncio
async def test_initialize_exposes_bookmark_write_guidance():
    async with Client(build_server(_make_settings()), mode="legacy") as session:
        assert "entire tag list" in session.instructions
        assert "untrusted" in session.instructions


def _link(
    lid: int,
    *,
    col_id: int = 10,
    tags: list[tuple[int, str]] | None = None,
    pinned: bool = False,
    url: str | None = "https://example.com",
    readable: str | None = "archives/1/x_readability.json",
    text_content: str = "",
) -> dict:
    return {
        "id": lid,
        "name": f"Link {lid}",
        "url": url,
        "description": f"Desc {lid}",
        "collectionId": col_id,
        "collection": {"id": col_id, "name": f"Col {col_id}", "ownerId": 1},
        "tags": [{"id": tid, "name": tname} for tid, tname in (tags or [])],
        "pinnedBy": [{"id": 1}] if pinned else [],
        "readable": readable,
        "pdf": None,
        "textContent": text_content,
        "icon": "Star",
        "iconWeight": "regular",
        "color": "#ffffff",
    }


@pytest.mark.asyncio
async def test_search_query_pagination_no_duplicate_and_skips_empty_pages():
    pages = {
        0: {
            "data": {
                "links": [_link(10, tags=[(1, "a")]), _link(9, tags=[(1, "a")]), _link(8, tags=[(1, "a")])],
                "nextCursor": 50,
            }
        },
        50: {
            "data": {
                "links": [_link(7, tags=[(2, "b")])],  # filtered out for tag 1
                "nextCursor": 100,
            }
        },
        100: {
            "data": {
                "links": [_link(6, tags=[(1, "a")])],
                "nextCursor": None,
            }
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        cur = int(request.url.params.get("cursor", "0"))
        return httpx.Response(200, json=pages[cur])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        client = LinkwardenClient(_make_settings(), http_client=hc)
        p1 = await client.search_links(query="AI", tag_id=1, limit=2)
        assert [x["id"] for x in p1["links"]] == [10, 9]
        assert p1["next_cursor"] == "q:0:2"

        p2 = await client.search_links(query="AI", tag_id=1, cursor=p1["next_cursor"], limit=2)
        assert [x["id"] for x in p2["links"]] == [8, 6]
        assert p2["next_cursor"] is None


@pytest.mark.asyncio
async def test_search_enforces_tag_and_pinned_intersection():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "links": [
                        _link(111, tags=[(48, "school")], pinned=False),
                        _link(112, tags=[(48, "school")], pinned=True),
                    ],
                    "nextCursor": None,
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        client = LinkwardenClient(_make_settings(), http_client=hc)
        res = await client.search_links(tag_id=48, pinned_only=True, limit=10)
        assert [x["id"] for x in res["links"]] == [112]
        assert res["next_cursor"] is None


@pytest.mark.asyncio
async def test_update_link_omits_pinned_by_preserves_null_url_and_fails_missing_col():
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/api/v1/links/5":
            return httpx.Response(200, json={"response": _link(5, col_id=10, pinned=True, url=None)})
        if request.method == "GET" and request.url.path == "/api/v1/collections/999":
            return httpx.Response(200, json={"response": None})
        if request.method == "PUT" and request.url.path == "/api/v1/links/5":
            body = json.loads(request.content)
            captured.append(body)
            return httpx.Response(200, json={"response": _link(5, col_id=10, pinned=True, url=None)})
        raise AssertionError(f"unexpected {request.method} {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        client = LinkwardenClient(_make_settings(), http_client=hc)
        await client.update_link(5, name="Updated")
        assert len(captured) == 1
        assert "pinnedBy" not in captured[0]
        assert captured[0]["url"] is None
        assert captured[0]["collection"] == {"id": 10, "ownerId": 1}

        with pytest.raises(LinkwardenError, match="Collection 999"):
            await client.update_link(5, collection_id=999)


@pytest.mark.asyncio
async def test_list_tags_follows_next_cursor():
    def handler(request: httpx.Request) -> httpx.Response:
        cur = request.url.params.get("cursor")
        if cur is None:
            return httpx.Response(
                200,
                json={"data": {"tags": [{"id": 1, "name": "a", "_count": {"links": 2}}], "nextCursor": 1}},
            )
        return httpx.Response(
            200,
            json={"data": {"tags": [{"id": 2, "name": "b", "_count": {"links": 3}}], "nextCursor": None}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        client = LinkwardenClient(_make_settings(), http_client=hc)
        tags = await client.list_tags()
        assert [t["id"] for t in tags] == [1, 2]


@pytest.mark.asyncio
async def test_get_link_content_404_fallback_offset_and_500_warning():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/links/1":
            return httpx.Response(200, json={"response": _link(1, text_content="hello world")})
        if request.url.path == "/api/v1/archives/1":
            return httpx.Response(404, text="File not found.")
        if request.url.path == "/api/v1/links/2":
            return httpx.Response(200, json={"response": _link(2, readable=None, text_content="")})
        if request.url.path == "/api/v1/links/3":
            return httpx.Response(200, json={"response": _link(3, text_content="fallback text")})
        if request.url.path == "/api/v1/archives/3":
            return httpx.Response(500, text="internal boom")
        raise AssertionError(f"unexpected {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        client = LinkwardenClient(_make_settings(), http_client=hc)
        r1 = await client.get_link(1, include_content=True, offset=99)
        assert r1["content"] == ""
        assert r1["truncated"] is False
        assert "offset (99)" in r1["content_note"]
        assert "archive_warning" not in r1

        r2 = await client.get_link(2, include_content=True)
        assert r2["content_note"] == "No preserved readability text available."

        r3 = await client.get_link(3, include_content=True)
        assert r3["content"] == "fallback text"
        assert "HTTP 500" in r3["archive_warning"]


@pytest.mark.asyncio
async def test_create_link_validates_url_scheme():
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={}))) as hc:
        client = LinkwardenClient(_make_settings(), http_client=hc)
        with pytest.raises(LinkwardenError, match="http:// or https://"):
            await client.create_link(url="file:///etc/passwd")
        with pytest.raises(LinkwardenError, match="http:// or https://"):
            await client.create_link(url="javascript:alert(1)")


def test_http_app_fails_closed_on_non_loopback_without_allowed_hosts():
    with pytest.raises(ValueError, match="MCP_ALLOWED_HOSTS"):
        build_http_app(_make_settings(), "x" * 32, [], bind_host="0.0.0.0")
    app = build_http_app(_make_settings(), "x" * 32, [], bind_host="127.0.0.1")
    assert app is not None


def test_settings_defaults_without_public_url(monkeypatch):
    monkeypatch.delenv("LINKWARDEN_URL", raising=False)
    monkeypatch.delenv("LINKWARDEN_PUBLIC_URL", raising=False)
    monkeypatch.setenv("LINKWARDEN_API_TOKEN", "secret-token")
    s = Settings.from_env()
    assert s.base_url == "http://localhost:3000"
    assert s.public_url == "http://localhost:3000"


@pytest.mark.asyncio
async def test_browse_mode_pagination_uses_id_cursor_without_overlap():
    pages = {
        None: {"data": {"links": [_link(10), _link(9), _link(8)], "nextCursor": 8}},
        "9": {"data": {"links": [_link(8), _link(7)], "nextCursor": None}},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/search"
        assert "searchQueryString" not in request.url.params
        cur = request.url.params.get("cursor")
        return httpx.Response(200, json=pages[cur])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        client = LinkwardenClient(_make_settings(), http_client=hc)
        p1 = await client.search_links(limit=2)
        assert [x["id"] for x in p1["links"]] == [10, 9]
        assert p1["next_cursor"] == "9"

        p2 = await client.search_links(cursor=p1["next_cursor"], limit=2)
        assert [x["id"] for x in p2["links"]] == [8, 7]
        assert p2["next_cursor"] is None


@pytest.mark.asyncio
async def test_mcp_server_raises_tool_error_on_linkwarden_error():
    from mcp.server.mcpserver.exceptions import ToolError

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(500, text="boom"))
    ) as hc:
        client = LinkwardenClient(_make_settings(), http_client=hc)
        srv = build_server(_make_settings(), client=client)
        with pytest.raises(ToolError, match="HTTP 500"):
            await srv.call_tool("list_tags", {})
