"""Remote In-Circuit Debugging (ICD) & Live Physical Hardware Inspector (`pylotos.icd`).

Provides two tightly integrated capabilities over LAN (`:8266/api/icd/*`) and USB (`pylot> icd`):
1. Non-intrusive physical hardware inspection and pin-guard-protected control
   (`hw_snapshot`, `gpio_control`, `i2c_inspect`).
2. Cooperative async MicroPython In-Circuit Debugger (`IcdDebugEngine`) supporting
   breakpoints, conditional breakpoints, logpoints, Step Over / Into / Out, Pause /
   Continue, stack/variable/`ui.State` inspection, and Debug Console evaluation without
   blocking Core 0 networking, `:8266`, USB TTY, or the hardware watchdog.
"""

import hal

from pylotos._compat import asleep_ms, json, mem_free
from pylotos._compat import ticks_ms as _ticks_ms
from pylotos.policy import HARD_DENIED_KEYS

_MAX_EVENTS = 64
_SAFE_BLOCK_SKIP = (
    "else:",
    "elif ",
    "except",
    "finally:",
    "@",
    "def ",
    "async def ",
    "class ",
)


def _safe_call(obj, name, default=None):
    fn = getattr(obj, name, None)
    if not callable(fn):
        return default
    try:
        return fn()
    except Exception:
        return default


def _json_safe(val, depth=0):
    if depth > 4:
        return repr(val)
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if isinstance(val, (bytes, bytearray)):
        if len(val) <= 32:
            return "b'" + "".join("{:02x}".format(b) for b in val) + "'"
        return "<bytes len={}>".format(len(val))
    if isinstance(val, dict):
        out = {}
        count = 0
        for k, v in val.items():
            if count >= 40:
                out["..."] = "{} more".format(len(val) - count)
                break
            out[str(k)] = _json_safe(v, depth + 1)
            count += 1
        return out
    if isinstance(val, (list, tuple)):
        out = []
        limit = 32 if len(val) > 32 else len(val)
        for i in range(limit):
            out.append(_json_safe(val[i], depth + 1))
        if len(val) > limit:
            out.append("...({} more)".format(len(val) - limit))
        return out
    return repr(val)


def _norm_path(path):
    s = str(path or "").replace("\\", "/").strip()
    while "//" in s:
        s = s.replace("//", "/")
    if s.startswith("./"):
        s = s[2:]
    return s


def _basename(path):
    s = _norm_path(path)
    idx = s.rfind("/")
    return s[idx + 1 :] if idx >= 0 else s


def _contains_secret_ref(expr):
    low = str(expr or "").lower()
    if "nvs_get_str" in low or "effective_admin_pass" in low:
        return True
    for key in HARD_DENIED_KEYS:
        if key in low:
            return True
    return False


def hw_snapshot():
    """Collect a comprehensive non-intrusive physical hardware snapshot."""
    snap = {
        "ts_ms": _ticks_ms(),
        "board": _safe_call(hal, "board_info", {}),
        "memory": _safe_call(hal, "mem_info", {"mp_free_bytes": mem_free()}),
        "power": _safe_call(hal, "power_status", {}),
        "pm_locks": _safe_call(hal, "pm_locks", {}),
        "bus": _safe_call(hal, "bus_info", {}),
        "gpio": _safe_call(hal, "gpio_snapshot", {"max_gpio": 0, "pins": []}),
        "input_matrix": _safe_call(hal, "input_matrix", 0),
        "tasks": _safe_call(hal, "tasks_info", []),
        "radios": {},
        "wired": {},
    }

    net_mod = getattr(hal, "net", None)
    if net_mod is not None:
        snap["radios"]["net"] = _safe_call(net_mod, "status", {})
        snap["wired"]["interfaces"] = _safe_call(net_mod, "interfaces", {})
        snap["wired"]["active_route"] = _safe_call(net_mod, "active_route", "")

    for rname in ("ble", "espnow", "rf"):
        sub = getattr(hal, rname, None)
        if sub is not None:
            st = _safe_call(sub, "stats", None)
            if st is None:
                st = _safe_call(sub, "status", None)
            if st is not None:
                snap["radios"][rname] = st
            if rname == "rf":
                duty = _safe_call(sub, "duty_info", None)
                if duty is not None:
                    snap["radios"]["rf_duty"] = duty

    for wname in ("can", "rs485"):
        sub = getattr(hal, wname, None)
        if sub is not None:
            st = _safe_call(sub, "stats", None)
            if st is not None:
                snap["wired"][wname] = st

    try:
        from pylotos import sensors

        snap["imu"] = _safe_call(sensors, "read_imu", None)
    except Exception:
        pass

    try:
        from pylotos import rtc

        snap["rtc"] = _safe_call(rtc, "status", None)
    except Exception:
        pass

    return snap


def gpio_control(action, pin, mode="in", pull="none", level=0):
    """Execute a pin-guard-protected GPIO mode, write, toggle, or ADC millivolt read."""
    act = str(action or "read").strip().lower()
    pin_num = int(pin)
    if act == "mode":
        if not hasattr(hal, "gpio_mode"):
            raise OSError("hal.gpio_mode unavailable")
        ok = bool(hal.gpio_mode(pin_num, str(mode or "in"), str(pull or "none")))
        return {"ok": ok, "action": "mode", "pin": pin_num, "mode": mode, "pull": pull}
    if act == "write":
        if not hasattr(hal, "gpio_write"):
            raise OSError("hal.gpio_write unavailable")
        lvl = 1 if int(level) else 0
        ok = bool(hal.gpio_write(pin_num, lvl))
        return {"ok": ok, "action": "write", "pin": pin_num, "level": lvl}
    if act == "toggle":
        if not hasattr(hal, "gpio_write") or not hasattr(hal, "gpio_snapshot"):
            raise OSError("hal.gpio_write/gpio_snapshot unavailable")
        snap = hal.gpio_snapshot()
        cur = 0
        for item in snap.get("pins", ()):
            if int(item.get("pin", -1)) == pin_num:
                cur = int(item.get("level", 0))
                break
        nxt = 0 if cur else 1
        ok = bool(hal.gpio_write(pin_num, nxt))
        return {"ok": ok, "action": "toggle", "pin": pin_num, "level": nxt}
    if act == "adc":
        if not hasattr(hal, "adc_read_mv"):
            raise OSError("hal.adc_read_mv unavailable")
        mv = int(hal.adc_read_mv(pin_num))
        return {"ok": True, "action": "adc", "pin": pin_num, "mv": mv}
    raise ValueError("Unsupported GPIO action: " + act)


def i2c_inspect(action, port=0, addr=0, reg=0, length=16, data=None, addrsize=8):
    """Inspect, dump, write, or recover an I2C bus/device through PylotOS's mutex-safe HAL."""
    act = str(action or "scan").strip().lower()
    p = int(port)
    if act == "scan":
        addrs = list(hal.i2c_scan(p)) if hasattr(hal, "i2c_scan") else []
        chips = []
        try:
            from pylotos.post import resolve_i2c_chip_name

            for a in addrs:
                chips.append({"addr": int(a), "hex": "0x{:02X}".format(int(a)), "name": resolve_i2c_chip_name(int(a))})
        except Exception:
            for a in addrs:
                chips.append({"addr": int(a), "hex": "0x{:02X}".format(int(a)), "name": ""})
        return {"ok": True, "action": "scan", "port": p, "addresses": addrs, "devices": chips}

    if act == "recover":
        ok = bool(hal.i2c_recover(p)) if hasattr(hal, "i2c_recover") else False
        return {"ok": ok, "action": "recover", "port": p}

    a = int(addr)
    if a < 0x03 or a > 0x77:
        raise ValueError("I2C address out of 7-bit range (0x03..0x77)")

    if act == "dump":
        start = max(0, int(reg))
        cnt = max(1, min(256, int(length)))
        out = bytearray()
        off = 0
        while off < cnt:
            chunk = min(16, cnt - off)
            part = hal.i2c_readfrom_mem(p, a, start + off, chunk, int(addrsize))
            out.extend(part)
            off += chunk
        return {
            "ok": True,
            "action": "dump",
            "port": p,
            "addr": a,
            "reg": start,
            "length": len(out),
            "bytes": [int(b) for b in out],
            "hex": "".join("{:02x}".format(b) for b in out),
        }

    if act == "write":
        r = max(0, int(reg))
        if isinstance(data, str):
            clean = data.replace(" ", "").replace("0x", "")
            if len(clean) % 2 != 0:
                raise ValueError("Hex data must have even length")
            raw = bytearray()
            for i in range(0, len(clean), 2):
                raw.append(int(clean[i : i + 2], 16))
        elif isinstance(data, (list, tuple)):
            raw = bytes(int(x) & 0xFF for x in data)
        elif isinstance(data, (bytes, bytearray)):
            raw = bytes(data)
        else:
            raise ValueError("data must be hex string or byte list")
        hal.i2c_writeto_mem(p, a, r, raw, int(addrsize))
        return {"ok": True, "action": "write", "port": p, "addr": a, "reg": r, "written": len(raw)}

    raise ValueError("Unsupported I2C action: " + act)


def _bracket_delta(line):
    delta = 0
    in_str = None
    esc = False
    for ch in line:
        if esc:
            esc = False
            continue
        if in_str is not None:
            if ch == "\\":
                esc = True
            elif ch == in_str:
                in_str = None
            continue
        if ch == "#":
            break
        if ch in ("'", '"'):
            in_str = ch
        elif ch in "([{":
            delta += 1
        elif ch in ")]}":
            delta -= 1
    return delta


def instrument_source(src, filename="<app>"):
    """Inject cooperative `await __icd_hit__` / `__icd_trace__` hooks without altering line numbers.

    Every instrumented statement stays on the SAME line index by prepending the hook on
    the same line using `;` or only when safe, keeping traceback line numbers accurate.
    Wait — in Python, `await __icd_hit__(...); <stmt>` keeps exact 1:1 line numbering for
    simple statements! For compound headers (`if`, `for`, `while`, `try`, `with`), we
    keep the line count 1:1 by not adding extra newlines or by mapping original lines.
    """
    lines = str(src or "").split("\n")
    out = []
    # Stack entries: (indent_spaces, func_name, is_async)
    scope_stack = []
    paren_depth = 0
    in_triple = None
    prev_continued = False

    for idx, raw in enumerate(lines):
        lineno = idx + 1
        stripped = raw.strip()

        # Track triple-quoted string blocks so we never touch inside multiline strings
        if in_triple is not None:
            out.append(raw)
            if in_triple in raw:
                in_triple = None
            continue

        if not stripped or stripped.startswith("#"):
            out.append(raw)
            continue

        indent = len(raw) - len(raw.lstrip(" "))
        # Pop scopes whose indentation is >= current line (unless inside parens)
        if paren_depth == 0 and not prev_continued:
            while scope_stack and indent <= scope_stack[-1][0]:
                scope_stack.pop()

        # Detect function/class declarations
        is_async_def = stripped.startswith("async def ")
        is_sync_def = stripped.startswith("def ")
        is_class = stripped.startswith("class ")

        if paren_depth == 0 and not prev_continued and (is_async_def or is_sync_def or is_class):
            if is_async_def:
                head = stripped[10:]
                fname = head.split("(", 1)[0].strip()
                scope_stack.append((indent, fname, True))
            elif is_sync_def:
                head = stripped[4:]
                fname = head.split("(", 1)[0].strip()
                scope_stack.append((indent, fname, False))
            else:
                head = stripped[6:]
                cname = head.split("(", 1)[0].split(":", 1)[0].strip()
                scope_stack.append((indent, cname, False))
            out.append(raw)
        else:
            can_hook = (
                paren_depth == 0
                and not prev_continued
                and len(scope_stack) > 0
                and not stripped.startswith("'''")
                and not stripped.startswith('"""')
            )
            if can_hook:
                for kw in _SAFE_BLOCK_SKIP:
                    if stripped.startswith(kw):
                        can_hook = False
                        break
            # Avoid hooking compound statements with ';' on the same line (SyntaxError)
            is_compound = (
                stripped.startswith("if ")
                or stripped.startswith("for ")
                or stripped.startswith("async for ")
                or stripped.startswith("while ")
                or stripped.startswith("try:")
                or stripped.startswith("with ")
                or stripped.startswith("async with ")
                or stripped.startswith("match ")
                or stripped.startswith("case ")
                or stripped.startswith("return")
                or stripped.startswith("raise")
                or stripped.startswith("yield")
                or stripped.startswith("import ")
                or stripped.startswith("from ")
                or stripped.startswith("global ")
                or stripped.startswith("nonlocal ")
            )
            if can_hook and not is_compound and not raw.rstrip().endswith("\\"):
                _s_ind, fname, is_async = scope_stack[-1]
                prefix = raw[:indent]
                if is_async:
                    hook = 'await __icd_hit__({}, "{}", locals()); '.format(lineno, fname)
                else:
                    hook = '__icd_trace__({}, "{}", locals()); '.format(lineno, fname)
                out.append(prefix + hook + stripped)
            else:
                out.append(raw)

        # Update multiline string / bracket continuation state
        if '"""' in raw and raw.count('"""') % 2 == 1:
            in_triple = '"""'
        elif "'''" in raw and raw.count("'''") % 2 == 1:
            in_triple = "'''"
        else:
            paren_depth = max(0, paren_depth + _bracket_delta(raw))
            prev_continued = raw.rstrip().endswith("\\")

    return "\n".join(out)


class IcdDebugEngine:
    """Cooperative on-device MicroPython ICD engine for LAN `:8266` and USB `pylot> icd`."""

    def __init__(self):
        self.active = False
        self.paused = False
        self.app_name = ""
        self.file_path = ""
        self.current_line = 0
        self.current_func = "<module>"
        self.current_depth = 0
        self.stop_reason = ""
        self._mode = "run"  # run | pause | step_over | step_in | step_out
        self._step_depth = 0
        self._resume_requested = False
        self._abort_requested = False
        self._breakpoints = {}  # norm_path_or_base -> {line: {"condition": str, "log_message": str, "hits": int}}
        self._locals = {}
        self._app_ns = None
        self._events = []
        self._seq = 0

    def _emit(self, kind, **payload):
        self._seq += 1
        ev = {"seq": self._seq, "ts_ms": _ticks_ms(), "type": kind}
        ev.update(payload)
        self._events.append(ev)
        if len(self._events) > _MAX_EVENTS:
            self._events = self._events[-_MAX_EVENTS:]
        return ev

    def begin_session(self, app_name, file_path, app_ns, stop_on_entry=False):
        """Attach debugger state to a newly launched MicroPython app."""
        self.active = True
        self.paused = False
        self.app_name = str(app_name or "")
        self.file_path = _norm_path(file_path)
        self.current_line = 0
        self.current_func = "<module>"
        self.current_depth = 0
        self.stop_reason = ""
        self._app_ns = app_ns
        self._locals = {}
        self._abort_requested = False
        self._resume_requested = False
        self._mode = "pause" if stop_on_entry else "run"
        self._emit("started", app=self.app_name, file=self.file_path, stop_on_entry=bool(stop_on_entry))

    def end_session(self, reason="exited"):
        """Detach debugger state cleanly when the debugged app exits or stops."""
        self._abort_requested = True
        self._resume_requested = True
        was_active = self.active
        self.active = False
        self.paused = False
        self._app_ns = None
        self._locals = {}
        if was_active:
            self._emit("terminated", app=self.app_name, reason=str(reason))

    def set_breakpoints(self, file_path, breakpoints):
        """Replace breakpoints for `file_path`; returns verified breakpoint descriptors."""
        key = _basename(file_path)
        table = {}
        verified = []
        for bp in breakpoints or ():
            if isinstance(bp, int):
                ln = int(bp)
                cond = ""
                log_msg = ""
            else:
                ln = int(bp.get("line", 0) or 0)
                cond = str(bp.get("condition", "") or "").strip()
                log_msg = str(bp.get("log_message", bp.get("logMessage", "")) or "").strip()
            if ln <= 0:
                continue
            table[ln] = {"condition": cond, "log_message": log_msg, "hits": 0}
            verified.append({"line": ln, "verified": True, "condition": cond, "log_message": log_msg})
        self._breakpoints[key] = table
        return verified

    def _lookup_bp(self, line):
        bname = _basename(self.file_path)
        table = self._breakpoints.get(bname)
        if table and line in table:
            return table[line]
        return None

    def _eval_condition(self, cond, frame_locals):
        if not cond:
            return True
        if _contains_secret_ref(cond):
            return False
        env = {}
        if isinstance(self._app_ns, dict):
            env.update(self._app_ns)
        if isinstance(frame_locals, dict):
            env.update(frame_locals)
        try:
            return bool(eval(cond, env, env))
        except Exception as exc:
            self._emit("output", category="stderr", text="[ICD condition error] {}: {}".format(cond, exc))
            return False

    def _format_logpoint(self, template, frame_locals):
        env = {}
        if isinstance(self._app_ns, dict):
            env.update(self._app_ns)
        if isinstance(frame_locals, dict):
            env.update(frame_locals)
        out = []
        i = 0
        n = len(template)
        while i < n:
            ch = template[i]
            if ch == "{":
                end = template.find("}", i + 1)
                if end > i:
                    expr = template[i + 1 : end].strip()
                    if _contains_secret_ref(expr):
                        out.append("<denied>")
                    else:
                        try:
                            out.append(str(eval(expr, env, env)))
                        except Exception as exc:
                            out.append("<err:{}>".format(exc))
                    i = end + 1
                    continue
            out.append(ch)
            i += 1
        return "".join(out)

    def trace(self, line, func_name, frame_locals):
        """Non-blocking hook invoked inside synchronous functions (logpoints & live locals)."""
        if not self.active:
            return
        self.current_line = int(line)
        self.current_func = str(func_name or "<sync>")
        self._locals = dict(frame_locals) if isinstance(frame_locals, dict) else {}
        bp = self._lookup_bp(self.current_line)
        if bp is not None and self._eval_condition(bp["condition"], self._locals):
            bp["hits"] += 1
            if bp["log_message"]:
                msg = self._format_logpoint(bp["log_message"], self._locals)
                self._emit("logpoint", file=self.file_path, line=self.current_line, func=self.current_func, text=msg)

    async def hit(self, line, func_name, frame_locals, depth=1):
        """Cooperative async checkpoint: pauses cleanly on breakpoints/steps without blocking OS."""
        if not self.active or self._abort_requested:
            return
        self.current_line = int(line)
        self.current_func = str(func_name or "<async>")
        self.current_depth = int(depth)
        self._locals = dict(frame_locals) if isinstance(frame_locals, dict) else {}

        reason = ""
        bp = self._lookup_bp(self.current_line)
        if bp is not None and self._eval_condition(bp["condition"], self._locals):
            bp["hits"] += 1
            if bp["log_message"]:
                msg = self._format_logpoint(bp["log_message"], self._locals)
                self._emit("logpoint", file=self.file_path, line=self.current_line, func=self.current_func, text=msg)
            else:
                reason = "breakpoint"

        if not reason:
            if self._mode == "pause":
                reason = "pause"
            elif self._mode == "step_in":
                reason = "step"
            elif self._mode == "step_over" and self.current_depth <= self._step_depth:
                reason = "step"
            elif self._mode == "step_out" and self.current_depth < self._step_depth:
                reason = "step"

        if not reason:
            return

        self.paused = True
        self.stop_reason = reason
        self._resume_requested = False
        self._emit(
            "stopped",
            reason=reason,
            file=self.file_path,
            line=self.current_line,
            func=self.current_func,
            depth=self.current_depth,
        )

        while self.active and not self._abort_requested and not self._resume_requested:
            await asleep_ms(20)

        self.paused = False
        self.stop_reason = ""

    def pause(self):
        """Request pause at the next cooperative async checkpoint."""
        self._mode = "pause"
        return {"ok": True, "mode": self._mode}

    def continue_run(self):
        """Resume execution until the next breakpoint."""
        self._mode = "run"
        self._resume_requested = True
        self._emit("continued", file=self.file_path, line=self.current_line)
        return {"ok": True, "mode": self._mode}

    def step_over(self):
        """Step to the next cooperative statement at the same or outer call depth."""
        self._mode = "step_over"
        self._step_depth = self.current_depth
        self._resume_requested = True
        return {"ok": True, "mode": self._mode}

    def step_in(self):
        """Step into the next cooperative statement at any depth."""
        self._mode = "step_in"
        self._step_depth = self.current_depth
        self._resume_requested = True
        return {"ok": True, "mode": self._mode}

    def step_out(self):
        """Step out to an enclosing cooperative frame."""
        self._mode = "step_out"
        self._step_depth = self.current_depth
        self._resume_requested = True
        return {"ok": True, "mode": self._mode}

    def get_stack_trace(self):
        """Return DAP-compatible stack frame list for the active debug session."""
        if not self.active:
            return []
        return [
            {
                "id": 1,
                "name": self.current_func or "<module>",
                "file": self.file_path,
                "line": self.current_line or 1,
                "column": 1,
            }
        ]

    def get_variables(self, scope="locals"):
        """Return JSON-safe variables for `locals`, `globals`, `ui_state`, or `hardware`."""
        sc = str(scope or "locals").strip().lower()
        if sc == "locals":
            out = {}
            for k, v in self._locals.items():
                if not str(k).startswith("__"):
                    out[str(k)] = _json_safe(v)
            return out
        if sc == "globals":
            out = {}
            if isinstance(self._app_ns, dict):
                for k, v in self._app_ns.items():
                    sk = str(k)
                    if sk.startswith("__") or callable(v):
                        continue
                    out[sk] = _json_safe(v)
            return out
        if sc == "ui_state":
            if isinstance(self._app_ns, dict):
                app_obj = self._app_ns.get("app") or self._app_ns.get("APP")
                if app_obj is not None and hasattr(app_obj, "state"):
                    st_obj = app_obj.state
                    data = getattr(st_obj, "_data", None)
                    if isinstance(data, dict):
                        return _json_safe(data)
                st_direct = self._app_ns.get("st") or self._app_ns.get("state")
                if st_direct is not None and hasattr(st_direct, "_data"):
                    return _json_safe(st_direct._data)
            return {}
        if sc == "hardware":
            return {
                "memory": _safe_call(hal, "mem_info", {}),
                "power": _safe_call(hal, "power_status", {}),
                "gpio": _safe_call(hal, "gpio_snapshot", {}),
            }
        return {}

    def evaluate(self, expression):
        """Evaluate a Python expression in the active app/frame context with secret-key guard."""
        expr = str(expression or "").strip()
        if not expr:
            return {"ok": True, "result": ""}
        if _contains_secret_ref(expr):
            raise PermissionError("Access to protected secrets is denied by pylotos.policy")
        env = {"hal": hal}
        if isinstance(self._app_ns, dict):
            env.update(self._app_ns)
        if isinstance(self._locals, dict):
            env.update(self._locals)
        try:
            val = eval(expr, env, env)
            return {"ok": True, "result": repr(val), "type": type(val).__name__, "value": _json_safe(val)}
        except SyntaxError:
            exec(expr, env, env)
            if isinstance(self._app_ns, dict):
                for k, v in env.items():
                    if k in self._app_ns:
                        self._app_ns[k] = v
            return {"ok": True, "result": "ok", "type": "NoneType", "value": None}

    def get_state(self, since=0):
        """Return debugger status, stack frames, and events with sequence > `since`."""
        s = int(since or 0)
        evs = [e for e in self._events if int(e["seq"]) > s]
        return {
            "active": self.active,
            "paused": self.paused,
            "app": self.app_name,
            "file": self.file_path,
            "line": self.current_line,
            "func": self.current_func,
            "stop_reason": self.stop_reason,
            "mode": self._mode,
            "seq": self._seq,
            "events": evs,
            "stack": self.get_stack_trace(),
        }

    def dispatch_command(self, body):
        """Execute a structured ICD command dict (used by `/api/icd/cmd` and `pylot> icd`)."""
        cmd = str(body.get("cmd", body.get("command", "")) or "").strip().lower()
        if cmd == "state":
            return self.get_state(since=body.get("since", 0))
        if cmd == "hw":
            return hw_snapshot()
        if cmd == "set_breakpoints":
            verified = self.set_breakpoints(body.get("file", ""), body.get("breakpoints", []))
            return {"ok": True, "breakpoints": verified}
        if cmd == "pause":
            return self.pause()
        if cmd == "continue":
            return self.continue_run()
        if cmd in ("next", "step_over"):
            return self.step_over()
        if cmd in ("step_in", "stepin"):
            return self.step_in()
        if cmd in ("step_out", "stepout"):
            return self.step_out()
        if cmd == "stack":
            return {"ok": True, "stack": self.get_stack_trace()}
        if cmd == "variables":
            scope = body.get("scope", "locals")
            return {"ok": True, "scope": scope, "variables": self.get_variables(scope)}
        if cmd == "evaluate":
            return self.evaluate(body.get("expression", ""))
        if cmd == "gpio":
            return gpio_control(
                body.get("action", "write"),
                body.get("pin", 0),
                mode=body.get("mode", "in"),
                pull=body.get("pull", "none"),
                level=body.get("level", 0),
            )
        if cmd == "i2c":
            return i2c_inspect(
                body.get("action", "scan"),
                port=body.get("port", 0),
                addr=body.get("addr", 0),
                reg=body.get("reg", 0),
                length=body.get("length", 16),
                data=body.get("data"),
                addrsize=body.get("addrsize", 8),
            )
        raise ValueError("Unknown ICD command: " + cmd)


icd = IcdDebugEngine()


def handle_tty_icd(args):
    """Handle `pylot> icd ...` commands over USB/SSH TTY."""
    if not args:
        return json.dumps(icd.get_state())
    sub = str(args[0]).strip().lower()
    if sub == "hw":
        return json.dumps(hw_snapshot())
    if sub == "state":
        since = int(args[1]) if len(args) > 1 else 0
        return json.dumps(icd.get_state(since=since))
    if sub == "json" and len(args) > 1:
        raw = " ".join(args[1:])
        payload = json.loads(raw)
        return json.dumps(icd.dispatch_command(payload))
    if sub == "cmd" and len(args) > 1:
        raw = " ".join(args[1:])
        payload = json.loads(raw)
        return json.dumps(icd.dispatch_command(payload))
    return json.dumps(icd.dispatch_command({"cmd": sub}))
