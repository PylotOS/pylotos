/* PylotOS Client-Side LAN OTA Discovery & Fleet Updater (`window.PylotOTA`)
 *
 * Communicates directly from the browser to PylotOS devices over local HTTP
 * (`:8266`) with zero helper daemon required:
 * - Pure-JS SHA-256 fallback (so challenge-response auth and firmware integrity
 *   checks also work on plain HTTP LAN origins where `crypto.subtle` is absent).
 * - ESP-IDF `*-ota.bin` header verification (`0xE9` + `0xABCD5432`) preventing
 *   accidental `*-full.bin` flashing over OTA.
 * - Multi-stage LAN discovery (saved devices + `.local` mDNS + parallel `/24` scan).
 * - Single-device and concurrent bulk fleet update orchestration with reboot verify.
 */
(function (global) {
  "use strict";

  const DEFAULT_PORT = 8266;
  const APP_DESC_MAGIC = 0xabcd5432;
  const FW_META_MARKER = "@@PYLOT_FW_META_V1:";

  /* Compact pure-JS SHA-256 (FIPS 180-4) for non-HTTPS origins & Node cross-tests */
  const SHA256_K = new Uint32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
  ]);

  function toBytes(input) {
    if (input instanceof Uint8Array) return input;
    if (input instanceof ArrayBuffer) return new Uint8Array(input);
    if (ArrayBuffer.isView(input)) return new Uint8Array(input.buffer, input.byteOffset, input.byteLength);
    return new TextEncoder().encode(String(input || ""));
  }

  function sha256HexSync(input) {
    const data = toBytes(input);
    const bitLen = data.length * 8;
    const padLen = ((data.length + 9 + 63) >> 6) << 6;
    const buf = new Uint8Array(padLen);
    buf.set(data, 0);
    buf[data.length] = 0x80;
    const dv = new DataView(buf.buffer);
    dv.setUint32(padLen - 8, Math.floor(bitLen / 0x100000000), false);
    dv.setUint32(padLen - 4, bitLen >>> 0, false);

    let h0 = 0x6a09e667;
    let h1 = 0xbb67ae85;
    let h2 = 0x3c6ef372;
    let h3 = 0xa54ff53a;
    let h4 = 0x510e527f;
    let h5 = 0x9b05688c;
    let h6 = 0x1f83d9ab;
    let h7 = 0x5be0cd19;

    const w = new Uint32Array(64);
    for (let off = 0; off < padLen; off += 64) {
      for (let i = 0; i < 16; i++) {
        w[i] = dv.getUint32(off + i * 4, false);
      }
      for (let i = 16; i < 64; i++) {
        const s0 = ((w[i - 15] >>> 7) | (w[i - 15] << 25)) ^ ((w[i - 15] >>> 18) | (w[i - 15] << 14)) ^ (w[i - 15] >>> 3);
        const s1 = ((w[i - 2] >>> 17) | (w[i - 2] << 15)) ^ ((w[i - 2] >>> 19) | (w[i - 2] << 13)) ^ (w[i - 2] >>> 10);
        w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
      }

      let a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
      for (let i = 0; i < 64; i++) {
        const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
        const ch = (e & f) ^ (~e & g);
        const temp1 = (h + S1 + ch + SHA256_K[i] + w[i]) >>> 0;
        const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
        const maj = (a & b) ^ (a & c) ^ (b & c);
        const temp2 = (S0 + maj) >>> 0;
        h = g; g = f; f = e; e = (d + temp1) >>> 0;
        d = c; c = b; b = a; a = (temp1 + temp2) >>> 0;
      }
      h0 = (h0 + a) >>> 0;
      h1 = (h1 + b) >>> 0;
      h2 = (h2 + c) >>> 0;
      h3 = (h3 + d) >>> 0;
      h4 = (h4 + e) >>> 0;
      h5 = (h5 + f) >>> 0;
      h6 = (h6 + g) >>> 0;
      h7 = (h7 + h) >>> 0;
    }

    const out = [h0, h1, h2, h3, h4, h5, h6, h7];
    return out.map((x) => (x >>> 0).toString(16).padStart(8, "0")).join("");
  }

  async function sha256Hex(input) {
    const bytes = toBytes(input);
    if (global.crypto && global.crypto.subtle && typeof global.crypto.subtle.digest === "function") {
      try {
        const digest = await global.crypto.subtle.digest("SHA-256", bytes);
        const arr = new Uint8Array(digest);
        let hex = "";
        for (let i = 0; i < arr.length; i++) {
          hex += arr[i].toString(16).padStart(2, "0");
        }
        return hex;
      } catch (_e) {
        // Fallback below on insecure contexts or older engines
      }
    }
    return sha256HexSync(bytes);
  }

  async function computeAuthDigest(nonce, otaKey, subject) {
    return sha256Hex(String(nonce || "") + ":" + String(otaKey || "") + ":" + String(subject || ""));
  }

  function validateOtaAppImage(bytes) {
    const arr = toBytes(bytes);
    if (arr.length < 4096) {
      return { ok: false, error: "File is too small (< 4 KiB) to be a valid PylotOS OTA app binary." };
    }
    if (arr[0] !== 0xe9) {
      return { ok: false, error: "Invalid ESP32 image header (expected magic byte 0xE9 at offset 0)." };
    }
    const dv = new DataView(arr.buffer, arr.byteOffset, arr.byteLength);
    const appMagic = dv.getUint32(32, true) >>> 0;
    if (appMagic !== APP_DESC_MAGIC) {
      return {
        ok: false,
        error:
          "This looks like a full flash image (*-full.bin) or bootloader, not an *-ota.bin app image. Use *-ota.bin for wireless OTA.",
      };
    }
    return { ok: true, error: "" };
  }

  function parseFirmwareMetadata(bytes) {
    const arr = toBytes(bytes);
    const marker = new TextEncoder().encode(FW_META_MARKER);
    if (arr.length < marker.length + 2) return null;
    for (let i = 0; i <= arr.length - marker.length; i++) {
      let match = true;
      for (let j = 0; j < marker.length; j++) {
        if (arr[i + j] !== marker[j]) {
          match = false;
          break;
        }
      }
      if (!match) continue;
      const start = i + marker.length;
      let end = Math.min(arr.length, start + 2048);
      for (let k = start; k < end; k++) {
        if (arr[k] === 0x0a || arr[k] === 0x00) {
          end = k;
          break;
        }
      }
      try {
        const text = new TextDecoder("utf-8").decode(arr.subarray(start, end)).trim();
        const parsed = JSON.parse(text);
        if (parsed && typeof parsed === "object") {
          if (Array.isArray(parsed.modules)) {
            parsed.modules = parsed.modules.map((m) => String(m).trim()).filter(Boolean);
          }
          return parsed;
        }
      } catch (_e) {
        return null;
      }
    }
    return null;
  }

  function computeModuleDiff(currentModules, targetModules) {
    const curSet = new Set((currentModules || []).map((m) => String(m).trim()).filter(Boolean));
    const tgtSet = new Set((targetModules || []).map((m) => String(m).trim()).filter(Boolean));
    const missing = [];
    const added = [];
    for (const m of curSet) {
      if (!tgtSet.has(m)) missing.push(m);
    }
    for (const m of tgtSet) {
      if (!curSet.has(m)) added.push(m);
    }
    missing.sort();
    added.sort();
    return { missing, added };
  }

  function inferBoardFromFilename(filename, boardIds) {
    const lower = String(filename || "").toLowerCase();
    const sorted = Array.from(boardIds || []).sort((a, b) => b.length - a.length);
    for (const id of sorted) {
      if (lower.includes(id.toLowerCase())) return id;
    }
    return "";
  }

  function defaultMdnsHosts(catalog) {
    const hosts = new Set(["pylotos.local"]);
    for (const entry of catalog || []) {
      if (entry && entry.board_id) {
        hosts.add("pylot-" + entry.board_id.replace(/^m5stack_/, "").replace(/_/g, "-") + ".local");
      }
    }
    return Array.from(hosts);
  }

  function cleanHostInput(raw) {
    let s = String(raw || "").trim();
    s = s.replace(/^https?:\/\//i, "");
    s = s.split("/")[0];
    if (s.includes(":")) {
      const parts = s.split(":");
      if (parts[1] && /^\d+$/.test(parts[1])) {
        return { host: parts[0], port: parseInt(parts[1], 10) };
      }
    }
    return { host: s, port: DEFAULT_PORT };
  }

  function deviceBaseUrl(host, port) {
    return "http://" + host + ":" + (port || DEFAULT_PORT);
  }

  async function probeDevice(hostOrIp, port, timeoutMs, outerSignal) {
    const p = port || DEFAULT_PORT;
    const ms = timeoutMs || 1800;
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), ms);
    const onOuterAbort = () => ctrl.abort();
    if (outerSignal) {
      if (outerSignal.aborted) {
        clearTimeout(timer);
        throw new Error("Aborted");
      }
      outerSignal.addEventListener("abort", onOuterAbort, { once: true });
    }
    try {
      const resp = await fetch(deviceBaseUrl(hostOrIp, p) + "/api/ota/info", {
        method: "GET",
        mode: "cors",
        cache: "no-store",
        targetAddressSpace: "local",
        signal: ctrl.signal,
      });
      if (!resp.ok) {
        throw new Error("HTTP " + resp.status);
      }
      const data = await resp.json();
      if (!data || data.service !== "pylotos-ota") {
        throw new Error("Not a PylotOS OTA device");
      }
      data._host = data.ip || hostOrIp;
      data._query_host = hostOrIp;
      data._port = p;
      data._online = true;
      data._last_seen = Date.now();
      data._recovery_mode = Boolean(
        data.recovery_mode || (data.ota && data.ota.ota_state === "recovery_rescue")
      );
      return data;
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
    } finally {
      clearTimeout(timer);
      if (outerSignal) {
        outerSignal.removeEventListener("abort", onOuterAbort);
      }
    }
  }

  function normalizeSubnetPrefix(prefix) {
    let s = String(prefix || "").trim().replace(/\/\d+$/, "").replace(/\.$/, "");
    const octets = s.split(".");
    if (octets.length === 4 && octets.every((o) => /^\d+$/.test(o) && Number(o) >= 0 && Number(o) <= 255)) {
      return octets.slice(0, 3).join(".");
    }
    if (octets.length === 3 && octets.every((o) => /^\d+$/.test(o) && Number(o) >= 0 && Number(o) <= 255)) {
      return octets.join(".");
    }
    throw new Error("Enter a /24 subnet prefix like 192.168.1");
  }

  function isPrivateIpv4(ip) {
    const p = String(ip || "").split(".").map(Number);
    if (p.length !== 4 || p.some((n) => Number.isNaN(n) || n < 0 || n > 255)) return false;
    if (p[0] === 10) return true;
    if (p[0] === 192 && p[1] === 168) return true;
    if (p[0] === 172 && p[1] >= 16 && p[1] <= 31) return true;
    return false;
  }

  function extractPrivateSubnetFromSdp(text) {
    const matches = String(text || "").match(/\b(?:\d{1,3}\.){3}\d{1,3}\b/g);
    if (!matches) return "";
    for (const ip of matches) {
      if (isPrivateIpv4(ip)) {
        return ip.split(".").slice(0, 3).join(".");
      }
    }
    return "";
  }

  function detectLocalSubnetViaWebRtc(timeoutMs) {
    const RTCPC = global.RTCPeerConnection || global.webkitRTCPeerConnection;
    if (typeof RTCPC !== "function") return Promise.resolve("");
    return new Promise((resolve) => {
      let done = false;
      let pc = null;
      const finish = (val) => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        if (pc) {
          try { pc.close(); } catch (_e) {}
        }
        resolve(val || "");
      };
      const timer = setTimeout(() => finish(""), timeoutMs || 1200);
      try {
        pc = new RTCPC({ iceServers: [] });
        pc.createDataChannel("pylot");
        pc.onicecandidate = (ev) => {
          if (!ev || !ev.candidate) {
            finish("");
            return;
          }
          const sub = extractPrivateSubnetFromSdp(ev.candidate.candidate || "");
          if (sub) finish(sub);
        };
        pc.createOffer()
          .then((offer) => {
            const sub = extractPrivateSubnetFromSdp(offer && offer.sdp);
            if (sub) {
              finish(sub);
              return;
            }
            return pc.setLocalDescription(offer);
          })
          .catch(() => finish(""));
      } catch (_e) {
        finish("");
      }
    });
  }

  async function scanSubnet(prefix, opts) {
    const options = opts || {};
    const cleanPrefix = normalizeSubnetPrefix(prefix);
    const port = options.port || DEFAULT_PORT;
    const concurrency = Math.max(1, Math.min(48, options.concurrency || 16));
    const timeoutMs = options.timeoutMs || 1800;
    const signal = options.signal;
    const found = [];
    let nextOctet = 1;
    let scanned = 0;

    async function worker() {
      while (nextOctet <= 254) {
        if (signal && signal.aborted) return;
        const oct = nextOctet++;
        const ip = cleanPrefix + "." + oct;
        try {
          const dev = await probeDevice(ip, port, timeoutMs, signal);
          found.push(dev);
          if (typeof options.onDevice === "function") options.onDevice(dev);
        } catch (_e) {
          // Ignore unreachable hosts during subnet sweep
        } finally {
          scanned++;
          if (typeof options.onProgress === "function") options.onProgress(scanned, 254);
        }
      }
    }

    const workers = [];
    for (let i = 0; i < concurrency; i++) workers.push(worker());
    await Promise.all(workers);
    return found;
  }

  async function identifyDevice(device) {
    const host = device._host || device.ip || device._query_host;
    const port = device._port || DEFAULT_PORT;
    const resp = await fetch(deviceBaseUrl(host, port) + "/api/ota/identify", {
      method: "POST",
      mode: "cors",
      targetAddressSpace: "local",
    });
    if (!resp.ok) throw new Error("Identify HTTP " + resp.status);
    return resp.json();
  }

  async function fetchDisplayFrame(device, opts) {
    const options = opts || {};
    const host = device._host || device.ip || device._query_host;
    const port = device._port || DEFAULT_PORT;
    const ms = options.timeoutMs || 3500;
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), ms);
    const outerSignal = options.signal;
    const onOuterAbort = () => ctrl.abort();
    if (outerSignal) {
      if (outerSignal.aborted) {
        clearTimeout(timer);
        throw new Error("Aborted");
      }
      outerSignal.addEventListener("abort", onOuterAbort, { once: true });
    }
    try {
      let query = "";
      if (options.force) {
        query = "?force=1";
      } else if (options.since !== undefined && options.since !== null && options.since !== "") {
        query = "?since=" + encodeURIComponent(String(options.since));
      }
      const resp = await fetch(deviceBaseUrl(host, port) + "/api/display/frame" + query, {
        method: "GET",
        mode: "cors",
        cache: "no-store",
        targetAddressSpace: "local",
        signal: ctrl.signal,
      });
      const seqHdr = resp.headers ? resp.headers.get("X-Pylot-Frame") : null;
      const frameSeq = seqHdr && /^\d+$/.test(seqHdr) ? parseInt(seqHdr, 10) : null;
      if (resp.status === 204) {
        return { changed: false, frameSeq };
      }
      if (!resp.ok) {
        const errJson = await resp.json().catch(() => ({}));
        throw new Error(errJson.error || "Display HTTP " + resp.status);
      }
      const text = await resp.text();
      return { changed: true, frameSeq, text };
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
    } finally {
      clearTimeout(timer);
      if (outerSignal) {
        outerSignal.removeEventListener("abort", onOuterAbort);
      }
    }
  }

  async function sendDisplayKey(device, key) {
    const host = device._host || device.ip || device._query_host;
    const port = device._port || DEFAULT_PORT;
    const resp = await fetch(deviceBaseUrl(host, port) + "/api/display/key", {
      method: "POST",
      mode: "cors",
      headers: { "Content-Type": "application/json" },
      targetAddressSpace: "local",
      body: JSON.stringify({ key: String(key || "") }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || "Key HTTP " + resp.status);
    return data;
  }

  const ttySessionTokens = new Map();

  function ttySessionKey(device) {
    const host = (device && (device._host || device.ip || device._query_host)) || "";
    const port = (device && device._port) || DEFAULT_PORT;
    return host + ":" + port;
  }

  function clearTtySession(device) {
    if (!device) {
      ttySessionTokens.clear();
      return;
    }
    ttySessionTokens.delete(ttySessionKey(device));
  }

  async function acquireDevSession(device, otaKey, onState) {
    const host = device._host || device.ip || device._query_host;
    const port = device._port || DEFAULT_PORT;
    if (typeof onState === "function") onState("auth", "Requesting dev session challenge...");
    const fresh = await probeDevice(host, port, 3000);
    const body = { scope: "pylotos.org/flash TTY" };
    if (fresh.auth_mode === "key") {
      if (!otaKey) {
        throw new Error("Device requires Fleet OTA Key (enter it in Fleet Manager above)");
      }
      body.nonce = fresh.nonce || "";
      body.auth_digest = await computeAuthDigest(fresh.nonce, otaKey, "apps-session");
    } else if (typeof onState === "function") {
      onState("confirm", "Approve 30-min Dev Session on device screen/button...");
    }

    const resp = await fetch(deviceBaseUrl(host, port) + "/api/apps/auth", {
      method: "POST",
      mode: "cors",
      headers: { "Content-Type": "application/json" },
      targetAddressSpace: "local",
      body: JSON.stringify(body),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.authorized || !data.token) {
      throw new Error(data.error || "Auth failed (HTTP " + resp.status + ")");
    }
    ttySessionTokens.set(ttySessionKey(device), data.token);
    return data.token;
  }

  async function execTtyCommand(device, cmd, opts) {
    const options = opts || {};
    const host = device._host || device.ip || device._query_host;
    const port = device._port || DEFAULT_PORT;
    const key = ttySessionKey(device);
    const timeoutMs = options.timeoutMs || 15000;

    async function _post(token) {
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), timeoutMs);
      try {
        const headers = { "Content-Type": "application/json" };
        if (token) headers["X-Pylot-Token"] = token;
        return await fetch(deviceBaseUrl(host, port) + "/api/tty/exec", {
          method: "POST",
          mode: "cors",
          cache: "no-store",
          headers,
          targetAddressSpace: "local",
          signal: ctrl.signal,
          body: JSON.stringify({ cmd: String(cmd || "") }),
        });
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
      } finally {
        clearTimeout(timer);
      }
    }

    let resp = await _post(ttySessionTokens.get(key) || "");
    if (resp.status === 404) {
      throw new Error(
        "Device firmware does not support Wi-Fi TTY yet (/api/tty/exec 404). Update firmware via LAN OTA above."
      );
    }
    if (resp.status === 401) {
      clearTtySession(device);
      const token = await acquireDevSession(device, options.otaKey || "", options.onState);
      resp = await _post(token);
    }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.error || "TTY HTTP " + resp.status);
    }
    return data;
  }

  function pushBytesXhr(url, token, sha256, bytes, onProgress) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", url, true);
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      xhr.setRequestHeader("X-Pylot-Token", token);
      if (sha256) xhr.setRequestHeader("X-Pylot-SHA256", sha256);
      xhr.timeout = 180000;

      let lastTs = performance.now();
      let lastLoaded = 0;
      xhr.upload.onprogress = (ev) => {
        if (!ev.lengthComputable || typeof onProgress !== "function") return;
        const now = performance.now();
        const dt = Math.max(0.05, (now - lastTs) / 1000);
        const kbps = ((ev.loaded - lastLoaded) / 1024 / dt).toFixed(0);
        if (now - lastTs >= 180 || ev.loaded >= ev.total) {
          lastTs = now;
          lastLoaded = ev.loaded;
          const pct = Math.min(100, Math.round((ev.loaded * 100) / ev.total));
          onProgress(pct, ev.loaded, ev.total, Number(kbps));
        }
      };

      xhr.onload = () => {
        let body = {};
        try {
          body = JSON.parse(xhr.responseText || "{}");
        } catch (_e) {}
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(body);
        } else {
          reject(new Error(body.error || "HTTP " + xhr.status));
        }
      };
      xhr.onerror = () => reject(new Error("Network error during OTA upload"));
      xhr.ontimeout = () => reject(new Error("OTA upload timed out"));
      xhr.send(bytes);
    });
  }

  async function waitForReboot(host, port, onState, maxWaitMs) {
    const deadline = Date.now() + (maxWaitMs || 38000);
    await new Promise((r) => setTimeout(r, 2600));
    while (Date.now() < deadline) {
      if (typeof onState === "function") onState("rebooting", "Waiting for device reboot...");
      try {
        const info = await probeDevice(host, port, 1600);
        return info;
      } catch (_e) {
        await new Promise((r) => setTimeout(r, 2200));
      }
    }
    throw new Error("Device rebooted; did not come back online within 38s");
  }

  async function waitForRecoveryReady(host, port, onState, maxWaitMs) {
    const deadline = Date.now() + (maxWaitMs || 25000);
    await new Promise((r) => setTimeout(r, 2000));
    while (Date.now() < deadline) {
      if (typeof onState === "function") {
        onState("recovery", "Waiting for Recovery (ota_1) on :" + port + "...");
      }
      try {
        const resp = await fetch(deviceBaseUrl(host, port) + "/api/ota/status", {
          method: "GET",
          mode: "cors",
          cache: "no-store",
          targetAddressSpace: "local",
        });
        if (resp.ok) {
          const st = await resp.json().catch(() => ({}));
          if (st.stage === "recovery_ready" || st.stage === "recovery_rescue") {
            return st;
          }
        }
      } catch (_e) {
        // Device is rebooting into ota_1 Recovery
      }
      await new Promise((r) => setTimeout(r, 700));
    }
    throw new Error("Recovery (ota_1) did not become ready within 25s");
  }

  async function prepareSession(device, payload, otaKey, onState) {
    const host = device._host || device.ip || device._query_host;
    const port = device._port || DEFAULT_PORT;
    if (typeof onState === "function") onState("preparing", "Requesting fresh challenge...");
    const fresh = await probeDevice(host, port, 2500);

    const body = Object.assign({}, payload, { nonce: fresh.nonce });
    if (fresh.auth_mode === "key") {
      if (!otaKey) {
        throw new Error("Device requires Fleet OTA Key");
      }
      const subject = (payload.sha256 || "").toLowerCase() || payload.url || "";
      body.auth_digest = await computeAuthDigest(fresh.nonce, otaKey, subject);
    } else if (typeof onState === "function") {
      onState("confirm", "Approve on device screen/button...");
    }

    const resp = await fetch(deviceBaseUrl(host, port) + "/api/ota/prepare", {
      method: "POST",
      mode: "cors",
      headers: { "Content-Type": "application/json" },
      targetAddressSpace: "local",
      body: JSON.stringify(body),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.authorized) {
      const err = new Error(data.error || "Prepare failed (HTTP " + resp.status + ")");
      if (data.code) err.code = data.code;
      if (Array.isArray(data.missing_modules)) err.missingModules = data.missing_modules;
      if (Array.isArray(data.added_modules)) err.addedModules = data.added_modules;
      if (Array.isArray(data.affected_apps)) err.affectedApps = data.affected_apps;
      throw err;
    }
    return {
      host,
      port,
      pushPort: data.push_port || port,
      mode: data.mode || payload.mode || "push",
      token: data.token,
      fresh,
    };
  }

  async function uploadOtaToDevice(device, opts) {
    const bytes = toBytes(opts.bytes);
    const val = validateOtaAppImage(bytes);
    if (!val.ok) throw new Error(val.error);

    const sha = (opts.sha256 || (await sha256Hex(bytes))).toLowerCase();
    const meta = opts.meta || parseFirmwareMetadata(bytes);
    const prepPayload = {
      mode: "push",
      board_id: opts.boardId || (meta && meta.board_id) || device.board_id,
      size: bytes.length,
      sha256: sha,
      version: opts.version || (meta && meta.version) || "",
    };
    if (meta && Array.isArray(meta.modules)) {
      prepPayload.target_modules = meta.modules;
    } else if (Array.isArray(opts.targetModules)) {
      prepPayload.target_modules = opts.targetModules;
    }
    if (opts.forceModuleChange) {
      prepPayload.force_module_change = true;
    }
    const prep = await prepareSession(device, prepPayload, opts.otaKey || "", opts.onState);

    const targetPort = prep.mode === "asym_push" ? prep.pushPort : prep.port;
    const alreadyInRecovery = Boolean(prep.fresh && prep.fresh._recovery_mode);
    if (prep.mode === "asym_push" && !alreadyInRecovery) {
      await waitForRecoveryReady(prep.host, targetPort, opts.onState, 25000);
    }

    if (typeof opts.onState === "function") {
      opts.onState(
        "uploading",
        prep.mode === "asym_push" ? "Streaming to Recovery ota_0..." : "Streaming to OTA slot..."
      );
    }
    const pushRes = await pushBytesXhr(
      deviceBaseUrl(prep.host, targetPort) + "/api/ota/push",
      prep.token,
      sha,
      bytes,
      opts.onProgress
    );

    if (typeof opts.onState === "function") opts.onState("rebooting", "Rebooting into ota_0...");
    const updatedInfo = await waitForReboot(prep.host, prep.port, opts.onState, 45000);
    return { push: pushRes, device: updatedInfo };
  }

  async function triggerPullOtaOnDevice(device, opts) {
    const prep = await prepareSession(
      device,
      {
        mode: "pull",
        board_id: device.board_id,
        size: 0,
        sha256: opts.sha256 || "",
        url: opts.url || "",
        version: opts.version || "",
      },
      opts.otaKey || "",
      opts.onState
    );

    if (typeof opts.onState === "function") {
      opts.onState("pulling", "Device downloading from GitHub HTTPS...");
    }
    const resp = await fetch(deviceBaseUrl(prep.host, prep.port) + "/api/ota/pull", {
      method: "POST",
      mode: "cors",
      headers: {
        "Content-Type": "application/json",
        "X-Pylot-Token": prep.token,
      },
      targetAddressSpace: "local",
      body: JSON.stringify({
        url: opts.url || "",
        sha256: opts.sha256 || "",
        version: opts.version || "",
        force: opts.force !== false,
        force_module_change: Boolean(opts.forceModuleChange),
      }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || "Pull OTA failed (HTTP " + resp.status + ")");
    }
    if (!data.rebooting) {
      return { pull: data, device: prep.fresh };
    }
    const isAsym = data.mode === "asym_pull" || prep.mode === "asym_pull";
    if (typeof opts.onState === "function") {
      opts.onState(
        "rebooting",
        isAsym ? "Recovery downloading & flashing ota_0..." : "Rebooting into new slot..."
      );
    }
    const updatedInfo = await waitForReboot(
      prep.host,
      prep.port,
      opts.onState,
      isAsym ? 65000 : 38000
    );
    return { pull: data, device: updatedInfo };
  }

  async function runFleetBatch(devices, workerFn, opts) {
    const list = Array.from(devices || []);
    const concurrency = Math.max(1, Math.min(8, (opts && opts.concurrency) || 3));
    const results = new Array(list.length);
    let idx = 0;

    async function runner() {
      while (idx < list.length) {
        const myIdx = idx++;
        const dev = list[myIdx];
        try {
          const res = await workerFn(dev, myIdx);
          results[myIdx] = { device: dev, ok: true, result: res, error: null };
        } catch (err) {
          results[myIdx] = { device: dev, ok: false, result: null, error: err };
        }
      }
    }

    const pool = [];
    for (let i = 0; i < Math.min(concurrency, list.length); i++) pool.push(runner());
    await Promise.all(pool);
    return results;
  }

  const api = {
    DEFAULT_PORT,
    sha256HexSync,
    sha256Hex,
    computeAuthDigest,
    validateOtaAppImage,
    parseFirmwareMetadata,
    computeModuleDiff,
    inferBoardFromFilename,
    defaultMdnsHosts,
    cleanHostInput,
    normalizeSubnetPrefix,
    extractPrivateSubnetFromSdp,
    detectLocalSubnetViaWebRtc,
    probeDevice,
    scanSubnet,
    identifyDevice,
    fetchDisplayFrame,
    sendDisplayKey,
    execTtyCommand,
    clearTtySession,
    waitForReboot,
    waitForRecoveryReady,
    uploadOtaToDevice,
    triggerPullOtaOnDevice,
    runFleetBatch,
  };
  global.PylotOTA = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
