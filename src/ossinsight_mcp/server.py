"""OSSInsight MCP server — wraps OSSInsight's REST API as MCP tools.
"""

import asyncio
import json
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

BASE_URL = "https://ossinsight.io/api/mcp"
HTTP_TIMEOUT = 30.0


async def _call_api(action: str, params: dict[str, str]) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        resp = await client.get(BASE_URL, params={"action": action, **params})
        resp.raise_for_status()
        return resp.json()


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
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def run() -> None:
    asyncio.run(main())