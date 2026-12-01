# Tutorial: LAN AI MCP Bridge (`tools/mcp_bridge/`) & Agent Skills

PylotOS ships a zero-dependency **Model Context Protocol (MCP) JSON-RPC 2.0 stdio bridge** (`tools/mcp_bridge/`) and a repository-packaged coding agent skill (`skills/pylotos-dev/SKILL.md`).

AI coding agents (**Claude Code**, **Cursor**, **Windsurf**, **VS Code Copilot**, **Gemini CLI**) can discover live ESP32 boards over mDNS, inspect `hal.describe()`, atomically deploy `/apps/` scripts with SHA-256 + `.bak` rollback protection, stream stdout/stderr logs, and **capture live PNG LCD screenshots** directly into their vision context.

---

## 1. Registering `pylotos-mcp-bridge` in Your Editor

Create or merge `.mcp.json` in your workspace (or `claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "pylotos": {
      "command": "python3",
      "args": ["-m", "tools.mcp_bridge"],
      "cwd": "/path/to/pylotos",
      "env": {
        "PYLOTOS_HOST": "pylotos-cardputer.local",
        "PYLOTOS_OTA_KEY": "optional-fleet-key-for-unattended-deploy"
      }
    }
  }
}
```

Test the MCP server locally from a terminal using the included host demo client:

```bash
python3 examples/host/mcp_ai_client_demo.py
```

---

## 2. All 15 Exposed MCP Tools

1. `discover_devices` — Multicast mDNS (`_pylotos._tcp.local.`) + `:8266/api/ota/info` probe.
2. `describe_board` — Full hardware, display, memory, bus, wireless, expansion-port & `asym-v1` OTA telemetry.
3. `list_apps` — Lists `/apps/` entries, running state, and boot autostart setting.
4. `read_app_file` — Reads UTF-8 source or JSON config under `/apps/`.
5. `deploy_app` — Atomic upload with SHA-256 verification, `.bak` backup, `run=true`, and crash `rollback_guard=true`.
6. `run_app` / 7. `stop_app` / 8. `rollback_app` — Full remote execution & instant `.bak` recovery.
9. `read_app_logs` — Incremental `since_seq` stdout/stderr log tailing.
10. `get_ui_state` — Serialized `pylotos.ui` widget tree, active theme, and notification queue.
11. `capture_screenshot` — Live `image/png` framebuffer capture returned natively to multimodal LLMs.
12. `get_app_config` / 13. `set_app_config` — Per-device `/apps/.config/<app>.json` management.
14. `get_coredump` — Inspects & downloads `0x13000` Flash ELF Core Dump slices.
15. `trigger_ota_check` — Queries or stages Asymmetric Recovery-OTA updates.

> [!IMPORTANT]
> **Runtime Policy Protection:** All remote MCP calls pass through `kernel/pylotos/policy.py`. Secret keys (`wifi_pass`, `ota_key`, `admin_pass`, `gh_token`, `mqtt_pass`) are **hard-denied** from remote reads.
