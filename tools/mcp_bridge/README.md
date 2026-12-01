# PylotOS LAN AI MCP Bridge (`tools/mcp_bridge`)

A zero-dependency Python [Model Context Protocol (MCP)](https://modelcontextprotocol.io) stdio server that lets AI coding agents (Antigravity, Claude Desktop, Cursor, Windsurf, VS Code Copilot) discover and control physical PylotOS boards directly over the local network (`:8266` / `:8443`).

## Features

- **Zero external dependencies:** Pure Python 3.11+ standard library (built-in RFC 6762 mDNS `_pylotos._tcp.local.` DNS-SD discovery, challenge-response SHA-256 auth, and pure-Python `@@PYFB:` RLE-565 → PNG screenshot encoder).
- **15 Structured MCP Tools:**
  - `discover_devices` — mDNS + static host discovery with `/api/ota/info` probing
  - `describe_board` — Full board hardware, memory, display, capability, and `asym-v1` OTA snapshot
  - `list_apps`, `read_app_file`, `deploy_app`, `run_app`, `stop_app`, `delete_app` — Atomic `/apps/` CRUD with SHA-256 verification and crash rollback guard
  - `read_logs`, `read_coredump` — Application stdout/error ring buffer & Flash ELF Core Dump summary + `PYLOT-CRASH|...` QR string
  - `capture_screenshot` — Live physical display framebuffer decoded to multimodal `image/png`
  - `send_input` — Remote navigation keys (`up`/`down`/`left`/`right`/`enter`/`esc`/`home`/`tab`) and `pylotos.ui` widget events
  - `run_tty` — Remote `pylot>` CLI command execution
  - `identify_device` — Visual banner + audible chime to locate a board on the desk
  - `trigger_ota` — Dry-run-by-default asymmetric Pull OTA trigger (`confirm=true` required)
- **MCP Resources:** `pylotos://devices`, `pylotos://device/{host}/info`, `pylotos://device/{host}/apps`.

## Quick Test

```bash
# Discover boards via mDNS and static hosts:
python3 -m tools.mcp_bridge --discover-only --device 192.168.1.42

# Start MCP stdio server against a default board:
PYLOTOS_OTA_KEY="your-admin-pass" python3 -m tools.mcp_bridge --host cardputer.local
```

## MCP Client Configuration

Add this entry to your MCP client configuration (`mcp_config.json`, `claude_desktop_config.json`, or `.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "pylotos": {
      "command": "python3",
      "args": ["-m", "tools.mcp_bridge", "--host", "pylotos.local"],
      "cwd": "/path/to/pylotos",
      "env": {
        "PYLOTOS_OTA_KEY": "your-admin-pass",
        "PYLOTOS_DEVICES": "pylotos.local:8266"
      }
    }
  }
}
```

## Security Notes

- Never sends plaintext passwords on the wire: authenticates using single-use challenge nonces (`sha256("{nonce}:{key}:{subject}")`) matching [`kernel/pylotos/lan_ota.py`](../../kernel/pylotos/lan_ota.py).
- When `ota_key` / `admin_pass` is unset on the device, mutating actions trigger the physical on-device `ConfirmDialog`.
- Destructive operations (`delete_app`, `trigger_ota`) default to safe dry-run previews unless `confirm: true` is explicitly passed.
