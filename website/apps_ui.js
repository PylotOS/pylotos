/* Browser UI controller for dedicated `pylotos.org/apps/` App & Config Studio. */
(function (global) {
  "use strict";

  const DEVICES_KEY = "pylotos_lan_devices_v1";
  const SUBNET_KEY = "pylotos_lan_subnet_v1";
  const PROV_KEY = "pylotos_flash_prov_v1";
  const GROUPS_KEY = "pylotos_device_groups_v1";
  const STUDIO_KEY = "pylotos_app_studio_v1";
  const GH_REPOS_KEY = "pylotos_gh_repos_v1";
  const GH_PAT_KEY = "pylotos_gh_pat_v1";
  const GH_PAT_SESS_KEY = "pylotos_gh_pat_sess_v1";
  const DEFAULT_GROUPS = ["default", "sensors", "display", "gateway"];
  const BOARD_COLORS = ["#38BDF8", "#FBBF24", "#34D399", "#F472B6", "#A78BFA", "#FB923C", "#2DD4BF", "#F87171"];

  document.addEventListener("DOMContentLoaded", () => {
    const OTA = global.PylotOTA;
    const Apps = global.PylotApps;
    const GH = global.PylotGitHub || null;
    const FB = global.PylotFB;
    if (!OTA || !Apps) return;

    const $ = (id) => document.getElementById(id);

    const fleetMap = new Map();
    const deviceApps = new Map();
    const deviceStates = new Map();
    const logSeqByDevice = new Map();
    const logEntries = [];
    const deviceGroups = loadJson(GROUPS_KEY, {});
    const savedGhRepos = loadJson(GH_REPOS_KEY, []);
    const studioState = initStudioState();
    let inspectedKey = "";
    let activeFileIdx = 0;
    let activeStudioTab = "code";
    let activeGroupFilter = "all";
    let subnetTouched = false;
    let scanAbortCtrl = null;
    let lcdStreamActive = false;
    let lcdPollTimer = null;
    let lcdPollAbort = null;
    let lcdFrameSeq = null;
    let logPollTimer = null;
    let statePollTimer = null;
    let draftTimer = null;
    let deployBusy = false;

    const ghSession = {
      owner: "",
      repo: "",
      slug: "",
      private: false,
      ref: "",
      commit: "",
      subpath: "",
      commits: [],
      subfolders: [""],
    };
    const gitWatch = {
      active: false,
      timer: null,
      owner: "",
      repo: "",
      ref: "",
      subpath: "",
      lastSha: "",
      etag: "",
      intervalSec: 30,
      checking: false,
    };
    const localWatch = {
      active: false,
      dirHandle: null,
      dirName: "",
      timer: null,
      snapshots: new Map(),
      checking: false,
    };

    function loadJson(key, fallback) {
      try {
        const raw = localStorage.getItem(key);
        return raw ? JSON.parse(raw) : fallback;
      } catch (_e) {
        return fallback;
      }
    }

    function saveJson(key, val) {
      try {
        localStorage.setItem(key, JSON.stringify(val));
      } catch (_e) {}
    }

    function initStudioState() {
      const saved = loadJson(STUDIO_KEY, null);
      if (saved && typeof saved === "object" && Array.isArray(saved.files) && saved.files.length) {
        return {
          app_name: saved.app_name || "fleet_demo",
          files: saved.files,
          base_config_text:
            typeof saved.base_config_text === "string"
              ? saved.base_config_text
              : JSON.stringify(Apps.STARTER_TEMPLATES.fleet_telemetry_demo.base_config, null, 2),
          device_overrides:
            saved.device_overrides && typeof saved.device_overrides === "object"
              ? saved.device_overrides
              : {},
          deploy_mode: saved.deploy_mode || "code_merge",
          run_after_deploy: saved.run_after_deploy !== false,
          rollback_guard: saved.rollback_guard !== false,
          autostart: Boolean(saved.autostart),
          source_meta: saved.source_meta && typeof saved.source_meta === "object" ? saved.source_meta : null,
        };
      }
      const tpl = Apps.STARTER_TEMPLATES.fleet_telemetry_demo;
      return {
        app_name: tpl.app_name,
        files: tpl.files.map((f) => Object.assign({}, f)),
        base_config_text: JSON.stringify(tpl.base_config, null, 2),
        device_overrides: {},
        deploy_mode: "code_merge",
        run_after_deploy: true,
        rollback_guard: true,
        autostart: false,
        source_meta: null,
      };
    }

    function boardColor(key) {
      let h = 0;
      const s = String(key || "");
      for (let i = 0; i < s.length; i++) {
        h = (h * 31 + s.charCodeAt(i)) >>> 0;
      }
      return BOARD_COLORS[h % BOARD_COLORS.length];
    }

    function boardShortLabel(dev) {
      return (dev && (dev.hostname || dev.device_id || dev._host || dev.ip)) || "board";
    }

    function updateSourceBadge() {
      const pill = $("studio-source-pill");
      if (!pill) return;
      const m = studioState.source_meta;
      if (m && m.source === "github" && m.repo) {
        const sha = m.commit ? "@" + String(m.commit).slice(0, 7) : "";
        pill.textContent = "GitHub: " + m.repo + (m.ref ? "#" + m.ref : "") + sha;
        pill.className = "apps-badge git";
      } else if (m && m.source === "local_folder") {
        pill.textContent = "Folder: " + (m.folder || "local");
        pill.className = "apps-badge run";
      } else if (m && m.source === "sdk_example") {
        pill.textContent = "SDK Example: " + (m.file || studioState.app_name);
        pill.className = "apps-badge run";
      } else {
        pill.textContent = "Studio Draft";
        pill.className = "apps-badge";
      }
      const outBtn = $("apps-sel-outdated-commit");
      if (outBtn) {
        outBtn.disabled = !(GH && m && m.source === "github" && m.commit);
      }
    }

    function updateWatcherBanner() {
      const ban = $("studio-watcher-banner");
      const txt = $("studio-watcher-text");
      if (!ban || !txt) return;
      const parts = [];
      if (gitWatch.active) {
        parts.push(
          "Git Watch: " +
            gitWatch.owner +
            "/" +
            gitWatch.repo +
            "@" +
            gitWatch.ref +
            (gitWatch.lastSha ? " (" + gitWatch.lastSha.slice(0, 7) + ")" : "") +
            " every " +
            gitWatch.intervalSec +
            "s"
        );
      }
      if (localWatch.active) {
        parts.push("Local Folder Watch: " + (localWatch.dirName || "folder") + " (800ms Ctrl+S auto-deploy)");
      }
      if (parts.length === 0) {
        ban.style.display = "none";
      } else {
        txt.textContent = parts.join("  |  ");
        ban.style.display = "flex";
      }
    }

    function scheduleDraftSave() {
      clearTimeout(draftTimer);
      draftTimer = setTimeout(() => saveJson(STUDIO_KEY, studioState), 250);
    }

    function escHtml(s) {
      return String(s || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    function deviceKey(dev) {
      return (dev && (dev.device_id || dev.mac || dev._host || dev.ip)) || "";
    }

    function getFleetKey() {
      const el = $("apps-fleet-key");
      return el ? el.value : "";
    }

    function getDeviceGroup(dev) {
      for (const k of Apps.deviceMatchKeys(dev)) {
        if (deviceGroups[k]) return deviceGroups[k];
      }
      return "default";
    }

    function setDeviceGroup(dev, grp) {
      const key = deviceKey(dev);
      if (!key) return;
      deviceGroups[key] = String(grp || "default").trim() || "default";
      saveJson(GROUPS_KEY, deviceGroups);
      renderGroupBar();
      renderFleetTable();
      renderOverridesMatrix();
    }

    function saveFleetHosts() {
      const hosts = Array.from(fleetMap.values()).map((d) => ({
        host: d._host || d.ip || d._query_host,
        port: d._port || OTA.DEFAULT_PORT,
      }));
      saveJson(DEVICES_KEY, hosts);
    }

    function syncSubnetUi(sub, hint) {
      if (!sub) return;
      if ($("apps-subnet")) $("apps-subnet").value = sub;
      try {
        localStorage.setItem(SUBNET_KEY, sub);
      } catch (_e) {}
      if ($("apps-manual-host") && !$("apps-manual-host").value) {
        $("apps-manual-host").placeholder = sub + ".42 or pylot-cardputer-adv.local";
      }
      if ($("apps-subnet-hint") && hint !== undefined) {
        $("apps-subnet-hint").textContent = hint;
      }
    }

    function showMixedBannerIfBlocked() {
      const b = $("apps-https-banner");
      if (b && fleetMap.size === 0) b.style.display = "flex";
    }

    function hideMixedBanner() {
      const b = $("apps-https-banner");
      if (b) b.style.display = "none";
    }

    function upsertDevice(info) {
      const key = deviceKey(info);
      if (!key) return null;
      const prev = fleetMap.get(key) || {};
      const merged = Object.assign({}, prev, info, {
        _selected: prev._selected !== undefined ? prev._selected : true,
        _busy: Boolean(prev._busy),
        _pct: prev._pct !== undefined ? prev._pct : 100,
        _state: prev._state || "ready",
        _msg: prev._msg || "Online",
      });
      fleetMap.set(key, merged);
      hideMixedBanner();
      saveFleetHosts();

      const queryTarget = new URLSearchParams(global.location.search).get("device") || "";
      if (!inspectedKey || (queryTarget && (merged._host === queryTarget || merged.ip === queryTarget || key === queryTarget))) {
        inspectedKey = key;
      }
      renderGroupBar();
      renderFleetTable();
      refreshInspectedSelect();
      renderOverridesMatrix();
      renderResolvedPreview();
      return merged;
    }

    function allGroupsList() {
      const set = new Set(DEFAULT_GROUPS);
      fleetMap.forEach((d) => set.add(getDeviceGroup(d)));
      return Array.from(set);
    }

    function visibleDevices() {
      const all = Array.from(fleetMap.values());
      if (activeGroupFilter === "all") return all;
      return all.filter((d) => getDeviceGroup(d) === activeGroupFilter);
    }

    function updateDeployButtons() {
      const selected = Array.from(fleetMap.values()).filter((d) => d._selected && !d._busy);
      const count = selected.length;
      if ($("studio-deploy-btn")) {
        $("studio-deploy-btn").textContent = "Deploy to Selected (" + count + ")";
        $("studio-deploy-btn").disabled = count === 0;
      }
      if ($("studio-run-sel-btn")) $("studio-run-sel-btn").disabled = count === 0;
      if ($("studio-stop-sel-btn")) $("studio-stop-sel-btn").disabled = count === 0;
    }

    function renderGroupBar() {
      const wrap = $("apps-group-chips");
      if (!wrap) return;
      const groups = allGroupsList();
      const chips = ['<button type="button" class="filter-btn' + (activeGroupFilter === "all" ? " active" : "") + '" data-grp="all">All (' + fleetMap.size + ")</button>"];
      groups.forEach((g) => {
        const cnt = Array.from(fleetMap.values()).filter((d) => getDeviceGroup(d) === g).length;
        if (cnt > 0 || DEFAULT_GROUPS.includes(g)) {
          chips.push(
            '<button type="button" class="filter-btn' +
              (activeGroupFilter === g ? " active" : "") +
              '" data-grp="' +
              escHtml(g) +
              '">' +
              escHtml(g) +
              (cnt ? " (" + cnt + ")" : "") +
              "</button>"
          );
        }
      });
      wrap.innerHTML = chips.join("");
      wrap.querySelectorAll("[data-grp]").forEach((btn) => {
        btn.addEventListener("click", () => {
          activeGroupFilter = btn.dataset.grp || "all";
          renderGroupBar();
          renderFleetTable();
        });
      });
    }

    function renderFleetTable() {
      const tbody = $("apps-fleet-tbody");
      if (!tbody) return;
      const devs = visibleDevices();
      if (devs.length === 0) {
        tbody.innerHTML =
          '<tr><td colspan="7" class="ota-empty">No LAN devices match. Click <strong>Scan</strong> or add an IP / <code>.local</code> above.</td></tr>';
        updateDeployButtons();
        return;
      }

      const groupChoices = allGroupsList();
      tbody.innerHTML = devs
        .map((dev) => {
          const key = escHtml(deviceKey(dev));
          const host = escHtml(dev._host || dev.ip || dev._query_host || "-");
          const curGrp = getDeviceGroup(dev);
          const summary = dev.apps_summary || {};
          const inv = deviceApps.get(deviceKey(dev));
          const runName = (inv && inv.active_app) || summary.running || "";
          const freeKb = (inv && inv.storage && inv.storage.free_kb) || summary.free_kb || 0;
          const runBadge = runName
            ? '<span class="apps-badge run">&#9654; ' + escHtml(runName) + "</span>"
            : '<span class="apps-badge">Idle</span>';
          let commitBadge = "";
          if (GH && studioState.source_meta && studioState.source_meta.source === "github" && studioState.source_meta.commit && inv) {
            const drift = GH.isDeviceCommitOutdated(
              inv,
              Apps.validateAppName(studioState.app_name).name || studioState.app_name,
              studioState.source_meta.repo,
              studioState.source_meta.commit
            );
            if (drift.installedCommit) {
              const cls = drift.outdated ? "apps-badge stale" : "apps-badge git";
              commitBadge = ' <span class="' + cls + '">@' + escHtml(drift.installedCommit.slice(0, 7)) + "</span>";
            } else {
              commitBadge = ' <span class="apps-badge stale">no commit</span>';
            }
          }
          const authLbl = dev.auth_mode === "key" ? "Key" : "Confirm";
          const authCls = dev.auth_mode === "key" ? "ota-pill key" : "ota-pill ask";
          const stateCls = dev._state === "done" ? "ok" : dev._state === "error" ? "err" : dev._busy ? "busy" : "";
          const opts = groupChoices
            .map((g) => '<option value="' + escHtml(g) + '"' + (g === curGrp ? " selected" : "") + ">" + escHtml(g) + "</option>")
            .join("");

          return (
            '<tr data-dev="' + key + '">' +
            '<td><input type="checkbox" class="apps-row-chk" data-dev="' + key + '"' +
            (dev._selected ? " checked" : "") + (dev._busy ? " disabled" : "") + "></td>" +
            '<td><div class="ota-dev-name"><span style="color:' + boardColor(key) + ';">&#9679;</span> ' + escHtml(dev.hostname || dev.device_id) + "</div>" +
            '<div class="ota-dev-sub"><code>' + host + "</code> &middot; " + escHtml(dev.board_name || dev.board_id) +
            (dev.version ? " &middot; <code>v" + escHtml(dev.version) + "</code>" : "") + "</div></td>" +
            '<td><select class="lcd-scale-select apps-grp-sel" data-dev="' + key + '">' + opts + "</select></td>" +
            "<td><div>" + runBadge + commitBadge + "</div>" +
            '<div class="ota-dev-sub">' + (freeKb ? freeKb + " KB free" : "LittleFS /apps") + "</div></td>" +
            '<td><span class="' + authCls + '">' + authLbl + "</span></td>" +
            '<td><div class="ota-progress-wrap"><div class="ota-progress-bar ' + stateCls + '" style="width:' + (dev._pct || 0) + '%;"></div></div>' +
            '<div class="ota-row-msg ' + stateCls + '">' + escHtml(dev._msg || "Online") + "</div></td>" +
            '<td><div style="display:flex;gap:6px;flex-wrap:nowrap;">' +
            '<button type="button" class="btn btn-secondary btn-sm apps-insp-btn" data-dev="' + key + '">Inspect</button>' +
            '<button type="button" class="btn btn-secondary btn-sm apps-live-btn" data-dev="' + key + '"' +
            (dev.display && dev.display.present === false ? " disabled" : "") + ">Live</button>" +
            '<button type="button" class="btn btn-secondary btn-sm apps-stop-row-btn" data-dev="' + key + '"' +
            (runName ? "" : " disabled") + ">Stop</button>" +
            "</div></td>" +
            "</tr>"
          );
        })
        .join("");

      tbody.querySelectorAll(".apps-row-chk").forEach((chk) => {
        chk.addEventListener("change", () => {
          const d = fleetMap.get(chk.dataset.dev);
          if (d) d._selected = chk.checked;
          updateDeployButtons();
        });
      });

      tbody.querySelectorAll(".apps-grp-sel").forEach((sel) => {
        sel.addEventListener("change", () => {
          const d = fleetMap.get(sel.dataset.dev);
          if (d) setDeviceGroup(d, sel.value);
        });
      });

      tbody.querySelectorAll(".apps-insp-btn").forEach((btn) => {
        btn.addEventListener("click", () => selectInspectedDevice(btn.dataset.dev));
      });

      tbody.querySelectorAll(".apps-live-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          selectInspectedDevice(btn.dataset.dev);
          toggleLcdStream(true);
        });
      });

      tbody.querySelectorAll(".apps-stop-row-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const d = fleetMap.get(btn.dataset.dev);
          if (!d) return;
          try {
            d._msg = "Stopping...";
            renderFleetTable();
            await Apps.stopApp(d, getFleetKey());
            d._msg = "Stopped";
            d._state = "done";
            if (d.apps_summary) d.apps_summary.running = null;
            await refreshInspectorApps(d);
          } catch (err) {
            d._msg = err.message;
            d._state = "error";
            renderFleetTable();
          }
        });
      });

      updateDeployButtons();
    }

    function parseBaseConfigSafe() {
      const txt = ($("studio-base-editor") && $("studio-base-editor").value) || studioState.base_config_text || "{}";
      const trimmed = txt.trim() || "{}";
      const parsed = JSON.parse(trimmed);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("Base config must be a JSON object");
      }
      return parsed;
    }

    function validateBaseEditor() {
      const badge = $("studio-base-valid");
      try {
        parseBaseConfigSafe();
        if (badge) {
          badge.textContent = "Valid JSON";
          badge.className = "ota-pill key";
        }
        return true;
      } catch (err) {
        if (badge) {
          badge.textContent = err.message;
          badge.className = "ota-pill ask";
        }
        return false;
      }
    }

    function renderFileTabs() {
      const wrap = $("studio-file-tabs");
      if (!wrap) return;
      if (activeFileIdx >= studioState.files.length) activeFileIdx = 0;
      wrap.innerHTML = studioState.files
        .map((f, idx) => {
          const cls = idx === activeFileIdx ? "studio-file-tab active" : "studio-file-tab";
          return '<button type="button" class="' + cls + '" data-idx="' + idx + '">' + escHtml(f.path) + "</button>";
        })
        .join("");
      wrap.querySelectorAll(".studio-file-tab").forEach((btn) => {
        btn.addEventListener("click", () => {
          saveActiveCodeBuffer();
          activeFileIdx = parseInt(btn.dataset.idx, 10) || 0;
          syncStudioInputsFromState();
        });
      });
      if ($("studio-del-file-btn")) {
        $("studio-del-file-btn").disabled = studioState.files.length <= 1;
      }
    }

    function saveActiveCodeBuffer() {
      const ed = $("studio-code-editor");
      if (ed && studioState.files[activeFileIdx]) {
        studioState.files[activeFileIdx].content = ed.value;
      }
      if ($("studio-base-editor")) {
        studioState.base_config_text = $("studio-base-editor").value;
      }
      scheduleDraftSave();
    }

    function syncStudioInputsFromState() {
      if ($("studio-app-name")) $("studio-app-name").value = studioState.app_name || "";
      if ($("studio-code-editor")) {
        const cur = studioState.files[activeFileIdx] || studioState.files[0] || { content: "" };
        $("studio-code-editor").value = cur.content || "";
      }
      if ($("studio-base-editor")) {
        $("studio-base-editor").value = studioState.base_config_text || "{}";
      }
      if ($("studio-deploy-mode")) $("studio-deploy-mode").value = studioState.deploy_mode || "code_merge";
      if ($("studio-opt-run")) $("studio-opt-run").checked = Boolean(studioState.run_after_deploy);
      if ($("studio-opt-guard")) $("studio-opt-guard").checked = Boolean(studioState.rollback_guard);
      if ($("studio-opt-auto")) $("studio-opt-auto").checked = Boolean(studioState.autostart);
      renderFileTabs();
      validateBaseEditor();
      renderOverridesMatrix();
      renderResolvedPreview();
      updateSourceBadge();
    }

    function setStudioTab(tab) {
      activeStudioTab = tab;
      document.querySelectorAll("[data-studio-tab]").forEach((btn) => {
        btn.classList.toggle("active", btn.dataset.studioTab === tab);
      });
      ["code", "base", "overrides", "preview", "github"].forEach((name) => {
        const pan = $("studio-panel-" + name);
        if (pan) pan.style.display = name === tab ? "block" : "none";
      });
      if (tab === "overrides") renderOverridesMatrix();
      if (tab === "preview") renderResolvedPreview();
    }

    function renderOverridesMatrix() {
      const box = $("studio-overrides-list");
      if (!box) return;
      const devs = Array.from(fleetMap.values());
      if (devs.length === 0) {
        box.innerHTML =
          '<div class="ota-empty">Discover LAN boards above to edit per-device JSON overrides.</div>';
        return;
      }

      box.innerHTML = devs
        .map((dev, idx) => {
          const k = deviceKey(dev);
          const ov = Apps.lookupDeviceOverride(studioState.device_overrides, dev);
          const rawTxt =
            typeof studioState._rawOverrides?.[k] === "string"
              ? studioState._rawOverrides[k]
              : JSON.stringify(ov, null, 2);
          return (
            '<div class="override-row" data-dev="' + escHtml(k) + '">' +
            '<div class="override-head">' +
            '<div><strong>#' + (idx + 1) + " " + escHtml(dev.hostname || dev.device_id) + "</strong> " +
            '<span class="ota-dev-sub"><code>' + escHtml(dev._host || dev.ip) + "</code> &middot; " +
            escHtml(getDeviceGroup(dev)) + "</span></div>" +
            '<div class="override-actions">' +
            '<span class="ota-pill key override-valid">OK</span>' +
            '<button type="button" class="btn btn-secondary btn-sm ov-pull-btn" data-dev="' + escHtml(k) + '">Pull Live</button>' +
            '<button type="button" class="btn btn-secondary btn-sm ov-prev-btn" data-dev="' + escHtml(k) + '">Preview</button>' +
            "</div></div>" +
            '<textarea class="studio-editor override-ta" rows="3" spellcheck="false" data-dev="' + escHtml(k) + '">' +
            escHtml(rawTxt) +
            "</textarea></div>"
          );
        })
        .join("");

      box.querySelectorAll(".override-ta").forEach((ta) => {
        const badge = ta.closest(".override-row")?.querySelector(".override-valid");
        const applyEdit = () => {
          const k = ta.dataset.dev;
          if (!studioState._rawOverrides) studioState._rawOverrides = {};
          studioState._rawOverrides[k] = ta.value;
          try {
            const parsed = JSON.parse(ta.value.trim() || "{}");
            if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
              throw new Error("Object required");
            }
            if (Object.keys(parsed).length === 0) {
              delete studioState.device_overrides[k];
            } else {
              studioState.device_overrides[k] = parsed;
            }
            if (badge) {
              badge.textContent = "Valid";
              badge.className = "ota-pill key override-valid";
            }
            scheduleDraftSave();
            renderResolvedPreview();
          } catch (err) {
            if (badge) {
              badge.textContent = err.message;
              badge.className = "ota-pill ask override-valid";
            }
          }
        };
        ta.addEventListener("input", applyEdit);
      });

      box.querySelectorAll(".ov-pull-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const dev = fleetMap.get(btn.dataset.dev);
          if (!dev) return;
          btn.disabled = true;
          try {
            const pulled = await Apps.pullConfigFromDevice(dev, studioState.app_name, getFleetKey());
            const k = deviceKey(dev);
            studioState.device_overrides[k] = pulled;
            if (!studioState._rawOverrides) studioState._rawOverrides = {};
            studioState._rawOverrides[k] = JSON.stringify(pulled, null, 2);
            scheduleDraftSave();
            renderOverridesMatrix();
            renderResolvedPreview();
          } catch (err) {
            alert("Pull failed: " + err.message);
          } finally {
            btn.disabled = false;
          }
        });
      });

      box.querySelectorAll(".ov-prev-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          if ($("studio-preview-dev")) $("studio-preview-dev").value = btn.dataset.dev;
          setStudioTab("preview");
        });
      });
    }

    function renderResolvedPreview() {
      const sel = $("studio-preview-dev");
      const pre = $("studio-preview-json");
      if (!sel || !pre) return;
      const devs = Array.from(fleetMap.values());
      const prevVal = sel.value;
      sel.innerHTML = "";
      if (devs.length === 0) {
        pre.textContent = JSON.stringify(
          Apps.resolveConfigForDevice(safeBaseObj(), {}, { hostname: "pylot-sample", ip: "192.168.1.42", board_id: "m5stack_cardputer_adv" }, 0),
          null,
          2
        );
        return;
      }
      devs.forEach((d, idx) => {
        const opt = document.createElement("option");
        opt.value = deviceKey(d);
        opt.textContent = "#" + (idx + 1) + " " + (d.hostname || d.device_id) + " (" + (d._host || d.ip) + ")";
        sel.appendChild(opt);
      });
      if (prevVal && fleetMap.has(prevVal)) sel.value = prevVal;
      else if (inspectedKey && fleetMap.has(inspectedKey)) sel.value = inspectedKey;

      const idx = devs.findIndex((d) => deviceKey(d) === sel.value);
      const targetDev = devs[Math.max(0, idx)];
      const resolved = Apps.resolveConfigForDevice(
        safeBaseObj(),
        studioState.device_overrides,
        targetDev,
        Math.max(0, idx)
      );
      pre.textContent = JSON.stringify(resolved, null, 2);
    }

    function safeBaseObj() {
      try {
        return parseBaseConfigSafe();
      } catch (_e) {
        return {};
      }
    }

    function refreshInspectedSelect() {
      const sel = $("insp-device-sel");
      if (!sel) return;
      const devs = Array.from(fleetMap.values());
      sel.innerHTML = "";
      if (devs.length === 0) {
        sel.innerHTML = '<option value="">No device selected</option>';
        return;
      }
      devs.forEach((d) => {
        const opt = document.createElement("option");
        opt.value = deviceKey(d);
        opt.textContent = (d.hostname || d.device_id) + " (" + (d._host || d.ip) + ")";
        sel.appendChild(opt);
      });
      if (inspectedKey && fleetMap.has(inspectedKey)) {
        sel.value = inspectedKey;
      } else {
        inspectedKey = deviceKey(devs[0]);
        sel.value = inspectedKey;
      }
    }

    async function selectInspectedDevice(key) {
      if (!fleetMap.has(key)) return;
      inspectedKey = key;
      refreshInspectedSelect();
      const dev = fleetMap.get(key);
      await refreshInspectorApps(dev);
      await refreshDevHooks(true);
      await pollInspectedLogs(true);
      if (lcdStreamActive) toggleLcdStream(true);
    }

    async function refreshInspectorApps(dev) {
      if (!dev) return;
      try {
        const inv = await Apps.listApps(dev);
        deviceApps.set(deviceKey(dev), inv);
        renderInspectorTable(dev, inv);
        renderFleetTable();
        updateHeapStrip();
      } catch (err) {
        if ($("insp-apps-tbody")) {
          $("insp-apps-tbody").innerHTML =
            '<tr><td colspan="3" class="ota-row-msg err">' + escHtml(err.message) + "</td></tr>";
        }
      }
    }

    function renderInspectorTable(dev, inv) {
      const st = inv.storage || {};
      const totalKb = st.total_kb || 0;
      const usedKb = st.used_kb || 0;
      const freeKb = st.free_kb || 0;
      const pct = totalKb > 0 ? Math.min(100, Math.round((usedKb * 100) / totalKb)) : 0;
      if ($("insp-storage-bar")) $("insp-storage-bar").style.width = pct + "%";
      if ($("insp-storage-lbl")) {
        $("insp-storage-lbl").textContent = totalKb
          ? usedKb + " / " + totalKb + " KB used (" + freeKb + " KB free)"
          : "LittleFS ready";
      }
      if ($("insp-run-badge")) {
        const delta = inv.heap_delta_kb || 0;
        const deltaStr = delta ? " | heap " + (delta > 0 ? "+" : "") + delta + " KB" : "";
        $("insp-run-badge").textContent = (inv.running ? "RUN: " + inv.active_app : String(inv.last_exit || "idle").toUpperCase()) + deltaStr;
        $("insp-run-badge").className = inv.running ? "ota-pill key" : "ota-pill ask";
      }

      const tbody = $("insp-apps-tbody");
      if (!tbody) return;
      const list = inv.apps || [];
      if (list.length === 0) {
        tbody.innerHTML = '<tr><td colspan="3" class="ota-empty">No apps in /apps yet.</td></tr>';
        return;
      }

      tbody.innerHTML = list
        .map((a) => {
          const badges = [];
          if (a.running) badges.push('<span class="apps-badge run">RUN</span>');
          if (a.autostart) badges.push('<span class="apps-badge boot">BOOT</span>');
          if (a.has_config) badges.push('<span class="apps-badge cfg">CFG</span>');
          if (a.has_backup) badges.push('<span class="apps-badge bak">.bak</span>');
          if (a.meta && a.meta.commit) {
            badges.push('<span class="apps-badge git">@' + escHtml(String(a.meta.commit).slice(0, 7)) + "</span>");
          }
          const nameEsc = escHtml(a.name);
          const entryEsc = escHtml(a.entry);
          return (
            "<tr>" +
            '<td><div><strong>' + escHtml(a.entry) + "</strong></div>" +
            '<div class="ota-dev-sub">' + a.size + " B " + badges.join(" ") + "</div></td>" +
            '<td style="text-align:right;"><div style="display:flex;gap:4px;justify-content:flex-end;flex-wrap:wrap;">' +
            (a.running
              ? '<button type="button" class="btn btn-secondary btn-sm insp-stop" data-app="' + nameEsc + '">Stop</button>'
              : '<button type="button" class="btn btn-primary btn-sm insp-run" data-app="' + nameEsc + '">Run</button>') +
            '<button type="button" class="btn btn-secondary btn-sm insp-edit" data-app="' + nameEsc + '" data-entry="' + entryEsc + '" data-cfg="' + escHtml(a.config_path || "") + '" data-hascfg="' + (a.has_config ? "1" : "0") + '">Edit</button>' +
            '<button type="button" class="btn btn-secondary btn-sm insp-boot" data-app="' + nameEsc + '" data-on="' + (a.autostart ? "1" : "0") + '" title="Toggle Boot Auto-Start">' + (a.autostart ? "&#9733;" : "&#9734;") + "</button>" +
            (a.has_backup
              ? '<button type="button" class="btn btn-secondary btn-sm insp-bak" data-app="' + nameEsc + '" title="Restore .bak">Undo</button>'
              : "") +
            '<button type="button" class="btn btn-secondary btn-sm insp-del" data-app="' + nameEsc + '" title="Delete app">&times;</button>' +
            "</div></td></tr>"
          );
        })
        .join("");

      tbody.querySelectorAll(".insp-run").forEach((b) =>
        b.addEventListener("click", async () => {
          await Apps.runApp(dev, b.dataset.app, getFleetKey());
          await refreshInspectorApps(dev);
          pollInspectedLogs(true);
        })
      );
      tbody.querySelectorAll(".insp-stop").forEach((b) =>
        b.addEventListener("click", async () => {
          await Apps.stopApp(dev, getFleetKey());
          await refreshInspectorApps(dev);
          pollInspectedLogs(true);
        })
      );
      tbody.querySelectorAll(".insp-boot").forEach((b) =>
        b.addEventListener("click", async () => {
          const target = b.dataset.on === "1" ? "" : b.dataset.app;
          await Apps.setAutostart(dev, target, getFleetKey());
          await refreshInspectorApps(dev);
        })
      );
      tbody.querySelectorAll(".insp-bak").forEach((b) =>
        b.addEventListener("click", async () => {
          await Apps.rollbackApp(dev, b.dataset.app, getFleetKey());
          await refreshInspectorApps(dev);
        })
      );
      tbody.querySelectorAll(".insp-del").forEach((b) =>
        b.addEventListener("click", async () => {
          if (!confirm("Delete /apps/" + b.dataset.app + " from " + (dev.hostname || dev.ip) + "?")) return;
          await Apps.deleteApp(dev, b.dataset.app, getFleetKey(), false);
          await refreshInspectorApps(dev);
        })
      );
      tbody.querySelectorAll(".insp-edit").forEach((b) =>
        b.addEventListener("click", async () => {
          try {
            const fileObj = await Apps.readAppFile(dev, b.dataset.entry, getFleetKey());
            studioState.app_name = b.dataset.app;
            studioState.files = [{ path: b.dataset.entry, content: fileObj.text }];
            if (b.dataset.hascfg === "1" && b.dataset.cfg) {
              const cfgRes = await Apps.readAppFile(dev, b.dataset.cfg, getFleetKey());
              studioState.base_config_text = cfgRes.text || "{}";
            }
            activeFileIdx = 0;
            syncStudioInputsFromState();
            scheduleDraftSave();
            setStudioTab("code");
          } catch (err) {
            alert("Load error: " + err.message);
          }
        })
      );
    }

    function appendLogEntry(boardKey, label, level, text) {
      logEntries.push({
        key: boardKey || "studio",
        label: label || "studio",
        color: boardColor(boardKey || "studio"),
        level: String(level || "stdout"),
        text: String(text || ""),
        ts: new Date().toLocaleTimeString(),
      });
      if (logEntries.length > 500) {
        logEntries.splice(0, logEntries.length - 500);
      }
      renderLogsConsole();
    }

    function renderLogsConsole() {
      const box = $("insp-logs-pre");
      if (!box) return;
      const lvlFilter = ($("logs-level-sel") && $("logs-level-sel").value) || "all";
      const txtFilter = (($("logs-filter-input") && $("logs-filter-input").value) || "").trim().toLowerCase();
      const filtered = logEntries.filter((e) => {
        if (lvlFilter === "warn_err" && e.level !== "error" && e.level !== "warn") return false;
        if (lvlFilter === "stdout" && (e.level === "error" || e.level === "warn")) return false;
        if (txtFilter && !e.text.toLowerCase().includes(txtFilter) && !e.label.toLowerCase().includes(txtFilter)) {
          return false;
        }
        return true;
      });
      box.innerHTML = filtered
        .map((e) => {
          const lvlCls =
            e.level === "error"
              ? "log-lvl-error"
              : e.level === "warn"
              ? "log-lvl-warn"
              : e.level === "watch"
              ? "log-lvl-watch"
              : e.level === "info"
              ? "log-lvl-info"
              : "";
          return (
            '<div class="log-line ' +
            lvlCls +
            '"><span class="log-board-tag" style="color:' +
            escHtml(e.color) +
            ';">[' +
            escHtml(e.label) +
            ']</span><span class="ota-dev-sub">[' +
            escHtml(e.level) +
            "]</span><span>" +
            escHtml(e.text) +
            "</span></div>"
          );
        })
        .join("");
      if ($("logs-autoscroll-chk") && $("logs-autoscroll-chk").checked) {
        box.scrollTop = box.scrollHeight;
      }
    }

    function heapBadgeClass(deltaKb) {
      const d = Number(deltaKb) || 0;
      if (d <= -16) return "heap-pill leak";
      if (d < -4) return "heap-pill warn";
      return "heap-pill ok";
    }

    function updateHeapStrip() {
      const strip = $("logs-heap-strip");
      if (!strip) return;
      const chips = [];
      fleetMap.forEach((dev, k) => {
        const st = deviceStates.get(k);
        const inv = deviceApps.get(k);
        const delta = st ? st.heap_delta_kb : inv ? inv.heap_delta_kb : null;
        if (delta === null || delta === undefined) return;
        const dNum = Number(delta) || 0;
        const sign = dNum > 0 ? "+" : "";
        chips.push(
          '<span class="' +
            heapBadgeClass(dNum) +
            '" style="border:1px solid ' +
            escHtml(boardColor(k)) +
            ';">' +
            escHtml(boardShortLabel(dev)) +
            ": " +
            sign +
            dNum +
            " KB</span>"
        );
      });
      strip.innerHTML = chips.join("");
    }

    async function pollInspectedLogs(onceOnly) {
      const scope = ($("logs-scope-sel") && $("logs-scope-sel").value) || "inspected";
      let targets = [];
      if (scope === "selected") {
        targets = Array.from(fleetMap.values()).filter((d) => d._selected);
      }
      if (targets.length === 0) {
        const single = fleetMap.get(inspectedKey);
        if (single) targets = [single];
      }

      if (targets.length > 0) {
        await Promise.all(
          targets.map(async (dev) => {
            const k = deviceKey(dev);
            const curSeq = logSeqByDevice.get(k) || 0;
            try {
              const res = await Apps.fetchLogs(dev, curSeq, getFleetKey());
              if (typeof res.seq === "number") logSeqByDevice.set(k, res.seq);
              if (Array.isArray(res.lines) && res.lines.length) {
                const lbl = boardShortLabel(dev);
                res.lines.forEach((ln) => {
                  logEntries.push({
                    key: k,
                    label: lbl,
                    color: boardColor(k),
                    level: String(ln.level || "stdout"),
                    text: String(ln.text || ""),
                    ts: new Date().toLocaleTimeString(),
                  });
                });
                if (logEntries.length > 500) {
                  logEntries.splice(0, logEntries.length - 500);
                }
              }
              const prevInv = deviceApps.get(k) || {};
              deviceApps.set(k, Object.assign({}, prevInv, {
                running: res.running,
                active_app: res.active_app,
                last_exit: res.last_exit,
                heap_delta_kb: res.heap_delta_kb,
              }));
              if (k === inspectedKey && $("insp-run-badge")) {
                const delta = res.heap_delta_kb || 0;
                const dStr = delta ? " | heap " + (delta > 0 ? "+" : "") + delta + " KB" : "";
                $("insp-run-badge").textContent =
                  (res.running ? "RUN: " + res.active_app : String(res.last_exit || "idle").toUpperCase()) + dStr;
              }
            } catch (_e) {
              // Wait for next poll tick
            }
          })
        );
        renderLogsConsole();
        updateHeapStrip();
      }

      if (!onceOnly && $("insp-logs-poll-chk") && $("insp-logs-poll-chk").checked) {
        clearTimeout(logPollTimer);
        logPollTimer = setTimeout(() => pollInspectedLogs(false), 1200);
      }
    }

    function renderDevHooks(dev, state) {
      const grid = $("devhooks-telemetry-grid");
      const wrap = $("devhooks-actions-wrap");
      const heapPill = $("devhooks-heap-badge");
      if (!grid || !wrap) return;

      const delta = state && typeof state.heap_delta_kb === "number" ? state.heap_delta_kb : null;
      if (heapPill) {
        if (delta === null) {
          heapPill.textContent = "Heap Δ --";
          heapPill.className = "heap-pill";
        } else {
          const sign = delta > 0 ? "+" : "";
          heapPill.textContent = "Heap Δ " + sign + delta + " KB (" + (state.heap_now_kb || 0) + " KB free)";
          heapPill.className = heapBadgeClass(delta);
        }
      }

      const tel = (state && state.telemetry && typeof state.telemetry === "object") ? state.telemetry : {};
      const telKeys = Object.keys(tel);
      if (telKeys.length === 0) {
        grid.innerHTML =
          '<div class="ota-empty">Run an app exposing <code>TELEMETRY</code> / <code>ACTIONS</code> to inspect live state.</div>';
      } else {
        grid.innerHTML = telKeys
          .map((k) => {
            const val = tel[k];
            const disp = typeof val === "object" ? JSON.stringify(val) : String(val);
            return (
              '<div class="devhook-metric"><div class="devhook-metric-k">' +
              escHtml(k) +
              '</div><div class="devhook-metric-v">' +
              escHtml(disp) +
              "</div></div>"
            );
          })
          .join("");
      }

      const actions = state && Array.isArray(state.actions) ? state.actions : [];
      if (actions.length === 0) {
        wrap.innerHTML = "";
        return;
      }
      wrap.innerHTML = actions
        .map(
          (act) =>
            '<button type="button" class="btn btn-primary btn-sm devhook-act-btn" data-action="' +
            escHtml(act) +
            '">&#9654; ' +
            escHtml(act) +
            "</button>"
        )
        .join("");

      wrap.querySelectorAll(".devhook-act-btn").forEach((btn) => {
        btn.addEventListener("click", () => invokeHookAction(btn.dataset.action));
      });
    }

    async function invokeHookAction(actionName) {
      const fleetMode = Boolean($("devhooks-fleet-chk") && $("devhooks-fleet-chk").checked);
      const rawArg = ($("devhooks-arg-input") && $("devhooks-arg-input").value) || "";
      const parsedArg = Apps.parseActionArgInput(rawArg);
      const resBox = $("devhooks-result");
      let targets = fleetMode
        ? Array.from(fleetMap.values()).filter((d) => d._selected && !d._busy)
        : [];
      if (!fleetMode && fleetMap.has(inspectedKey)) {
        targets = [fleetMap.get(inspectedKey)];
      }
      if (!targets.length) return;

      const outputs = [];
      await OTA.runFleetBatch(
        targets,
        async (dev) => {
          const out = await Apps.invokeAppAction(dev, actionName, parsedArg, getFleetKey());
          const lbl = boardShortLabel(dev);
          outputs.push(lbl + " -> " + JSON.stringify(out.result));
          appendLogEntry(deviceKey(dev), lbl, "info", "[ACTION " + actionName + "] " + JSON.stringify(out.result));
        },
        { concurrency: 3 }
      );
      if (resBox) {
        resBox.textContent = outputs.join("\n");
        resBox.style.display = outputs.length ? "block" : "none";
      }
      await refreshDevHooks(true);
    }

    async function refreshDevHooks(onceOnly) {
      const dev = fleetMap.get(inspectedKey);
      if (dev) {
        try {
          const st = await Apps.fetchAppState(dev, getFleetKey());
          deviceStates.set(deviceKey(dev), st);
          renderDevHooks(dev, st);
          updateHeapStrip();
        } catch (_e) {
          // Ignore transient polling failures
        }
      }
      if (!onceOnly && $("devhooks-poll-chk") && $("devhooks-poll-chk").checked) {
        clearTimeout(statePollTimer);
        statePollTimer = setTimeout(() => refreshDevHooks(false), 1800);
      }
    }

    // --- Embedded Live Wi-Fi LCD Mirror ---
    const lcdCanvas = $("insp-lcd-canvas");
    const lcdCtx = lcdCanvas ? lcdCanvas.getContext("2d") : null;

    if (lcdCanvas && lcdCtx) {
      lcdCtx.fillStyle = "#0B1120";
      lcdCtx.fillRect(0, 0, lcdCanvas.width, lcdCanvas.height);
      lcdCtx.strokeStyle = "#1E293B";
      lcdCtx.strokeRect(4.5, 4.5, lcdCanvas.width - 9, lcdCanvas.height - 9);
      lcdCtx.fillStyle = "#38BDF8";
      lcdCtx.font = "bold 12px monospace";
      lcdCtx.textAlign = "center";
      lcdCtx.fillText("PylotOS Wi-Fi LCD Mirror", lcdCanvas.width / 2, lcdCanvas.height / 2 - 8);
      lcdCtx.fillStyle = "#94A3B8";
      lcdCtx.font = "10px monospace";
      lcdCtx.fillText("Click Live or Snap LCD above", lcdCanvas.width / 2, lcdCanvas.height / 2 + 12);
    }

    function drawFramePacket(pkt) {
      if (!pkt || !lcdCanvas || !lcdCtx) return;
      if (pkt.type === "R") {
        if (lcdCanvas.width !== pkt.scrW || lcdCanvas.height !== pkt.scrH) {
          lcdCanvas.width = pkt.scrW;
          lcdCanvas.height = pkt.scrH;
        }
        lcdCtx.putImageData(new ImageData(pkt.rgba, pkt.w, pkt.h), pkt.x, pkt.y);
      } else if (pkt.type === "F") {
        if (lcdCanvas.width !== pkt.scrW || lcdCanvas.height !== pkt.scrH) {
          lcdCanvas.width = pkt.scrW;
          lcdCanvas.height = pkt.scrH;
        }
        lcdCtx.fillStyle = "rgb(" + pkt.rgba[0] + "," + pkt.rgba[1] + "," + pkt.rgba[2] + ")";
        lcdCtx.fillRect(0, 0, pkt.scrW, pkt.scrH);
      }
    }

    async function fetchOneLcdFrame(force) {
      const dev = fleetMap.get(inspectedKey);
      if (!dev || !FB) return;
      if (lcdPollAbort) lcdPollAbort.abort();
      lcdPollAbort = new AbortController();
      const res = await OTA.fetchDisplayFrame(dev, {
        force: Boolean(force),
        since: force ? null : lcdFrameSeq,
        timeoutMs: 3500,
        signal: lcdPollAbort.signal,
      });
      if (res && res.frameSeq) lcdFrameSeq = res.frameSeq;
      if (res && res.changed && res.text) {
        const splitter = FB.createStreamSplitter(() => {}, drawFramePacket);
        splitter.push(res.text);
        if ($("insp-lcd-badge")) {
          $("insp-lcd-badge").textContent = lcdStreamActive ? "WIFI LIVE" : "SNAP";
          $("insp-lcd-badge").className = lcdStreamActive ? "lcd-badge live" : "lcd-badge snap";
        }
      }
    }

    async function pollLcdLoop() {
      if (!lcdStreamActive) return;
      try {
        await fetchOneLcdFrame(false);
      } catch (_e) {}
      if (lcdStreamActive) {
        clearTimeout(lcdPollTimer);
        lcdPollTimer = setTimeout(pollLcdLoop, 260);
      }
    }

    function toggleLcdStream(enable) {
      lcdStreamActive = Boolean(enable);
      clearTimeout(lcdPollTimer);
      if ($("insp-lcd-stream-btn")) {
        $("insp-lcd-stream-btn").textContent = lcdStreamActive ? "Stop Live" : "Live Stream";
        $("insp-lcd-stream-btn").classList.toggle("btn-live-on", lcdStreamActive);
      }
      if (!lcdStreamActive) {
        if (lcdPollAbort) {
          lcdPollAbort.abort();
          lcdPollAbort = null;
        }
        if ($("insp-lcd-badge")) {
          $("insp-lcd-badge").textContent = "PAUSED";
          $("insp-lcd-badge").className = "lcd-badge";
        }
        return;
      }
      lcdFrameSeq = null;
      fetchOneLcdFrame(true).finally(() => {
        if (lcdStreamActive) pollLcdLoop();
      });
    }

    // --- Deploy & Fleet Batch Orchestration ---
    async function runBulkDeploy() {
      if (deployBusy) return;
      deployBusy = true;
      try {
        saveActiveCodeBuffer();
        const appCheck = Apps.validateAppName(studioState.app_name);
        if (!appCheck.ok) {
          alert(appCheck.error);
          return;
        }
        let baseCfg = {};
        if (studioState.deploy_mode !== "code_only") {
          try {
            baseCfg = parseBaseConfigSafe();
          } catch (err) {
            alert("Fix Base Config JSON first: " + err.message);
            setStudioTab("base");
            return;
          }
        }
        const targets = Array.from(fleetMap.values()).filter((d) => d._selected && !d._busy);
        if (!targets.length) return;
        const conc = parseInt(($("apps-concurrency") && $("apps-concurrency").value) || "3", 10) || 3;
        const statusEl = $("apps-scan-status");
        if (statusEl) statusEl.textContent = "Deploying '" + appCheck.name + "' to " + targets.length + " device(s)...";

        await OTA.runFleetBatch(
          targets,
          async (dev, idx) => {
            dev._busy = true;
            dev._state = "busy";
            dev._pct = 15;
            dev._msg = "Starting deploy...";
            renderFleetTable();
            try {
              await Apps.deployAppToDevice(dev, {
                appName: appCheck.name,
                files: studioState.files,
                baseConfig: baseCfg,
                deviceOverrides: studioState.device_overrides,
                deviceIndex: idx,
                deployMode: studioState.deploy_mode,
                runAfterDeploy: studioState.run_after_deploy,
                rollbackGuard: studioState.rollback_guard,
                autostart: studioState.autostart,
                meta: studioState.source_meta || undefined,
                otaKey: getFleetKey(),
                onState: (_st, msg) => {
                  dev._pct = 65;
                  dev._msg = msg;
                  renderFleetTable();
                },
              });
              dev._pct = 100;
              dev._state = "done";
              dev._msg = studioState.run_after_deploy ? "Deployed & running!" : "Deployed!";
              await refreshInspectorApps(dev);
              if (deviceKey(dev) === inspectedKey && studioState.run_after_deploy) {
                pollInspectedLogs(false);
                refreshDevHooks(false);
              }
            } catch (err) {
              dev._state = "error";
              dev._msg = err.message;
              if (err.likelyMixedContent) showMixedBannerIfBlocked();
              throw err;
            } finally {
              dev._busy = false;
              renderFleetTable();
            }
          },
          { concurrency: conc }
        );

        if (statusEl) statusEl.textContent = "Deploy batch complete for '" + appCheck.name + "'.";
      } finally {
        deployBusy = false;
      }
    }

    // --- GitHub Source, Git ETag Watch & Local IDE Folder Watch ---
    function loadGhPatInitial() {
      let memPat = "";
      try {
        memPat = localStorage.getItem(GH_PAT_KEY) || "";
      } catch (_e) {}
      let sessPat = "";
      try {
        sessPat = sessionStorage.getItem(GH_PAT_SESS_KEY) || "";
      } catch (_e) {}
      if ($("gh-pat-input")) $("gh-pat-input").value = memPat || sessPat || "";
      if ($("gh-pat-remember")) $("gh-pat-remember").checked = Boolean(memPat);
    }

    function getGhPat() {
      return ($("gh-pat-input") && $("gh-pat-input").value.trim()) || "";
    }

    function persistGhPat() {
      const val = getGhPat();
      const rem = Boolean($("gh-pat-remember") && $("gh-pat-remember").checked);
      try {
        sessionStorage.setItem(GH_PAT_SESS_KEY, val);
      } catch (_e) {}
      try {
        if (rem && val) localStorage.setItem(GH_PAT_KEY, val);
        else localStorage.removeItem(GH_PAT_KEY);
      } catch (_e) {}
    }

    function renderSavedGhRepos() {
      const sel = $("gh-saved-repos");
      if (!sel) return;
      const cur = ghSession.slug || "";
      sel.innerHTML = '<option value="">-- Recent GitHub repos --</option>' +
        savedGhRepos.map((r) => '<option value="' + escHtml(r) + '">' + escHtml(r) + "</option>").join("");
      if (cur && savedGhRepos.includes(cur)) sel.value = cur;
    }

    function rememberGhRepo(slug) {
      if (!slug) return;
      const idx = savedGhRepos.indexOf(slug);
      if (idx >= 0) savedGhRepos.splice(idx, 1);
      savedGhRepos.unshift(slug);
      if (savedGhRepos.length > 15) savedGhRepos.length = 15;
      saveJson(GH_REPOS_KEY, savedGhRepos);
      renderSavedGhRepos();
    }

    async function refreshGhSubfolders() {
      if (!GH || !ghSession.owner || !ghSession.commit) return;
      const treeInfo = await GH.fetchTreeFiles(
        ghSession.owner,
        ghSession.repo,
        ghSession.commit,
        ghSession.subpath,
        getGhPat()
      );
      ghSession.subfolders = treeInfo.subfolders || [""];
      const subSel = $("gh-subpath-select");
      if (subSel) {
        const cur = ghSession.subpath || "";
        subSel.innerHTML = ghSession.subfolders
          .map((sf) => '<option value="' + escHtml(sf) + '">' + (sf ? "/" + escHtml(sf) : "/ (Repo Root)") + "</option>")
          .join("");
        subSel.value = ghSession.subfolders.includes(cur) ? cur : "";
        ghSession.subpath = subSel.value;
      }
    }

    async function selectGhRef(refName) {
      if (!GH || !ghSession.owner || !refName) return;
      ghSession.ref = refName;
      const commits = await GH.fetchCommits(ghSession.owner, ghSession.repo, refName, getGhPat(), 15);
      ghSession.commits = commits;
      const cSel = $("gh-commit-select");
      if (cSel) {
        cSel.innerHTML = commits
          .map((c) => '<option value="' + escHtml(c.sha) + '">' + escHtml(c.short_sha + " - " + c.message) + "</option>")
          .join("");
        if (commits.length) {
          cSel.value = commits[0].sha;
          ghSession.commit = commits[0].sha;
        }
      }
      if (ghSession.commit) await refreshGhSubfolders();
      if ($("gh-load-btn")) $("gh-load-btn").disabled = !ghSession.commit;
      if ($("gh-load-deploy-btn")) $("gh-load-deploy-btn").disabled = !ghSession.commit;
      if ($("gh-watch-btn")) $("gh-watch-btn").disabled = !ghSession.commit;
    }

    async function connectGitHubRepo(rawInput) {
      if (!GH) return;
      const parsed = GH.parseRepoInput(rawInput);
      if (!parsed.ok) {
        alert(parsed.error);
        return;
      }
      persistGhPat();
      const statusEl = $("gh-watch-status");
      if (statusEl) statusEl.textContent = "Connecting to " + parsed.slug + "...";
      try {
        const info = await GH.fetchRepoInfo(parsed.owner, parsed.repo, getGhPat());
        ghSession.owner = info.owner;
        ghSession.repo = info.repo;
        ghSession.slug = info.owner + "/" + info.repo;
        ghSession.private = info.private;
        ghSession.subpath = parsed.hintSubpath || "";
        rememberGhRepo(ghSession.slug);
        if ($("gh-repo-input")) $("gh-repo-input").value = ghSession.slug;

        const refs = await GH.fetchRefs(info.owner, info.repo, getGhPat());
        const rSel = $("gh-ref-select");
        const wantRef = parsed.hintRef || info.default_branch || "main";
        if (rSel) {
          const bOpts = refs.branches.map((b) => '<option value="' + escHtml(b.name) + '">branch: ' + escHtml(b.name) + "</option>");
          const tOpts = refs.tags.map((t) => '<option value="' + escHtml(t.name) + '">tag: ' + escHtml(t.name) + "</option>");
          rSel.innerHTML = [...bOpts, ...tOpts].join("") || '<option value="' + escHtml(wantRef) + '">' + escHtml(wantRef) + "</option>";
          rSel.value = wantRef;
        }
        await selectGhRef((rSel && rSel.value) || wantRef);
        if (statusEl) {
          statusEl.textContent =
            "Connected to " + ghSession.slug + (info.private ? " (Private)" : " (Public)") + " @ " + (ghSession.commit || "").slice(0, 7);
        }
      } catch (err) {
        if (statusEl) statusEl.textContent = "GitHub error: " + err.message;
      }
    }

    async function applyGitHubCommit(owner, repo, ref, sha, subpath, deployAfter) {
      if (!GH) return;
      const includeConfig = !($("gh-load-cfg-chk") && !$("gh-load-cfg-chk").checked);
      const bundle = await GH.loadAppFromCommit(
        owner,
        repo,
        sha,
        subpath,
        { pat: getGhPat(), ref, includeConfig }
      );
      studioState.app_name = bundle.app_name;
      studioState.files = bundle.files;
      if (bundle.has_repo_config && bundle.base_config) {
        studioState.base_config_text = JSON.stringify(bundle.base_config, null, 2);
      }
      studioState.source_meta = bundle.meta;
      activeFileIdx = 0;
      syncStudioInputsFromState();
      scheduleDraftSave();
      renderFleetTable();
      appendLogEntry(
        "github",
        "GitHub",
        "watch",
        "Loaded " + bundle.meta.repo + "@" + sha.slice(0, 7) + " (" + bundle.files.length + " file(s))"
      );
      if (deployAfter) {
        await runBulkDeploy();
      }
    }

    async function checkGitWatchTick() {
      if (!gitWatch.active || gitWatch.checking || !GH) return;
      gitWatch.checking = true;
      try {
        const res = await GH.fetchHeadCommit(
          gitWatch.owner,
          gitWatch.repo,
          gitWatch.ref,
          getGhPat(),
          gitWatch.etag
        );
        if (res.etag) gitWatch.etag = res.etag;
        const rateTxt = res.rateRemaining ? " (quota left: " + res.rateRemaining + ")" : "";
        if (!res.changed) {
          if ($("gh-watch-status")) {
            $("gh-watch-status").textContent =
              "ETag 304 unchanged @ " + (gitWatch.lastSha || "").slice(0, 7) + " at " + new Date().toLocaleTimeString() + rateTxt;
          }
          return;
        }
        if (res.sha && res.sha !== gitWatch.lastSha) {
          gitWatch.lastSha = res.sha;
          ghSession.commit = res.sha;
          updateWatcherBanner();
          appendLogEntry(
            "watch",
            "GIT WATCH",
            "watch",
            "New commit " + res.short_sha + " (" + res.message + ") -> auto-deploying..."
          );
          await applyGitHubCommit(
            gitWatch.owner,
            gitWatch.repo,
            gitWatch.ref,
            res.sha,
            gitWatch.subpath,
            true
          );
          if ($("gh-watch-status")) {
            $("gh-watch-status").textContent =
              "Auto-deployed commit " + res.short_sha + " at " + new Date().toLocaleTimeString() + rateTxt;
          }
        }
      } catch (err) {
        appendLogEntry("watch", "GIT WATCH", "warn", "Poll error: " + err.message);
      } finally {
        gitWatch.checking = false;
      }
    }

    function stopGitWatch() {
      gitWatch.active = false;
      clearInterval(gitWatch.timer);
      gitWatch.timer = null;
      if ($("gh-watch-btn")) {
        $("gh-watch-btn").textContent = "Start Watch";
        $("gh-watch-btn").classList.remove("btn-live-on");
      }
      updateWatcherBanner();
    }

    function startGitWatch() {
      if (!GH || !ghSession.owner || !ghSession.ref) return;
      stopGitWatch();
      gitWatch.active = true;
      gitWatch.owner = ghSession.owner;
      gitWatch.repo = ghSession.repo;
      gitWatch.ref = ghSession.ref;
      gitWatch.subpath = ghSession.subpath || "";
      gitWatch.lastSha = ghSession.commit || "";
      gitWatch.etag = "";
      gitWatch.intervalSec = parseInt(($("gh-watch-interval") && $("gh-watch-interval").value) || "30", 10) || 30;
      if ($("gh-watch-btn")) {
        $("gh-watch-btn").textContent = "Stop Watch";
        $("gh-watch-btn").classList.add("btn-live-on");
      }
      updateWatcherBanner();
      appendLogEntry(
        "watch",
        "GIT WATCH",
        "watch",
        "Watching " + gitWatch.owner + "/" + gitWatch.repo + "@" + gitWatch.ref + " every " + gitWatch.intervalSec + "s"
      );
      gitWatch.timer = setInterval(checkGitWatchTick, gitWatch.intervalSec * 1000);
      checkGitWatchTick();
    }

    function stopLocalWatch() {
      localWatch.active = false;
      clearInterval(localWatch.timer);
      localWatch.timer = null;
      localWatch.dirHandle = null;
      localWatch.snapshots.clear();
      if ($("local-watch-btn")) {
        $("local-watch-btn").textContent = "Watch Folder (IDE)";
        $("local-watch-btn").classList.remove("btn-live-on");
      }
      updateWatcherBanner();
    }

    async function readDirectoryFiles(dirHandle) {
      const files = [];
      for await (const [name, handle] of dirHandle.entries()) {
        if (name.startsWith(".")) continue;
        if (handle.kind === "file" && (name.endsWith(".py") || name.endsWith(".json"))) {
          const f = await handle.getFile();
          files.push({ path: name, file: f });
        } else if (handle.kind === "directory") {
          for await (const [subName, subHandle] of handle.entries()) {
            if (!subName.startsWith(".") && subHandle.kind === "file" && (subName.endsWith(".py") || subName.endsWith(".json"))) {
              const sf = await subHandle.getFile();
              files.push({ path: name + "/" + subName, file: sf });
            }
          }
        }
      }
      files.sort((a, b) => a.path.localeCompare(b.path));
      return files;
    }

    async function pollLocalFolderTick() {
      if (!localWatch.active || localWatch.checking || !localWatch.dirHandle) return;
      localWatch.checking = true;
      try {
        const scanned = await readDirectoryFiles(localWatch.dirHandle);
        const changed = [];
        for (const item of scanned) {
          const stamp = item.file.lastModified + ":" + item.file.size;
          if (localWatch.snapshots.get(item.path) !== stamp) {
            changed.push(item);
            localWatch.snapshots.set(item.path, stamp);
          }
        }
        if (changed.length > 0) {
          const pyList = [];
          let cfgText = null;
          for (const item of scanned) {
            const text = await item.file.text();
            if (item.path === "config.json" || item.path.endsWith("/config.json")) {
              cfgText = text;
            } else if (item.path.endsWith(".py")) {
              pyList.push({ path: item.path, content: text });
            }
          }
          if (pyList.length) {
            if (pyList.length === 1 && !pyList[0].path.includes("/")) {
              studioState.app_name = pyList[0].path.replace(/\.py$/i, "");
            } else {
              studioState.app_name = localWatch.dirName.replace(/[^A-Za-z0-9_-]/g, "_").slice(0, 48) || studioState.app_name;
            }
            studioState.files = pyList;
          }
          if (cfgText !== null) studioState.base_config_text = cfgText;
          studioState.source_meta = { source: "local_folder", folder: localWatch.dirName };
          syncStudioInputsFromState();
          scheduleDraftSave();
          appendLogEntry(
            "watch",
            "LOCAL WATCH",
            "watch",
            "Detected save in " + changed.map((c) => c.path).join(", ") + " -> auto-deploying..."
          );
          await runBulkDeploy();
        }
      } catch (err) {
        appendLogEntry("watch", "LOCAL WATCH", "warn", "Folder poll error: " + err.message);
        stopLocalWatch();
      } finally {
        localWatch.checking = false;
      }
    }

    async function startLocalWatch() {
      if (typeof global.showDirectoryPicker !== "function") {
        alert("Watch Folder requires Chromium (Chrome/Edge) over HTTPS or localhost.");
        return;
      }
      try {
        const handle = await global.showDirectoryPicker({ mode: "read" });
        stopLocalWatch();
        localWatch.active = true;
        localWatch.dirHandle = handle;
        localWatch.dirName = handle.name || "local";
        localWatch.snapshots.clear();
        if ($("local-watch-btn")) {
          $("local-watch-btn").textContent = "Stop Folder Watch";
          $("local-watch-btn").classList.add("btn-live-on");
        }
        updateWatcherBanner();
        appendLogEntry("watch", "LOCAL WATCH", "watch", "Watching local folder '" + localWatch.dirName + "'");
        await pollLocalFolderTick();
        localWatch.timer = setInterval(pollLocalFolderTick, 800);
      } catch (err) {
        if (err && err.name !== "AbortError") {
          appendLogEntry("watch", "LOCAL WATCH", "warn", err.message);
        }
      }
    }

    // --- Wire Event Listeners ---
    if ($("apps-banner-close")) {
      $("apps-banner-close").addEventListener("click", hideMixedBanner);
    }

    const savedProv = loadJson(PROV_KEY, null);
    if ($("apps-fleet-key") && savedProv && savedProv.ota_key) {
      $("apps-fleet-key").value = savedProv.ota_key;
    }
    if ($("apps-key-toggle") && $("apps-fleet-key")) {
      $("apps-key-toggle").addEventListener("click", () => {
        const pw = $("apps-fleet-key").type === "password";
        $("apps-fleet-key").type = pw ? "text" : "password";
        $("apps-key-toggle").textContent = pw ? "Hide" : "Show";
      });
    }

    const savedSub = loadJson(SUBNET_KEY, null) || (() => {
      try { return localStorage.getItem(SUBNET_KEY); } catch (_e) { return null; }
    })();
    if (savedSub) syncSubnetUi(savedSub, "");
    if (typeof OTA.detectLocalSubnetViaWebRtc === "function") {
      OTA.detectLocalSubnetViaWebRtc(1200).then((sub) => {
        if (sub && !subnetTouched && fleetMap.size === 0) syncSubnetUi(sub, "PC IP");
      });
    }

    if ($("apps-scan-btn")) {
      $("apps-scan-btn").addEventListener("click", async () => {
        if (scanAbortCtrl) scanAbortCtrl.abort();
        scanAbortCtrl = new AbortController();
        const signal = scanAbortCtrl.signal;
        $("apps-scan-btn").style.display = "none";
        if ($("apps-stop-btn")) {
          $("apps-stop-btn").style.display = "";
          $("apps-stop-btn").disabled = false;
        }
        let mixedErr = false;
        try {
          const saved = (loadJson(DEVICES_KEY, []) || []).map((h) => h.host);
          const catalogHosts = Array.isArray(global.PYLOT_CATALOG_BOARDS)
            ? OTA.defaultMdnsHosts(global.PYLOT_CATALOG_BOARDS)
            : ["pylotos.local", "pylot-cardputer-adv.local", "pylot-core2.local", "pylot-cores3.local"];
          await Promise.all(
            Array.from(new Set([...saved, ...catalogHosts])).map(async (h) => {
              if (signal.aborted) return;
              try {
                upsertDevice(await OTA.probeDevice(h, OTA.DEFAULT_PORT, 1800, signal));
              } catch (err) {
                if (err && err.likelyMixedContent) mixedErr = true;
              }
            })
          );
          const prefix = OTA.normalizeSubnetPrefix(($("apps-subnet") && $("apps-subnet").value) || "192.168.1");
          syncSubnetUi(prefix);
          if (!signal.aborted) {
            await OTA.scanSubnet(prefix, {
              port: OTA.DEFAULT_PORT,
              concurrency: 16,
              timeoutMs: 1800,
              signal,
              onDevice: upsertDevice,
              onProgress: (done, total) => {
                if ($("apps-scan-status")) {
                  $("apps-scan-status").textContent =
                    "Scanning " + prefix + ".1..254 (" + done + "/" + total + ") — " + fleetMap.size + " online";
                }
              },
            });
          }
          if ($("apps-scan-status")) {
            $("apps-scan-status").textContent = "Scan complete: " + fleetMap.size + " PylotOS device(s) found.";
          }
        } catch (err) {
          if ($("apps-scan-status")) $("apps-scan-status").textContent = "Scan notice: " + err.message;
        } finally {
          if (mixedErr) showMixedBannerIfBlocked();
          $("apps-scan-btn").style.display = "";
          if ($("apps-stop-btn")) {
            $("apps-stop-btn").style.display = "none";
            $("apps-stop-btn").disabled = true;
          }
        }
      });
    }

    if ($("apps-stop-btn")) {
      $("apps-stop-btn").addEventListener("click", () => {
        if (scanAbortCtrl) scanAbortCtrl.abort();
      });
    }

    if ($("apps-add-btn") && $("apps-manual-host")) {
      const addHost = async () => {
        const parsed = OTA.cleanHostInput($("apps-manual-host").value);
        if (!parsed.host) return;
        try {
          const info = await OTA.probeDevice(parsed.host, parsed.port, 2500);
          const added = upsertDevice(info);
          $("apps-manual-host").value = "";
          if (added) selectInspectedDevice(deviceKey(added));
        } catch (err) {
          if (err && err.likelyMixedContent) showMixedBannerIfBlocked();
          if ($("apps-scan-status")) $("apps-scan-status").textContent = "Could not reach " + parsed.host + ": " + err.message;
        }
      };
      $("apps-add-btn").addEventListener("click", addHost);
      $("apps-manual-host").addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          addHost();
        }
      });
    }

    if ($("apps-sel-all")) {
      $("apps-sel-all").addEventListener("click", () => {
        visibleDevices().forEach((d) => {
          if (!d._busy) d._selected = true;
        });
        renderFleetTable();
      });
    }
    if ($("apps-master-chk")) {
      $("apps-master-chk").addEventListener("change", () => {
        visibleDevices().forEach((d) => {
          if (!d._busy) d._selected = $("apps-master-chk").checked;
        });
        renderFleetTable();
      });
    }
    if ($("apps-clear-btn")) {
      $("apps-clear-btn").addEventListener("click", () => {
        toggleLcdStream(false);
        fleetMap.clear();
        deviceApps.clear();
        saveFleetHosts();
        renderGroupBar();
        renderFleetTable();
        refreshInspectedSelect();
        renderOverridesMatrix();
      });
    }

    document.querySelectorAll("[data-studio-tab]").forEach((btn) => {
      btn.addEventListener("click", () => setStudioTab(btn.dataset.studioTab));
    });

    if ($("studio-app-name")) {
      $("studio-app-name").addEventListener("input", () => {
        studioState.app_name = $("studio-app-name").value.trim();
        if (studioState.files.length === 1 && !studioState.files[0].path.includes("/") && studioState.app_name) {
          studioState.files[0].path = studioState.app_name + ".py";
          renderFileTabs();
        }
        scheduleDraftSave();
      });
    }

    if ($("studio-code-editor")) {
      const ed = $("studio-code-editor");
      ed.addEventListener("input", saveActiveCodeBuffer);
      ed.addEventListener("keydown", (ev) => {
        if (ev.key === "Tab") {
          ev.preventDefault();
          const start = ed.selectionStart;
          const end = ed.selectionEnd;
          ed.value = ed.value.slice(0, start) + "    " + ed.value.slice(end);
          ed.selectionStart = ed.selectionEnd = start + 4;
          saveActiveCodeBuffer();
        } else if ((ev.ctrlKey || ev.metaKey) && (ev.key === "s" || ev.key === "Enter")) {
          ev.preventDefault();
          runBulkDeploy();
        }
      });
      ed.addEventListener("dragover", (ev) => ev.preventDefault());
      ed.addEventListener("drop", async (ev) => {
        ev.preventDefault();
        const file = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
        if (!file) return;
        const text = await file.text();
        if (file.name.endsWith(".pylot-app.json")) {
          Object.assign(studioState, Apps.importAppBundle(text), {
            base_config_text: JSON.stringify(Apps.importAppBundle(text).base_config, null, 2),
          });
          activeFileIdx = 0;
          syncStudioInputsFromState();
        } else if (file.name.endsWith(".json")) {
          studioState.base_config_text = text;
          syncStudioInputsFromState();
          setStudioTab("base");
        } else {
          studioState.app_name = file.name.replace(/\.py$/i, "");
          studioState.files[activeFileIdx] = { path: file.name, content: text };
          syncStudioInputsFromState();
        }
      });
    }

    if ($("studio-base-editor")) {
      $("studio-base-editor").addEventListener("input", () => {
        studioState.base_config_text = $("studio-base-editor").value;
        validateBaseEditor();
        scheduleDraftSave();
        if (activeStudioTab === "preview") renderResolvedPreview();
      });
    }

    if ($("studio-format-base")) {
      $("studio-format-base").addEventListener("click", () => {
        try {
          studioState.base_config_text = JSON.stringify(parseBaseConfigSafe(), null, 2);
          $("studio-base-editor").value = studioState.base_config_text;
          validateBaseEditor();
          scheduleDraftSave();
        } catch (_e) {}
      });
    }

    document.querySelectorAll(".var-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        const ed = $("studio-base-editor");
        if (!ed) return;
        const tok = chip.dataset.var || "";
        const pos = ed.selectionStart || ed.value.length;
        ed.value = ed.value.slice(0, pos) + tok + ed.value.slice(ed.selectionEnd || pos);
        studioState.base_config_text = ed.value;
        validateBaseEditor();
        scheduleDraftSave();
      });
    });

    async function fetchTextWithFallback(urls) {
      let lastErr = new Error("Failed to fetch example");
      for (const u of urls) {
        try {
          const resp = await fetch(u, { mode: "cors", cache: "no-store" });
          if (resp.ok) return await resp.text();
          lastErr = new Error("HTTP " + resp.status + " fetching " + u);
        } catch (err) {
          lastErr = err;
        }
      }
      throw lastErr;
    }

    function setSdkImportBanner(msg, showDeploy) {
      const ban = $("sdk-import-banner");
      const txt = $("sdk-import-text");
      const btn = $("sdk-import-deploy-btn");
      if (!ban || !txt) return;
      if (!msg) {
        ban.style.display = "none";
        return;
      }
      txt.textContent = msg;
      if (btn) btn.style.display = showDeploy ? "" : "none";
      ban.style.display = "flex";
    }

    async function loadSdkExample(fname, opts) {
      const o = opts || {};
      const clean = String(fname || "").trim().replace(/^.*\//, "");
      if (!/^[A-Za-z0-9_-]+\.py$/.test(clean)) {
        setSdkImportBanner("Invalid SDK example filename: " + clean, false);
        return false;
      }
      const appName = clean.replace(/\.py$/i, "");
      setSdkImportBanner("Loading official SDK example '" + clean + "' ...", false);
      try {
        const urls = o.overrideUrl
          ? [o.overrideUrl]
          : [
              "https://raw.githubusercontent.com/PylotOS/pylotos-sdk/main/examples/" + encodeURIComponent(clean),
              "https://sdk.pylotos.org/examples/" + encodeURIComponent(clean),
            ];
        const code = await fetchTextWithFallback(urls);
        studioState.app_name = appName;
        studioState.files = [{ path: clean, content: code }];
        studioState.base_config_text = "{}";
        studioState.run_after_deploy = o.autorun !== false;
        studioState.rollback_guard = true;
        studioState.source_meta = { source: "sdk_example", file: clean };
        activeFileIdx = 0;
        syncStudioInputsFromState();
        setStudioTab("code");
        updateSourceBadge();
        scheduleDraftSave();
        const sel = $("studio-template");
        if (sel && sel.querySelector('option[value="sdk:' + clean + '"]')) {
          sel.value = "sdk:" + clean;
        }
        setSdkImportBanner("Loaded official SDK example '" + appName + "' — click Deploy & Run Now!", true);
        return true;
      } catch (err) {
        setSdkImportBanner("Failed to load '" + clean + "': " + (err && err.message ? err.message : String(err)), false);
        return false;
      }
    }

    if ($("sdk-import-deploy-btn")) {
      $("sdk-import-deploy-btn").addEventListener("click", () => {
        if (fleetMap.size === 0) {
          setSdkImportBanner("No LAN board detected yet — click Scan Subnet or enter your board IP above, then Deploy.", true);
          return;
        }
        const selected = Array.from(fleetMap.values()).filter((d) => d._selected && !d._busy);
        if (selected.length === 0) {
          const first = fleetMap.values().next().value;
          if (first) {
            first._selected = true;
            renderFleetTable();
          }
        }
        runBulkDeploy();
      });
    }

    if ($("studio-load-tpl")) {
      $("studio-load-tpl").addEventListener("click", () => {
        const key = ($("studio-template") && $("studio-template").value) || "fleet_telemetry_demo";
        if (key.startsWith("sdk:")) {
          loadSdkExample(key.slice(4), { autorun: true });
          return;
        }
        const tpl = Apps.STARTER_TEMPLATES[key];
        if (!tpl) return;
        studioState.app_name = tpl.app_name;
        studioState.files = tpl.files.map((f) => Object.assign({}, f));
        studioState.base_config_text = JSON.stringify(tpl.base_config || {}, null, 2);
        studioState.source_meta = null;
        activeFileIdx = 0;
        syncStudioInputsFromState();
        updateSourceBadge();
        setSdkImportBanner("", false);
        scheduleDraftSave();
      });
    }

    if ($("studio-add-file-btn")) {
      $("studio-add-file-btn").addEventListener("click", () => {
        const base = Apps.validateAppName(studioState.app_name).name || "my_app";
        if (studioState.files.length === 1 && !studioState.files[0].path.includes("/")) {
          studioState.files[0].path = base + "/main.py";
        }
        const rel = prompt("Enter module filename inside /apps/" + base + "/ (e.g. helper.py):");
        if (!rel) return;
        const clean = rel.trim().replace(/^\/+/, "");
        const fullRel = clean.includes("/") ? clean : base + "/" + clean;
        studioState.files.push({ path: fullRel, content: "# Helper module\n" });
        activeFileIdx = studioState.files.length - 1;
        syncStudioInputsFromState();
        scheduleDraftSave();
      });
    }

    if ($("studio-del-file-btn")) {
      $("studio-del-file-btn").addEventListener("click", () => {
        if (studioState.files.length <= 1) return;
        studioState.files.splice(activeFileIdx, 1);
        activeFileIdx = Math.max(0, activeFileIdx - 1);
        syncStudioInputsFromState();
        scheduleDraftSave();
      });
    }

    if ($("studio-file-in")) {
      $("studio-file-in").addEventListener("change", async () => {
        const files = Array.from($("studio-file-in").files || []);
        if (!files.length) return;
        const loaded = [];
        for (const f of files) {
          const text = await f.text();
          if (f.name.endsWith(".pylot-app.json")) {
            const b = Apps.importAppBundle(text);
            studioState.app_name = b.app_name;
            studioState.files = b.files;
            studioState.base_config_text = JSON.stringify(b.base_config, null, 2);
            studioState.device_overrides = b.device_overrides;
            activeFileIdx = 0;
            syncStudioInputsFromState();
            scheduleDraftSave();
            return;
          }
          if (f.name.endsWith(".json") && files.length === 1) {
            studioState.base_config_text = text;
            syncStudioInputsFromState();
            setStudioTab("base");
            scheduleDraftSave();
            return;
          }
          loaded.push({ path: f.name, content: text });
        }
        if (loaded.length === 1) {
          studioState.app_name = loaded[0].path.replace(/\.py$/i, "");
        }
        studioState.files = loaded;
        activeFileIdx = 0;
        syncStudioInputsFromState();
        scheduleDraftSave();
      });
    }

    if ($("studio-export-btn")) {
      $("studio-export-btn").addEventListener("click", () => {
        saveActiveCodeBuffer();
        const bundle = Apps.exportAppBundle({
          app_name: studioState.app_name,
          files: studioState.files,
          base_config: safeBaseObj(),
          device_overrides: studioState.device_overrides,
          deploy_mode: studioState.deploy_mode,
          run_after_deploy: studioState.run_after_deploy,
          rollback_guard: studioState.rollback_guard,
          autostart: studioState.autostart,
        });
        const url = URL.createObjectURL(new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" }));
        const a = document.createElement("a");
        a.href = url;
        a.download = bundle.app_name + ".pylot-app.json";
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
      });
    }

    if ($("studio-import-btn") && $("studio-file-in")) {
      $("studio-import-btn").addEventListener("click", () => $("studio-file-in").click());
    }

    if ($("studio-pull-all-cfg")) {
      $("studio-pull-all-cfg").addEventListener("click", async () => {
        const devs = Array.from(fleetMap.values());
        await OTA.runFleetBatch(
          devs,
          async (dev) => {
            const pulled = await Apps.pullConfigFromDevice(dev, studioState.app_name, getFleetKey());
            const k = deviceKey(dev);
            studioState.device_overrides[k] = pulled;
            if (!studioState._rawOverrides) studioState._rawOverrides = {};
            studioState._rawOverrides[k] = JSON.stringify(pulled, null, 2);
          },
          { concurrency: 3 }
        );
        scheduleDraftSave();
        renderOverridesMatrix();
        renderResolvedPreview();
      });
    }

    ["studio-deploy-mode", "studio-opt-run", "studio-opt-guard", "studio-opt-auto"].forEach((id) => {
      const el = $(id);
      if (!el) return;
      el.addEventListener("change", () => {
        studioState.deploy_mode = $("studio-deploy-mode").value;
        studioState.run_after_deploy = $("studio-opt-run").checked;
        studioState.rollback_guard = $("studio-opt-guard").checked;
        studioState.autostart = $("studio-opt-auto").checked;
        scheduleDraftSave();
      });
    });

    if ($("studio-deploy-btn")) $("studio-deploy-btn").addEventListener("click", runBulkDeploy);

    if ($("studio-run-sel-btn")) {
      $("studio-run-sel-btn").addEventListener("click", async () => {
        const targets = Array.from(fleetMap.values()).filter((d) => d._selected && !d._busy);
        const appName = Apps.validateAppName(studioState.app_name).name;
        await OTA.runFleetBatch(targets, async (dev) => {
          await Apps.runApp(dev, appName, getFleetKey());
          dev._msg = "Started " + appName;
          dev._state = "done";
          renderFleetTable();
          if (deviceKey(dev) === inspectedKey) await refreshInspectorApps(dev);
        });
      });
    }

    if ($("studio-stop-sel-btn")) {
      $("studio-stop-sel-btn").addEventListener("click", async () => {
        const targets = Array.from(fleetMap.values()).filter((d) => d._selected && !d._busy);
        await OTA.runFleetBatch(targets, async (dev) => {
          await Apps.stopApp(dev, getFleetKey());
          dev._msg = "Stopped";
          if (dev.apps_summary) dev.apps_summary.running = null;
          renderFleetTable();
          if (deviceKey(dev) === inspectedKey) await refreshInspectorApps(dev);
        });
      });
    }

    if ($("studio-preview-dev")) {
      $("studio-preview-dev").addEventListener("change", renderResolvedPreview);
    }

    if ($("insp-device-sel")) {
      $("insp-device-sel").addEventListener("change", () => selectInspectedDevice($("insp-device-sel").value));
    }
    if ($("insp-refresh-btn")) {
      $("insp-refresh-btn").addEventListener("click", () => {
        const d = fleetMap.get(inspectedKey);
        if (d) refreshInspectorApps(d);
      });
    }
    if ($("insp-lcd-stream-btn")) {
      $("insp-lcd-stream-btn").addEventListener("click", () => toggleLcdStream(!lcdStreamActive));
    }
    if ($("insp-lcd-shot-btn")) {
      $("insp-lcd-shot-btn").addEventListener("click", () => fetchOneLcdFrame(true));
    }
    document.querySelectorAll(".insp-key-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const d = fleetMap.get(inspectedKey);
        if (!d) return;
        await OTA.sendDisplayKey(d, btn.dataset.key);
        setTimeout(() => fetchOneLcdFrame(true), 80);
      });
    });

    if ($("insp-logs-refresh")) {
      $("insp-logs-refresh").addEventListener("click", () => pollInspectedLogs(true));
    }
    if ($("insp-logs-clear") && $("insp-logs-pre")) {
      $("insp-logs-clear").addEventListener("click", () => {
        logEntries.length = 0;
        $("insp-logs-pre").innerHTML = "";
      });
    }
    if ($("insp-logs-download")) {
      $("insp-logs-download").addEventListener("click", () => {
        const txt = logEntries
          .map((e) => e.ts + " [" + e.label + "] [" + e.level + "] " + e.text)
          .join("\n");
        const url = URL.createObjectURL(new Blob([txt], { type: "text/plain" }));
        const a = document.createElement("a");
        a.href = url;
        a.download = "pylotos-fleet-" + new Date().toISOString().replace(/[:.]/g, "-") + ".log";
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
      });
    }
    ["logs-level-sel", "logs-filter-input"].forEach((id) => {
      if ($(id)) $(id).addEventListener("input", renderLogsConsole);
    });
    if ($("logs-scope-sel")) {
      $("logs-scope-sel").addEventListener("change", () => pollInspectedLogs(true));
    }
    if ($("insp-logs-poll-chk")) {
      $("insp-logs-poll-chk").addEventListener("change", () => {
        if ($("insp-logs-poll-chk").checked) pollInspectedLogs(false);
        else clearTimeout(logPollTimer);
      });
    }
    if ($("devhooks-refresh-btn")) {
      $("devhooks-refresh-btn").addEventListener("click", () => refreshDevHooks(true));
    }
    if ($("devhooks-poll-chk")) {
      $("devhooks-poll-chk").addEventListener("change", () => {
        if ($("devhooks-poll-chk").checked) refreshDevHooks(false);
        else clearTimeout(statePollTimer);
      });
    }

    // GitHub & Watchers UI listeners
    loadGhPatInitial();
    renderSavedGhRepos();
    if ($("gh-pat-toggle") && $("gh-pat-input")) {
      $("gh-pat-toggle").addEventListener("click", () => {
        const pw = $("gh-pat-input").type === "password";
        $("gh-pat-input").type = pw ? "text" : "password";
        $("gh-pat-toggle").textContent = pw ? "Hide" : "Show";
      });
    }
    if ($("gh-pat-input")) $("gh-pat-input").addEventListener("change", persistGhPat);
    if ($("gh-pat-remember")) $("gh-pat-remember").addEventListener("change", persistGhPat);
    if ($("gh-pat-clear")) {
      $("gh-pat-clear").addEventListener("click", () => {
        if ($("gh-pat-input")) $("gh-pat-input").value = "";
        persistGhPat();
      });
    }
    if ($("gh-saved-repos")) {
      $("gh-saved-repos").addEventListener("change", () => {
        const slug = $("gh-saved-repos").value;
        if (slug && $("gh-repo-input")) {
          $("gh-repo-input").value = slug;
          connectGitHubRepo(slug);
        }
      });
    }
    if ($("gh-del-repo-btn") && $("gh-saved-repos")) {
      $("gh-del-repo-btn").addEventListener("click", () => {
        const slug = $("gh-saved-repos").value || ($("gh-repo-input") && $("gh-repo-input").value.trim());
        if (!slug) return;
        const idx = savedGhRepos.indexOf(slug);
        if (idx >= 0) savedGhRepos.splice(idx, 1);
        saveJson(GH_REPOS_KEY, savedGhRepos);
        renderSavedGhRepos();
      });
    }
    if ($("gh-connect-btn") && $("gh-repo-input")) {
      $("gh-connect-btn").addEventListener("click", () => connectGitHubRepo($("gh-repo-input").value));
      $("gh-repo-input").addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          connectGitHubRepo($("gh-repo-input").value);
        }
      });
    }
    if ($("gh-ref-select")) {
      $("gh-ref-select").addEventListener("change", () => selectGhRef($("gh-ref-select").value));
    }
    if ($("gh-commit-select")) {
      $("gh-commit-select").addEventListener("change", async () => {
        ghSession.commit = $("gh-commit-select").value;
        await refreshGhSubfolders();
      });
    }
    if ($("gh-subpath-select")) {
      $("gh-subpath-select").addEventListener("change", () => {
        ghSession.subpath = $("gh-subpath-select").value;
      });
    }
    if ($("gh-load-btn")) {
      $("gh-load-btn").addEventListener("click", async () => {
        try {
          await applyGitHubCommit(ghSession.owner, ghSession.repo, ghSession.ref, ghSession.commit, ghSession.subpath, false);
          setStudioTab("code");
        } catch (err) {
          alert("GitHub load failed: " + err.message);
        }
      });
    }
    if ($("gh-load-deploy-btn")) {
      $("gh-load-deploy-btn").addEventListener("click", async () => {
        try {
          await applyGitHubCommit(ghSession.owner, ghSession.repo, ghSession.ref, ghSession.commit, ghSession.subpath, true);
        } catch (err) {
          alert("GitHub deploy failed: " + err.message);
        }
      });
    }
    if ($("gh-watch-btn")) {
      $("gh-watch-btn").addEventListener("click", () => {
        if (gitWatch.active) stopGitWatch();
        else startGitWatch();
      });
    }
    if ($("local-watch-btn")) {
      if (typeof global.showDirectoryPicker !== "function") {
        $("local-watch-btn").disabled = true;
        $("local-watch-btn").title = "Requires Chromium (Chrome/Edge) over HTTPS or localhost";
      } else {
        $("local-watch-btn").addEventListener("click", () => {
          if (localWatch.active) stopLocalWatch();
          else startLocalWatch();
        });
      }
    }
    if ($("studio-watcher-stop-btn")) {
      $("studio-watcher-stop-btn").addEventListener("click", () => {
        stopGitWatch();
        stopLocalWatch();
      });
    }
    if ($("apps-sel-outdated-commit")) {
      $("apps-sel-outdated-commit").addEventListener("click", async () => {
        const m = studioState.source_meta;
        if (!GH || !m || !m.commit) return;
        const appName = Apps.validateAppName(studioState.app_name).name || studioState.app_name;
        const vis = visibleDevices();
        await Promise.all(
          vis.map(async (dev) => {
            const k = deviceKey(dev);
            if (!deviceApps.has(k)) {
              try {
                deviceApps.set(k, await Apps.listApps(dev));
              } catch (_e) {}
            }
            const inv = deviceApps.get(k);
            const drift = GH.isDeviceCommitOutdated(inv, appName, m.repo, m.commit);
            if (!dev._busy) dev._selected = Boolean(drift.outdated);
          })
        );
        renderFleetTable();
      });
    }

    async function readInspectedDeviceGit() {
      const dev = fleetMap.get(inspectedKey);
      if (!dev) return;
      try {
        const st = await Apps.getDeviceGitStatus(dev);
        if ($("dev-git-enabled")) $("dev-git-enabled").checked = Boolean(st.enabled);
        if ($("dev-git-boot")) $("dev-git-boot").checked = Boolean(st.on_boot);
        if ($("dev-git-merge")) $("dev-git-merge").checked = Boolean(st.merge_cfg);
        if ($("dev-git-autorun")) $("dev-git-autorun").checked = Boolean(st.auto_run);
        if ($("dev-git-interval")) $("dev-git-interval").value = String(st.interval_s !== undefined ? st.interval_s : 300);
        if ($("dev-git-status-lbl")) {
          const tokTag = st.has_token ? " | token saved" : "";
          const cTag = st.last_commit ? " @" + String(st.last_commit).slice(0, 7) : "";
          $("dev-git-status-lbl").textContent = (st.enabled ? "ON: " + (st.repo || "-") : "OFF") + cTag + tokTag + " (" + st.last_status + ")";
          $("dev-git-status-lbl").className = st.enabled ? "apps-badge run" : "apps-badge";
        }
      } catch (err) {
        if ($("dev-git-status-lbl")) {
          $("dev-git-status-lbl").textContent = err.message;
          $("dev-git-status-lbl").className = "apps-badge stale";
        }
      }
    }

    if ($("dev-git-status-btn")) {
      $("dev-git-status-btn").addEventListener("click", readInspectedDeviceGit);
    }

    if ($("dev-git-save-btn")) {
      $("dev-git-save-btn").addEventListener("click", async () => {
        const targets = Array.from(fleetMap.values()).filter((d) => d._selected && !d._busy);
        if (!targets.length) return;
        const repoVal = ghSession.slug || ($("gh-repo-input") && $("gh-repo-input").value.trim()) || "";
        const refVal = ghSession.ref || ($("gh-ref-select") && $("gh-ref-select").value) || "main";
        const subVal = ghSession.subpath || ($("gh-subpath-select") && $("gh-subpath-select").value) || "";
        const appName = Apps.validateAppName(studioState.app_name).name || "";
        const payload = {
          enabled: Boolean($("dev-git-enabled") && $("dev-git-enabled").checked),
          on_boot: Boolean(!$("dev-git-boot") || $("dev-git-boot").checked),
          merge_cfg: Boolean(!$("dev-git-merge") || $("dev-git-merge").checked),
          auto_run: Boolean(!$("dev-git-autorun") || $("dev-git-autorun").checked),
          interval_s: parseInt(($("dev-git-interval") && $("dev-git-interval").value) || "300", 10) || 0,
          ref: refVal,
          subpath: subVal,
          app: appName,
        };
        if (repoVal) payload.repo = repoVal;
        if ($("dev-git-send-pat") && $("dev-git-send-pat").checked && getGhPat()) {
          payload.gh_token = getGhPat();
        }
        await OTA.runFleetBatch(
          targets,
          async (dev) => {
            const res = await Apps.configureDeviceGit(dev, payload, getFleetKey());
            dev._msg = res.enabled ? "Git Auto-Pull ON" : "Git Auto-Pull OFF";
            dev._state = "done";
            appendLogEntry(deviceKey(dev), boardShortLabel(dev), "watch", "Saved Device Git Auto-Pull policy (" + (res.repo || "-") + "@" + res.ref + ")");
            renderFleetTable();
          },
          { concurrency: 3 }
        );
        readInspectedDeviceGit();
      });
    }

    if ($("dev-git-clear-pat")) {
      $("dev-git-clear-pat").addEventListener("click", async () => {
        const targets = Array.from(fleetMap.values()).filter((d) => d._selected && !d._busy);
        if (!targets.length) return;
        await OTA.runFleetBatch(targets, async (dev) => {
          await Apps.configureDeviceGit(dev, { clear_token: true }, getFleetKey());
          appendLogEntry(deviceKey(dev), boardShortLabel(dev), "info", "Cleared device NVS gh_token");
        });
        readInspectedDeviceGit();
      });
    }

    if ($("dev-git-sync-btn")) {
      $("dev-git-sync-btn").addEventListener("click", async () => {
        const targets = Array.from(fleetMap.values()).filter((d) => d._selected && !d._busy);
        if (!targets.length) return;
        await OTA.runFleetBatch(targets, async (dev) => {
          dev._busy = true;
          dev._state = "busy";
          dev._msg = "Pulling from GitHub TLS...";
          renderFleetTable();
          try {
            const res = await Apps.triggerDeviceGitSync(dev, true, getFleetKey());
            dev._state = "done";
            dev._msg = res.updated ? "Synced @" + String(res.commit || "").slice(0, 7) : "Up to date";
            appendLogEntry(deviceKey(dev), boardShortLabel(dev), "watch", "Device Git pull: " + JSON.stringify(res));
            if (deviceKey(dev) === inspectedKey) await refreshInspectorApps(dev);
          } catch (err) {
            dev._state = "error";
            dev._msg = err.message;
          } finally {
            dev._busy = false;
            renderFleetTable();
          }
        });
        readInspectedDeviceGit();
      });
    }

    // Boot UI & auto-probe saved hosts + mDNS + ?device=
    syncStudioInputsFromState();
    setStudioTab("code");
    renderGroupBar();
    renderFleetTable();
    updateWatcherBanner();

    const urlParams = new URLSearchParams(global.location.search);
    const queryDev = urlParams.get("device") || "";
    const querySdkExample = urlParams.get("sdk_example") || "";
    const queryImportUrl = urlParams.get("import_url") || "";
    const queryAutorun = urlParams.get("autorun") !== "0";
    if (querySdkExample) {
      loadSdkExample(querySdkExample, { autorun: queryAutorun });
    } else if (
      queryImportUrl &&
      /^https:\/\/(raw\.githubusercontent\.com\/PylotOS\/|sdk\.pylotos\.org\/examples\/)[A-Za-z0-9_./-]+\.py$/i.test(
        queryImportUrl
      )
    ) {
      const hintName = urlParams.get("app") || queryImportUrl.split("/").pop() || "imported_app.py";
      const fileName = hintName.endsWith(".py") ? hintName : hintName + ".py";
      loadSdkExample(fileName, { autorun: queryAutorun, overrideUrl: queryImportUrl });
    }
    const autoHosts = Array.from(
      new Set([
        ...(queryDev ? [queryDev] : []),
        ...(loadJson(DEVICES_KEY, []) || []).map((h) => h.host),
        "pylotos.local",
        "pylot-cardputer-adv.local",
        "pylot-core2.local",
        "pylot-cores3.local",
      ])
    );
    Promise.all(
      autoHosts.map(async (h) => {
        try {
          return upsertDevice(await OTA.probeDevice(h, OTA.DEFAULT_PORT, 1800));
        } catch (_e) {
          return null;
        }
      })
    ).then(() => {
      if (fleetMap.size > 0 && $("apps-scan-status")) {
        $("apps-scan-status").textContent = "Auto-discovered " + fleetMap.size + " PylotOS device(s) on LAN.";
      }
      if (inspectedKey && fleetMap.has(inspectedKey)) {
        refreshInspectorApps(fleetMap.get(inspectedKey));
        refreshDevHooks(false);
        pollInspectedLogs(false);
      }
    });
  });
})(typeof window !== "undefined" ? window : globalThis);
