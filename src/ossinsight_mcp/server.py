"""OSSInsight MCP server — wraps OSSInsight's REST API as MCP tools.
"""

import asyncio
import json
import logging
import random
from typing import Any

import httpx
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    Tool,
    TextContent,
)

logger = logging.getLogger(__name__)

BASE_URL = "https://ossinsight.io/api/mcp"
HTTP_TIMEOUT = 30.0
MAX_RETRIES = 3
BASE_BACKOFF = 1.0  # seconds
MAX_BACKOFF = 30.0   # seconds — cap for exponential growth

# ── HTTP client (connection pool) ────────────────────────────────────────────

_http_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:
    """Return the shared HTTP client, creating it lazily if needed."""
    global _http_client
    if _http_client is None:
        _http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(HTTP_TIMEOUT),
            limits=httpx.Limits(
                max_keepalive_connections=5,
                max_connections=10,
                keepalive_expiry=30.0,
            ),
        )
    return _http_client


async def _close_client() -> None:
    """Close the shared HTTP client, if it was created."""
    global _http_client
    client = _http_client
    if client is not None:
        _http_client = None
        await client.aclose()


# ── Retry / backoff helpers ──────────────────────────────────────────────────


def _sleep_with_jitter(base: float, attempt: int, cap: float = MAX_BACKOFF) -> float:
    """Full Jitter (AWS recommended): random(0, min(cap, base * 2^attempt)).

    Per Marc Brooker's canonical analysis (AWS Architecture Blog, 2015):
    - Full Jitter has the lowest server load and fastest completion time
    - No state needed between retries
    - Maximum randomization prevents thundering herd synchronization
    - See: http-backoff-algorithms.md §3a
    """
    temp = min(cap, base * (2**attempt))
    return random.uniform(0, temp)


def _extract_retry_after(resp: httpx.Response) -> float | None:
    """Extract Retry-After header value (seconds or HTTP-date)."""
    val = resp.headers.get("Retry-After")
    if val is None:
        return None
    try:
        return float(val)
    except ValueError:
        # Could be an HTTP-date — fall back to exponential backoff
        return None


async def _call_api(action: str, params: dict[str, str]) -> dict[str, Any]:
    """Call the OSSInsight API with retry/backoff for transient errors.

    Retries up to *MAX_RETRIES* times on 429 (rate-limited) or 5xx
    (server error) responses, using exponential backoff with jitter.
    Honors the ``Retry-After`` header when present.
    """
    client = _get_client()
    last_exc: Exception | None = None

    for attempt in range(MAX_RETRIES):
        try:
            resp = await client.get(BASE_URL, params={"action": action, **params})
        except httpx.RequestError as exc:
            last_exc = exc
            if attempt < MAX_RETRIES - 1:
                delay = _sleep_with_jitter(BASE_BACKOFF, attempt)
                logger.warning(
                    "Request error on attempt %d/%d: %s — retrying in %.1fs",
                    attempt + 1, MAX_RETRIES, exc, delay,
                )
                await asyncio.sleep(delay)
                continue
            raise

        if resp.status_code == 429:
            if attempt < MAX_RETRIES - 1:
                retry_after = _extract_retry_after(resp) or _sleep_with_jitter(
                    BASE_BACKOFF, attempt
                )
                logger.warning(
                    "Rate limited (429) on attempt %d/%d — retrying in %.1fs",
                    attempt + 1, MAX_RETRIES, retry_after,
                )
                await asyncio.sleep(retry_after)
                continue
            resp.raise_for_status()  # will raise on final attempt

        if 500 <= resp.status_code < 600:
            if attempt < MAX_RETRIES - 1:
                delay = _sleep_with_jitter(BASE_BACKOFF, attempt)
                logger.warning(
                    "Server error %d on attempt %d/%d — retrying in %.1fs",
                    resp.status_code, attempt + 1, MAX_RETRIES, delay,
                )
                await asyncio.sleep(delay)
                continue
            resp.raise_for_status()

        resp.raise_for_status()
        return resp.json()

    # All retries exhausted — raise the last captured exception, or build
    # an informative message from the last response.
    if last_exc is not None:
        logger.error("All %d retries exhausted; last error: %s", MAX_RETRIES, last_exc)
        raise last_exc  # type: ignore[misc]
    raise RuntimeError("All retries exhausted without a recoverable error")


# ── Tool definitions ──────────────────────────────────────────────────────────

TOOLS = [
    Tool(
        name="ossinsight_repo",
        description="Get GitHub repository metadata: stars, forks, language, license, description.",
        inputSchema={
            "type": "object",
            "properties": {
                "owner": {"type": "string", "description": "GitHub owner (e.g. 'nginx')"},
                "repo": {"type": "string", "description": "Repository name (e.g. 'nginx')"},
            },
            "required": ["owner", "repo"],
        },
    ),
    Tool(
        name="ossinsight_trending",
        description="Get trending GitHub repos by language and timeframe.",
        inputSchema={
            "type": "object",
            "properties": {
                "language": {"type": "string", "description": "Language filter (default: '' for all)", "default": ""},
                "period": {"type": "string", "description": "past_24_hours | past_week (default) | past_month | past_3_months", "default": "past_week"},
            },
        },
    ),
    Tool(
        name="ossinsight_collections",
        description="List all curated collections.",
        inputSchema={"type": "object", "properties": {}},
    ),
    Tool(
        name="ossinsight_search",
        description="Search GitHub repos and collections.",
        inputSchema={
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "Search keyword"},
                "page": {"type": "integer", "description": "Page (1-based)", "default": 1},
                "page_size": {"type": "integer", "description": "Results per page", "default": 20},
                "sort": {"type": "string", "description": "popular | recent", "default": "popular"},
            },
            "required": ["q"],
        },
    ),
    Tool(
        name="ossinsight_compare",
        description="Compare two GitHub repositories side-by-side.",
        inputSchema={
            "type": "object",
            "properties": {
                "repo1": {"type": "string", "description": "First repo as 'owner/name'"},
                "repo2": {"type": "string", "description": "Second repo as 'owner/name'"},
            },
            "required": ["repo1", "repo2"],
        },
    ),
    Tool(
        name="ossinsight_ranking",
        description="Rank repositories in a collection by stars/issues/PRs over a time range.",
        inputSchema={
            "type": "object",
            "properties": {
                "collection_id": {"type": "integer", "description": "Collection ID (use ossinsight_collections)"},
                "metric": {"type": "string", "description": "stars (default) | issues | prs", "default": "stars"},
                "range": {"type": "string", "description": "day | week | month (default) | year", "default": "month"},
            },
            "required": ["collection_id"],
        },
    ),
]

TOOL_BY_NAME = {t.name: t for t in TOOLS}


# ── Handlers ─────────────────────────────────────────────────────────────────

async def handle_list_tools(
    ctx: ServerRequestContext, params: PaginatedRequestParams | None = None
) -> ListToolsResult:
    return ListToolsResult(tools=TOOLS)


async def handle_call_tool(
    ctx: ServerRequestContext, params: CallToolRequestParams
) -> CallToolResult:
    args = params.arguments or {}
    name = params.name

    if name not in TOOL_BY_NAME:
        return CallToolResult(content=[TextContent(type="text", text=f"Unknown tool: {name}")])

    try:
        if name == "ossinsight_repo":
            result = await _call_api("repo", {"owner": args["owner"], "repo": args["repo"]})
        elif name == "ossinsight_trending":
            period = args.get("period", "past_week")
            if period not in {"past_24_hours", "past_week", "past_month", "past_3_months"}:
                return CallToolResult(content=[TextContent(type="text", text=f"Invalid period: {period}")])
            result = await _call_api("trending", {"language": args.get("language", ""), "period": period})
        elif name == "ossinsight_collections":
            result = await _call_api("collections", {})
        elif name == "ossinsight_search":
            result = await _call_api("search", {
                "q": args["q"],
                "page": str(args.get("page", 1)),
                "pageSize": str(args.get("page_size", 20)),
                "sort": args.get("sort", "popular"),
            })
        elif name == "ossinsight_compare":
            result = await _call_api("compare", {"repo1": args["repo1"], "repo2": args["repo2"]})
        elif name == "ossinsight_ranking":
            metric = args.get("metric", "stars")
            rng = args.get("range", "month")
            if metric not in {"stars", "issues", "prs"}:
                return CallToolResult(content=[TextContent(type="text", text=f"Invalid metric: {metric}")])
            if rng not in {"day", "week", "month", "year"}:
                return CallToolResult(content=[TextContent(type="text", text=f"Invalid range: {rng}")])
            result = await _call_api("ranking", {
                "collectionId": str(args["collection_id"]),
                "metric": metric,
                "range": rng,
            })
        else:
            return CallToolResult(content=[TextContent(type="text", text=f"Unimplemented: {name}")])

        if not result.get("ok"):
            return CallToolResult(content=[TextContent(type="text", text=f"API error: {result.get('error', 'unknown')}")])

        return CallToolResult(content=[TextContent(type="text", text=json.dumps(result.get("data", {}), indent=2))])

    except httpx.HTTPStatusError as e:
        return CallToolResult(content=[TextContent(type="text", text=f"HTTP {e.response.status_code}: {e.response.text[:500]}")])
    except httpx.RequestError as e:
        return CallToolResult(content=[TextContent(type="text", text=f"Request failed: {e}")])
    except KeyError as e:
        return CallToolResult(content=[TextContent(type="text", text=f"Missing required arg: {e}")])


# ── Server setup ─────────────────────────────────────────────────────────────

server = Server(
    "ossinsight-mcp",
    on_list_tools=handle_list_tools,
    on_call_tool=handle_call_tool,
)


async def main() -> None:
    """Run the MCP server, ensuring the shared HTTP client is closed on exit."""
    async with stdio_server() as (read_stream, write_stream):
        try:
            await server.run(
                read_stream, write_stream,
                server.create_initialization_options(),
            )
        finally:
            await _close_client()


def run() -> None:
    asyncio.run(main())