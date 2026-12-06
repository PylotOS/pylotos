"""Secondary BLE DFU Field OTA Channel over NimBLE GATT (`pylotos.ble_dfu`).

Provides Wi-Fi-less field firmware recovery/staging over NimBLE BLE GATT using a
compact framed protocol (`BEGIN` -> `DATA` chunks -> `COMMIT` / `ABORT`) that validates
the ESP-IDF image header (`0xE9` / `0xABCD5432`), streaming SHA-256, and optional
ECDSA-P256 signature before writing to the `ota_1` / Recovery staging API.
"""

import struct

import sys_ota

from pylotos._compat import binascii, hashlib

_DFU_PFX = "50594c4f-5400-4446-5500-00000000000"
DFU_SERVICE_UUID = _DFU_PFX + "1"
DFU_CTRL_UUID = _DFU_PFX + "2"
DFU_DATA_UUID = _DFU_PFX + "3"

OP_BEGIN = 0x01
OP_DATA = 0x02
OP_COMMIT = 0x03
OP_ABORT = 0x04

STATUS_OK = 0x00
STATUS_BAD_STATE = 0x01
STATUS_BAD_HEADER = 0x02
STATUS_SHA_MISMATCH = 0x03
STATUS_SIG_INVALID = 0x04
STATUS_ERR = 0x05


def _hex(data):
    return binascii.hexlify(data).decode("utf-8").lower()


class BleDfuSession:
    """Stateful BLE DFU frame receiver feeding `sys_ota` flash staging."""

    def __init__(self, target="recovery"):
        self.target = target
        self.active = False
        self.expected_size = 0
        self.expected_sha = ""
        self.expected_sig = ""
        self.written = 0
        self._hasher = None
        self._head = bytearray()
        self.fw_meta = None

    def _fail(self, status, msg):
        self.abort()
        return status, msg

    def handle_packet(self, pkt):
        """Process one BLE GATT DFU control/data packet and return `(status_byte, message)`."""
        if not pkt:
            return STATUS_ERR, "empty"
        op = pkt[0]

        if op == OP_BEGIN:
            # Format: [0x01][size:u32 LE][sha256:32B][optional sig:64B]
            if len(pkt) < 37:
                return STATUS_ERR, "short_begin"
            self.expected_size = struct.unpack("<I", pkt[1:5])[0]
            self.expected_sha = _hex(pkt[5:37])
            self.expected_sig = _hex(pkt[37:101]) if len(pkt) >= 101 else ""
            if self.expected_size < 64:
                return STATUS_BAD_HEADER, "size_too_small"
            try:
                if self.expected_sig:
                    try:
                        sys_ota.flash_recovery_begin(self.expected_size, self.expected_sha, self.expected_sig)
                    except TypeError:
                        sys_ota.flash_recovery_begin(self.expected_size, self.expected_sha)
                else:
                    sys_ota.flash_recovery_begin(self.expected_size, self.expected_sha)
            except Exception as exc:
                return STATUS_ERR, str(exc)
            self.active = True
            self.written = 0
            self._hasher = hashlib.sha256()
            self._head = bytearray()
            return STATUS_OK, "ready"

        if op == OP_DATA:
            if not self.active:
                return STATUS_BAD_STATE, "not_started"
            chunk = pkt[1:]
            if not chunk:
                return STATUS_OK, "noop"
            if len(self._head) < 36:
                self._head.extend(chunk[: 36 - len(self._head)])
                if len(self._head) >= 36 and (
                    self._head[0] != 0xE9 or self._head[32:36] != b"\x32\x54\xcd\xab"
                ):
                    return self._fail(STATUS_BAD_HEADER, "invalid_esp_magic")
            try:
                sys_ota.flash_recovery_write(chunk)
            except Exception as exc:
                return self._fail(STATUS_ERR, str(exc))
            self._hasher.update(chunk)
            self.written += len(chunk)
            return STATUS_OK, str(self.written)

        if op == OP_COMMIT:
            if not self.active:
                return STATUS_BAD_STATE, "not_started"
            digest = _hex(self._hasher.digest())
            if digest != self.expected_sha or self.written != self.expected_size:
                return self._fail(STATUS_SHA_MISMATCH, "digest_or_size_mismatch")
            if self.expected_sig and hasattr(sys_ota, "verify_ecdsa"):
                if not sys_ota.verify_ecdsa(digest, self.expected_sig):
                    return self._fail(STATUS_SIG_INVALID, "ecdsa_invalid")
            try:
                try:
                    sys_ota.flash_recovery_finish()
                except TypeError:
                    sys_ota.flash_recovery_finish(self.expected_sha, self.expected_sig)
            except Exception as exc:
                return self._fail(STATUS_ERR, str(exc))
            self.active = False
            return STATUS_OK, digest

        if op == OP_ABORT:
            return self._fail(STATUS_OK, "aborted")

        return STATUS_ERR, "unknown_op"

    def abort(self):
        """Abort an in-progress BLE DFU session cleanly."""
        if self.active:
            try:
                sys_ota.flash_recovery_abort()
            except Exception:
                pass
        self.active = False
        self.written = 0
        self._hasher = None
        self._head = bytearray()
