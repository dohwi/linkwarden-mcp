"""HTTP mode: streamable-http MCP app wrapped with Bearer auth and /health."""

from __future__ import annotations

import hmac
import json

from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp, Receive, Scope, Send

from .client import Settings
from .server import build_server

_LOOPBACK_BINDS = {"127.0.0.1", "localhost", "::1"}
_LOOPBACK_ALLOWED_HOSTS = ["127.0.0.1:*", "localhost:*", "[::1]:*"]


class BearerAuth:
    """Require `Authorization: Bearer <token>` on all paths except /health."""

    def __init__(self, app: ASGIApp, token: str):
        self.app = app
        self._token = token.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] != "/health":
            headers = dict(scope["headers"])
            given = headers.get(b"authorization", b"")
            ok = given.startswith(b"Bearer ") and hmac.compare_digest(
                given[7:].strip(), self._token
            )
            if not ok:
                body = json.dumps({"error": "unauthorized"}).encode()
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"www-authenticate", b"Bearer"),
                            (b"content-length", str(len(body)).encode()),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


class Health:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] == "/health":
            body = b'{"status":"ok"}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


def build_http_app(
    settings: Settings,
    auth_token: str,
    allowed_hosts: list[str],
    *,
    bind_host: str = "127.0.0.1",
) -> ASGIApp:
    effective_hosts = [h.strip() for h in allowed_hosts if h.strip()]
    if not effective_hosts:
        if bind_host in _LOOPBACK_BINDS:
            effective_hosts = list(_LOOPBACK_ALLOWED_HOSTS)
        else:
            raise ValueError(
                "MCP_ALLOWED_HOSTS must be configured when binding to a non-loopback host"
            )

    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=effective_hosts,
        allowed_origins=[],
    )
    mcp_app = build_server(settings).streamable_http_app(
        stateless_http=True, json_response=True, transport_security=security
    )
    return Health(BearerAuth(mcp_app, auth_token))
