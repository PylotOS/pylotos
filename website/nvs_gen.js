/* PylotOS Client-Side ESP-IDF NVS v2 Partition Generator (`window.PylotNVS`)
 *
 * Generates a bit-exact 24 KiB (0x6000) ESP-IDF v5.x NVS v2 partition in browser
 * RAM (zero server roundtrip — Wi-Fi passwords never leave the user's browser!)
 * matching `tools/provision.py` and `esp_rom_crc32_le(0xFFFFFFFF, ...)`.
 */
(function (global) {
  "use strict";

  const NVS_PARTITION_OFFSET = 0x9000;
  const NVS_PARTITION_SIZE = 0x6000; // 24,576 bytes (6 x 4096-byte pages)
  const NVS_PAGE_SIZE = 4096;
  const NVS_VERSION_V2 = 0xfe;
  const NVS_PAGE_ACTIVE = 0xfffffffe;
  const ITEM_TYPE_U8 = 0x01;
  const ITEM_TYPE_SZ = 0x21;
  const CHUNK_ANY = 0xff;

  const CRC_TABLE = new Uint32Array(256);
  for (let i = 0; i < 256; i++) {
    let c = i;
    for (let k = 0; k < 8; k++) {
      c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    }
    CRC_TABLE[i] = c >>> 0;
  }

  /** Exact match for ESP32 ROM `esp_rom_crc32_le(initCrc, bytes, len)`. */
  function espCrc32(bytes, initCrc) {
    let crc = (~(initCrc === undefined ? 0xffffffff : initCrc)) >>> 0;
    for (let i = 0; i < bytes.length; i++) {
      crc = (CRC_TABLE[(crc ^ bytes[i]) & 0xff] ^ (crc >>> 8)) >>> 0;
    }
    return (~crc) >>> 0;
  }

  function packKey16(name) {
    const enc = new TextEncoder().encode(name);
    if (enc.length > 15) {
      throw new Error("NVS key exceeds 15 bytes: " + name);
    }
    const out = new Uint8Array(16);
    out.set(enc, 0);
    return out;
  }

  function packItemWithCrc(nsIndex, datatype, span, chunkIdx, key, data8) {
    const item = new Uint8Array(32);
    const dv = new DataView(item.buffer);
    item[0] = nsIndex & 0xff;
    item[1] = datatype & 0xff;
    item[2] = span & 0xff;
    item[3] = chunkIdx & 0xff;
    item.set(packKey16(key), 8);
    item.set(data8, 24);

    const crcInput = new Uint8Array(28);
    crcInput.set(item.subarray(0, 4), 0);
    crcInput.set(item.subarray(8, 32), 4);
    dv.setUint32(4, espCrc32(crcInput, 0xffffffff), true);
    return item;
  }

  function markEntriesWritten(page, startEntry, count) {
    for (let idx = startEntry; idx < startEntry + count; idx++) {
      const byteIdx = 32 + (idx >> 2);
      const bitShift = (idx & 3) * 2;
      page[byteIdx] &= ~(1 << bitShift);
    }
  }

  function buildConfigJson(fields) {
    const doc = { ver: 1 };
    const keys = [
      "hostname",
      "wifi_ssid",
      "wifi_pass",
      "wifi2_ssid",
      "wifi2_pass",
      "wifi_auto",
      "tz",
      "brightness",
      "sound",
      "sleep_sec",
      "boot_mode",
      "post_mode",
      "ota_repo",
      "ota_channel",
      "ota_branch",
      "app_branch",
      "lan_ota",
      "ota_key",
      "ip_mode",
      "ip_addr",
      "ip_mask",
      "ip_gw",
      "ip_dns1",
      "ip_dns2",
      "ntp_server",
      "ap_setup_enabled",
      "admin_enabled",
      "admin_http_port",
      "admin_https",
      "admin_https_port",
      "admin_redirect_https",
      "admin_pass",
      "ui_pin_lock",
      "ssh_enabled",
      "ssh_port",
      "ssh_user",
      "ssh_pubkey",
      "web_ui",
      "web_http_port",
      "web_https",
      "web_https_port",
      "acme_enabled",
      "acme_staging",
      "acme_domain",
      "acme_email",
      "acme_challenge",
      "acme_dns_provider",
      "acme_dns_token",
      "acme_dns_zone_id",
      "acme_dns_webhook",
      "charge_ma",
    ];
    for (const k of keys) {
      const v = fields[k];
      if (v !== undefined && v !== null && v !== "") {
        doc[k] = v;
      }
    }
    return JSON.stringify(doc);
  }

  function writeStringEntry(page, nsIndex, entryIdx, key, val) {
    const rawUtf8 = new TextEncoder().encode(String(val));
    const strBytes = new Uint8Array(rawUtf8.length + 1);
    strBytes.set(rawUtf8, 0);
    strBytes[rawUtf8.length] = 0;

    const dataSize = strBytes.length;
    const dataEntries = Math.ceil(dataSize / 32);
    const totalSpan = 1 + dataEntries;
    if (entryIdx + totalSpan > 126) {
      throw new Error("Configuration is too large for a single NVS page.");
    }

    const szMeta = new Uint8Array(8);
    const szDv = new DataView(szMeta.buffer);
    szDv.setUint16(0, dataSize, true);
    szDv.setUint16(2, 0xffff, true);
    szDv.setUint32(4, espCrc32(strBytes, 0xffffffff), true);
    page.set(packItemWithCrc(nsIndex, ITEM_TYPE_SZ, totalSpan, CHUNK_ANY, key, szMeta), 64 + entryIdx * 32);
    page.set(strBytes, 64 + (entryIdx + 1) * 32);
    return entryIdx + totalSpan;
  }

  function initNvsPage(page, seqNo, nsName, nsIndex) {
    const dv = new DataView(page.buffer, page.byteOffset, NVS_PAGE_SIZE);
    dv.setUint32(0, NVS_PAGE_ACTIVE, true);
    dv.setUint32(4, seqNo >>> 0, true);
    page[8] = NVS_VERSION_V2;
    dv.setUint32(28, espCrc32(page.subarray(4, 28), 0xffffffff), true);

    const nsData = new Uint8Array(8);
    nsData.fill(0xff);
    nsData[0] = nsIndex & 0xff;
    page.set(packItemWithCrc(0, ITEM_TYPE_U8, 1, CHUNK_ANY, nsName, nsData), 64);
    return 1;
  }

  function generateNvsPartition(configJson, namespace, key, otaMeta) {
    const ns = namespace || "pylotos";
    const k = key || "cfg";

    const part = new Uint8Array(NVS_PARTITION_SIZE);
    part.fill(0xff);
    const page0 = part.subarray(0, NVS_PAGE_SIZE);
    let idx0 = initNvsPage(page0, 0, ns, 1);
    idx0 = writeStringEntry(page0, 1, idx0, k, configJson);
    markEntriesWritten(page0, 0, idx0);

    if (otaMeta && typeof otaMeta === "object") {
      const ch = String(otaMeta.ota_channel || "").trim();
      const br = ch === "custom" ? String(otaMeta.ota_branch || "").trim() : "";
      const lkgUrl = String(otaMeta.lkg_url || "").trim();
      const lkgSha = String(otaMeta.lkg_sha || "").trim().toLowerCase();
      const validLkg = lkgUrl.startsWith("https://") && /^[0-9a-f]{64}$/.test(lkgSha);

      const pairs = [];
      if (ch) pairs.push(["ota_channel", ch]);
      if (br) pairs.push(["ota_branch", br]);
      if (validLkg) {
        pairs.push(["lkg_url", lkgUrl]);
        pairs.push(["lkg_sha", lkgSha]);
      }

      if (pairs.length > 0) {
        const page1 = part.subarray(NVS_PAGE_SIZE, NVS_PAGE_SIZE * 2);
        let idx1 = initNvsPage(page1, 1, "pylot_ota", 2);
        for (const [ok, ov] of pairs) {
          idx1 = writeStringEntry(page1, 2, idx1, ok, ov);
        }
        markEntriesWritten(page1, 0, idx1);
      }
    }
    return part;
  }

  function patchFullFirmwareImage(firmwareBytes, nvsBytes, flashOffsetInt) {
    const fileOffset = NVS_PARTITION_OFFSET - (flashOffsetInt || 0);
    if (fileOffset < 0 || fileOffset + NVS_PARTITION_SIZE > firmwareBytes.length) {
      throw new Error("Firmware image is smaller than NVS partition range.");
    }
    const copy = new Uint8Array(firmwareBytes.length);
    copy.set(firmwareBytes, 0);
    copy.set(nvsBytes, fileOffset);
    return copy;
  }

  global.PylotNVS = {
    NVS_PARTITION_OFFSET,
    NVS_PARTITION_SIZE,
    espCrc32,
    buildConfigJson,
    generateNvsPartition,
    patchFullFirmwareImage,
  };
})(typeof window !== "undefined" ? window : globalThis);
