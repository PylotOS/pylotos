/* PylotOS GitHub Repository Source & ETag Commit Watcher (`window.PylotGitHub`).
 *
 * Pure browser-side GitHub REST API v3 client supporting:
 * - Public and private repos (via user-supplied browser PAT sent only to api.github.com).
 * - Branch / Tag / Commit SHA selection + subfolder discovery for PylotOS `/apps`.
 * - Conditional `If-None-Match` (ETag) polling (`304 Not Modified` = 0 rate-limit cost).
 * - Commit drift comparison against `/api/apps/list` device `.meta` provenance.
 */
(function (global) {
  "use strict";

  const GITHUB_API = "https://api.github.com";

  function getFetch(fetchImpl) {
    if (typeof fetchImpl === "function") return fetchImpl;
    if (typeof global.fetch === "function") return global.fetch.bind(global);
    throw new Error("Fetch API unavailable");
  }

  function decodeBase64Utf8(b64) {
    const clean = String(b64 || "").replace(/\s+/g, "");
    if (!clean) return "";
    if (typeof global.atob === "function") {
      const bin = global.atob(clean);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) {
        bytes[i] = bin.charCodeAt(i);
      }
      if (typeof TextDecoder === "function") {
        return new TextDecoder("utf-8").decode(bytes);
      }
      let out = "";
      for (let i = 0; i < bytes.length; i++) out += String.fromCharCode(bytes[i]);
      return out;
    }
    if (typeof Buffer !== "undefined") {
      return Buffer.from(clean, "base64").toString("utf8");
    }
    throw new Error("No base64 decoder available");
  }

  function parseRepoInput(raw) {
    const trimmed = String(raw || "").trim();
    if (!trimmed) {
      return { ok: false, error: "Enter owner/repo or a GitHub URL" };
    }

    let pathPart = "";
    const sshMatch = trimmed.match(/^git@github\.com:([^#?\s]+)$/i);
    if (sshMatch) {
      pathPart = sshMatch[1];
    } else if (/^https?:\/\//i.test(trimmed)) {
      try {
        const u = new URL(trimmed);
        if (!/^(www\.)?github\.com$/i.test(u.hostname)) {
          return { ok: false, error: "Only github.com repositories are supported" };
        }
        pathPart = u.pathname;
      } catch (_e) {
        return { ok: false, error: "Invalid GitHub URL" };
      }
    } else {
      pathPart = trimmed.replace(/^github\.com\//i, "");
    }

    const segs = pathPart
      .replace(/^\/+|\/+$/g, "")
      .split("/")
      .filter(Boolean);
    if (segs.length < 2) {
      return { ok: false, error: "Expected owner/repo format" };
    }

    const owner = segs[0];
    const repo = segs[1].replace(/\.git$/i, "");
    if (!/^[A-Za-z0-9_.-]+$/.test(owner) || !/^[A-Za-z0-9_.-]+$/.test(repo)) {
      return { ok: false, error: "Invalid repository owner or name" };
    }

    let hintRef = "";
    let hintSubpath = "";
    if (segs[2] === "tree" && segs.length >= 4) {
      hintRef = decodeURIComponent(segs[3]);
      if (segs.length > 4) {
        hintSubpath = segs.slice(4).map(decodeURIComponent).join("/");
      }
    }

    return {
      ok: true,
      owner,
      repo,
      slug: owner + "/" + repo,
      hintRef,
      hintSubpath,
      error: "",
    };
  }

  function buildHeaders(pat, etag) {
    const headers = {
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
    };
    const token = String(pat || "").trim();
    if (token) {
      headers.Authorization = "Bearer " + token;
    }
    if (etag) {
      headers["If-None-Match"] = String(etag);
    }
    return headers;
  }

  function headerValue(headers, name) {
    if (!headers) return "";
    if (typeof headers.get === "function") {
      return headers.get(name) || headers.get(name.toLowerCase()) || "";
    }
    const lower = name.toLowerCase();
    for (const k of Object.keys(headers)) {
      if (k.toLowerCase() === lower) return headers[k] || "";
    }
    return "";
  }

  async function ghRequestJson(url, pat, etag, fetchImpl) {
    const fn = getFetch(fetchImpl);
    const resp = await fn(url, {
      method: "GET",
      headers: buildHeaders(pat, etag),
      cache: "no-store",
    });
    const outEtag = headerValue(resp.headers, "ETag");
    const rateRemaining = headerValue(resp.headers, "X-RateLimit-Remaining");
    if (resp.status === 304) {
      return { notModified: true, status: 304, data: null, etag: outEtag || etag || "", rateRemaining };
    }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const msg = (data && data.message) ? data.message : "GitHub HTTP " + resp.status;
      const err = new Error(
        resp.status === 404
          ? "Repository or ref not found (add a Personal Access Token for private repos)"
          : resp.status === 403 && rateRemaining === "0"
          ? "GitHub API rate limit exceeded (add a PAT for 5,000 req/hr)"
          : msg
      );
      err.httpStatus = resp.status;
      throw err;
    }
    return { notModified: false, status: resp.status, data, etag: outEtag, rateRemaining };
  }

  function encodePathSegments(pathStr) {
    return String(pathStr || "")
      .split("/")
      .filter(Boolean)
      .map(encodeURIComponent)
      .join("/");
  }

  async function fetchRepoInfo(owner, repo, pat, fetchImpl) {
    const res = await ghRequestJson(
      GITHUB_API + "/repos/" + encodeURIComponent(owner) + "/" + encodeURIComponent(repo),
      pat,
      null,
      fetchImpl
    );
    const d = res.data || {};
    return {
      owner: (d.owner && d.owner.login) || owner,
      repo: d.name || repo,
      default_branch: d.default_branch || "main",
      private: Boolean(d.private),
      description: d.description || "",
      rateRemaining: res.rateRemaining,
    };
  }

  async function fetchRefs(owner, repo, pat, fetchImpl) {
    const base = GITHUB_API + "/repos/" + encodeURIComponent(owner) + "/" + encodeURIComponent(repo);
    const [bRes, tRes] = await Promise.all([
      ghRequestJson(base + "/branches?per_page=100", pat, null, fetchImpl),
      ghRequestJson(base + "/tags?per_page=50", pat, null, fetchImpl).catch(() => ({ data: [] })),
    ]);
    const branches = (Array.isArray(bRes.data) ? bRes.data : []).map((b) => ({
      name: b.name,
      sha: (b.commit && b.commit.sha) || "",
    }));
    const tags = (Array.isArray(tRes.data) ? tRes.data : []).map((t) => ({
      name: t.name,
      sha: (t.commit && t.commit.sha) || "",
    }));
    return { branches, tags };
  }

  async function fetchCommits(owner, repo, ref, pat, limit, fetchImpl) {
    const n = Math.max(1, Math.min(50, Number(limit) || 15));
    const url =
      GITHUB_API +
      "/repos/" +
      encodeURIComponent(owner) +
      "/" +
      encodeURIComponent(repo) +
      "/commits?sha=" +
      encodeURIComponent(ref || "main") +
      "&per_page=" +
      n;
    const res = await ghRequestJson(url, pat, null, fetchImpl);
    const list = Array.isArray(res.data) ? res.data : [];
    return list.map((c) => {
      const sha = String(c.sha || "");
      const msg = String((c.commit && c.commit.message) || "").split("\n")[0];
      const author = (c.commit && c.commit.author && c.commit.author.name) || "";
      const date = (c.commit && c.commit.author && c.commit.author.date) || "";
      return {
        sha,
        short_sha: sha.slice(0, 7),
        message: msg.slice(0, 72),
        author,
        date,
      };
    });
  }

  async function fetchHeadCommit(owner, repo, ref, pat, etag, fetchImpl) {
    const url =
      GITHUB_API +
      "/repos/" +
      encodeURIComponent(owner) +
      "/" +
      encodeURIComponent(repo) +
      "/commits/" +
      encodeURIComponent(ref || "main");
    const res = await ghRequestJson(url, pat, etag, fetchImpl);
    if (res.notModified) {
      return {
        changed: false,
        etag: res.etag,
        rateRemaining: res.rateRemaining,
      };
    }
    const c = res.data || {};
    const sha = String(c.sha || "");
    const msg = String((c.commit && c.commit.message) || "").split("\n")[0];
    const author = (c.commit && c.commit.author && c.commit.author.name) || "";
    const date = (c.commit && c.commit.author && c.commit.author.date) || "";
    return {
      changed: true,
      sha,
      short_sha: sha.slice(0, 7),
      message: msg.slice(0, 72),
      author,
      date,
      etag: res.etag,
      rateRemaining: res.rateRemaining,
    };
  }

  function normalizeSubpath(subpath) {
    return String(subpath || "")
      .replace(/\\/g, "/")
      .replace(/^\/+|\/+$/g, "");
  }

  function extractAppEntriesFromTree(treeItems, subpath) {
    const items = Array.isArray(treeItems) ? treeItems : [];
    const blobs = items.filter((it) => it && it.type === "blob" && typeof it.path === "string");

    const folderSet = new Set([""]);
    for (const b of blobs) {
      if (b.path.endsWith(".py")) {
        const dir = b.path.includes("/") ? b.path.slice(0, b.path.lastIndexOf("/")) : "";
        if (dir) folderSet.add(dir);
      }
    }
    const subfolders = Array.from(folderSet).sort((a, b) => {
      if (a === "") return -1;
      if (b === "") return 1;
      return a.localeCompare(b);
    });

    const cleanSub = normalizeSubpath(subpath);
    const prefix = cleanSub ? cleanSub + "/" : "";
    const pyFiles = [];
    const jsonCandidates = [];

    for (const b of blobs) {
      if (prefix && !b.path.startsWith(prefix)) continue;
      const rel = prefix ? b.path.slice(prefix.length) : b.path;
      // Enforce PylotOS /apps max 1-level path inside selected subfolder (flat files)
      if (!rel || rel.includes("/")) continue;
      const lower = rel.toLowerCase();
      if (lower.endsWith(".py") && !rel.startsWith(".")) {
        pyFiles.push({ name: rel, repoPath: b.path, sha: b.sha || "" });
      } else if (lower.endsWith(".json") && !rel.startsWith(".")) {
        jsonCandidates.push({ name: rel, repoPath: b.path, sha: b.sha || "" });
      }
    }

    pyFiles.sort((a, b) => {
      if (a.name === "main.py") return -1;
      if (b.name === "main.py") return 1;
      return a.name.localeCompare(b.name);
    });

    let defaultAppName = "";
    if (cleanSub) {
      const leaf = cleanSub.split("/").pop() || "";
      defaultAppName = leaf.replace(/[^A-Za-z0-9_-]/g, "_");
    } else if (pyFiles.length === 1) {
      defaultAppName = pyFiles[0].name.replace(/\.py$/i, "").replace(/[^A-Za-z0-9_-]/g, "_");
    } else if (pyFiles.length > 1) {
      const nonMain = pyFiles.find((f) => f.name !== "main.py") || pyFiles[0];
      defaultAppName = nonMain.name.replace(/\.py$/i, "").replace(/[^A-Za-z0-9_-]/g, "_");
    }

    const cfgOrder = [
      "config.json",
      "base_config.json",
      defaultAppName ? defaultAppName.toLowerCase() + ".json" : "",
    ].filter(Boolean);
    let configFile = null;
    for (const wanted of cfgOrder) {
      const hit = jsonCandidates.find((j) => j.name.toLowerCase() === wanted);
      if (hit) {
        configFile = hit;
        break;
      }
    }

    return {
      subpath: cleanSub,
      subfolders,
      pyFiles,
      configFile,
      defaultAppName: (defaultAppName || "gh_app").slice(0, 48),
    };
  }

  async function fetchTreeFiles(owner, repo, sha, subpath, pat, fetchImpl) {
    const url =
      GITHUB_API +
      "/repos/" +
      encodeURIComponent(owner) +
      "/" +
      encodeURIComponent(repo) +
      "/git/trees/" +
      encodeURIComponent(sha) +
      "?recursive=1";
    const res = await ghRequestJson(url, pat, null, fetchImpl);
    const data = res.data || {};
    return extractAppEntriesFromTree(data.tree || [], subpath);
  }

  async function fetchFileContent(owner, repo, repoPath, refSha, pat, fetchImpl) {
    const url =
      GITHUB_API +
      "/repos/" +
      encodeURIComponent(owner) +
      "/" +
      encodeURIComponent(repo) +
      "/contents/" +
      encodePathSegments(repoPath) +
      "?ref=" +
      encodeURIComponent(refSha);
    const res = await ghRequestJson(url, pat, null, fetchImpl);
    const data = res.data || {};
    if (data.encoding === "base64" && typeof data.content === "string") {
      return decodeBase64Utf8(data.content);
    }
    if (typeof data.content === "string") {
      return data.content;
    }
    throw new Error("Unsupported content payload for " + repoPath);
  }

  async function loadAppFromCommit(owner, repo, sha, subpath, opts, fetchImpl) {
    const o = opts || {};
    const treeInfo = await fetchTreeFiles(owner, repo, sha, subpath, o.pat || "", fetchImpl);
    if (!treeInfo.pyFiles.length) {
      throw new Error(
        "No .py files found in " + (treeInfo.subpath ? "/" + treeInfo.subpath : "repository root")
      );
    }

    const rawAppName = String(o.appNameOverride || treeInfo.defaultAppName || "gh_app")
      .trim()
      .replace(/[^A-Za-z0-9_-]/g, "_")
      .slice(0, 48) || "gh_app";

    const isPackage = treeInfo.pyFiles.length > 1 || treeInfo.pyFiles[0].name === "main.py";
    const downloadedPy = await Promise.all(
      treeInfo.pyFiles.map(async (f) => ({
        name: f.name,
        content: await fetchFileContent(owner, repo, f.repoPath, sha, o.pat || "", fetchImpl),
      }))
    );

    const mappedFiles = isPackage
      ? downloadedPy.map((f) => ({ path: rawAppName + "/" + f.name, content: f.content }))
      : [{ path: rawAppName + ".py", content: downloadedPy[0].content }];

    let baseConfig = null;
    let hasRepoConfig = false;
    if (o.includeConfig !== false && treeInfo.configFile) {
      try {
        const cfgTxt = await fetchFileContent(
          owner,
          repo,
          treeInfo.configFile.repoPath,
          sha,
          o.pat || "",
          fetchImpl
        );
        const parsed = JSON.parse(cfgTxt);
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          baseConfig = parsed;
          hasRepoConfig = true;
        }
      } catch (_e) {
        // Ignore malformed optional repo config JSON
      }
    }

    return {
      app_name: rawAppName,
      files: mappedFiles,
      base_config: baseConfig,
      has_repo_config: hasRepoConfig,
      subfolders: treeInfo.subfolders,
      meta: {
        source: "github",
        repo: owner + "/" + repo,
        ref: String(o.ref || "main"),
        commit: String(sha || ""),
        subpath: treeInfo.subpath,
      },
    };
  }

  function isDeviceCommitOutdated(deviceAppsInv, appName, targetRepo, targetCommit) {
    const inv = deviceAppsInv || {};
    const list = Array.isArray(inv.apps) ? inv.apps : [];
    const wantCommit = String(targetCommit || "").trim().toLowerCase();
    const wantRepo = String(targetRepo || "").trim().toLowerCase();
    const match = list.find((a) => a && a.name === appName);
    if (!match) {
      return { installed: false, outdated: true, installedCommit: "", installedRepo: "" };
    }
    const meta = (match.meta && typeof match.meta === "object") ? match.meta : {};
    const instCommit = String(meta.commit || "").trim().toLowerCase();
    const instRepo = String(meta.repo || "").trim().toLowerCase();
    if (!instCommit || !wantCommit) {
      return { installed: true, outdated: true, installedCommit: instCommit, installedRepo: instRepo };
    }
    const repoMatches = !wantRepo || !instRepo || instRepo === wantRepo;
    const commitMatches =
      instCommit === wantCommit ||
      wantCommit.startsWith(instCommit) ||
      instCommit.startsWith(wantCommit);
    return {
      installed: true,
      outdated: !(repoMatches && commitMatches),
      installedCommit: instCommit,
      installedRepo: instRepo,
    };
  }

  const api = {
    decodeBase64Utf8,
    parseRepoInput,
    buildHeaders,
    fetchRepoInfo,
    fetchRefs,
    fetchCommits,
    fetchHeadCommit,
    extractAppEntriesFromTree,
    fetchTreeFiles,
    loadAppFromCommit,
    isDeviceCommitOutdated,
  };

  global.PylotGitHub = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
