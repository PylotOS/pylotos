"""Hardware `BM8563` I2C RTC & timezone-aware system clock helpers (`pylotos.rtc`).

Bridges MicroPython's system clock (`time` / `machine.RTC`), Wi-Fi NTP sync,
configured POSIX/ISO `tz` offset (`cfg.get("tz", "UTC0")`), and battery-backed
`BM8563` I2C real-time clock chips (`0x51` on Core2, CoreS3, StickC Plus2, Dial):
- Restores accurate UTC system time on cold offline boot when `BM8563` is valid.
- Persists fresh UTC time back to `BM8563` automatically whenever `wifi.sync_ntp()`
  succeeds.
"""

import time

from pylotos.bus import SharedI2C, i2c_port_ready
from pylotos.config import cfg

BM8563_ADDR = 0x51
_DAYS_BEFORE_MONTH = (0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334)


def _bcd2bin(val):
    return ((val >> 4) * 10) + (val & 0x0F)


def _bin2bcd(val):
    v = int(val)
    return ((v // 10) << 4) | (v % 10)


def _fmt_utc(y, mo, d, h, mi, s):
    return "{:04d}-{:02d}-{:02d}T{:02d}:{:02d}:{:02d}Z".format(y, mo, d, h, mi, s)


def ymdhms_to_unix(year, month, day, hour=0, minute=0, second=0):
    """Convert `(year, month, day, hour, minute, second)` UTC to 1970 Unix epoch seconds."""
    y = int(year)
    m = max(1, min(12, int(month)))
    d = max(1, min(31, int(day)))
    # Days from 1970-01-01 to y-01-01
    y_prev = y - 1
    leaps = (y_prev // 4 - 492) - (y_prev // 100 - 19) + (y_prev // 400 - 4)
    days = (y - 1970) * 365 + leaps + _DAYS_BEFORE_MONTH[m - 1] + (d - 1)
    if m > 2 and ((y % 4 == 0 and y % 100 != 0) or y % 400 == 0):
        days += 1
    return days * 86400 + int(hour) * 3600 + int(minute) * 60 + int(second)


def unix_to_ymdhms(unix_sec):
    """Convert 1970 Unix epoch seconds to `(year, month, day, hour, minute, second, weekday_mon0)`."""
    days, rem = divmod(int(unix_sec), 86400)
    hour, rem = divmod(rem, 3600)
    minute, second = divmod(rem, 60)
    wday_mon0 = (days + 3) % 7  # 1970-01-01 was Thursday (3)

    # Civil date from days since 1970-01-01 (Howard Hinnant algorithm)
    z = days + 719468
    era = z // 146097
    doe = z - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    y = yoe + era * 400
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    day = doy - (153 * mp + 2) // 5 + 1
    month = mp + (3 if mp < 10 else -9)
    if month <= 2:
        y += 1
    return (y, month, day, hour, minute, second, wday_mon0)


def parse_tz_offset_sec(tz_str):
    """Parse a POSIX TZ (`CET-1CEST...`, `EST5`, `UTC0`) or ISO (`+02:00`) offset into seconds.

    Note:
        POSIX TZ strings invert the sign (`CET-1` = 1 hour east of UTC = `+3600` s),
        whereas explicit leading `+`/`-` ISO offsets (`+02:00`) use standard sign.
    """
    s = str(tz_str or "UTC0").strip()
    if not s:
        return 0

    iso_mode = s[0] in "+-"
    i = 0
    n = len(s)
    if not iso_mode:
        while i < n and (("A" <= s[i] <= "Z") or ("a" <= s[i] <= "z")):
            i += 1
        if i >= n:
            return 0

    sign = 1
    if i < n and s[i] in "+-":
        if s[i] == "-":
            sign = -1
        i += 1

    h_start = i
    while i < n and "0" <= s[i] <= "9":
        i += 1
    if i == h_start:
        return 0
    hours = int(s[h_start:i])
    minutes = 0
    if i < n and s[i] == ":":
        i += 1
        m_start = i
        while i < n and "0" <= s[i] <= "9":
            i += 1
        if i > m_start:
            minutes = int(s[m_start:i])

    raw_sec = sign * (hours * 3600 + minutes * 60)
    return raw_sec if iso_mode else -raw_sec


class BM8563:
    """NXP/Hym `BM8563` I2C Real-Time Clock (`0x51`) driver."""

    def __init__(self, bus=None, addr=BM8563_ADDR):
        self.bus = bus or SharedI2C(0, auto_init=False)
        self.addr = int(addr)

    def read_utc(self):
        """Read `(year, month, day, hour, minute, second, vl_low)` from `BM8563`."""
        raw = self.bus.readfrom_mem(self.addr, 0x02, 7)
        return (
            (1900 if (raw[5] & 0x80) else 2000) + _bcd2bin(raw[6]),
            _bcd2bin(raw[5] & 0x1F),
            _bcd2bin(raw[3] & 0x3F),
            _bcd2bin(raw[2] & 0x3F),
            _bcd2bin(raw[1] & 0x7F),
            _bcd2bin(raw[0] & 0x7F),
            (raw[0] & 0x80) != 0,
        )

    def write_utc(self, year, month, day, hour, minute, second, wday_mon0=0):
        """Write UTC date/time into `BM8563` and clear the Voltage-Low (`VL`) flag."""
        y = int(year)
        self.bus.writeto_mem(self.addr, 0x00, b"\x00\x00")
        self.bus.writeto_mem(
            self.addr,
            0x02,
            bytes((
                _bin2bcd(second) & 0x7F,
                _bin2bcd(minute) & 0x7F,
                _bin2bcd(hour) & 0x3F,
                _bin2bcd(day) & 0x3F,
                ((int(wday_mon0) + 1) % 7) & 0x07,
                (_bin2bcd(month) & 0x1F) | (0x80 if y < 2000 else 0),
                _bin2bcd((y - (1900 if y < 2000 else 2000)) % 100),
            )),
        )


def probe_hw_rtc(port=0):
    """Return a `BM8563` instance if `0x51` responds on `I2C0`, else `None`."""
    p = int(port)
    if not i2c_port_ready(p):
        return None
    try:
        bus = SharedI2C(p, auto_init=False)
        if BM8563_ADDR in bus.scan():
            return BM8563(bus, BM8563_ADDR)
    except Exception:
        pass
    return None


def _system_utc_tuple():
    t = time.gmtime()
    return (t[0], t[1], t[2], t[3], t[4], t[5])


def _set_system_utc(year, month, day, hour, minute, second, wday_mon0=0):
    try:
        import machine  # type: ignore

        if hasattr(machine, "RTC"):
            machine.RTC().datetime(
                (int(year), int(month), int(day), int(wday_mon0), int(hour), int(minute), int(second), 0)
            )
            return True
    except Exception:
        pass
    return False


def sync_from_hw_rtc():
    """Restore system UTC clock from `BM8563` at boot when valid (`year >= 2025` and `VL == 0`)."""
    chip = probe_hw_rtc(0)
    if chip is None:
        return {"present": False, "restored": False}
    try:
        y, mo, d, h, mi, s, vl = chip.read_utc()
        if (not vl) and (2025 <= y <= 2099) and (1 <= mo <= 12) and (1 <= d <= 31):
            wd = unix_to_ymdhms(ymdhms_to_unix(y, mo, d, h, mi, s))[6]
            _set_system_utc(y, mo, d, h, mi, s, wd)
            return {"present": True, "restored": True, "utc": _fmt_utc(y, mo, d, h, mi, s)}
        return {"present": True, "restored": False, "vl_low": vl, "year": y}
    except Exception as exc:
        return {"present": True, "restored": False, "error": str(exc)}


def sync_to_hw_rtc(utc_tuple=None):
    """Write current system UTC `(y, mo, d, h, mi, s)` into `BM8563` if present."""
    chip = probe_hw_rtc(0)
    if chip is None:
        return False
    try:
        y, mo, d, h, mi, s = utc_tuple or _system_utc_tuple()
        if y < 2025:
            return False
        wd = unix_to_ymdhms(ymdhms_to_unix(y, mo, d, h, mi, s))[6]
        chip.write_utc(y, mo, d, h, mi, s, wd)
        return True
    except Exception:
        return False


def status():
    """Return structured UTC + local timezone clock & `BM8563` hardware RTC status."""
    y, mo, d, h, mi, s = _system_utc_tuple()
    unix_utc = ymdhms_to_unix(y, mo, d, h, mi, s)
    tz_str = str(cfg.get("tz", "UTC0") or "UTC0")
    off_sec = parse_tz_offset_sec(tz_str)
    ly, lmo, ld, lh, lmi, ls, _ = unix_to_ymdhms(unix_utc + off_sec)

    abs_off = abs(off_sec)
    off_lbl = "{}{:02d}:{:02d}".format("+" if off_sec >= 0 else "-", abs_off // 3600, (abs_off % 3600) // 60)

    hw_chip = probe_hw_rtc(0)
    hw_info = {"present": hw_chip is not None, "chip": "BM8563" if hw_chip is not None else None}
    if hw_chip is not None:
        try:
            hy, hmo, hd, hh, hmi, hs, vl = hw_chip.read_utc()
            hw_info["utc"] = _fmt_utc(hy, hmo, hd, hh, hmi, hs)
            hw_info["vl_low"] = vl
        except Exception as exc:
            hw_info["error"] = str(exc)

    return {
        "synced": y >= 2025,
        "utc": _fmt_utc(y, mo, d, h, mi, s),
        "local": "{:04d}-{:02d}-{:02d} {:02d}:{:02d}:{:02d} ({})".format(
            ly, lmo, ld, lh, lmi, ls, off_lbl
        ),
        "tz": tz_str,
        "offset_sec": off_sec,
        "unix": unix_utc,
        "hw_rtc": hw_info,
    }
