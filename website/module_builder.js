/* PylotOS Interactive Web Flasher Module Configurator (`window.PylotModuleBuilder`)
 *
 * Consumes `flash/modules_catalog.json` (exported from `tools/modules_registry.py`)
 * to let users customize firmware modules per board, inspect live `ota_0` size
 * headroom, download saved JSON build configs, or trigger `custom-firmware.yml`.
 */
(function (global) {
  "use strict";

  const OTA0_MIB_BY_FLASH = {
    4: 2.125,
    8: 3.125,
    16: 3.875,
  };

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

  function buildCliCommand(catalogData, board, profileId, selectedSet) {
    const parts = ["python3", "tools/build.py", "--board", board.board_id];
    const delta = deltaFromProfile(catalogData, profileId, board, selectedSet);
    if (profileId !== "default" || delta.length > 0) {
      parts.push("--profile", profileId);
    }
    if (delta.length > 0) {
      parts.push("--modules", delta.join(","));
    }
    return parts.join(" ");
  }

  function buildGhWorkflowCommand(catalogData, board, profileId, selectedSet) {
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
    return parts.join(" ");
  }

  function createController(catalogData, initialBoard) {
    let board = initialBoard;
    let profileId = "default";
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

    function render() {
      const grid = global.document && global.document.getElementById("mod-builder-grid");
      const meterFill = global.document && global.document.getElementById("mod-budget-fill");
      const meterLbl = global.document && global.document.getElementById("mod-budget-lbl");
      const warnBox = global.document && global.document.getElementById("mod-builder-warn");
      const cliPre = global.document && global.document.getElementById("mod-cli-preview");
      const badge = global.document && global.document.getElementById("mod-builder-badge");
      if (!grid || !board) return;

      const flashMib = Number(board.flash_mib || 4);
      const slotMib = OTA0_MIB_BY_FLASH[flashMib] || 2.125;
      const limitBytes = Math.round(slotMib * 1024 * 1024 - 32768);
      const estBytes = estimateOtaBytes(catalogData, board, selected);
      const pct = Math.min(100, Math.round((estBytes / Math.max(1, limitBytes)) * 100));

      if (meterFill) {
        meterFill.style.width = pct + "%";
        meterFill.style.background = pct > 95 ? "#ef4444" : pct > 80 ? "#f59e0b" : "#38bdf8";
      }
      if (meterLbl) {
        meterLbl.textContent =
          "~" + (estBytes / 1048576).toFixed(2) + " / " + (limitBytes / 1048576).toFixed(2) + " MiB (" + pct + "%)";
      }
      if (badge) {
        badge.textContent = profileId + " (" + selected.size + " mods)";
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
      if (cliPre) {
        cliPre.textContent = buildCliCommand(catalogData, board, profileId, selected);
      }

      const catTitles = Object.fromEntries(
        ((catalogData && catalogData.categories) || []).map((c) => [c.id, c.title])
      );
      const htmlParts = [];
      for (const cat of (catalogData && catalogData.categories) || []) {
        const mods = ((catalogData && catalogData.modules) || []).filter((m) => m.category === cat.id);
        htmlParts.push('<div class="mod-cat-block"><div class="mod-cat-title">' + (catTitles[cat.id] || cat.id) + "</div>");
        for (const m of mods) {
          const cmp = isModuleCompatible(m, board);
          const chk = selected.has(m.id) && cmp.ok ? " checked" : "";
          const dis = cmp.ok ? "" : " disabled";
          const titleTxt = cmp.ok ? m.description : cmp.reason;
          htmlParts.push(
            '<label class="mod-chk-item' +
              (cmp.ok ? "" : " mod-disabled") +
              '" title="' +
              titleTxt.replace(/"/g, "&quot;") +
              '">' +
              '<input type="checkbox" class="mod-chk" data-mod="' +
              m.id +
              '"' +
              chk +
              dis +
              ">" +
              "<span>" +
              m.id +
              "</span>" +
              "<em>" +
              (cmp.ok ? m.est_flash_kb + "K" : "N/A") +
              "</em>" +
              "</label>"
          );
        }
        htmlParts.push("</div>");
      }
      grid.innerHTML = htmlParts.join("");
      grid.querySelectorAll(".mod-chk").forEach((el) => {
        el.addEventListener("change", () => {
          const id = el.getAttribute("data-mod");
          if (!id) return;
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
      const presetSel = doc.getElementById("mod-preset-select");
      if (presetSel) {
        presetSel.addEventListener("change", () => {
          profileId = presetSel.value || "default";
          selected = profileModulesForBoard(catalogData, profileId, board);
          applyDeps();
          render();
        });
      }
      const copyCliBtn = doc.getElementById("mod-copy-cli");
      if (copyCliBtn) {
        copyCliBtn.addEventListener("click", async () => {
          const cmd = buildCliCommand(catalogData, board, profileId, selected);
          if (global.navigator && global.navigator.clipboard) {
            await global.navigator.clipboard.writeText(cmd);
          }
          copyCliBtn.textContent = "Copied CLI!";
          setTimeout(() => {
            copyCliBtn.textContent = "Copy build.py CLI";
          }, 1500);
        });
      }
      const copyGhBtn = doc.getElementById("mod-copy-gh");
      if (copyGhBtn) {
        copyGhBtn.addEventListener("click", async () => {
          const cmd = buildGhWorkflowCommand(catalogData, board, profileId, selected);
          if (global.navigator && global.navigator.clipboard) {
            await global.navigator.clipboard.writeText(cmd);
          }
          copyGhBtn.textContent = "Copied gh CLI!";
          setTimeout(() => {
            copyGhBtn.textContent = "Copy Cloud Build CLI";
          }, 1500);
        });
      }
      const dlCfgBtn = doc.getElementById("mod-download-cfg");
      if (dlCfgBtn) {
        dlCfgBtn.addEventListener("click", () => {
          const payload = {
            board: board.board_id,
            profile: profileId,
            modules: Array.from(selected).sort(),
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
      getSelection() {
        return {
          board_id: board ? board.board_id : "",
          profile: profileId,
          modules: Array.from(selected).sort(),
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
