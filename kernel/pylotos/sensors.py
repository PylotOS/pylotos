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
import time

import hal

from pylotos.bus import SharedI2C

_sleep_ms = getattr(time, "sleep_ms", lambda ms: time.sleep(ms / 1000.0))

# Official Bosch Sensortec BSD-3-Clause 328-byte BMI270 `maximum_fifo` config blob
# (Copyright (c) 2023 Bosch Sensortec GmbH, BMI270_SensorAPI v2.86.1).
_BMI270_MAX_FIFO_CFG = bytes((
    0xC8, 0x2E, 0x00, 0x2E, 0x80, 0x2E, 0x1A, 0x00, 0xC8, 0x2E, 0x00, 0x2E, 0xC8, 0x2E, 0x00, 0x2E,
    0xC8, 0x2E, 0x00, 0x2E, 0xC8, 0x2E, 0x00, 0x2E, 0xC8, 0x2E, 0x00, 0x2E, 0xC8, 0x2E, 0x00, 0x2E,
    0x90, 0x32, 0x21, 0x2E, 0x59, 0xF5, 0x10, 0x30, 0x21, 0x2E, 0x6A, 0xF5, 0x1A, 0x24, 0x22, 0x00,
    0x80, 0x2E, 0x3B, 0x00, 0xC8, 0x2E, 0x44, 0x47, 0x22, 0x00, 0x37, 0x00, 0xA4, 0x00, 0xFF, 0x0F,
    0xD1, 0x00, 0x07, 0xAD, 0x80, 0x2E, 0x00, 0xC1, 0x80, 0x2E, 0x00, 0xC1, 0x80, 0x2E, 0x00, 0xC1,
    0x80, 0x2E, 0x00, 0xC1, 0x80, 0x2E, 0x00, 0xC1, 0x80, 0x2E, 0x00, 0xC1, 0x80, 0x2E, 0x00, 0xC1,
    0x80, 0x2E, 0x00, 0xC1, 0x80, 0x2E, 0x00, 0xC1, 0x80, 0x2E, 0x00, 0xC1, 0x80, 0x2E, 0x00, 0xC1,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x11, 0x24, 0xFC, 0xF5, 0x80, 0x30, 0x40, 0x42, 0x50, 0x50,
    0x00, 0x30, 0x12, 0x24, 0xEB, 0x00, 0x03, 0x30, 0x00, 0x2E, 0xC1, 0x86, 0x5A, 0x0E, 0xFB, 0x2F,
    0x21, 0x2E, 0xFC, 0xF5, 0x13, 0x24, 0x63, 0xF5, 0xE0, 0x3C, 0x48, 0x00, 0x22, 0x30, 0xF7, 0x80,
    0xC2, 0x42, 0xE1, 0x7F, 0x3A, 0x25, 0xFC, 0x86, 0xF0, 0x7F, 0x41, 0x33, 0x98, 0x2E, 0xC2, 0xC4,
    0xD6, 0x6F, 0xF1, 0x30, 0xF1, 0x08, 0xC4, 0x6F, 0x11, 0x24, 0xFF, 0x03, 0x12, 0x24, 0x00, 0xFC,
    0x61, 0x09, 0xA2, 0x08, 0x36, 0xBE, 0x2A, 0xB9, 0x13, 0x24, 0x38, 0x00, 0x64, 0xBB, 0xD1, 0xBE,
    0x94, 0x0A, 0x71, 0x08, 0xD5, 0x42, 0x21, 0xBD, 0x91, 0xBC, 0xD2, 0x42, 0xC1, 0x42, 0x00, 0xB2,
    0xFE, 0x82, 0x05, 0x2F, 0x50, 0x30, 0x21, 0x2E, 0x21, 0xF2, 0x00, 0x2E, 0x00, 0x2E, 0xD0, 0x2E,
    0xF0, 0x6F, 0x02, 0x30, 0x02, 0x42, 0x20, 0x26, 0xE0, 0x6F, 0x02, 0x31, 0x03, 0x40, 0x9A, 0x0A,
    0x02, 0x42, 0xF0, 0x37, 0x05, 0x2E, 0x5E, 0xF7, 0x10, 0x08, 0x12, 0x24, 0x1E, 0xF2, 0x80, 0x42,
    0x83, 0x84, 0xF1, 0x7F, 0x0A, 0x25, 0x13, 0x30, 0x83, 0x42, 0x3B, 0x82, 0xF0, 0x6F, 0x00, 0x2E,
    0x00, 0x2E, 0xD0, 0x2E, 0x12, 0x40, 0x52, 0x42, 0x00, 0x2E, 0x12, 0x40, 0x52, 0x42, 0x3E, 0x84,
    0x00, 0x40, 0x40, 0x42, 0x7E, 0x82, 0xE1, 0x7F, 0xF2, 0x7F, 0x98, 0x2E, 0x6A, 0xD6, 0x21, 0x30,
    0x23, 0x2E, 0x61, 0xF5, 0xEB, 0x2C, 0xE1, 0x6F,
))


class BMI270:
    """Bosch `BMI270` 6-axis IMU (`±4g`, `±2000 dps`, internal temperature)."""

    chip = "BMI270"

    def __init__(self, bus, addr=0x68):
        self.bus = bus
        self.addr = int(addr)
        self._init_chip()

    def _w8(self, reg, val):
        self.bus.writeto_mem(self.addr, reg, bytes((val & 0xFF,)))

    def _r8(self, reg):
        return self.bus.readfrom_mem(self.addr, reg, 1)[0]

    def _init_chip(self):
        # Skip ASIC upload if already initialized across soft reboot (`init_ok == 0x01`)
        st = self._r8(0x21) & 0x0F
        if st != 0x01:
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

        self._w8(0x40, 0xA8)  # ACC_CONF: 100 Hz, normal avg4, filter_perf
        self._w8(0x41, 0x01)  # ACC_RANGE: +-4g (8192 LSB/g)
        self._w8(0x42, 0xA9)  # GYR_CONF: 200 Hz, normal, noise+filter perf
        self._w8(0x43, 0x00)  # GYR_RANGE: +-2000 dps (16.384 LSB/dps)
        self._w8(0x7D, 0x0E)  # PWR_CTRL: enable temp + acc + gyr
        self._w8(0x7C, 0x02)  # PWR_CONF: fast power-up, adv_power_save off
        _sleep_ms(4)

    def read(self):
        """Read scaled accelerometer `(g)`, gyroscope `(dps)`, and die temperature."""
        raw = self.bus.readfrom_mem(self.addr, 0x0C, 12)
        ax, ay, az, gx, gy, gz = struct.unpack("<hhhhhh", raw)
        temp_c = None
        try:
            traw = struct.unpack("<h", self.bus.readfrom_mem(self.addr, 0x22, 2))[0]
            if traw != -32768:
                temp_c = round(traw / 512.0 + 23.0, 1)
        except Exception:
            temp_c = None
        return {
            "chip": self.chip,
            "addr": "0x{:02X}".format(self.addr),
            "accel": (round(ax / 8192.0, 3), round(ay / 8192.0, 3), round(az / 8192.0, 3)),
            "gyro": (round(gx / 16.384, 2), round(gy / 16.384, 2), round(gz / 16.384, 2)),
            "temp_c": temp_c,
        }


class MPU6886:
    """InvenSense `MPU6886` 6-axis IMU (`±4g`, `±2000 dps`, internal temperature)."""

    chip = "MPU6886"

    def __init__(self, bus, addr=0x68):
        self.bus = bus
        self.addr = int(addr)
        self._init_chip()

    def _w8(self, reg, val):
        self.bus.writeto_mem(self.addr, reg, bytes((val & 0xFF,)))

    def _init_chip(self):
        self._w8(0x6B, 0x00)  # PWR_MGMT_1: wake
        _sleep_ms(8)
        self._w8(0x6B, 0x01)  # PWR_MGMT_1: auto PLL clock
        self._w8(0x1C, 0x08)  # ACCEL_CONFIG: +-4g (8192 LSB/g)
        self._w8(0x1B, 0x18)  # GYRO_CONFIG: +-2000 dps (16.4 LSB/dps)
        self._w8(0x1A, 0x01)  # CONFIG: 176 Hz DLPF
        self._w8(0x19, 0x05)  # SMPLRT_DIV
        _sleep_ms(2)

    def read(self):
        """Read scaled accelerometer `(g)`, gyroscope `(dps)`, and die temperature."""
        raw = self.bus.readfrom_mem(self.addr, 0x3B, 14)
        ax, ay, az, traw, gx, gy, gz = struct.unpack(">hhhhhhh", raw)
        return {
            "chip": self.chip,
            "addr": "0x{:02X}".format(self.addr),
            "accel": (round(ax / 8192.0, 3), round(ay / 8192.0, 3), round(az / 8192.0, 3)),
            "gyro": (round(gx / 16.4, 2), round(gy / 16.4, 2), round(gz / 16.4, 2)),
            "temp_c": round(traw / 326.8 + 25.0, 1),
        }


class QMI8658:
    """QST `QMI8658` 6-axis IMU (`±4g`, `±2048 dps`, internal temperature)."""

    chip = "QMI8658"

    def __init__(self, bus, addr=0x6B):
        self.bus = bus
        self.addr = int(addr)
        self._init_chip()

    def _w8(self, reg, val):
        self.bus.writeto_mem(self.addr, reg, bytes((val & 0xFF,)))

    def _init_chip(self):
        self._w8(0x02, 0x60)  # CTRL1: addr auto-increment + little-endian
        self._w8(0x03, 0x15)  # CTRL2: +-4g @ 250 Hz (8192 LSB/g)
        self._w8(0x04, 0x75)  # CTRL3: +-2048 dps @ 250 Hz (16.0 LSB/dps)
        self._w8(0x08, 0x03)  # CTRL7: enable accel + gyro
        _sleep_ms(4)

    def read(self):
        """Read scaled accelerometer `(g)`, gyroscope `(dps)`, and die temperature."""
        raw = self.bus.readfrom_mem(self.addr, 0x33, 14)
        traw, ax, ay, az, gx, gy, gz = struct.unpack("<hhhhhhh", raw)
        return {
            "chip": self.chip,
            "addr": "0x{:02X}".format(self.addr),
            "accel": (round(ax / 8192.0, 3), round(ay / 8192.0, 3), round(az / 8192.0, 3)),
            "gyro": (round(gx / 16.0, 2), round(gy / 16.0, 2), round(gz / 16.0, 2)),
            "temp_c": round(traw / 256.0, 1),
        }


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

    if hasattr(hal, "bus_info"):
        ready = False
        for ent in hal.bus_info().get("i2c", ()):
            if ent.get("port") == p and ent.get("ready"):
                ready = True
                break
        if not ready:
            return None

    try:
        bus = SharedI2C(p, auto_init=False)
        addrs = bus.scan()
    except Exception:
        return None

    drv = None
    for cand in (0x68, 0x69):
        if cand not in addrs:
            continue
        # Probe Bosch BMI270 (`0x00 == 0x24`) first, then InvenSense MPU6886 (`0x75 == 0x19`)
        try:
            cid = bus.readfrom_mem(cand, 0x00, 1)[0]
            if cid == 0x24:
                drv = BMI270(bus, cand)
                break
        except Exception:
            pass
        if cand == 0x68:
            try:
                who = bus.readfrom_mem(cand, 0x75, 1)[0]
                if who == 0x19:
                    drv = MPU6886(bus, cand)
                    break
            except Exception:
                pass

    if drv is None:
        for cand in (0x6B, 0x6A):
            if cand not in addrs:
                continue
            try:
                who = bus.readfrom_mem(cand, 0x00, 1)[0]
                if who == 0x05:
                    drv = QMI8658(bus, cand)
                    break
            except Exception:
                pass

    if drv is not None:
        _cached_imu = drv
        _cached_port = p
    return drv
