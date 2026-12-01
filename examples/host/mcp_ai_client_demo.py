#!/usr/bin/env python3
"""Host-side JSON-RPC 2.0 stdio demo client for the PylotOS LAN AI MCP Bridge.

Spawns `python3 -m tools.mcp_bridge` as a child process, performs the MCP
`initialize` handshake, lists all 15 exposed PylotOS tools, and optionally runs
mDNS LAN discovery (`discover_devices`).

Usage:
    python3 examples/host/mcp_ai_client_demo.py
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _rpc(proc: subprocess.Popen[str], req_id: int, method: str, params: dict | None = None) -> dict:
    assert proc.stdin is not None and proc.stdout is not None
    msg = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
    proc.stdin.write(json.dumps(msg) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    return json.loads(line)


def main() -> int:
    """Run MCP handshake and list all 15 PylotOS tools."""
    proc = subprocess.Popen(
        [sys.executable, "-m", "tools.mcp_bridge"],
        cwd=str(REPO_ROOT),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        init_res = _rpc(
            proc,
            1,
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pylotos-demo-client", "version": "1.0.0"},
            },
        )
        server_info = init_res["result"]["serverInfo"]
        print(f"Connected to MCP server: {server_info['name']} v{server_info['version']}")

        tools_res = _rpc(proc, 2, "tools/list")
        tools = tools_res["result"]["tools"]
        print(f"Exposed MCP tools ({len(tools)}):")
        for idx, tool in enumerate(tools, 1):
            print(f"  {idx:2d}. {tool['name']:<20s} — {tool['description'][:68]}...")
    finally:
        proc.terminate()
        proc.wait(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
