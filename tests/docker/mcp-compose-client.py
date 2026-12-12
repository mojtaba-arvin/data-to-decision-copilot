from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx2
from mcp import ClientSession
from mcp.client.auth.extensions.client_credentials import ClientCredentialsOAuthProvider
from mcp.client.streamable_http import streamable_http_client


class InMemoryTokenStorage:
    def __init__(self) -> None:
        self.tokens: Any = None
        self.client_info: Any = None

    async def get_tokens(self) -> Any:
        return self.tokens

    async def set_tokens(self, tokens: Any) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> Any:
        return self.client_info

    async def set_client_info(self, client_info: Any) -> None:
        self.client_info = client_info


async def run() -> None:
    expectation = os.environ["D2D_MCP_EXPECTATION"]
    issuer = "http://127.0.0.1:8766"
    resource = f"{issuer}/mcp"
    client_id = os.environ["D2D_MCP_CLIENT_ID"]
    client_secret = os.environ["D2D_MCP_CLIENT_SECRET"]
    if expectation in {"revoked", "foreign"}:
        async with httpx2.AsyncClient(timeout=10.0, trust_env=False) as client:
            response = await client.post(
                f"{issuer}/token",
                data={
                    "grant_type": "client_credentials",
                    "resource": resource,
                    "scope": "mcp:connect",
                },
                auth=(client_id, client_secret),
            )
        assert response.status_code == 401, response.text
        assert response.json().get("error") == "invalid_client", response.text
        label = "foreign-tenant" if expectation == "foreign" else "revoked"
        print(f"PASS: {label} MCP client credentials are rejected")
        return

    storage = InMemoryTokenStorage()
    oauth = ClientCredentialsOAuthProvider(
        server_url=resource,
        storage=storage,
        client_id=client_id,
        client_secret=client_secret,
        scope=os.environ.get("D2D_MCP_SCOPE", "mcp:connect query:execute"),
        issuer=issuer,
    )
    async with (
        httpx2.AsyncClient(
            auth=oauth,
            base_url=issuer,
            timeout=30.0,
            trust_env=False,
        ) as http_client,
        streamable_http_client(resource, http_client=http_client) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
        await session.initialize()
        result = await session.call_tool(
            "d2d_query",
            {"question": "count rows in sales"},
        )
        if expectation == "allow":
            assert result.is_error is not True, result
            output = " ".join(getattr(item, "text", "") for item in result.content)
            assert "4" in output, output
        elif expectation == "deny":
            assert result.is_error is True, result
        else:
            raise ValueError(f"unknown expectation: {expectation}")
    print(f"PASS: MCP client expectation={expectation}")


if __name__ == "__main__":
    asyncio.run(run())
