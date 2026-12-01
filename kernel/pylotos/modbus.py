"""Industrial Modbus RTU (CRC-16) and Modbus TCP (MBAP) codec & async client."""

import asyncio
import struct


def modbus_crc16(data):
    """Compute standard Modbus RTU CRC-16 (poly `0xA001`, init `0xFFFF`)."""
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF


def build_rtu_frame(unit_id, func_code, pdu_payload):
    """Wrap `(unit_id, func_code, pdu_payload)` into a CRC-16 protected Modbus RTU frame."""
    body = bytes((unit_id & 0xFF, func_code & 0xFF)) + bytes(pdu_payload)
    crc = modbus_crc16(body)
    return body + struct.pack("<H", crc)


def parse_rtu_frame(frame):
    """Validate CRC-16 and return `(unit_id, func_code, payload_bytes)` or raise `ValueError`."""
    if not frame or len(frame) < 4:
        raise ValueError("short Modbus RTU frame")
    body = bytes(frame[:-2])
    got = struct.unpack("<H", frame[-2:])[0]
    exp = modbus_crc16(body)
    if got != exp:
        raise ValueError("Modbus RTU CRC mismatch")
    return body[0], body[1], body[2:]


def build_read_holding_pdu(start_addr, count):
    """Function 0x03 Read Holding Registers PDU payload."""
    return struct.pack(">HH", int(start_addr) & 0xFFFF, int(count) & 0xFFFF)


def build_write_single_pdu(reg_addr, value):
    """Function 0x06 Write Single Register PDU payload."""
    return struct.pack(">HH", int(reg_addr) & 0xFFFF, int(value) & 0xFFFF)


def build_tcp_frame(tx_id, unit_id, func_code, pdu_payload):
    """Build a Modbus TCP MBAP frame (`tx_id, proto=0, length, unit_id, fc, payload`)."""
    pdu = bytes((unit_id & 0xFF, func_code & 0xFF)) + bytes(pdu_payload)
    return struct.pack(">HHH", tx_id & 0xFFFF, 0, len(pdu)) + pdu


def parse_tcp_frame(frame):
    """Parse a Modbus TCP MBAP frame into `(tx_id, unit_id, func_code, payload)`."""
    if not frame or len(frame) < 8:
        raise ValueError("short Modbus TCP frame")
    tx_id, proto, length = struct.unpack(">HHH", frame[:6])
    if proto != 0 or len(frame) < 6 + length or length < 2:
        raise ValueError("invalid Modbus TCP MBAP header")
    unit_id = frame[6]
    func_code = frame[7]
    return tx_id, unit_id, func_code, bytes(frame[8 : 6 + length])


class ModbusTcpClient:
    """Async Modbus TCP client for industrial PLC/meter integration."""

    def __init__(self, host, port=502, unit_id=1):
        self.host = host
        self.port = int(port)
        self.unit_id = int(unit_id)
        self._tx_id = 0
        self._reader = None
        self._writer = None

    async def connect(self):
        self._reader, self._writer = await asyncio.open_connection(self.host, self.port)

    async def read_holding_registers(self, start_addr, count=1):
        self._tx_id = (self._tx_id + 1) & 0xFFFF
        req = build_tcp_frame(self._tx_id, self.unit_id, 0x03, build_read_holding_pdu(start_addr, count))
        self._writer.write(req)
        await self._writer.drain()
        hdr = await self._reader.readexactly(6)
        _tid, _proto, length = struct.unpack(">HHH", hdr)
        body = await self._reader.readexactly(length)
        _, _, fc, payload = parse_tcp_frame(hdr + body)
        if fc & 0x80:
            raise OSError("Modbus exception code " + str(payload[0] if payload else 0))
        bc = payload[0]
        regs = []
        for i in range(1, 1 + bc, 2):
            regs.append(struct.unpack(">H", payload[i : i + 2])[0])
        return regs

    async def close(self):
        if self._writer is not None:
            try:
                self._writer.close()
            except Exception:
                pass
            self._writer = None
            self._reader = None
