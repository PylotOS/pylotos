"""Unified 6-axis IMU sensor HAL (`pylotos.sensors`) over `SharedI2C`.

Auto-detects and initializes onboard 6-axis IMUs across PylotOS boards:
- **Bosch `BMI270`** (`0x68` / `0x69` — M5Stack Cardputer ADV, CoreS3, AtomS3R),
  including Bosch Sensortec's BSD-3-Clause `328`-byte `maximum_fifo` ASIC init
  blob so accelerometer, gyroscope, and temperature work out of the box without
  8 KiB ROM bloat.
- **InvenSense `MPU6886`** (`0x68`, `WHO_AM_I=0x19` — Core2, Fire, StickC Plus2, AtomS3).
- **QST `QMI8658`** (`0x6B` / `0x6A`, `WHO_AM_I=0x05` — Waveshare S3 LCD boards).
"""

import struct

from pylotos._compat import sleep_ms as _sleep_ms
from pylotos.bus import SharedI2C, i2c_port_ready

# Official Bosch Sensortec BSD-3-Clause 328-byte BMI270 `maximum_fifo` config blob
# (Copyright (c) 2023 Bosch Sensortec GmbH, BMI270_SensorAPI v2.86.1).
_BMI270_MAX_FIFO_CFG = (
    b"\xc8\x2e\x00\x2e\x80\x2e\x1a\x00\xc8\x2e\x00\x2e\xc8\x2e\x00\x2e"
    b"\xc8\x2e\x00\x2e\xc8\x2e\x00\x2e\xc8\x2e\x00\x2e\xc8\x2e\x00\x2e"
    b"\x90\x32\x21\x2e\x59\xf5\x10\x30\x21\x2e\x6a\xf5\x1a\x24\x22\x00"
    b"\x80\x2e\x3b\x00\xc8\x2e\x44\x47\x22\x00\x37\x00\xa4\x00\xff\x0f"
    b"\xd1\x00\x07\xad\x80\x2e\x00\xc1\x80\x2e\x00\xc1\x80\x2e\x00\xc1"
    b"\x80\x2e\x00\xc1\x80\x2e\x00\xc1\x80\x2e\x00\xc1\x80\x2e\x00\xc1"
    b"\x80\x2e\x00\xc1\x80\x2e\x00\xc1\x80\x2e\x00\xc1\x80\x2e\x00\xc1"
    b"\x00\x00\x00\x00\x00\x00\x11\x24\xfc\xf5\x80\x30\x40\x42\x50\x50"
    b"\x00\x30\x12\x24\xeb\x00\x03\x30\x00\x2e\xc1\x86\x5a\x0e\xfb\x2f"
    b"\x21\x2e\xfc\xf5\x13\x24\x63\xf5\xe0\x3c\x48\x00\x22\x30\xf7\x80"
    b"\xc2\x42\xe1\x7f\x3a\x25\xfc\x86\xf0\x7f\x41\x33\x98\x2e\xc2\xc4"
    b"\xd6\x6f\xf1\x30\xf1\x08\xc4\x6f\x11\x24\xff\x03\x12\x24\x00\xfc"
    b"\x61\x09\xa2\x08\x36\xbe\x2a\xb9\x13\x24\x38\x00\x64\xbb\xd1\xbe"
    b"\x94\x0a\x71\x08\xd5\x42\x21\xbd\x91\xbc\xd2\x42\xc1\x42\x00\xb2"
    b"\xfe\x82\x05\x2f\x50\x30\x21\x2e\x21\xf2\x00\x2e\x00\x2e\xd0\x2e"
    b"\xf0\x6f\x02\x30\x02\x42\x20\x26\xe0\x6f\x02\x31\x03\x40\x9a\x0a"
    b"\x02\x42\xf0\x37\x05\x2e\x5e\xf7\x10\x08\x12\x24\x1e\xf2\x80\x42"
    b"\x83\x84\xf1\x7f\x0a\x25\x13\x30\x83\x42\x3b\x82\xf0\x6f\x00\x2e"
    b"\x00\x2e\xd0\x2e\x12\x40\x52\x42\x00\x2e\x12\x40\x52\x42\x3e\x84"
    b"\x00\x40\x40\x42\x7e\x82\xe1\x7f\xf2\x7f\x98\x2e\x6a\xd6\x21\x30"
    b"\x23\x2e\x61\xf5\xeb\x2c\xe1\x6f"
)


class _BaseIMU:
    """Shared I2C register write & scaled telemetry formatter for 6-axis IMUs."""

    chip = ""
    _def_addr = 0x68

    def __init__(self, bus, addr=None):
        self.bus = bus
        self.addr = int(self._def_addr if addr is None else addr)
        self._init_chip()

    def _w8(self, reg, val):
        self.bus.writeto_mem(self.addr, reg, bytes((val & 0xFF,)))

    def _wregs(self, pairs):
        for i in range(0, len(pairs), 2):
            self._w8(pairs[i], pairs[i + 1])

    def _fmt(self, ax, ay, az, gx, gy, gz, g_scale, temp_c):
        return {
            "chip": self.chip,
            "addr": "0x{:02X}".format(self.addr),
            "accel": (round(ax / 8192.0, 3), round(ay / 8192.0, 3), round(az / 8192.0, 3)),
            "gyro": (round(gx / g_scale, 2), round(gy / g_scale, 2), round(gz / g_scale, 2)),
            "temp_c": temp_c,
        }


class BMI270(_BaseIMU):
    """Bosch `BMI270` 6-axis IMU (`±4g`, `±2000 dps`, internal temperature)."""

    chip = "BMI270"

    def _r8(self, reg):
        return self.bus.readfrom_mem(self.addr, reg, 1)[0]

    def _init_chip(self):
        # Skip ASIC upload if already initialized across soft reboot (`init_ok == 0x01`)
        if (self._r8(0x21) & 0x0F) != 0x01:
            self._w8(0x7C, 0x00)  # PWR_CONF: disable adv_power_save before SRAM upload
            _sleep_ms(1)
            self._w8(0x59, 0x00)  # INIT_CTRL: prepare config load
            mv = memoryview(_BMI270_MAX_FIFO_CFG)
            total = len(mv)
            idx = 0
            while idx < total:
                chunk = mv[idx : min(idx + 32, total)]
                word = idx // 2
                # INIT_ADDR_0 holds bits 0..3; INIT_ADDR_1 holds bits 4..11
                self.bus.writeto_mem(self.addr, 0x5B, bytes((word & 0x0F, (word >> 4) & 0xFF)))
                self.bus.writeto_mem(self.addr, 0x5E, chunk)
                idx += len(chunk)
            self._w8(0x59, 0x01)  # INIT_CTRL: complete config load
            for _ in range(16):
                _sleep_ms(12)
                if (self._r8(0x21) & 0x0F) == 0x01:
                    break

        # ACC_CONF, ACC_RANGE(+-4g), GYR_CONF, GYR_RANGE(+-2000dps), PWR_CTRL, PWR_CONF
        self._wregs(b"\x40\xa8\x41\x01\x42\xa9\x43\x00\x7d\x0e\x7c\x02")
        _sleep_ms(4)

    def read(self):
        """Read scaled accelerometer `(g)`, gyroscope `(dps)`, and die temperature."""
        ax, ay, az, gx, gy, gz = struct.unpack("<hhhhhh", self.bus.readfrom_mem(self.addr, 0x0C, 12))
        temp_c = None
        try:
            traw = struct.unpack("<h", self.bus.readfrom_mem(self.addr, 0x22, 2))[0]
            if traw != -32768:
                temp_c = round(traw / 512.0 + 23.0, 1)
        except Exception:
            pass
        return self._fmt(ax, ay, az, gx, gy, gz, 16.384, temp_c)


class MPU6886(_BaseIMU):
    """InvenSense `MPU6886` 6-axis IMU (`±4g`, `±2000 dps`, internal temperature)."""

    chip = "MPU6886"

    def _init_chip(self):
        self._w8(0x6B, 0x00)  # PWR_MGMT_1: wake
        _sleep_ms(8)
        # PWR_MGMT_1(PLL), ACCEL_CONFIG(+-4g), GYRO_CONFIG(+-2000dps), CONFIG(176Hz), SMPLRT_DIV
        self._wregs(b"\x6b\x01\x1c\x08\x1b\x18\x1a\x01\x19\x05")
        _sleep_ms(2)

    def read(self):
        """Read scaled accelerometer `(g)`, gyroscope `(dps)`, and die temperature."""
        ax, ay, az, traw, gx, gy, gz = struct.unpack(">hhhhhhh", self.bus.readfrom_mem(self.addr, 0x3B, 14))
        return self._fmt(ax, ay, az, gx, gy, gz, 16.4, round(traw / 326.8 + 25.0, 1))


class QMI8658(_BaseIMU):
    """QST `QMI8658` 6-axis IMU (`±4g`, `±2048 dps`, internal temperature)."""

    chip = "QMI8658"
    _def_addr = 0x6B

    def _init_chip(self):
        # CTRL1(auto-inc+LE), CTRL2(+-4g@250Hz), CTRL3(+-2048dps@250Hz), CTRL7(acc+gyr)
        self._wregs(b"\x02\x60\x03\x15\x04\x75\x08\x03")
        _sleep_ms(4)

    def read(self):
        """Read scaled accelerometer `(g)`, gyroscope `(dps)`, and die temperature."""
        traw, ax, ay, az, gx, gy, gz = struct.unpack("<hhhhhhh", self.bus.readfrom_mem(self.addr, 0x33, 14))
        return self._fmt(ax, ay, az, gx, gy, gz, 16.0, round(traw / 256.0, 1))


_PROBE_TABLE = (
    (0x68, 0x00, 0x24, BMI270),
    (0x68, 0x75, 0x19, MPU6886),
    (0x69, 0x00, 0x24, BMI270),
    (0x6B, 0x00, 0x05, QMI8658),
    (0x6A, 0x00, 0x05, QMI8658),
)

_cached_imu = None
_cached_port = -1


def reset_cache():
    """Clear cached IMU singleton (used in host tests and bus re-scans)."""
    global _cached_imu, _cached_port
    _cached_imu = None
    _cached_port = -1


def imu(port=0, force_reinit=False):
    """Probe and return the active board's 6-axis IMU instance, or `None` if absent."""
    global _cached_imu, _cached_port
    p = int(port)
    if not force_reinit and _cached_imu is not None and _cached_port == p:
        return _cached_imu
    if not i2c_port_ready(p):
        return None
    try:
        bus = SharedI2C(p, auto_init=False)
        addrs = bus.scan()
    except Exception:
        return None

    for cand, reg, want, cls in _PROBE_TABLE:
        if cand not in addrs:
            continue
        try:
            if bus.readfrom_mem(cand, reg, 1)[0] == want:
                drv = cls(bus, cand)
                _cached_imu = drv
                _cached_port = p
                return drv
        except Exception:
            pass
    return None
