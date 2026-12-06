/* PylotOS Interactive Web Flasher Custom Firmware Wizard (`window.PylotModuleBuilder`)
 *
 * Consumes `flash/modules_catalog.json` (exported from `tools/modules_registry.py`)
 * to guide users step-by-step through:
 *   1. Choosing a board + preset profile & build options
 *   2. Toggling individual C/Python modules with live explanations & `ota_0` headroom
 *   3. Building via GitHub Actions Cloud Builder (click-by-click form values or `gh` CLI)
 *      or local `tools/build.py` CLI / interactive `--configure` TUI / JSON config
 *   4. Flashing the resulting `*-ota.bin` (LAN OTA) or `*-full.bin` (USB)
 */
(function (global) {
  "use strict";

  const OTA0_MIB_BY_FLASH = {
    4: 2.125,
    8: 3.125,
    16: 3.875,
  };

  function escHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function isModuleCompatible(mod, board) {
    if (!mod || !board) return { ok: true, reason: "" };
    const chip = String(board.chip || "").toLowerCase();
    const flash = Number(board.flash_mib || 4);
    const psram = Number(board.psram_mib || 0);
    if (Array.isArray(mod.allowed_chips) && mod.allowed_chips.length > 0 && !mod.allowed_chips.includes(chip)) {
      return { ok: false, reason: "Requires " + mod.allowed_chips.join("/").toUpperCase() };
    }
    if (mod.min_flash_mb > 0 && flash < mod.min_flash_mb) {
      return { ok: false, reason: "Requires >= " + mod.min_flash_mb + " MiB Flash" };
    }
    if (mod.min_psram_mb > 0 && psram < mod.min_psram_mb) {
      return { ok: false, reason: "Requires >= " + mod.min_psram_mb + " MiB PSRAM" };
    }
    return { ok: true, reason: "" };
  }

  function defaultModulesForBoard(catalogData, board) {
    const chip = String((board && board.chip) || "").toLowerCase();
    const isXtensa = chip !== "esp32c3" && chip !== "esp32c6";
    const out = new Set();
    for (const m of (catalogData && catalogData.modules) || []) {
      if (m.default_policy === "all" || (m.default_policy === "xtensa" && isXtensa)) {
        out.add(m.id);
      }
    }
    return out;
  }

  function profileModulesForBoard(catalogData, profileId, board) {
    if (profileId === "default") return defaultModulesForBoard(catalogData, board);
    if (profileId === "full") {
      const out = new Set();
      for (const m of (catalogData && catalogData.modules) || []) {
        if (isModuleCompatible(m, board).ok) out.add(m.id);
      }
      return out;
    }
    const prof = ((catalogData && catalogData.profiles) || []).find((p) => p.id === profileId);
    const out = new Set();
    for (const id of (prof && prof.modules) || []) {
      const mod = ((catalogData && catalogData.modules) || []).find((m) => m.id === id);
      if (mod && isModuleCompatible(mod, board).ok) out.add(id);
    }
    return out;
  }

  function estimateOtaBytes(catalogData, board, selectedSet) {
    const chip = String((board && board.chip) || "esp32s3").toLowerCase();
    const baseMap = (catalogData && catalogData.base_core_kb_by_chip) || {};
    let kb = Number(baseMap[chip] || 1160);
    for (const m of (catalogData && catalogData.modules) || []) {
      if (selectedSet.has(m.id)) kb += Number(m.est_flash_kb || 0);
    }
    return kb * 1024;
  }

  function deltaFromProfile(catalogData, profileId, board, selectedSet) {
    const base = profileModulesForBoard(catalogData, profileId, board);
    const adds = [];
    const dels = [];
    for (const id of selectedSet) {
      if (!base.has(id)) adds.push("+" + id);
    }
    for (const id of base) {
      if (!selectedSet.has(id)) dels.push("-" + id);
    }
    adds.sort();
    dels.sort();
    return adds.concat(dels);
  }

  function buildCliCommand(catalogData, board, profileId, selectedSet, opts) {
    const o = opts || {};
    const parts = ["python3", "tools/build.py", "--board", board.board_id];
    const delta = deltaFromProfile(catalogData, profileId, board, selectedSet);
    if (profileId !== "default" || delta.length > 0) {
      parts.push("--profile", profileId);
    }
    if (delta.length > 0) {
      parts.push("--modules", delta.join(","));
    }
    if (o.securityProfile && o.securityProfile !== "none") {
      parts.push("--security-profile", o.securityProfile);
    }
    if (o.usbMode && o.usbMode !== "jtag") {
      parts.push("--usb-mode", o.usbMode);
    }
    return parts.join(" ");
  }

  function buildGhWorkflowCommand(catalogData, board, profileId, selectedSet, opts) {
    const o = opts || {};
    const delta = deltaFromProfile(catalogData, profileId, board, selectedSet);
    const parts = [
      "gh",
      "workflow",
      "run",
      "custom-firmware.yml",
      "-f",
      "board=" + board.board_id,
      "-f",
      "profile=" + profileId,
    ];
    if (delta.length > 0) {
      parts.push("-f", "modules=" + delta.join(","));
    }
    if (o.securityProfile && o.securityProfile !== "none") {
      parts.push("-f", "security_profile=" + o.securityProfile);
    }
    if (o.usbMode && o.usbMode !== "jtag") {
      parts.push("-f", "usb_mode=" + o.usbMode);
    }
    return parts.join(" ");
  }

  async function copyText(text, btn, doneLabel) {
    const orig = btn ? btn.textContent : "";
    try {
      if (global.navigator && global.navigator.clipboard) {
        await global.navigator.clipboard.writeText(String(text || ""));
      }
      if (btn) {
        btn.textContent = doneLabel || "Copied!";
        setTimeout(() => {
          btn.textContent = orig;
        }, 1400);
      }
    } catch (_e) {
      /* ignore clipboard denial */
    }
  }

  function createController(catalogData, initialBoard) {
    let board = initialBoard;
    let profileId = "default";
    let securityProfile = "none";
    let usbMode = "jtag";
    let searchTerm = "";
    let activeStep = 1;
    let activeBuildTab = "cloud";
    let inspectedModId = "camera";
    let selected = profileModulesForBoard(catalogData, profileId, board);
    const byId = Object.fromEntries(((catalogData && catalogData.modules) || []).map((m) => [m.id, m]));

    function applyDeps() {
      let changed = true;
      while (changed) {
        changed = false;
        for (const id of Array.from(selected)) {
          const m = byId[id];
          if (!m) continue;
          for (const dep of m.depends_on || []) {
            if (!selected.has(dep) && isModuleCompatible(byId[dep], board).ok) {
              selected.add(dep);
              changed = true;
            }
          }
          if (Array.isArray(m.requires_any) && m.requires_any.length > 0) {
            if (!m.requires_any.some((r) => selected.has(r))) {
              selected.delete(id);
              changed = true;
            }
          }
        }
      }
    }

    function setStep(stepNum) {
      activeStep = Math.max(1, Math.min(4, Number(stepNum) || 1));
      const doc = global.document;
      if (!doc) return;
      doc.querySelectorAll(".mod-wiz-step").forEach((btn) => {
        btn.classList.toggle("active", Number(btn.getAttribute("data-wiz-step")) === activeStep);
      });
      doc.querySelectorAll(".mod-wiz-pane").forEach((pane) => {
        pane.style.display = Number(pane.getAttribute("data-wiz-pane")) === activeStep ? "block" : "none";
      });
    }

    function setBuildTab(tab) {
      activeBuildTab = tab === "local" ? "local" : "cloud";
      const doc = global.document;
      if (!doc) return;
      doc.querySelectorAll(".mod-build-tab").forEach((btn) => {
        btn.classList.toggle("active", btn.getAttribute("data-build-tab") === activeBuildTab);
      });
      doc.querySelectorAll(".mod-build-pane").forEach((pane) => {
        pane.style.display = pane.getAttribute("data-build-pane") === activeBuildTab ? "block" : "none";
      });
    }

    function renderInspector(modId) {
      const doc = global.document;
      const box = doc && doc.getElementById("mod-inspector");
      if (!box) return;
      const m = byId[modId];
      if (!m) return;
      inspectedModId = modId;
      const cmp = isModuleCompatible(m, board);
      const reqParts = [];
      if (Array.isArray(m.allowed_chips) && m.allowed_chips.length) {
        reqParts.push("SoC: " + m.allowed_chips.join("/").toUpperCase());
      }
      if (m.min_flash_mb > 0) reqParts.push("Flash >= " + m.min_flash_mb + " MiB");
      if (m.min_psram_mb > 0) reqParts.push("PSRAM >= " + m.min_psram_mb + " MiB");
      if (m.recommended_psram_mb > 0) reqParts.push("Recommended PSRAM >= " + m.recommended_psram_mb + " MiB");
      if (Array.isArray(m.depends_on) && m.depends_on.length) {
        reqParts.push("Requires: " + m.depends_on.join(", "));
      }
      if (Array.isArray(m.requires_any) && m.requires_any.length) {
        reqParts.push("Needs one of: " + m.requires_any.join(" / "));
      }
      const statusBadge = !cmp.ok
        ? '<span class="mod-insp-tag warn">' + escHtml(cmp.reason) + "</span>"
        : selected.has(m.id)
          ? '<span class="mod-insp-tag on">ENABLED (~' + m.est_flash_kb + " KiB)</span>"
          : '<span class="mod-insp-tag off">DISABLED (~' + m.est_flash_kb + " KiB)</span>";
      box.innerHTML =
        '<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:4px;">' +
        "<strong><code>" +
        escHtml(m.id) +
        "</code> &mdash; " +
        escHtml(m.title) +
        "</strong>" +
        statusBadge +
        "</div>" +
        "<div>" +
        escHtml(m.description) +
        "</div>" +
        (reqParts.length
          ? '<div style="margin-top:4px;font-size:0.73rem;color:var(--pylot-muted);">' + escHtml(reqParts.join(" · ")) + "</div>"
          : "");
    }

    function renderPresetCards() {
      const doc = global.document;
      const host = doc && doc.getElementById("mod-preset-cards");
      if (!host || !board) return;
      const cards = [];
      for (const p of (catalogData && catalogData.profiles) || []) {
        const mods = profileModulesForBoard(catalogData, p.id, board);
        const estMb = (estimateOtaBytes(catalogData, board, mods) / 1048576).toFixed(2);
        const isActive = p.id === profileId;
        cards.push(
          '<button type="button" class="mod-preset-card' +
            (isActive ? " active" : "") +
            '" data-preset-id="' +
            escHtml(p.id) +
            '">' +
            '<div class="mod-preset-head"><strong>' +
            escHtml(p.id) +
            "</strong><span>" +
            mods.size +
            " mods · ~" +
            estMb +
            " MiB</span></div>" +
            '<div class="mod-preset-desc">' +
            escHtml(p.description) +
            "</div></button>"
        );
      }
      host.innerHTML = cards.join("");
      host.querySelectorAll(".mod-preset-card").forEach((btn) => {
        btn.addEventListener("click", () => {
          profileId = btn.getAttribute("data-preset-id") || "default";
          const sel = doc.getElementById("mod-preset-select");
          if (sel) sel.value = profileId;
          selected = profileModulesForBoard(catalogData, profileId, board);
          applyDeps();
          render();
        });
      });
    }

    function renderGhFields(delta) {
      const doc = global.document;
      const host = doc && doc.getElementById("mod-gh-fields");
      if (!host || !board) return;
      const rows = [
        { k: "board", v: board.board_id, note: "Target hardware folder ID" },
        { k: "profile", v: profileId, note: "Starting preset profile" },
        {
          k: "modules",
          v: delta.length ? delta.join(",") : "(leave empty)",
          raw: delta.join(","),
          note: delta.length ? "Added/removed modules vs preset" : "No changes from preset",
        },
        { k: "security_profile", v: securityProfile, note: "Flash/boot hardening profile" },
        { k: "usb_mode", v: usbMode, note: "ESP32-S3 USB OTG mode" },
      ];
      host.innerHTML = rows
        .map((r, idx) => {
          const valToCopy = r.raw !== undefined ? r.raw : r.v;
          return (
            '<div class="mod-form-row">' +
            '<span class="mod-form-key"><code>' +
            escHtml(r.k) +
            "</code></span>" +
            '<code class="mod-form-val">' +
            escHtml(r.v) +
            "</code>" +
            '<span class="mod-form-note">' +
            escHtml(r.note) +
            "</span>" +
            '<button type="button" class="btn btn-secondary btn-sm mod-field-copy" data-copy-idx="' +
            idx +
            '"' +
            (valToCopy ? "" : " disabled") +
            ">Copy</button>" +
            "</div>"
          );
        })
        .join("");
      host.querySelectorAll(".mod-field-copy").forEach((btn) => {
        const idx = Number(btn.getAttribute("data-copy-idx"));
        const r = rows[idx];
        const valToCopy = r && (r.raw !== undefined ? r.raw : r.v);
        btn.addEventListener("click", () => copyText(valToCopy, btn, "Copied!"));
      });
    }

    function render() {
      const doc = global.document;
      const grid = doc && doc.getElementById("mod-builder-grid");
      const meterFill = doc && doc.getElementById("mod-budget-fill");
      const meterLbl = doc && doc.getElementById("mod-budget-lbl");
      const boardLbl = doc && doc.getElementById("mod-board-lbl");
      const warnBox = doc && doc.getElementById("mod-builder-warn");
      const cliPre = doc && doc.getElementById("mod-cli-preview");
      const ghPre = doc && doc.getElementById("mod-gh-preview");
      const tuiPre = doc && doc.getElementById("mod-tui-preview");
      const cfgPre = doc && doc.getElementById("mod-cfg-preview");
      const espPre = doc && doc.getElementById("mod-esptool-preview");
      const badge = doc && doc.getElementById("mod-builder-badge");
      if (!grid || !board) return;

      const flashMib = Number(board.flash_mib || 4);
      const slotMib = OTA0_MIB_BY_FLASH[flashMib] || 2.125;
      const limitBytes = Math.round(slotMib * 1024 * 1024 - 32768);
      const estBytes = estimateOtaBytes(catalogData, board, selected);
      const pct = Math.min(100, Math.round((estBytes / Math.max(1, limitBytes)) * 100));
      const opts = { securityProfile, usbMode };
      const delta = deltaFromProfile(catalogData, profileId, board, selected);

      if (boardLbl) {
        boardLbl.textContent =
          board.board_id + " (" + String(board.chip || "").toUpperCase() + ", " + flashMib + "M/" + Number(board.psram_mib || 0) + "M PSRAM)";
      }
      if (meterFill) {
        meterFill.style.width = pct + "%";
        meterFill.style.background = pct > 95 ? "#ef4444" : pct > 80 ? "#f59e0b" : "#38bdf8";
      }
      if (meterLbl) {
        meterLbl.textContent =
          "~" + (estBytes / 1048576).toFixed(2) + " / " + (limitBytes / 1048576).toFixed(2) + " MiB (" + pct + "%)";
      }
      if (badge) {
        badge.textContent = profileId + (delta.length ? "*" : "") + " (" + selected.size + " mods)";
      }

      const warns = [];
      if (!selected.has("display_ui")) {
        warns.push("display_ui is off: setting ota_key / admin_pass in NVS is required for LAN OTA.");
      }
      if (selected.has("camera") && Number(board.psram_mib || 0) < 4) {
        warns.push("camera works best with >= 4 MiB PSRAM for VGA/JPEG buffers.");
      }
      if (estBytes > limitBytes) {
        warns.push("Estimated firmware size exceeds ota_0 limit — disable unused modules.");
      }
      if (warnBox) {
        warnBox.textContent = warns.join(" ");
        warnBox.style.display = warns.length ? "block" : "none";
      }

      if (cliPre) cliPre.textContent = buildCliCommand(catalogData, board, profileId, selected, opts);
      if (ghPre) ghPre.textContent = buildGhWorkflowCommand(catalogData, board, profileId, selected, opts);
      if (tuiPre) tuiPre.textContent = "python3 tools/build.py --board " + board.board_id + " --configure";
      if (cfgPre) cfgPre.textContent = "python3 tools/build.py --build-config pylotos-build-" + board.board_id + ".json";
      if (espPre) {
        const offset = String(board.chip || "").toLowerCase() === "esp32" ? "0x1000" : "0x0";
        espPre.textContent = "esptool.py write_flash " + offset + " pylotos-" + board.board_id + "-*-full.bin";
      }

      renderPresetCards();
      renderGhFields(delta);
      renderInspector(inspectedModId);

      const catTitles = Object.fromEntries(
        ((catalogData && catalogData.categories) || []).map((c) => [c.id, c.title])
      );
      const needle = searchTerm.trim().toLowerCase();
      const htmlParts = [];
      for (const cat of (catalogData && catalogData.categories) || []) {
        const mods = ((catalogData && catalogData.modules) || []).filter((m) => {
          if (m.category !== cat.id) return false;
          if (!needle) return true;
          return (
            m.id.toLowerCase().includes(needle) ||
            String(m.title || "").toLowerCase().includes(needle) ||
            String(m.description || "").toLowerCase().includes(needle)
          );
        });
        if (!mods.length) continue;
        htmlParts.push('<div class="mod-cat-block"><div class="mod-cat-title">' + escHtml(catTitles[cat.id] || cat.id) + "</div>");
        for (const m of mods) {
          const cmp = isModuleCompatible(m, board);
          const chk = selected.has(m.id) && cmp.ok ? " checked" : "";
          const dis = cmp.ok ? "" : " disabled";
          const titleTxt = cmp.ok ? m.description : cmp.reason;
          htmlParts.push(
            '<label class="mod-chk-item' +
              (cmp.ok ? "" : " mod-disabled") +
              '" data-inspect-mod="' +
              escHtml(m.id) +
              '" title="' +
              escHtml(titleTxt) +
              '">' +
              '<input type="checkbox" class="mod-chk" data-mod="' +
              escHtml(m.id) +
              '"' +
              chk +
              dis +
              ">" +
              '<span class="mod-chk-main"><strong>' +
              escHtml(m.id) +
              "</strong><small>" +
              escHtml(cmp.ok ? m.title : cmp.reason) +
              "</small></span>" +
              "<em>" +
              (cmp.ok ? m.est_flash_kb + "K" : "N/A") +
              "</em>" +
              "</label>"
          );
        }
        htmlParts.push("</div>");
      }
      grid.innerHTML = htmlParts.length ? htmlParts.join("") : '<div class="prov-note">No modules match your filter.</div>';
      grid.querySelectorAll(".mod-chk-item").forEach((lbl) => {
        const id = lbl.getAttribute("data-inspect-mod");
        if (!id) return;
        lbl.addEventListener("mouseenter", () => renderInspector(id));
        lbl.addEventListener("click", () => renderInspector(id));
      });
      grid.querySelectorAll(".mod-chk").forEach((el) => {
        el.addEventListener("change", () => {
          const id = el.getAttribute("data-mod");
          if (!id) return;
          inspectedModId = id;
          if (el.checked) selected.add(id);
          else selected.delete(id);
          applyDeps();
          render();
        });
      });
    }

    function wireUi() {
      const doc = global.document;
      if (!doc) return;

      doc.querySelectorAll(".mod-wiz-step").forEach((btn) => {
        btn.addEventListener("click", () => setStep(btn.getAttribute("data-wiz-step")));
      });
      doc.querySelectorAll("[data-wiz-goto]").forEach((btn) => {
        btn.addEventListener("click", () => setStep(btn.getAttribute("data-wiz-goto")));
      });
      doc.querySelectorAll(".mod-build-tab").forEach((btn) => {
        btn.addEventListener("click", () => setBuildTab(btn.getAttribute("data-build-tab")));
      });

      const presetSel = doc.getElementById("mod-preset-select");
      if (presetSel) {
        presetSel.addEventListener("change", () => {
          profileId = presetSel.value || "default";
          selected = profileModulesForBoard(catalogData, profileId, board);
          applyDeps();
          render();
        });
      }
      const secSel = doc.getElementById("mod-sec-select");
      if (secSel) {
        secSel.addEventListener("change", () => {
          securityProfile = secSel.value || "none";
          render();
        });
      }
      const usbSel = doc.getElementById("mod-usb-select");
      if (usbSel) {
        usbSel.addEventListener("change", () => {
          usbMode = usbSel.value || "jtag";
          render();
        });
      }
      const searchIn = doc.getElementById("mod-search-input");
      if (searchIn) {
        searchIn.addEventListener("input", () => {
          searchTerm = searchIn.value || "";
          render();
        });
      }
      const resetBtn = doc.getElementById("mod-reset-preset");
      if (resetBtn) {
        resetBtn.addEventListener("click", () => {
          selected = profileModulesForBoard(catalogData, profileId, board);
          applyDeps();
          render();
        });
      }
      const copyCliBtn = doc.getElementById("mod-copy-cli");
      if (copyCliBtn) {
        copyCliBtn.addEventListener("click", () =>
          copyText(buildCliCommand(catalogData, board, profileId, selected, { securityProfile, usbMode }), copyCliBtn, "Copied CLI!")
        );
      }
      const copyGhBtn = doc.getElementById("mod-copy-gh");
      if (copyGhBtn) {
        copyGhBtn.addEventListener("click", () =>
          copyText(buildGhWorkflowCommand(catalogData, board, profileId, selected, { securityProfile, usbMode }), copyGhBtn, "Copied gh CLI!")
        );
      }
      const dlCfgBtn = doc.getElementById("mod-download-cfg");
      if (dlCfgBtn) {
        dlCfgBtn.addEventListener("click", () => {
          const payload = {
            board: board.board_id,
            profile: profileId,
            modules: Array.from(selected).sort(),
            security_profile: securityProfile,
            usb_mode: usbMode,
          };
          const blob = new Blob([JSON.stringify(payload, null, 2) + "\n"], { type: "application/json" });
          const url = URL.createObjectURL(blob);
          const a = doc.createElement("a");
          a.href = url;
          a.download = "pylotos-build-" + board.board_id + ".json";
          doc.body.appendChild(a);
          a.click();
          a.remove();
          setTimeout(() => URL.revokeObjectURL(url), 1000);
        });
      }
    }

    wireUi();
    setStep(1);
    setBuildTab("cloud");
    render();

    return {
      setBoard(nextBoard) {
        board = nextBoard;
        selected = profileModulesForBoard(catalogData, profileId, board);
        applyDeps();
        render();
      },
      setProfile(nextProfile) {
        profileId = nextProfile || "default";
        selected = profileModulesForBoard(catalogData, profileId, board);
        applyDeps();
        render();
      },
      setStep,
      getSelection() {
        return {
          board_id: board ? board.board_id : "",
          profile: profileId,
          modules: Array.from(selected).sort(),
          security_profile: securityProfile,
          usb_mode: usbMode,
        };
      },
    };
  }

  async function init(initialBoard) {
    try {
      const resp = await fetch("./modules_catalog.json", { cache: "no-store" });
      if (!resp.ok) return null;
      const catalogData = await resp.json();
      const ctrl = createController(catalogData, initialBoard);
      api._controller = ctrl;
      return ctrl;
    } catch (_e) {
      return null;
    }
  }

  const api = {
    isModuleCompatible,
    defaultModulesForBoard,
    profileModulesForBoard,
    estimateOtaBytes,
    deltaFromProfile,
    buildCliCommand,
    buildGhWorkflowCommand,
    createController,
    init,
    _controller: null,
  };
  global.PylotModuleBuilder = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
