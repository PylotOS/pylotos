"""Model Context Protocol (MCP) JSON-RPC 2.0 stdio bridge server for PylotOS."""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from typing import Any, TextIO
from urllib.parse import unquote

from .client import PylotClientError, PylotDeviceClient
from .discovery import DEFAULT_LAN_PORT, discover_devices, parse_host_spec

SERVER_NAME = "pylotos-mcp-bridge"
SERVER_VERSION = "0.1.0"
SUPPORTED_PROTOCOLS = ("2025-03-26", "2024-11-05")

TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "discover_devices",
        "description": (
            "Discover PylotOS boards on the LAN via mDNS (_pylotos._tcp.local.) and static "
            "configuration, probing /api/ota/info for board ID, firmware version, and OTA schema."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "timeout_s": {"type": "number", "default": 1.0},
                "hosts": {"type": "array", "items": {"type": "string"}},
                "use_mdns": {"type": "boolean", "default": True},
                "probe": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "describe_board",
        "description": (
            "Return full hardware, display, memory, capabilities, network, and asymmetric OTA "
            "telemetry from a PylotOS device (/api/ota/info)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string", "description": "Device IP or hostname.local"},
                "port": {"type": "integer", "default": DEFAULT_LAN_PORT},
            },
        },
    },
    {
        "name": "list_apps",
        "description": "List installed MicroPython apps under /apps/ and show active runtime state.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "port": {"type": "integer", "default": DEFAULT_LAN_PORT},
            },
        },
    },
    {
        "name": "read_app_file",
        "description": "Read source or config text of a file under /apps/ (e.g. 'demo.py' or 'pkg/main.py').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "port": {"type": "integer", "default": DEFAULT_LAN_PORT},
                "path": {"type": "string", "description": "Relative path under /apps/"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "deploy_app",
        "description": (
            "Atomically upload a MicroPython app file under /apps/ with SHA-256 verification, "
            "automatic .bak backup, optional immediate launch, and crash rollback guard."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "port": {"type": "integer", "default": DEFAULT_LAN_PORT},
                "path": {"type": "string", "description": "Relative path under /apps/ (e.g. 'hello.py')"},
                "content": {"type": "string", "description": "UTF-8 file contents"},
                "run": {"type": "boolean", "default": False},
                "autostart": {"type": "boolean", "default": False},
                "rollback_guard": {"type": "boolean", "default": True},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "run_app",
        "description": "Start an installed /apps/ application on the device.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "port": {"type": "integer", "default": DEFAULT_LAN_PORT},
                "app": {"type": "string"},
                "rollback_guard": {"type": "boolean", "default": True},
            },
            "required": ["app"],
        },
    },
    {
        "name": "stop_app",
        "description": "Cooperatively stop the currently running /apps/ application.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "port": {"type": "integer", "default": DEFAULT_LAN_PORT},
            },
        },
    },
    {
        "name": "delete_app",
        "description": "Delete an installed /apps/ application (requires confirm=true).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "port": {"type": "integer", "default": DEFAULT_LAN_PORT},
                "app": {"type": "string"},
                "confirm": {"type": "boolean", "default": False},
            },
            "required": ["app"],
        },
    },
    {
        "name": "read_logs",
        "description": "Read buffered application stdout/error logs and heap delta from the device.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "port": {"type": "integer", "default": DEFAULT_LAN_PORT},
                "since": {"type": "integer", "default": 0},
            },
        },
    },
    {
        "name": "read_coredump",
        "description": "Inspect the Flash ELF Core Dump partition and crash QR diagnostic string.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "port": {"type": "integer", "default": DEFAULT_LAN_PORT},
            },
        },
    },
    {
        "name": "capture_screenshot",
        "description": "Capture the device's physical RGB565/OLED framebuffer as a PNG image.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "port": {"type": "integer", "default": DEFAULT_LAN_PORT},
            },
        },
    },
    {
        "name": "send_input",
        "description": (
            "Send a navigation key ('up','down','left','right','enter','esc','home','tab') "
            "or a declarative pylotos.ui widget event to the device."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "port": {"type": "integer", "default": DEFAULT_LAN_PORT},
                "key": {"type": "string"},
                "widget_id": {"type": "string"},
                "event_type": {"type": "string", "default": "click"},
                "value": {},
            },
        },
    },
    {
        "name": "run_tty",
        "description": "Execute a pylot> CLI command remotely over /api/tty/exec (e.g. 'status', 'pm status', 'sd status').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "port": {"type": "integer", "default": DEFAULT_LAN_PORT},
                "cmd": {"type": "string"},
            },
            "required": ["cmd"],
        },
    },
    {
        "name": "identify_device",
        "description": "Flash an identify banner and play an audible chime on the target board.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "port": {"type": "integer", "default": DEFAULT_LAN_PORT},
            },
        },
    },
    {
        "name": "trigger_ota",
        "description": (
            "Preview (default dry-run) or execute an asymmetric Pull OTA firmware update. "
            "Set confirm=true to actually stage Recovery and flash ota_0."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "port": {"type": "integer", "default": DEFAULT_LAN_PORT},
                "url": {"type": "string", "default": ""},
                "sha256": {"type": "string", "default": ""},
                "size": {"type": "integer", "default": 0},
                "sig": {"type": "string", "default": ""},
                "version": {"type": "string", "default": ""},
                "force": {"type": "boolean", "default": True},
                "confirm": {"type": "boolean", "default": False},
            },
        },
    },
]


class McpBridgeServer:
    """Stateless-friendly JSON-RPC 2.0 MCP server bridging AI clients to PylotOS LAN boards."""

    def __init__(
        self,
        *,
        default_host: str = "",
        default_port: int = DEFAULT_LAN_PORT,
        ota_key: str = "",
        extra_hosts: list[str] | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.default_host = default_host.strip()
        self.default_port = int(default_port)
        self.ota_key = ota_key or os.environ.get("PYLOTOS_OTA_KEY", "")
        self.extra_hosts = list(extra_hosts or [])
        self.timeout = float(timeout)
        self._clients: dict[tuple[str, int], PylotDeviceClient] = {}

    def _client_for(self, args: dict[str, Any]) -> PylotDeviceClient:
        raw_host = str(args.get("host", "") or self.default_host).strip()
        if not raw_host:
            if self.extra_hosts:
                host, port = parse_host_spec(self.extra_hosts[0], self.default_port)
            else:
                raise ValueError(
                    "Missing 'host' argument (and no default host configured via --host or PYLOTOS_DEVICES)"
                )
        else:
            host, parsed_port = parse_host_spec(raw_host, self.default_port)
            port = int(args.get("port", parsed_port) or parsed_port)
        key = (host, port)
        cli = self._clients.get(key)
        if cli is None:
            cli = PylotDeviceClient(
                host=host,
                port=port,
                ota_key=self.ota_key,
                timeout=self.timeout,
            )
            self._clients[key] = cli
        return cli

    def _json_text(self, obj: Any) -> dict[str, Any]:
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(obj, indent=2, sort_keys=True),
                }
            ]
        }

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Invoke a named MCP tool and return an MCP `CallToolResult` dict."""
        args = dict(arguments or {})
        try:
            if name == "discover_devices":
                hosts = list(self.extra_hosts)
                if self.default_host:
                    hosts.append(f"{self.default_host}:{self.default_port}")
                for h in args.get("hosts") or []:
                    hosts.append(str(h))
                devs = discover_devices(
                    timeout_s=float(args.get("timeout_s", 1.0)),
                    extra_hosts=hosts,
                    use_mdns=bool(args.get("use_mdns", True)),
                    probe=bool(args.get("probe", True)),
                )
                return self._json_text({"devices": [d.to_dict() for d in devs]})

            cli = self._client_for(args)

            if name == "describe_board":
                return self._json_text(cli.info())
            if name == "list_apps":
                return self._json_text(cli.list_apps())
            if name == "read_app_file":
                return self._json_text(cli.read_app_file(str(args["path"])))
            if name == "deploy_app":
                return self._json_text(
                    cli.deploy_app(
                        str(args["path"]),
                        str(args["content"]),
                        run=bool(args.get("run", False)),
                        autostart=bool(args.get("autostart", False)),
                        rollback_guard=bool(args.get("rollback_guard", True)),
                    )
                )
            if name == "run_app":
                return self._json_text(
                    cli.run_app(str(args["app"]), rollback_guard=bool(args.get("rollback_guard", True)))
                )
            if name == "stop_app":
                return self._json_text(cli.stop_app())
            if name == "delete_app":
                if not args.get("confirm"):
                    return self._json_text(
                        {
                            "dry_run": True,
                            "message": f"Pass confirm=True to delete app {args['app']!r}.",
                        }
                    )
                return self._json_text(cli.delete_app(str(args["app"])))
            if name == "read_logs":
                return self._json_text(cli.read_logs(since=int(args.get("since", 0) or 0)))
            if name == "read_coredump":
                return self._json_text(cli.coredump_info())
            if name == "capture_screenshot":
                frame, seq = cli.capture_screenshot(force=True)
                b64_png = base64.b64encode(frame.png_bytes).decode("ascii")
                meta = {
                    "host": cli.host,
                    "port": cli.port,
                    "width": frame.width,
                    "height": frame.height,
                    "bands": frame.band_count,
                    "frame_seq": seq,
                    "png_bytes": len(frame.png_bytes),
                }
                return {
                    "content": [
                        {"type": "text", "text": json.dumps(meta, indent=2)},
                        {"type": "image", "data": b64_png, "mimeType": "image/png"},
                    ]
                }
            if name == "send_input":
                if args.get("widget_id"):
                    res = cli.ui_event(
                        str(args["widget_id"]),
                        event_type=str(args.get("event_type", "click") or "click"),
                        value=args.get("value"),
                    )
                elif args.get("key"):
                    res = cli.send_key(str(args["key"]))
                else:
                    raise ValueError("Provide either 'key' or 'widget_id'")
                return self._json_text(res)
            if name == "run_tty":
                return self._json_text(cli.run_tty(str(args["cmd"])))
            if name == "identify_device":
                return self._json_text(cli.identify())
            if name == "trigger_ota":
                return self._json_text(
                    cli.trigger_ota_pull(
                        url=str(args.get("url", "") or ""),
                        sha256=str(args.get("sha256", "") or ""),
                        size=int(args.get("size", 0) or 0),
                        sig=str(args.get("sig", "") or ""),
                        version=str(args.get("version", "") or ""),
                        force=bool(args.get("force", True)),
                        confirm=bool(args.get("confirm", False)),
                    )
                )
            return {
                "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
                "isError": True,
            }
        except (PylotClientError, KeyError, ValueError, OSError) as exc:
            return {
                "content": [{"type": "text", "text": f"Error: {exc}"}],
                "isError": True,
            }

    def read_resource(self, uri: str) -> dict[str, Any]:
        """Resolve a `pylotos://` MCP resource URI."""
        if uri == "pylotos://devices":
            hosts = list(self.extra_hosts)
            if self.default_host:
                hosts.append(f"{self.default_host}:{self.default_port}")
            devs = discover_devices(extra_hosts=hosts, use_mdns=True, probe=True)
            return {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "application/json",
                        "text": json.dumps([d.to_dict() for d in devs], indent=2),
                    }
                ]
            }
        if uri.startswith("pylotos://device/"):
            rest = uri[len("pylotos://device/") :]
            parts = rest.split("/", 1)
            if len(parts) == 2:
                host_spec = unquote(parts[0])
                leaf = parts[1]
                cli = self._client_for({"host": host_spec})
                if leaf == "info":
                    data = cli.info()
                elif leaf == "apps":
                    data = cli.list_apps()
                else:
                    raise ValueError(f"Unsupported device resource leaf: {leaf!r}")
                return {
                    "contents": [
                        {
                            "uri": uri,
                            "mimeType": "application/json",
                            "text": json.dumps(data, indent=2),
                        }
                    ]
                }
        raise ValueError(f"Unknown resource URI: {uri!r}")

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 MCP message and return a response dict (or None for notifications)."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return {
                "jsonrpc": "2.0",
                "id": msg.get("id") if isinstance(msg, dict) else None,
                "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request"},
            }

        method = str(msg.get("method", "") or "")
        req_id = msg.get("id")
        params = msg.get("params") or {}
        is_notification = "id" not in msg

        if method == "notifications/initialized":
            return None

        try:
            if method == "initialize":
                req_proto = str(params.get("protocolVersion", "") or "")
                proto = req_proto if req_proto in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
                result: Any = {
                    "protocolVersion": proto,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS_SCHEMA}
            elif method == "tools/call":
                tname = str(params.get("name", "") or "")
                targs = params.get("arguments") or {}
                result = self.call_tool(tname, targs)
            elif method == "resources/list":
                result = {
                    "resources": [
                        {
                            "uri": "pylotos://devices",
                            "name": "Discovered PylotOS Devices",
                            "mimeType": "application/json",
                        }
                    ]
                }
            elif method == "resources/templates/list":
                result = {
                    "resourceTemplates": [
                        {
                            "uriTemplate": "pylotos://device/{host}/info",
                            "name": "PylotOS Board Info",
                            "mimeType": "application/json",
                        },
                        {
                            "uriTemplate": "pylotos://device/{host}/apps",
                            "name": "PylotOS Installed Apps",
                            "mimeType": "application/json",
                        },
                    ]
                }
            elif method == "resources/read":
                result = self.read_resource(str(params.get("uri", "") or ""))
            else:
                if is_notification:
                    return None
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
        except Exception as exc:
            if is_notification:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": str(exc)},
            }

        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def serve_stdio(self, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> int:
        """Serve newline-delimited JSON-RPC 2.0 MCP messages over stdio."""
        for line in stdin:
            raw = line.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError as exc:
                resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                stdout.write(json.dumps(resp) + "\n")
                stdout.flush()
                continue
            resp = self.handle_message(msg)
            if resp is not None:
                stdout.write(json.dumps(resp) + "\n")
                stdout.flush()
        return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for the PylotOS LAN AI MCP Bridge."""
    parser = argparse.ArgumentParser(
        prog="pylotos-mcp",
        description="Model Context Protocol (MCP) stdio bridge for PylotOS LAN devices.",
    )
    parser.add_argument("--host", default="", help="Default PylotOS device IP or hostname.local")
    parser.add_argument("--port", type=int, default=DEFAULT_LAN_PORT, help="Default LAN API port (8266)")
    parser.add_argument(
        "--key",
        default="",
        help="Admin/OTA key for challenge-response auth (defaults to $PYLOTOS_OTA_KEY)",
    )
    parser.add_argument(
        "--device",
        action="append",
        default=[],
        help="Additional static device host[:port] (repeatable)",
    )
    parser.add_argument("--timeout", type=float, default=10.0, help="HTTP request timeout in seconds")
    parser.add_argument(
        "--discover-only",
        action="store_true",
        help="Discover LAN devices, print JSON summary, and exit without starting stdio loop",
    )
    args = parser.parse_args(argv)

    if args.discover_only:
        hosts = list(args.device)
        if args.host:
            hosts.append(f"{args.host}:{args.port}")
        devs = discover_devices(extra_hosts=hosts, use_mdns=True, probe=True)
        print(json.dumps([d.to_dict() for d in devs], indent=2))
        return 0

    srv = McpBridgeServer(
        default_host=args.host,
        default_port=args.port,
        ota_key=args.key,
        extra_hosts=args.device,
        timeout=args.timeout,
    )
    return srv.serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
