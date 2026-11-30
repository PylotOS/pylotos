/* PylotOS Bulk Fleet Provisioning, CSV/JSON Inventory, Drift Check & LAN Admin (`window.PylotBulk`)
 *
 * Powers the central `pylotos.org/flash/` Bulk Control Panel:
 * - Template + auto-incrementing Static IPv4 resolution (`{{index02}}`, `192.168.1.101 + i`)
 * - RFC 4180 CSV & JSON Fleet Inventory import/export with MAC-first matching
 * - Config Drift computation (`IN SYNC` vs `DRIFT: Wi-Fi, IP, TLS`)
 * - Concurrent LAN Bulk Pull, Bulk Push, and Bulk Actions over `:8266 /api/admin/*`
 */
(function (global) {
  "use strict";

  const DEFAULT_PORT = 8266;

  function isValidIpv4(ip) {
    if (typeof ip !== "string") return false;
    const parts = ip.trim().split(".");
    if (parts.length !== 4) return false;
    for (const p of parts) {
      if (!/^\d{1,3}$/.test(p)) return false;
      if (p.length > 1 && p[0] === "0") return false;
      const n = Number(p);
      if (n < 0 || n > 255) return false;
    }
    return true;
  }

  function ipv4ToInt(ip) {
    if (!isValidIpv4(ip)) throw new Error("Invalid IPv4 address: " + ip);
    const p = ip.trim().split(".").map(Number);
    return (((p[0] << 24) >>> 0) + (p[1] << 16) + (p[2] << 8) + p[3]) >>> 0;
  }

  function intToIpv4(num) {
    const u = num >>> 0;
    return [
      (u >>> 24) & 255,
      (u >>> 16) & 255,
      (u >>> 8) & 255,
      u & 255,
    ].join(".");
  }

  function incrementIpv4(baseIp, offset) {
    const start = ipv4ToInt(baseIp);
    const step = Math.max(0, parseInt(offset || 0, 10));
    const next = (start + step) >>> 0;
    const lastOctet = next & 255;
    if (lastOctet === 0 || lastOctet === 255) {
      throw new Error("Incremented IPv4 lands on network/broadcast address: " + intToIpv4(next));
    }
    return intToIpv4(next);
  }

  function normalizeMac(mac) {
    return String(mac || "")
      .toUpperCase()
      .replace(/[^0-9A-F]/g, "");
  }

  function expandTemplate(val, ctx) {
    if (typeof val !== "string" || !val.includes("{{")) return val;
    const idx = Number(ctx.index || 0);
    const idx1 = idx + 1;
    const macClean = normalizeMac(ctx.mac || "");
    const mac4 = macClean.length >= 4 ? macClean.slice(-4) : "0000";
    const map = {
      index: String(idx),
      index1: String(idx1),
      index02: String(idx1).padStart(2, "0"),
      index03: String(idx1).padStart(3, "0"),
      board_id: String(ctx.board_id || "esp32"),
      mac4: mac4.toLowerCase(),
    };
    return val.replace(/\{\{\s*([a-z0-9_]+)\s*\}\}/gi, (_m, k) => {
      const key = String(k).toLowerCase();
      return Object.prototype.hasOwnProperty.call(map, key) ? map[key] : "";
    });
  }

  function parseCsvLine(line) {
    const out = [];
    let cur = "";
    let inQ = false;
    for (let i = 0; i < line.length; i++) {
      const ch = line[i];
      if (inQ) {
        if (ch === '"' && line[i + 1] === '"') {
          cur += '"';
          i++;
        } else if (ch === '"') {
          inQ = false;
        } else {
          cur += ch;
        }
      } else if (ch === '"') {
        inQ = true;
      } else if (ch === ",") {
        out.push(cur.trim());
        cur = "";
      } else {
        cur += ch;
      }
    }
    out.push(cur.trim());
    return out;
  }

  function coerceScalar(key, val) {
    if (val === "" || val === undefined || val === null) return "";
    const boolKeys = new Set([
      "wifi_auto", "lan_ota", "ap_setup_enabled", "admin_enabled", "admin_https",
      "admin_redirect_https", "ui_pin_lock", "ssh_enabled", "web_ui", "web_https",
      "acme_enabled", "acme_staging", "sound", "git_sync_enabled",
    ]);
    const intKeys = new Set([
      "brightness", "sleep_sec", "admin_http_port", "admin_https_port",
      "web_http_port", "web_https_port", "ssh_port", "charge_ma",
    ]);
    if (boolKeys.has(key)) {
      return /^(1|true|yes|on)$/i.test(String(val));
    }
    if (intKeys.has(key)) {
      const n = parseInt(String(val), 10);
      return Number.isFinite(n) ? n : 0;
    }
    return String(val);
  }

  function parseFleetCsv(csvText) {
    const lines = String(csvText || "")
      .replace(/\r\n/g, "\n")
      .replace(/\r/g, "\n")
      .split("\n")
      .map((l) => l.trim())
      .filter((l) => l && !l.startsWith("#"));
    if (lines.length < 2) return [];
    const headers = parseCsvLine(lines[0]).map((h) => h.toLowerCase().trim());
    const rows = [];
    for (let i = 1; i < lines.length; i++) {
      const cols = parseCsvLine(lines[i]);
      const obj = {};
      for (let j = 0; j < headers.length; j++) {
        const hk = headers[j];
        if (!hk) continue;
        const v = j < cols.length ? cols[j] : "";
        if (v !== "") {
          obj[hk] = coerceScalar(hk, v);
        }
      }
      if (Object.keys(obj).length > 0) rows.push(obj);
    }
    return rows;
  }

  function parseFleetInventory(text) {
    const trimmed = String(text || "").trim();
    if (!trimmed) return [];
    if (trimmed.startsWith("[") || trimmed.startsWith("{")) {
      const parsed = JSON.parse(trimmed);
      if (Array.isArray(parsed)) return parsed;
      if (parsed && Array.isArray(parsed.devices)) return parsed.devices;
      return [];
    }
    return parseFleetCsv(trimmed);
  }

  function csvCell(v) {
    const s = v === undefined || v === null ? "" : String(v);
    return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  }

  function exportFleetCsv(devices) {
    const cols = [
      "mac", "hostname", "board_id", "ip_mode", "ip_addr", "ip_mask", "ip_gw",
      "ip_dns1", "ota_channel", "admin_enabled", "admin_http_port", "ssh_enabled", "acme_domain",
    ];
    const lines = [cols.join(",")];
    for (const d of devices || []) {
      const cfg = (d && d._admin_snap && d._admin_snap.config) || d || {};
      const row = {
        mac: (d && (d.mac || (d._admin_snap && d._admin_snap.mac))) || "",
        hostname: cfg.hostname || (d && d.hostname) || "",
        board_id: (d && d.board_id) || "",
        ip_mode: cfg.ip_mode || (d && d.ip_mode) || "dhcp",
        ip_addr: cfg.ip_addr || (d && (d.ip || d._host)) || "",
        ip_mask: cfg.ip_mask || "255.255.255.0",
        ip_gw: cfg.ip_gw || "",
        ip_dns1: cfg.ip_dns1 || "1.1.1.1",
        ota_channel: cfg.ota_channel || "stable",
        admin_enabled: cfg.admin_enabled !== undefined ? cfg.admin_enabled : true,
        admin_http_port: cfg.admin_http_port || 8080,
        ssh_enabled: cfg.ssh_enabled !== undefined ? cfg.ssh_enabled : true,
        acme_domain: cfg.acme_domain || "",
      };
      lines.push(cols.map((c) => csvCell(row[c])).join(","));
    }
    return lines.join("\n") + "\n";
  }

  function findInventoryRow(inventoryRows, index, deviceMeta) {
    const rows = Array.isArray(inventoryRows) ? inventoryRows : [];
    if (!rows.length) return null;
    const devMac = normalizeMac(deviceMeta && deviceMeta.mac);
    const devHost = String((deviceMeta && deviceMeta.hostname) || "").toLowerCase();
    if (devMac) {
      const byMac = rows.find((r) => normalizeMac(r.mac) === devMac);
      if (byMac) return byMac;
    }
    if (devHost) {
      const byHost = rows.find((r) => String(r.hostname || "").toLowerCase() === devHost);
      if (byHost) return byHost;
    }
    // Sequential fallback for unmapped rows (rows without a conflicting pinned MAC)
    const seqRow = rows[index];
    if (seqRow && (!seqRow.mac || !devMac || normalizeMac(seqRow.mac) === devMac)) {
      return seqRow;
    }
    return null;
  }

  function resolveBulkProfile(baseProfile, index, deviceMeta, inventoryRows) {
    const base = Object.assign({}, baseProfile || {});
    const meta = deviceMeta || {};
    const matched = findInventoryRow(inventoryRows, index, meta);
    const merged = Object.assign({}, base, matched || {});
    const ctx = {
      index: index || 0,
      board_id: meta.board_id || merged.board_id || "esp32",
      mac: meta.mac || merged.mac || "",
    };

    const out = {};
    for (const [k, v] of Object.entries(merged)) {
      if (k === "ip_start" || k === "mac" || k === "role" || k === "board_id") continue;
      if (v === undefined || v === null || v === "") continue;
      out[k] = typeof v === "string" ? expandTemplate(v, ctx) : v;
    }

    // Auto-increment static IPv4 from `ip_start` (or `base.ip_addr`) unless inventory row set an explicit IP
    const rowHasIp = matched && matched.ip_addr && isValidIpv4(String(matched.ip_addr));
    if (out.ip_mode === "static" && !rowHasIp) {
      const seedIp = base.ip_start || base.ip_addr || "";
      if (seedIp && isValidIpv4(seedIp)) {
        out.ip_addr = incrementIpv4(seedIp, index || 0);
      }
    }

    // Keep unified admin_pass <-> ota_key synchronized for NVS provisioning
    if (out.admin_pass && !out.ota_key) out.ota_key = out.admin_pass;
    else if (out.ota_key && !out.admin_pass) out.admin_pass = out.ota_key;

    return out;
  }

  function detectIpCollisions(profiles) {
    const seen = new Map();
    const collisions = [];
    (profiles || []).forEach((p, idx) => {
      if (p && p.ip_mode === "static" && p.ip_addr) {
        const ip = String(p.ip_addr).trim();
        if (seen.has(ip)) {
          collisions.push({ ip, firstIndex: seen.get(ip), duplicateIndex: idx });
        } else {
          seen.set(ip, idx);
        }
      }
    });
    return collisions;
  }

  const DRIFT_GROUPS = {
    wifi_ssid: "Wi-Fi",
    wifi2_ssid: "Wi-Fi",
    wifi_auto: "Wi-Fi",
    ip_mode: "IP",
    ip_addr: "IP",
    ip_mask: "IP",
    ip_gw: "IP",
    ip_dns1: "IP",
    ntp_server: "IP",
    ap_setup_enabled: "IP",
    admin_enabled: "Ports",
    admin_http_port: "Ports",
    admin_https: "Ports",
    admin_https_port: "Ports",
    web_ui: "Ports",
    ssh_enabled: "Ports",
    ssh_port: "Ports",
    acme_enabled: "TLS",
    acme_domain: "TLS",
    acme_challenge: "TLS",
    acme_dns_provider: "TLS",
    ota_channel: "OTA",
    boot_mode: "Boot",
    post_mode: "Boot",
    ui_pin_lock: "Auth",
  };

  function computeConfigDrift(deviceSnapshot, targetProfile) {
    const actual = (deviceSnapshot && deviceSnapshot.config) || {};
    const secrets = (deviceSnapshot && deviceSnapshot.secrets) || {};
    const diffs = [];
    const groupSet = new Set();

    for (const [k, exp] of Object.entries(targetProfile || {})) {
      if (exp === undefined || exp === null || exp === "") continue;
      if (k === "admin_pass" || k === "ota_key") {
        if (!secrets.has_admin_pass) {
          diffs.push({ key: k, group: "Auth", actual: "(unset)", expected: "(set)" });
          groupSet.add("Auth");
        }
        continue;
      }
      if (k === "wifi_pass" || k === "wifi2_pass" || k === "acme_dns_token" || k === "gh_token") {
        continue;
      }
      if (k === "hostname" && String(exp).includes("{{")) {
        continue;
      }
      const grp = DRIFT_GROUPS[k];
      if (!grp) continue;
      const act = actual[k];
      if (String(act) !== String(exp)) {
        diffs.push({ key: k, group: grp, actual: act, expected: exp });
        groupSet.add(grp);
      }
    }

    return {
      inSync: diffs.length === 0,
      groups: Array.from(groupSet),
      diffs,
    };
  }

  function adminPanelUrl(device) {
    const host = (device && (device._host || device.ip || device._query_host)) || "";
    if (!host) return "";
    if (device.admin_https) {
      return "https://" + host + ":" + (device.admin_https_port || 8443) + "/";
    }
    return "http://" + host + ":" + (device.admin_http_port || 8080) + "/";
  }

  /* --- LAN `:8266 /api/admin/*` Client --- */
  const adminTokens = new Map();

  function _devKey(device) {
    const host = (device && (device._host || device.ip || device._query_host)) || "";
    return host + ":" + ((device && device._port) || DEFAULT_PORT);
  }

  function _baseUrl(device) {
    const host = (device && (device._host || device.ip || device._query_host)) || "";
    return "http://" + host + ":" + ((device && device._port) || DEFAULT_PORT);
  }

  async function fetchAdminState(device) {
    const resp = await fetch(_baseUrl(device) + "/api/admin/state", {
      method: "GET",
      mode: "cors",
      cache: "no-store",
      targetAddressSpace: "local",
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || "Admin state HTTP " + resp.status);
    device._admin_snap = data;
    if (data.mac) device.mac = data.mac;
    return data;
  }

  async function acquireAdminSession(device, adminPass, onState) {
    if (typeof onState === "function") onState("auth", "Authenticating admin session...");
    const snap = await fetchAdminState(device);
    const body = { scope: "pylotos.org/flash Bulk Admin" };
    if (snap.auth_mode === "key") {
      if (!adminPass) throw new Error("Device requires Unified Admin Password / Fleet Key");
      const ota = global.PylotOTA;
      const digest = await ota.computeAuthDigest(snap.nonce || "", adminPass, "admin-session");
      body.nonce = snap.nonce || "";
      body.auth_digest = digest;
    } else if (typeof onState === "function") {
      onState("confirm", "Approve Admin Session on device screen/button...");
    }
    const resp = await fetch(_baseUrl(device) + "/api/admin/auth", {
      method: "POST",
      mode: "cors",
      headers: { "Content-Type": "application/json" },
      targetAddressSpace: "local",
      body: JSON.stringify(body),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.authorized || !data.token) {
      throw new Error(data.error || "Admin auth failed (HTTP " + resp.status + ")");
    }
    adminTokens.set(_devKey(device), data.token);
    return data.token;
  }

  async function _authedPost(device, path, payload, opts) {
    const options = opts || {};
    const key = _devKey(device);
    const doFetch = (tok) => {
      const headers = { "Content-Type": "application/json" };
      if (tok) headers["X-Pylot-Token"] = tok;
      return fetch(_baseUrl(device) + path, {
        method: "POST",
        mode: "cors",
        headers,
        targetAddressSpace: "local",
        body: JSON.stringify(payload || {}),
      });
    };
    let tok = adminTokens.get(key) || "";
    if (!tok) tok = await acquireAdminSession(device, options.adminPass || "", options.onState);
    let resp = await doFetch(tok);
    if (resp.status === 401) {
      adminTokens.delete(key);
      tok = await acquireAdminSession(device, options.adminPass || "", options.onState);
      resp = await doFetch(tok);
    }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || "HTTP " + resp.status);
    return data;
  }

  async function pushAdminConfig(device, patch, opts) {
    return _authedPost(device, "/api/admin/config", patch, opts);
  }

  async function runAdminAction(device, action, args, opts) {
    return _authedPost(device, "/api/admin/action", { action, args: args || {} }, opts);
  }

  async function bulkPullFleet(devices, baseProfile, inventoryRows, opts) {
    const ota = global.PylotOTA;
    return ota.runFleetBatch(
      devices,
      async (dev, idx) => {
        const snap = await fetchAdminState(dev);
        const expected = resolveBulkProfile(baseProfile, idx, dev, inventoryRows);
        const drift = computeConfigDrift(snap, expected);
        dev._drift = drift;
        return { snap, drift, expected };
      },
      opts
    );
  }

  async function bulkPushFleet(devices, baseProfile, inventoryRows, opts) {
    const ota = global.PylotOTA;
    const resolved = (devices || []).map((dev, idx) =>
      resolveBulkProfile(baseProfile, idx, dev, inventoryRows)
    );
    const collisions = detectIpCollisions(resolved);
    if (collisions.length > 0) {
      throw new Error(
        "Duplicate Static IPv4 detected in bulk batch: " + collisions.map((c) => c.ip).join(", ")
      );
    }
    return ota.runFleetBatch(
      devices,
      async (dev, idx) => {
        const res = await pushAdminConfig(dev, resolved[idx], opts);
        if (res.snapshot) {
          dev._admin_snap = res.snapshot;
          dev._drift = computeConfigDrift(res.snapshot, resolved[idx]);
        }
        return res;
      },
      opts
    );
  }

  async function bulkActionFleet(devices, action, args, opts) {
    const ota = global.PylotOTA;
    return ota.runFleetBatch(
      devices,
      async (dev) => {
        if (action === "locate") {
          return ota.identifyDevice(dev);
        }
        return runAdminAction(dev, action, args, opts);
      },
      opts
    );
  }

  const api = {
    isValidIpv4,
    ipv4ToInt,
    intToIpv4,
    incrementIpv4,
    normalizeMac,
    expandTemplate,
    parseFleetCsv,
    parseFleetInventory,
    exportFleetCsv,
    findInventoryRow,
    resolveBulkProfile,
    detectIpCollisions,
    computeConfigDrift,
    adminPanelUrl,
    fetchAdminState,
    acquireAdminSession,
    pushAdminConfig,
    runAdminAction,
    bulkPullFleet,
    bulkPushFleet,
    bulkActionFleet,
  };
  global.PylotBulk = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
