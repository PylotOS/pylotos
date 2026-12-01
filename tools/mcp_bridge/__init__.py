"""LAN AI Model Context Protocol (MCP) Bridge for PylotOS (`tools.mcp_bridge`).

Provides zero-dependency Python tooling that discovers PylotOS devices over
mDNS (`_pylotos._tcp.local.`) or static host configuration and exposes the
device `:8266` / `:8443` LAN API as structured MCP tools and resources.
"""

from .client import PylotClientError, PylotDeviceClient
from .discovery import DiscoveredDevice, discover_devices
from .frame_decoder import DecodedFrame, decode_pyfb_to_png
from .server import McpBridgeServer

__all__ = [
    "DecodedFrame",
    "DiscoveredDevice",
    "McpBridgeServer",
    "PylotClientError",
    "PylotDeviceClient",
    "decode_pyfb_to_png",
    "discover_devices",
]
