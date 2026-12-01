"""Lightweight typed OS PubSub event bus (`pylotos.events`).

Cleanly separated from hardware `pylotos.bus` (`SharedI2C`). Uses `asyncio.Event`
for zero-polling `wait_for()` and supports exact topics, prefix wildcards
(`'app.*'`), and global (`'*'`) subscribers without allowing a failing app
callback to disrupt core OS subsystems.
"""

try:
    import asyncio
except ImportError:
    import uasyncio as asyncio  # type: ignore

TOPIC_WIFI_CHANGED = "wifi.changed"
TOPIC_POWER_BATTERY = "power.battery"
TOPIC_INPUT_HOTKEY = "input.hotkey"
TOPIC_SENSOR_IMU = "sensor.imu"
TOPIC_OTA_STATE = "ota.state"
TOPIC_APP_STARTED = "app.started"
TOPIC_APP_STOPPED = "app.stopped"
TOPIC_SERVICE_STATE = "service.state"


def _is_coro(obj):
    return obj is not None and (hasattr(obj, "send") or hasattr(obj, "__next__"))


def _schedule_coro(coro):
    try:
        if hasattr(asyncio, "create_task"):
            asyncio.create_task(coro)
        else:
            asyncio.get_event_loop().create_task(coro)
    except Exception:
        if hasattr(coro, "close"):
            try:
                coro.close()
            except Exception:
                pass


def _topic_matches(pattern, topic):
    if pattern == "*" or pattern == topic:
        return True
    if pattern.endswith(".*"):
        prefix = pattern[:-1]
        return topic.startswith(prefix)
    return False


class Subscription:
    """Handle returned by `EventBus.subscribe()` for clean lifecycle teardown."""

    def __init__(self, bus, topic, handler):
        self._bus = bus
        self.topic = str(topic)
        self._handler = handler
        self._active = True

    def unsubscribe(self):
        if self._active:
            self._active = False
            self._bus.unsubscribe(self.topic, self._handler)


class EventBus:
    """Cooperative typed OS event bus with `asyncio.Event` waiters and last-value cache."""

    def __init__(self, max_last=32):
        self._subs = {}      # topic_pattern -> list[handler]
        self._waiters = {}   # topic_pattern -> list[[asyncio.Event, box]]
        self._last = {}      # exact_topic -> last payload
        self._max_last = max(8, int(max_last))
        self._published = 0
        self._delivered = 0
        self._errors = 0

    def subscribe(self, topic, handler):
        """Subscribe `handler(topic, payload)` to an exact topic, `'prefix.*'`, or `'*'`."""
        pat = str(topic or "").strip()
        if not pat or not callable(handler):
            raise ValueError("topic and callable handler required")
        lst = self._subs.get(pat)
        if lst is None:
            lst = []
            self._subs[pat] = lst
        if handler not in lst:
            lst.append(handler)
        return Subscription(self, pat, handler)

    def unsubscribe(self, topic, handler):
        """Remove `handler` from `topic`; returns True if found."""
        pat = str(topic or "").strip()
        lst = self._subs.get(pat)
        if not lst or handler not in lst:
            return False
        lst.remove(handler)
        if not lst:
            self._subs.pop(pat, None)
        return True

    def publish(self, topic, payload=None):
        """Publish `payload` on `topic`, notify subscribers & waiters, and return delivery count."""
        t = str(topic or "").strip()
        if not t:
            return 0
        self._published += 1
        if t not in self._last and len(self._last) >= self._max_last:
            oldest = next(iter(self._last))
            self._last.pop(oldest, None)
        self._last[t] = payload

        count = 0
        for pat in list(self._subs):
            if not _topic_matches(pat, t):
                continue
            for fn in list(self._subs.get(pat, ())):
                try:
                    res = fn(t, payload)
                    if _is_coro(res):
                        _schedule_coro(res)
                    count += 1
                    self._delivered += 1
                except Exception:
                    self._errors += 1

        for pat in list(self._waiters):
            if not _topic_matches(pat, t):
                continue
            wlist = self._waiters.pop(pat, None) or []
            for entry in wlist:
                entry[1][0] = (t, payload)
                entry[0].set()
                count += 1
                self._delivered += 1

        return count

    async def wait_for(self, topic, timeout_ms=0):
        """Suspend cooperatively until `topic` (exact or wildcard) is published."""
        pat = str(topic or "").strip()
        evt = asyncio.Event()
        box = [None]
        entry = (evt, box)
        lst = self._waiters.get(pat)
        if lst is None:
            lst = []
            self._waiters[pat] = lst
        lst.append(entry)
        try:
            ms = int(timeout_ms or 0)
            if ms > 0:
                if hasattr(asyncio, "wait_for_ms"):
                    await asyncio.wait_for_ms(evt.wait(), ms)
                else:
                    await asyncio.wait_for(evt.wait(), ms / 1000.0)
            else:
                await evt.wait()
            return box[0][1] if box[0] is not None else None
        finally:
            cur = self._waiters.get(pat)
            if cur is not None and entry in cur:
                cur.remove(entry)
                if not cur:
                    self._waiters.pop(pat, None)

    def last(self, topic, default=None):
        """Return the most recent payload published on exact `topic`."""
        return self._last.get(str(topic or "").strip(), default)

    def topics(self):
        """Return sorted tuple of known active subscriber/cached topics."""
        seen = set(self._subs.keys())
        seen.update(self._last.keys())
        return tuple(sorted(seen))

    def clear(self, topic=None):
        """Remove subscribers and cached payloads (for one `topic` or entire bus)."""
        if topic is None:
            self._subs.clear()
            self._waiters.clear()
            self._last.clear()
            return
        t = str(topic or "").strip()
        self._subs.pop(t, None)
        self._waiters.pop(t, None)
        self._last.pop(t, None)

    def stats(self):
        """Return JSON-serializable delivery counters and subscriber count."""
        sub_cnt = 0
        for lst in self._subs.values():
            sub_cnt += len(lst)
        return {
            "published": self._published,
            "delivered": self._delivered,
            "errors": self._errors,
            "subscribers": sub_cnt,
            "topics": len(self._last),
        }


events = EventBus()
