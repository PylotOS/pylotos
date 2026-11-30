/* PylotOS LAN Fleet App & Per-Device Config Engine (`window.PylotApps`).
 *
 * Companion to `ota_lan.js` powering `pylotos.org/apps/`:
 * - 3-Layer Config Resolution: Shared Base Config + Device Template Variables
 *   (`{{hostname}}`, `{{ip}}`, `{{mac}}`, `{{board_id}}`, `{{index}}`, `{{index1}}`)
 *   + Per-Device Override Matrix (`deepMerge`).
 * - Portable `.pylot-app.json` multi-file + fleet-override bundle export/import.
 * - 30-min sliding `X-Pylot-Token` dev session cache over `:8266/api/apps/*`.
 */
(function (global) {
  "use strict";

  const DEFAULT_PORT = 8266;
  const sessionTokens = new Map();

  function getOtaLib() {
    if (global.PylotOTA) return global.PylotOTA;
    if (typeof require === "function") {
      try {
        return require("./ota_lan.js");
      } catch (_e) {}
    }
    return null;
  }

  function isPlainObject(val) {
    return val !== null && typeof val === "object" && !Array.isArray(val);
  }

  function deepMerge(base, patch) {
    const out = isPlainObject(base) ? Object.assign({}, base) : {};
    if (!isPlainObject(patch)) return out;
    for (const k of Object.keys(patch)) {
      const pv = patch[k];
      if (isPlainObject(pv) && isPlainObject(out[k])) {
        out[k] = deepMerge(out[k], pv);
      } else if (isPlainObject(pv)) {
        out[k] = deepMerge({}, pv);
      } else if (Array.isArray(pv)) {
        out[k] = pv.slice();
      } else {
        out[k] = pv;
      }
    }
    return out;
  }

  function validateAppName(name) {
    const clean = String(name || "").trim().replace(/\.py$/i, "");
    if (!/^[A-Za-z0-9_-]{1,48}$/.test(clean)) {
      return {
        ok: false,
        name: clean,
        error: "App name must be 1-48 chars using letters, numbers, '_' or '-'.",
      };
    }
    return { ok: true, name: clean, error: "" };
  }

  function deviceHostPort(device) {
    const host = (device && (device._host || device.ip || device._query_host)) || "";
    const port = (device && device._port) || DEFAULT_PORT;
    return { host, port, base: "http://" + host + ":" + port };
  }

  function deviceMatchKeys(device) {
    if (!device) return [];
    const keys = [];
    if (device.device_id) keys.push(String(device.device_id));
    if (device.hostname) keys.push(String(device.hostname));
    if (device.mac) keys.push(String(device.mac));
    if (device.ip) keys.push(String(device.ip));
    if (device._host) keys.push(String(device._host));
    return Array.from(new Set(keys.filter(Boolean)));
  }

  function lookupDeviceOverride(overridesMap, device) {
    if (!isPlainObject(overridesMap) || !device) return {};
    for (const key of deviceMatchKeys(device)) {
      if (isPlainObject(overridesMap[key])) {
        return overridesMap[key];
      }
    }
    return {};
  }

  function buildTemplateVars(device, index) {
    const d = device || {};
    const idx = Number.isFinite(Number(index)) ? Number(index) : 0;
    const host = d._host || d.ip || d._query_host || "";
    const hn = d.hostname || d.device_id || (d.board_id ? d.board_id.replace(/^m5stack_/, "pylot-") : "pylot");
    return {
      hostname: String(hn),
      ip: String(d.ip || host || ""),
      mac: String(d.mac || ""),
      board_id: String(d.board_id || ""),
      board_name: String(d.board_name || d.board_id || ""),
      chip: String(d.chip || ""),
      device_id: String(d.device_id || hn),
      index: String(idx),
      index1: String(idx + 1),
    };
  }

  function substituteString(str, vars) {
    return String(str).replace(/\{\{\s*([a-zA-Z0-9_]+)\s*\}\}/g, (full, key) => {
      return Object.prototype.hasOwnProperty.call(vars, key) ? vars[key] : full;
    });
  }

  function interpolateTemplates(value, vars) {
    if (typeof value === "string") {
      return substituteString(value, vars);
    }
    if (Array.isArray(value)) {
      return value.map((item) => interpolateTemplates(item, vars));
    }
    if (isPlainObject(value)) {
      const keys = Object.keys(value);
      if (keys.length === 1 && keys[0] === "$int") {
        const rendered = substituteString(value.$int, vars);
        const parsed = parseInt(rendered, 10);
        return Number.isNaN(parsed) ? 0 : parsed;
      }
      if (keys.length === 1 && keys[0] === "$bool") {
        const rendered = substituteString(value.$bool, vars).trim().toLowerCase();
        return rendered === "1" || rendered === "true" || rendered === "yes" || rendered === "on";
      }
      const out = {};
      for (const k of keys) {
        out[k] = interpolateTemplates(value[k], vars);
      }
      return out;
    }
    return value;
  }

  function resolveConfigForDevice(baseConfig, overridesMap, device, index) {
    const base = isPlainObject(baseConfig) ? baseConfig : {};
    const overrideObj = lookupDeviceOverride(overridesMap, device);
    const merged = deepMerge(base, overrideObj);
    const vars = buildTemplateVars(device, index || 0);
    return interpolateTemplates(merged, vars);
  }

  function normalizeFilesList(appName, files) {
    const clean = validateAppName(appName).name || "my_app";
    const list = Array.isArray(files) ? files : [];
    const nonEmpty = list
      .filter((f) => f && typeof f.path === "string" && typeof f.content === "string")
      .map((f) => ({ path: f.path.trim().replace(/^\/+/, ""), content: f.content }));
    if (nonEmpty.length === 0) {
      return [{ path: clean + ".py", content: "" }];
    }
    if (nonEmpty.length === 1 && !nonEmpty[0].path.includes("/")) {
      return [{ path: clean + ".py", content: nonEmpty[0].content }];
    }
    return nonEmpty;
  }

  function exportAppBundle(state) {
    const s = state || {};
    const check = validateAppName(s.app_name || s.appName || "my_app");
    const appName = check.ok ? check.name : "my_app";
    return {
      schema: 1,
      app_name: appName,
      files: normalizeFilesList(appName, s.files),
      base_config: isPlainObject(s.base_config) ? deepMerge({}, s.base_config) : {},
      device_overrides: isPlainObject(s.device_overrides) ? deepMerge({}, s.device_overrides) : {},
      deploy_mode: String(s.deploy_mode || "code_merge"),
      run_after_deploy: s.run_after_deploy !== false,
      autostart: Boolean(s.autostart),
      rollback_guard: s.rollback_guard !== false,
    };
  }

  function importAppBundle(raw) {
    const obj = typeof raw === "string" ? JSON.parse(raw) : raw;
    if (!isPlainObject(obj)) {
      throw new Error("Bundle must be a JSON object");
    }
    const appName = validateAppName(obj.app_name || "imported_app").name || "imported_app";
    return exportAppBundle({
      app_name: appName,
      files: obj.files,
      base_config: obj.base_config,
      device_overrides: obj.device_overrides,
      deploy_mode: obj.deploy_mode,
      run_after_deploy: obj.run_after_deploy,
      autostart: obj.autostart,
      rollback_guard: obj.rollback_guard,
    });
  }

  const STARTER_TEMPLATES = {
    fleet_telemetry_demo: {
      app_name: "fleet_demo",
      files: [
        {
          path: "fleet_demo.py",
          content: [
            '"""Fleet App & Per-Device Config Demo (/apps/fleet_demo.py)."""',
            "try:",
            "    import asyncio",
            "except ImportError:",
            "    import uasyncio as asyncio",
            "",
            "import hal",
            "from pylotos import app_config",
            "from pylotos.ui import theme",
            "",
            "cfg = app_config.load({",
            '    "node": "pylot-node",',
            '    "role": "sensor",',
            '    "slot_num": 1,',
            '    "interval_ms": 1500,',
            "})",
            "",
            'TELEMETRY = {"node": cfg["node"], "role": cfg["role"], "ticks": 0, "pings": 0}',
            "",
            "def on_ping(arg=None):",
            '    TELEMETRY["pings"] += 1',
            '    print("[ACTION] ping", TELEMETRY["pings"], "node=", cfg["node"], arg or "")',
            "    if hal.has_cap('audio'):",
            "        hal.beep(1046, 50, 40)",
            '    return {"node": cfg["node"], "pings": TELEMETRY["pings"]}',
            "",
            'ACTIONS = {"ping": on_ping}',
            "",
            "async def run(cv):",
            '    print("Fleet Demo started:", cfg)',
            "    sleep_ms = getattr(asyncio, 'sleep_ms', lambda ms: asyncio.sleep(ms / 1000.0))",
            "    poll = shell.poll_input if hasattr(shell, 'poll_input') else hal.input_poll",
            "    while not should_stop():",
            '        TELEMETRY["ticks"] += 1',
            "        if cv and cv.present:",
            "            def _draw(c):",
            "                c.fill(theme.BG_MIDNIGHT)",
            "                c.fill_rect(0, 0, c.width, 16, theme.BG_DARK)",
            '                c.text_center("FLEET: " + str(cfg.get("role", "node")).upper(), 4, theme.GOLD_HI)',
            '                c.text("Node: " + str(cfg.get("node", "")), 8, 28, theme.CYAN)',
            '                c.text("Tick #" + str(TELEMETRY["ticks"]) + "  #" + str(cfg.get("slot_num", 1)), 8, 46, theme.WHITE)',
            '                c.text("Press key or Stop", 8, c.height - 14, theme.MUTED)',
            "            cv.render(_draw)",
            "        print('[' + str(cfg.get('node')) + '] tick=' + str(TELEMETRY['ticks']) + ' role=' + str(cfg.get('role')))",
            "        for _ in range(max(1, int(cfg.get('interval_ms', 1500)) // 50)):",
            "            if should_stop():",
            "                break",
            "            evt = poll()",
            "            if evt and evt[0] in (1, 3):",
            "                return",
            "            await sleep_ms(50)",
          ].join("\n") + "\n",
        },
      ],
      base_config: {
        node: "{{hostname}}",
        ip: "{{ip}}",
        role: "worker",
        slot_num: { $int: "{{index1}}" },
        interval_ms: 1500,
      },
    },
    hello_pylot: {
      app_name: "hello_pylot",
      files: [
        {
          path: "hello_pylot.py",
          content: [
            '"""Cooperative PylotOS Hello App (/apps/hello_pylot.py)."""',
            "try:",
            "    import asyncio",
            "except ImportError:",
            "    import uasyncio as asyncio",
            "import hal",
            "from pylotos.ui import theme",
            "",
            "async def run(cv):",
            "    if hal.has_cap('audio'):",
            "        hal.beep(880, 45, 35)",
            "    if cv and cv.present:",
            "        def _draw(c):",
            "            c.fill(theme.BG_MIDNIGHT)",
            "            c.fill_rect(0, 0, c.width, 16, theme.BG_DARK)",
            '            c.text_center("HELLO PYLOTOS!", 4, theme.GOLD_HI)',
            '            c.text_center(hal.board_info()["board_name"], c.height // 2 - 8, theme.CYAN)',
            '            c.text_center("Press any key to exit", c.height - 14, theme.MUTED)',
            "        cv.render(_draw)",
            "        poll = shell.poll_input if hasattr(shell, 'poll_input') else hal.input_poll",
            "        sleep_ms = getattr(asyncio, 'sleep_ms', lambda ms: asyncio.sleep(ms / 1000.0))",
            "        for _ in range(200):",
            "            if should_stop():",
            "                break",
            "            evt = poll()",
            "            if evt and evt[0] in (1, 3):",
            "                break",
            "            await sleep_ms(50)",
            "    else:",
            '        print("Hello from", hal.board_info()["board_name"])',
          ].join("\n") + "\n",
        },
      ],
      base_config: {},
    },
    ui_dashboard_demo: {
      app_name: "ui_dashboard",
      files: [
        {
          path: "ui_dashboard.py",
          content: [
            '"""Adaptive PylotOS UI/UX & Web Dashboard Demo (/apps/ui_dashboard.py)."""',
            "import pylotos.ui as ui",
            "",
            'st = ui.State(temp=22.4, target=22.0, heat=True, mode="Auto", hist=[21.2, 21.6, 22.0, 22.4])',
            "",
            "def _boost():",
            "    st.target = 25.0",
            "    st.heat = True",
            '    app.toast("Boost -> 25C")',
            "",
            "app = ui.App(",
            '    "Smart Climate",',
            "    state=st,",
            "    shell=shell,",
            "    screens=[",
            '        ui.Screen("Overview", children=[',
            "            ui.Grid(cols=2, children=[",
            '                ui.Metric("Room", st.bind("temp"), unit="C", accent="cyan"),',
            '                ui.Gauge("Target", st.bind("target"), min=16, max=30, unit="C", accent="gold"),',
            "            ]),",
            '            ui.Sparkline("Trend", st.bind("hist"), unit="C"),',
            "        ]),",
            '        ui.Screen("Controls", children=[',
            '            ui.Card("Climate", children=[',
            '                ui.Switch("Heating", st.bind("heat")),',
            '                ui.Slider("Target", st.bind("target"), min=16, max=30, step=0.5, unit="C"),',
            '                ui.Select("Mode", st.bind("mode"), options=["Auto", "Eco", "Comfort"]),',
            '                ui.Button("Boost 25C", on_click=_boost, shortcut="b"),',
            "            ]),",
            "        ]),",
            "    ],",
            ")",
            "",
            "async def run(cv):",
            "    await app.run_async(cv, should_stop=should_stop)",
          ].join("\n") + "\n",
        },
      ],
      base_config: {},
    },
  };

  function sessionCacheKey(device) {
    const hp = deviceHostPort(device);
    return hp.host + ":" + hp.port;
  }

  function clearSession(device) {
    sessionTokens.delete(sessionCacheKey(device));
  }

  async function apiFetch(url, init) {
    try {
      return await fetch(url, Object.assign({ mode: "cors", cache: "no-store", targetAddressSpace: "local" }, init || {}));
    } catch (err) {
      if (
        err &&
        err.name === "TypeError" &&
        typeof global.location !== "undefined" &&
        global.location.protocol === "https:"
      ) {
        err.likelyMixedContent = true;
      }
      throw err;
    }
  }

  async function listApps(device) {
    const hp = deviceHostPort(device);
    const resp = await apiFetch(hp.base + "/api/apps/list", { method: "GET" });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || "Apps list HTTP " + resp.status);
    return data;
  }

  async function ensureSession(device, otaKey, onState, forceRefresh) {
    const key = sessionCacheKey(device);
    if (!forceRefresh && sessionTokens.has(key)) {
      return sessionTokens.get(key);
    }
    const ota = getOtaLib();
    const hp = deviceHostPort(device);
    if (typeof onState === "function") onState("auth", "Authenticating dev session...");
    const info = await listApps(device);
    const body = { scope: "pylotos.org/apps" };
    if (info.auth_mode === "key") {
      if (!otaKey) throw new Error("Device requires Fleet OTA Key");
      body.nonce = info.nonce || "";
      body.auth_digest = await ota.computeAuthDigest(info.nonce, otaKey, "apps-session");
    } else if (typeof onState === "function") {
      onState("confirm", "Approve 'LAN App Dev' on device once (30m session)...");
    }

    const resp = await apiFetch(hp.base + "/api/apps/auth", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.authorized || !data.token) {
      throw new Error(data.error || "Dev session auth failed (HTTP " + resp.status + ")");
    }
    sessionTokens.set(key, data.token);
    return data.token;
  }

  async function withSession(device, otaKey, onState, fn) {
    let tok = await ensureSession(device, otaKey, onState, false);
    try {
      return await fn(tok);
    } catch (err) {
      if (err && err.httpStatus === 401) {
        clearSession(device);
        tok = await ensureSession(device, otaKey, onState, true);
        return await fn(tok);
      }
      throw err;
    }
  }

  async function parseJsonOrThrow(resp) {
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const err = new Error(data.error || "HTTP " + resp.status);
      err.httpStatus = resp.status;
      throw err;
    }
    return data;
  }

  async function readAppFile(device, relPath, otaKey, onState) {
    const hp = deviceHostPort(device);
    return withSession(device, otaKey, onState, async (tok) => {
      const resp = await apiFetch(
        hp.base + "/api/apps/read?path=" + encodeURIComponent(relPath),
        { method: "GET", headers: { "X-Pylot-Token": tok } }
      );
      if (!resp.ok) {
        const errBody = await resp.json().catch(() => ({}));
        const err = new Error(errBody.error || "HTTP " + resp.status);
        err.httpStatus = resp.status;
        throw err;
      }
      const text = await resp.text();
      const sha256 = (resp.headers && resp.headers.get("X-Pylot-SHA256")) || "";
      return { path: relPath, text, sha256 };
    });
  }

  async function uploadAppFile(device, relPath, content, opts) {
    const o = opts || {};
    const hp = deviceHostPort(device);
    const ota = getOtaLib();
    const bytes =
      content instanceof Uint8Array
        ? content
        : new TextEncoder().encode(String(content === undefined ? "" : content));
    const sha = await ota.sha256Hex(bytes);

    return withSession(device, o.otaKey || "", o.onState, async (tok) => {
      const qs =
        "?path=" +
        encodeURIComponent(relPath) +
        (o.run ? "&run=1" : "") +
        (o.autostart ? "&autostart=1" : "") +
        (o.rollbackGuard ? "&rollback_guard=1" : "");
      const headers = {
        "Content-Type": "application/octet-stream",
        "X-Pylot-Token": tok,
        "X-Pylot-SHA256": sha,
      };
      if (o.meta && isPlainObject(o.meta)) {
        headers["X-Pylot-Meta"] = JSON.stringify(o.meta);
      }
      const resp = await apiFetch(hp.base + "/api/apps/upload" + qs, {
        method: "POST",
        headers,
        body: bytes,
      });
      return parseJsonOrThrow(resp);
    });
  }

  async function postJsonApp(device, endpoint, payload, otaKey, onState) {
    const hp = deviceHostPort(device);
    return withSession(device, otaKey || "", onState, async (tok) => {
      const resp = await apiFetch(hp.base + endpoint, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Pylot-Token": tok,
        },
        body: JSON.stringify(payload || {}),
      });
      return parseJsonOrThrow(resp);
    });
  }

  function updateAppConfig(device, appName, configObj, opts) {
    const o = opts || {};
    return postJsonApp(
      device,
      "/api/apps/config",
      {
        app: appName,
        mode: o.mode || "merge",
        config: configObj || {},
        restart: Boolean(o.restart),
      },
      o.otaKey || "",
      o.onState
    );
  }

  function runApp(device, appName, otaKey, opts) {
    const o = opts || {};
    return postJsonApp(
      device,
      "/api/apps/run",
      { app: appName, rollback_guard_ms: o.rollbackGuard ? 5000 : 0 },
      otaKey,
      o.onState
    );
  }

  function stopApp(device, otaKey, onState) {
    return postJsonApp(device, "/api/apps/stop", {}, otaKey, onState);
  }

  function rollbackApp(device, appName, otaKey, opts) {
    const o = opts || {};
    return postJsonApp(
      device,
      "/api/apps/rollback",
      { app: appName, restart: Boolean(o.restart) },
      otaKey,
      o.onState
    );
  }

  function setAutostart(device, appNameOrEmpty, otaKey, onState) {
    return postJsonApp(
      device,
      "/api/apps/autostart",
      { app: appNameOrEmpty || "" },
      otaKey,
      onState
    );
  }

  function deleteApp(device, appName, otaKey, includeConfig, onState) {
    return postJsonApp(
      device,
      "/api/apps/delete",
      { app: appName, include_config: Boolean(includeConfig) },
      otaKey,
      onState
    );
  }

  async function fetchLogs(device, sinceSeq, otaKey) {
    const hp = deviceHostPort(device);
    return withSession(device, otaKey || "", null, async (tok) => {
      const resp = await apiFetch(
        hp.base + "/api/apps/logs?since=" + encodeURIComponent(String(sinceSeq || 0)),
        { method: "GET", headers: { "X-Pylot-Token": tok } }
      );
      return parseJsonOrThrow(resp);
    });
  }

  async function fetchAppState(device, otaKey) {
    const hp = deviceHostPort(device);
    return withSession(device, otaKey || "", null, async (tok) => {
      const resp = await apiFetch(hp.base + "/api/apps/state", {
        method: "GET",
        headers: { "X-Pylot-Token": tok },
      });
      return parseJsonOrThrow(resp);
    });
  }

  function parseActionArgInput(raw) {
    const s = String(raw === undefined || raw === null ? "" : raw).trim();
    if (!s) return undefined;
    try {
      return JSON.parse(s);
    } catch (_e) {
      return s;
    }
  }

  function invokeAppAction(device, actionName, args, otaKey, onState) {
    const payload = { action: String(actionName || "").trim() };
    if (args !== undefined) {
      payload.args = args;
    }
    return postJsonApp(device, "/api/apps/action", payload, otaKey, onState);
  }

  async function getDeviceGitStatus(device) {
    const hp = deviceHostPort(device);
    const resp = await apiFetch(hp.base + "/api/apps/git/status", { method: "GET" });
    return parseJsonOrThrow(resp);
  }

  function configureDeviceGit(device, settings, otaKey, onState) {
    return postJsonApp(device, "/api/apps/git/config", settings || {}, otaKey, onState);
  }

  function triggerDeviceGitSync(device, force, otaKey, onState) {
    return postJsonApp(device, "/api/apps/git/sync", { force: Boolean(force) }, otaKey, onState);
  }

  async function pullConfigFromDevice(device, appName, otaKey) {
    const clean = validateAppName(appName).name;
    if (!clean) return {};
    const candidates = [clean + ".json", clean + "/config.json"];
    for (const rel of candidates) {
      try {
        const res = await readAppFile(device, rel, otaKey);
        const parsed = JSON.parse(res.text || "{}");
        return isPlainObject(parsed) ? parsed : {};
      } catch (err) {
        if (err && err.httpStatus === 404) continue;
        throw err;
      }
    }
    return {};
  }

  async function deployAppToDevice(device, opts) {
    const o = opts || {};
    const check = validateAppName(o.appName);
    if (!check.ok) throw new Error(check.error);
    const appName = check.name;
    const mode = o.deployMode || "code_merge";
    const files = normalizeFilesList(appName, o.files);
    const includeCode = mode !== "config_only";
    const includeConfig = mode !== "code_only";
    const cfgMode = mode === "code_replace" ? "replace" : "merge";
    const runAfter = Boolean(o.runAfterDeploy);
    const autostart = Boolean(o.autostart);
    const rollbackGuard = Boolean(o.rollbackGuard);
    const onState = o.onState;

    if (includeCode) {
      for (let i = 0; i < files.length; i++) {
        const f = files[i];
        const isLastAndNoCfg = !includeConfig && i === files.length - 1;
        if (typeof onState === "function") {
          onState("uploading", "Uploading " + f.path + " (" + (i + 1) + "/" + files.length + ")...");
        }
        await uploadAppFile(device, f.path, f.content, {
          otaKey: o.otaKey || "",
          run: isLastAndNoCfg && runAfter,
          autostart: isLastAndNoCfg && autostart,
          rollbackGuard,
          meta: i === 0 ? o.meta : undefined,
          onState,
        });
      }
    }

    if (includeConfig) {
      const resolvedCfg = resolveConfigForDevice(
        o.baseConfig || {},
        o.deviceOverrides || {},
        device,
        o.deviceIndex || 0
      );
      if (autostart) {
        await setAutostart(device, appName, o.otaKey || "", onState);
      }
      if (typeof onState === "function") {
        onState("config", "Applying " + cfgMode + " config...");
      }
      await updateAppConfig(device, appName, resolvedCfg, {
        mode: cfgMode,
        restart: includeCode ? false : runAfter,
        otaKey: o.otaKey || "",
        onState,
      });
      if (includeCode && runAfter) {
        if (typeof onState === "function") onState("running", "Starting " + appName + "...");
        await runApp(device, appName, o.otaKey || "", { rollbackGuard, onState });
      }
    }

    return { ok: true, app: appName, mode };
  }

  const api = {
    DEFAULT_PORT,
    STARTER_TEMPLATES,
    deepMerge,
    validateAppName,
    deviceMatchKeys,
    lookupDeviceOverride,
    buildTemplateVars,
    interpolateTemplates,
    resolveConfigForDevice,
    exportAppBundle,
    importAppBundle,
    clearSession,
    ensureSession,
    listApps,
    readAppFile,
    uploadAppFile,
    updateAppConfig,
    runApp,
    stopApp,
    rollbackApp,
    setAutostart,
    deleteApp,
    fetchLogs,
    fetchAppState,
    parseActionArgInput,
    invokeAppAction,
    getDeviceGitStatus,
    configureDeviceGit,
    triggerDeviceGitSync,
    pullConfigFromDevice,
    deployAppToDevice,
  };

  global.PylotApps = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
