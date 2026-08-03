# ossinsight-mcp

An MCP server wrapping the OSSInsight REST API — GitHub repo analytics, trending, collections, search, compare, and rankings.

## Project commands

```bash
uv sync                    # install dependencies
uv run ossinsight-mcp       # run the server (stdio)
uv run pytest tests/        # run tests
uv run ruff check .         # lint
uv build                    # build package
```

## MCP server pattern

This is a stdio-based MCP server. It reads JSON-RPC messages from stdin and writes responses to stdout. No HTTP server, no file I/O.

## Project structure

- `src/ossinsight_mcp/server.py` — main server, 184 lines, all logic in one file
- `tests/test_server.py` — unit + integration tests
- `pyproject.toml` — managed by `uv`

## Updating

- Keep `pyproject.toml` dependencies synced with `uv sync`
- Bump version in `pyproject.toml` before tagging
- Tag with `v*` triggers PyPI publish via CI

## Related projects

See README.md for full comparison. Key competitors:
- [damonxue/mcp-ossinsight](https://github.com/damonxue/mcp-ossinsight) (5 tools, developer analysis, 14★)
- [gztchan/ossinsight-mcp](https://github.com/gztchan/ossinsight-mcp) (4 tools, demographics, 3★)