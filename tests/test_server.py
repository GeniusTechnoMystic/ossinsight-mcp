"""Tests for ossinsight-mcp server."""
import json
import subprocess
import sys
from pathlib import Path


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
    from ossinsight_mcp.server import TOOLS
    for t in TOOLS:
        assert t.name, f"Tool missing name: {t}"
        assert t.description, f"Tool {t.name} missing description"
        assert t.inputSchema, f"Tool {t.name} missing inputSchema"
        assert "properties" in t.inputSchema, f"Tool {t.name} inputSchema missing properties"


def test_server_initializes():
    """Verify the MCP server initializes via stdio."""
    server_path = Path(__file__).parent.parent
    proc = subprocess.Popen(
        [sys.executable, "-m", "uv", "run", "ossinsight-mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(server_path),
    )
    init = json.dumps({
        "jsonrpc": "2.0", "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1.0"},
        },
    })
    proc.stdin.write(init + "\n")
    proc.stdin.flush()
    import time
    time.sleep(0.5)
    proc.stdin.close()
    out, _ = proc.communicate(timeout=15)
    assert '"result"' in out, f"Init failed: {out[:200]}"
    assert '"serverInfo"' in out, f"No serverInfo: {out[:200]}"