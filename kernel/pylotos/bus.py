"""Thread-safe shared I2C bus wrapper (`pylotos.bus`) bridged to C `hal_bus.c`.

ESP-IDF v5.5's `i2c_master` driver claims hardware I2C controllers exclusively,
so instantiating `machine.I2C(0)` from Python fails whenever C HAL drivers
(`AXP192`/`AXP2101` PMIC, `TCA8418` keyboard, `FT6336U` touch) already own the bus.

`SharedI2C` exposes a drop-in `machine.I2C`-compatible Python API synchronized
through the C FreeRTOS mutex and persistent device-handle cache, while
`grove_i2c()` initializes the board's external HY2.0-4P `Port.A` bus on demand.
"""

import hal


def i2c_port_ready(port=0, binfo=None):
    """Return True if I2C `port` is reported ready by `hal.bus_info()` (or when `bus_info` is absent)."""
    if binfo is None:
        if not hasattr(hal, "bus_info"):
            return True
        binfo = hal.bus_info()
    p = int(port)
    for ent in binfo.get("i2c", ()):
        if ent.get("port") == p and ent.get("ready"):
            return True
    return False


class SharedI2C:
    """`machine.I2C`-compatible wrapper backed by PylotOS's C bus manager."""

    def __init__(self, port=0, *, sda=None, scl=None, freq=400000, auto_init=True):
        self.port = int(port)
        sda_pin = -1 if sda is None else int(sda)
        scl_pin = -1 if scl is None else int(scl)
        if auto_init and hasattr(hal, "i2c_init"):
            explicit = sda_pin >= 0 and scl_pin >= 0
            if not hal.i2c_init(self.port, sda_pin if explicit else -1, scl_pin if explicit else -1, int(freq)) and explicit:
                raise OSError("I2C{} init failed".format(self.port))

    def info(self):
        """Return pinout and transaction telemetry dict for this I2C port."""
        if hasattr(hal, "bus_info"):
            for entry in hal.bus_info().get("i2c", ()):
                if entry.get("port") == self.port:
                    return entry
        return {"port": self.port, "ready": False}

    def scan(self):
        """Scan valid 7-bit target addresses (`0x08..0x77`) on this bus."""
        return hal.i2c_scan(self.port)

    def recover(self):
        """Run a 9-clock SCL + STOP unstick recovery sequence on this bus."""
        return bool(hal.i2c_recover(self.port)) if hasattr(hal, "i2c_recover") else False

    def writeto(self, addr, buf, stop=True):
        """Write bytes from `buf` to 7-bit target `addr`; returns byte count."""
        return hal.i2c_writeto(self.port, int(addr), buf)

    def readfrom(self, addr, nbytes, stop=True):
        """Read `nbytes` from 7-bit target `addr` and return `bytes`."""
        return hal.i2c_readfrom(self.port, int(addr), int(nbytes))

    def readfrom_into(self, addr, buf, stop=True):
        """Read `len(buf)` bytes from 7-bit target `addr` into mutable `buf`."""
        mv = memoryview(buf)
        mv[:] = hal.i2c_readfrom(self.port, int(addr), len(mv))

    def writeto_mem(self, addr, memaddr, buf, *, addrsize=8):
        """Write `buf` to an 8-bit or 16-bit register `memaddr` on `addr`."""
        hal.i2c_writeto_mem(self.port, int(addr), int(memaddr), buf, int(addrsize))

    def readfrom_mem(self, addr, memaddr, nbytes, *, addrsize=8):
        """Read `nbytes` from an 8-bit or 16-bit register `memaddr` on `addr`."""
        return hal.i2c_readfrom_mem(self.port, int(addr), int(memaddr), int(nbytes), int(addrsize))

    def readfrom_mem_into(self, addr, memaddr, buf, *, addrsize=8):
        """Read `len(buf)` bytes from register `memaddr` on `addr` into `buf`."""
        mv = memoryview(buf)
        mv[:] = hal.i2c_readfrom_mem(self.port, int(addr), int(memaddr), len(mv), int(addrsize))

    def __repr__(self):
        inf = self.info()
        return "SharedI2C(port={}, sda={}, scl={}, freq={}, ready={})".format(
            self.port, inf.get("sda", -1), inf.get("scl", -1), inf.get("freq_hz", 0), inf.get("ready", False)
        )


def grove_i2c(freq=400000):
    """Initialize (on demand) and return the external HY2.0-4P Grove `Port.A` I2C bus."""
    grove = (hal.bus_info() if hasattr(hal, "bus_info") else {}).get("grove", {})
    if not grove.get("present"):
        raise OSError("Grove I2C port not available on this board")
    port, sda, scl = int(grove["port"]), int(grove["sda"]), int(grove["scl"])
    if not hal.i2c_init(port, sda, scl, int(freq)):
        raise OSError("Failed to initialize Grove I2C{} (SDA={}, SCL={})".format(port, sda, scl))
    return SharedI2C(port, auto_init=False)
