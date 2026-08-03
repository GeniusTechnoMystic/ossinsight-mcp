"""Tests for ossinsight-mcp server."""
import asyncio
import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
import respx

from ossinsight_mcp.server import (
    BASE_URL,
    MAX_RETRIES,
    TOOLS,
    _call_api,
    handle_call_tool,
)
from mcp.types import CallToolRequestParams, CallToolResult


def test_server_imports():
    """Verify the server module imports without errors."""
    import ossinsight_mcp.server  # noqa: F401
    assert True


def test_tool_list():
    """Verify the TOOLS list has all 6 expected tools."""
    from ossinsight_mcp.server import TOOLS
    tool_names = {t.name for t in TOOLS}
    expected = {
        "ossinsight_repo", "ossinsight_trending", "ossinsight_collections",
        "ossinsight_search", "ossinsight_compare", "ossinsight_ranking",
    }
    assert tool_names == expected, f"Expected {expected}, got {tool_names}"


def test_tool_schemas():
    """Verify each tool has a name, description, and inputSchema."""
    for t in TOOLS:
        assert t.name, f"Tool missing name: {t}"
        assert t.description, f"Tool {t.name} missing description"
        assert t.input_schema, f"Tool {t.name} missing inputSchema"
        assert "properties" in t.input_schema, f"Tool {t.name} inputSchema missing properties"


def test_server_initializes():
    """Verify the MCP server initializes via stdio.

    Uses proc.communicate(input=...) so the initialize request is written and
    stdin closed in one deterministic step — no ad-hoc time.sleep races.
    """
    server_path = Path(__file__).parent.parent
    init = json.dumps({
        "jsonrpc": "2.0", "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1.0"},
        },
    })
    proc = subprocess.Popen(
        [sys.executable, "-c", "from ossinsight_mcp.server import run; run()"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(server_path),
    )
    out, err = proc.communicate(input=init + "\n", timeout=15)
    assert '"result"' in out, f"Init failed. stdout: {out[:200]} stderr: {err[:200]}"
    assert '"serverInfo"' in out, f"No serverInfo. stdout: {out[:200]} stderr: {err[:200]}"


# ── _call_api: mocked HTTP behavior ──────────────────────────────────────────

@pytest.mark.asyncio
@respx.mock
async def test_call_api_success():
    """_call_api returns parsed JSON for a 200 OK response."""
    respx.get(BASE_URL).mock(return_value=httpx.Response(200, json={"ok": True, "data": {"stars": 42}}))
    result = await _call_api("repo", {"owner": "nginx", "repo": "nginx"})
    assert result == {"ok": True, "data": {"stars": 42}}
    # Verify the action param was forwarded to the upstream.
    request = respx.calls.last.request
    assert request.url.params["action"] == "repo"
    assert request.url.params["owner"] == "nginx"


@pytest.mark.asyncio
@respx.mock
async def test_call_api_4xx_raises_http_status_error():
    """_call_api raises HTTPStatusError for a 4xx response (e.g. 404)."""
    respx.get(BASE_URL).mock(return_value=httpx.Response(404, text="not found"))
    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        await _call_api("repo", {"owner": "nope", "repo": "missing"})
    assert excinfo.value.response.status_code == 404


@pytest.mark.asyncio
@respx.mock
async def test_call_api_5xx_raises_http_status_error():
    """_call_api raises HTTPStatusError for a 5xx response (e.g. 500)."""
    respx.get(BASE_URL).mock(return_value=httpx.Response(500, text="boom"))
    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        await _call_api("trending", {"period": "past_week"})
    assert excinfo.value.response.status_code == 500


@pytest.mark.asyncio
@respx.mock
async def test_call_api_connection_error():
    """_call_api raises RequestError when the upstream is unreachable."""
    respx.get(BASE_URL).mock(side_effect=httpx.ConnectError("connection refused"))
    with pytest.raises(httpx.RequestError):
        await _call_api("collections", {})


# ── handle_call_tool: invalid inputs → immediate validation errors ──────────

async def _call_tool(name: str, arguments: dict | None = None) -> CallToolResult:
    """Invoke handle_call_tool with a minimal context."""
    params = CallToolRequestParams(name=name, arguments=arguments)
    return await handle_call_tool(None, params)  # type: ignore[arg-type]


def _text(result: CallToolResult) -> str:
    """Extract the text payload from a CallToolResult."""
    return result.content[0].text


@pytest.mark.asyncio
async def test_invalid_period_returns_validation_error():
    """ossinsight_trending with an invalid period is rejected before any HTTP call."""
    result = await _call_tool("ossinsight_trending", {"period": "past_year"})
    assert "Invalid period: past_year" in _text(result)


@pytest.mark.asyncio
async def test_invalid_metric_returns_validation_error():
    """ossinsight_ranking with an invalid metric is rejected before any HTTP call."""
    result = await _call_tool("ossinsight_ranking", {"collection_id": 1, "metric": "forks"})
    assert "Invalid metric: forks" in _text(result)


@pytest.mark.asyncio
async def test_invalid_range_returns_validation_error():
    """ossinsight_ranking with an invalid range is rejected before any HTTP call."""
    result = await _call_tool("ossinsight_ranking", {"collection_id": 1, "range": "decade"})
    assert "Invalid range: decade" in _text(result)


@pytest.mark.asyncio
async def test_unknown_tool_returns_error():
    """An unknown tool name returns a clear error."""
    result = await _call_tool("ossinsight_nonexistent", {})
    assert "Unknown tool: ossinsight_nonexistent" in _text(result)


# ── handle_call_tool: upstream ok=false → API error text ─────────────────────

@pytest.mark.asyncio
async def test_upstream_ok_false_returns_api_error(monkeypatch):
    """When upstream returns ok=false, the handler surfaces the API error text."""
    async def fake_call_api(action, params):
        return {"ok": False, "error": "rate limited by upstream"}
    monkeypatch.setattr("ossinsight_mcp.server._call_api", fake_call_api)
    result = await _call_tool("ossinsight_repo", {"owner": "nginx", "repo": "nginx"})
    assert "API error: rate limited by upstream" in _text(result)


@pytest.mark.asyncio
async def test_upstream_ok_false_missing_error_field(monkeypatch):
    """ok=false without an error field falls back to 'unknown'."""
    async def fake_call_api(action, params):
        return {"ok": False}
    monkeypatch.setattr("ossinsight_mcp.server._call_api", fake_call_api)
    result = await _call_tool("ossinsight_collections", {})
    assert "API error: unknown" in _text(result)


# ── handle_call_tool: missing required args → KeyError handling ──────────────

@pytest.mark.asyncio
async def test_missing_required_arg_repo(monkeypatch):
    """ossinsight_repo without owner/repo is caught by the KeyError branch."""
    async def fake_call_api(action, params):
        raise AssertionError("should not reach the API")
    monkeypatch.setattr("ossinsight_mcp.server._call_api", fake_call_api)
    result = await _call_tool("ossinsight_repo", {"owner": "nginx"})
    assert "Missing required arg: 'repo'" in _text(result)


@pytest.mark.asyncio
async def test_missing_required_arg_search(monkeypatch):
    """ossinsight_search without q is caught by the KeyError branch."""
    async def fake_call_api(action, params):
        raise AssertionError("should not reach the API")
    monkeypatch.setattr("ossinsight_mcp.server._call_api", fake_call_api)
    result = await _call_tool("ossinsight_search", {})
    assert "Missing required arg: 'q'" in _text(result)


@pytest.mark.asyncio
async def test_missing_required_arg_compare(monkeypatch):
    """ossinsight_compare without repo2 is caught by the KeyError branch."""
    async def fake_call_api(action, params):
        raise AssertionError("should not reach the API")
    monkeypatch.setattr("ossinsight_mcp.server._call_api", fake_call_api)
    result = await _call_tool("ossinsight_compare", {"repo1": "a/b"})
    assert "Missing required arg: 'repo2'" in _text(result)


# ── handle_call_tool: HTTP / transport error propagation ─────────────────────

@pytest.mark.asyncio
async def test_upstream_http_error_returns_status_text(monkeypatch):
    """A 4xx from upstream is surfaced as an HTTP <status> error message."""
    async def fake_call_api(action, params):
        raise httpx.HTTPStatusError(
            "404 Client Error", request=httpx.Request("GET", BASE_URL),
            response=httpx.Response(404, text="not found"),
        )
    monkeypatch.setattr("ossinsight_mcp.server._call_api", fake_call_api)
    result = await _call_tool("ossinsight_repo", {"owner": "nginx", "repo": "nginx"})
    assert "HTTP 404: not found" in _text(result)


@pytest.mark.asyncio
async def test_upstream_request_error_returns_message(monkeypatch):
    """A transport-level failure is surfaced as 'Request failed: ...'."""
    async def fake_call_api(action, params):
        raise httpx.ConnectError("connection refused")
    monkeypatch.setattr("ossinsight_mcp.server._call_api", fake_call_api)
    result = await _call_tool("ossinsight_search", {"q": "llm"})
    assert "Request failed:" in _text(result)


# ── handle_call_tool: JSON formatting, incl. large responses ─────────────────

@pytest.mark.asyncio
async def test_success_returns_pretty_json(monkeypatch):
    """A successful call returns the data as indented JSON text."""
    async def fake_call_api(action, params):
        return {"ok": True, "data": {"full_name": "nginx/nginx", "stars": 12345}}
    monkeypatch.setattr("ossinsight_mcp.server._call_api", fake_call_api)
    result = await _call_tool("ossinsight_repo", {"owner": "nginx", "repo": "nginx"})
    text = _text(result)
    parsed = json.loads(text)
    assert parsed == {"full_name": "nginx/nginx", "stars": 12345}
    # Verify indentation — json.dumps(..., indent=2) puts each key on its own line.
    assert '\n  "full_name"' in text


@pytest.mark.asyncio
async def test_large_response_round_trips(monkeypatch):
    """A large response is serialized without truncation or data loss."""
    big_data = {"items": [{"id": i, "name": f"repo-{i}", "stars": i * 100} for i in range(2000)]}
    async def fake_call_api(action, params):
        return {"ok": True, "data": big_data}
    monkeypatch.setattr("ossinsight_mcp.server._call_api", fake_call_api)
    result = await _call_tool("ossinsight_ranking", {"collection_id": 1, "metric": "stars", "range": "month"})
    text = _text(result)
    parsed = json.loads(text)
    assert parsed == big_data
    assert len(parsed["items"]) == 2000
    assert parsed["items"][-1] == {"id": 1999, "name": "repo-1999", "stars": 199900}
    # Large output is emitted as a single text content, not split.
    assert len(result.content) == 1


@pytest.mark.asyncio
async def test_empty_data_returns_empty_object(monkeypatch):
    """ok=true with missing/empty data renders as an empty JSON object."""
    async def fake_call_api(action, params):
        return {"ok": True}
    monkeypatch.setattr("ossinsight_mcp.server._call_api", fake_call_api)
    result = await _call_tool("ossinsight_collections", {})
    assert json.loads(_text(result)) == {}


# ── handle_call_tool: end-to-end through mocked HTTP ─────────────────────────

@pytest.mark.asyncio
@respx.mock
async def test_repo_tool_end_to_end_http():
    """ossinsight_repo wired through real _call_api + mocked HTTP."""
    respx.get(BASE_URL).mock(return_value=httpx.Response(
        200, json={"ok": True, "data": {"full_name": "nginx/nginx", "stars": 12345}}
    ))
    result = await _call_tool("ossinsight_repo", {"owner": "nginx", "repo": "nginx"})
    assert json.loads(_text(result))["full_name"] == "nginx/nginx"
    request = respx.calls.last.request
    assert request.url.params["action"] == "repo"


# ── _call_api: 429 / Retry-After / exhaustion tests ────────────────────────────


@respx.mock
@pytest.mark.asyncio
async def test_call_api_429_retry_then_success():
    """_call_api retries on 429 and succeeds when Retry-After is honored."""
    respx.get(BASE_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "1"}),
            httpx.Response(200, json={"ok": True, "data": {"stars": 42}}),
        ]
    )
    result = await _call_api("repo", {"owner": "nginx", "repo": "nginx"})
    assert result == {"ok": True, "data": {"stars": 42}}
    assert len(respx.calls) == 2


@respx.mock
@pytest.mark.asyncio
async def test_call_api_429_retry_exhaustion():
    """_call_api raises after all retries exhausted on persistent 429."""
    respx.get(BASE_URL).mock(return_value=httpx.Response(429))
    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        await _call_api("repo", {"owner": "nginx", "repo": "nginx"})
    assert excinfo.value.response.status_code == 429
    assert len(respx.calls) == MAX_RETRIES


@respx.mock
@pytest.mark.asyncio
async def test_call_api_5xx_retry_then_success():
    """_call_api retries on 5xx and succeeds on third attempt."""
    respx.get(BASE_URL).mock(
        side_effect=[
            httpx.Response(500),
            httpx.Response(502),
            httpx.Response(200, json={"ok": True, "data": {"stars": 42}}),
        ]
    )
    result = await _call_api("repo", {"owner": "nginx", "repo": "nginx"})
    assert result == {"ok": True, "data": {"stars": 42}}
    assert len(respx.calls) == 3


@respx.mock
@pytest.mark.asyncio
async def test_call_api_5xx_retry_exhaustion():
    """_call_api raises after all retries exhausted on persistent 5xx."""
    respx.get(BASE_URL).mock(return_value=httpx.Response(503))
    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        await _call_api("repo", {"owner": "nginx", "repo": "nginx"})
    assert excinfo.value.response.status_code == 503
    assert len(respx.calls) == MAX_RETRIES


@respx.mock
@pytest.mark.asyncio
async def test_call_api_network_retry_then_success():
    """_call_api retries on network errors and succeeds."""
    respx.get(BASE_URL).mock(
        side_effect=[
            httpx.RequestError("connection reset"),
            httpx.Response(200, json={"ok": True}),
        ]
    )
    result = await _call_api("repo", {"owner": "nginx", "repo": "nginx"})
    assert result == {"ok": True}
    assert len(respx.calls) == 2
