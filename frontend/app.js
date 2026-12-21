const VAR_REGEX = /\{\{\s*([a-zA-Z0-9_\u4e00-\u9fff-]+)\s*\}\}/g;
const TOP_LIMIT = 6;

const state = {
  authenticated: false,
  authRequired: true,
  routes: [],
  sharedVars: [],
  commands: [],
  quickVars: {},
  cardVarOverrides: {}, // { [cmdId]: { [key]: value } }
  openVarPanels: new Set(),
  openGuardrails: new Set(),
  pendingConfirm: null, // { type: 'delete'|'reset', id: string }
  searchQuery: "",
  groupSortMode: "scene", // 'scene' | 'freq'
  showFullRank: false,
  activeAnchor: "section-top",
  lastPulsedId: null,
  importParsedPayload: null,
  quickVarSaveTimer: null,
  toastTimer: null,
};

const els = {
  lockScreen: document.getElementById("lock-screen"),
  loginForm: document.getElementById("login-form"),
  passcodeInput: document.getElementById("passcode-input"),
  loginError: document.getElementById("login-error"),
  loginSubmit: document.getElementById("login-submit"),

  appShell: document.getElementById("app-shell"),
  serviceStatus: document.getElementById("service-status"),
  searchInput: document.getElementById("search-input"),
  searchClear: document.getElementById("search-clear"),
  btnNewCommand: document.getElementById("btn-new-command"),
  btnOpenBackup: document.getElementById("btn-open-backup"),
  btnLogout: document.getElementById("btn-logout"),

  sharedVarsInputs: document.getElementById("shared-vars-inputs"),
  btnClearVars: document.getElementById("btn-clear-vars"),
  mobileRouteBar: document.getElementById("mobile-route-bar"),
  alertBanner: document.getElementById("alert-banner"),
  alertBannerText: document.getElementById("alert-banner-text"),
  alertBannerAction: document.getElementById("alert-banner-action"),

  railNav: document.getElementById("rail-nav"),
  railTotalCommands: document.getElementById("rail-total-commands"),
  railTotalCopies: document.getElementById("rail-total-copies"),

  btnToggleFullRank: document.getElementById("btn-toggle-full-rank"),
  topBoard: document.getElementById("top-board"),
  sortScene: document.getElementById("sort-scene"),
  sortFreq: document.getElementById("sort-freq"),
  searchMeta: document.getElementById("search-meta"),
  routesContainer: document.getElementById("routes-container"),

  editorBackdrop: document.getElementById("editor-backdrop"),
  editorTitle: document.getElementById("editor-title"),
  editorClose: document.getElementById("editor-close"),
  editorCancel: document.getElementById("editor-cancel"),
  editorForm: document.getElementById("editor-form"),
  editorId: document.getElementById("editor-id"),
  editorCmdTitle: document.getElementById("editor-cmd-title"),
  editorRoute: document.getElementById("editor-route"),
  editorTrigger: document.getElementById("editor-trigger"),
  editorTemplate: document.getElementById("editor-template"),
  editorVarsPreview: document.getElementById("editor-vars-preview"),
  editorOutput: document.getElementById("editor-output"),
  editorGuardrail: document.getElementById("editor-guardrail"),
  editorError: document.getElementById("editor-error"),
  editorSubmit: document.getElementById("editor-submit"),

  backupBackdrop: document.getElementById("backup-backdrop"),
  backupClose: document.getElementById("backup-close"),
  btnExportJson: document.getElementById("btn-export-json"),
  importFileInput: document.getElementById("import-file-input"),
  importFileLabel: document.getElementById("import-file-label"),
  btnImportJson: document.getElementById("btn-import-json"),
  backupStatus: document.getElementById("backup-status"),
  backupError: document.getElementById("backup-error"),

  toast: document.getElementById("toast"),
};

function apiUrl(path) {
  return `./api/${path.replace(/^\/+/, "")}`;
}

async function apiFetch(path, options = {}) {
  const res = await fetch(apiUrl(path), {
    credentials: "same-origin",
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });
  let body = null;
  try {
    body = await res.json();
  } catch {
    body = null;
  }
  if (res.status === 401 && path !== "auth/login") {
    handleSessionExpired();
    throw new Error((body && body.error) || "会话已过期，请重新输入口令解锁。");
  }
  if (!res.ok) {
    throw new Error((body && body.error) || `请求失败（HTTP ${res.status}）`);
  }
  setServiceOnline(true);
  return body;
}

function setServiceOnline(online) {
  els.serviceStatus.classList.toggle("status-online", online);
  els.serviceStatus.classList.toggle("status-offline", !online);
  els.serviceStatus.querySelector(".status-text").textContent = online ? "已连接" : "同步异常";
}

function showBanner(text, actionLabel = "", actionFn = null) {
  els.alertBannerText.textContent = text;
  if (actionLabel && actionFn) {
    els.alertBannerAction.textContent = actionLabel;
    els.alertBannerAction.onclick = actionFn;
    els.alertBannerAction.hidden = false;
  } else {
    els.alertBannerAction.hidden = true;
  }
  els.alertBanner.hidden = false;
}

function hideBanner() {
  els.alertBanner.hidden = true;
}

function showToast(message) {
  clearTimeout(state.toastTimer);
  els.toast.textContent = message;
  els.toast.hidden = false;
  state.toastTimer = setTimeout(() => {
    els.toast.hidden = true;
  }, 2400);
}

function handleSessionExpired() {
  state.authenticated = false;
  if (!els.appShell.hidden) {
    showBanner("登录会话已过期，请重新解锁后继续同步计数。", "重新解锁", () => {
      showLockScreen();
    });
  }
}

function showLockScreen() {
  els.appShell.hidden = true;
  els.lockScreen.hidden = false;
  els.loginError.hidden = true;
  els.passcodeInput.value = "";
  setTimeout(() => els.passcodeInput.focus(), 20);
}

function showAppShell() {
  els.lockScreen.hidden = true;
  els.appShell.hidden = false;
  els.btnLogout.hidden = !state.authRequired;
  hideBanner();
}

function getVarFallback(cmd, key) {
  const found = (cmd.vars || []).find((v) => v.key === key);
  if (found && found.fallback) return found.fallback;
  const shared = state.sharedVars.find((v) => v.key === key);
  if (shared && shared.label) return `<${shared.label}>`;
  return `<${key}>`;
}

function getVarLabel(cmd, key) {
  const found = (cmd.vars || []).find((v) => v.key === key);
  if (found && found.label) return found.label;
  const shared = state.sharedVars.find((v) => v.key === key);
  if (shared && shared.label) return shared.label;
  return key;
}

function resolveVarValue(cmd, key) {
  const cardMap = state.cardVarOverrides[cmd.id] || {};
  if (cardMap[key] && cardMap[key].trim()) {
    return { value: cardMap[key].trim(), filled: true };
  }
  const sharedVal = state.quickVars[key];
  if (sharedVal && sharedVal.trim()) {
    return { value: sharedVal.trim(), filled: true };
  }
  return { value: getVarFallback(cmd, key), filled: false };
}

function renderResolvedText(cmd) {
  return cmd.template.replace(VAR_REGEX, (_, key) => resolveVarValue(cmd, key).value);
}

function extractVarsFromText(text) {
  const seen = new Set();
  const list = [];
  for (const match of text.matchAll(VAR_REGEX)) {
    const key = match[1];
    if (!seen.has(key)) {
      seen.add(key);
      list.push(key);
    }
  }
  return list;
}

function routeMetaMap() {
  const map = new Map();
  for (const r of state.routes) {
    map.set(r.id, r);
  }
  map.set("custom", {
    id: "custom",
    badge: "自定义",
    name: "我的自定义指令",
    summary: "在网页内新增或由内置口令另存的个人专属指令，仅持久化于服务器数据库。",
  });
  return map;
}

function compareByFrequency(a, b) {
  const diff = (b.count || 0) - (a.count || 0);
  if (diff !== 0) return diff;
  const timeA = a.lastCopiedAt || "";
  const timeB = b.lastCopiedAt || "";
  if (timeA !== timeB) return timeB.localeCompare(timeA);
  return (b.weight || 0) - (a.weight || 0);
}

function matchesSearch(cmd, query) {
  if (!query) return true;
  const q = query.toLowerCase();
  const routeMap = routeMetaMap();
  const route = routeMap.get(cmd.routeId);
  const haystack = [
    cmd.title,
    cmd.trigger,
    cmd.template,
    cmd.output,
    cmd.guardrail,
    route ? route.badge : "",
    route ? route.name : "",
  ]
    .join("\n")
    .toLowerCase();
  return haystack.includes(q);
}

async function copyTextToClipboard(text) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  textarea.select();
  const ok = document.execCommand("copy");
  document.body.removeChild(textarea);
  if (!ok) {
    throw new Error("浏览器拒绝写入剪贴板");
  }
}

async function handleCopyCommand(cmd, buttonEl) {
  const text = renderResolvedText(cmd);
  try {
    await copyTextToClipboard(text);
  } catch (err) {
    showToast(`复制失败：${err.message}`);
    return;
  }

  // Immediate tactile confirmation on clicked button
  if (buttonEl) {
    buttonEl.textContent = "已复制";
    buttonEl.classList.add("is-copied");
    clearTimeout(buttonEl._copyTimer);
    buttonEl._copyTimer = setTimeout(() => {
      buttonEl.textContent = "复制";
      buttonEl.classList.remove("is-copied");
    }, 1600);
  }

  // Persist copy count without shifting Zone B card positions
  try {
    const updated = await apiFetch(`commands/${encodeURIComponent(cmd.id)}/copy`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    cmd.count = updated.count;
    cmd.lastCopiedAt = updated.lastCopiedAt;
    state.lastPulsedId = cmd.id;
    renderTopBoard();
    renderRailAndCounts();
    updateInlineCountDisplays(cmd.id, cmd.count);
  } catch (err) {
    setServiceOnline(false);
    showToast(`正文已复制，计数暂未同步：${err.message}`);
  }
}

function updateInlineCountDisplays(cmdId, count) {
  document.querySelectorAll(`[data-cmd-count="${CSS.escape(cmdId)}"]`).forEach((el) => {
    el.innerHTML = `${count}<span>次</span>`;
  });
}

function renderSharedVarsBar() {
  els.sharedVarsInputs.innerHTML = "";
  for (const def of state.sharedVars) {
    const wrap = document.createElement("div");
    wrap.className = "var-inline-field";

    const label = document.createElement("label");
    label.setAttribute("for", `shared-var-${def.key}`);
    label.textContent = def.label;

    const input = document.createElement("input");
    input.id = `shared-var-${def.key}`;
    input.type = "text";
    input.placeholder = def.placeholder || `输入${def.label}`;
    input.value = state.quickVars[def.key] || "";
    input.classList.toggle("has-value", Boolean(input.value.trim()));

    input.addEventListener("input", () => {
      state.quickVars[def.key] = input.value;
      input.classList.toggle("has-value", Boolean(input.value.trim()));
      renderTopBoard();
      renderRoutesContainer();
      schedulePersistQuickVars();
    });

    wrap.append(label, input);
    els.sharedVarsInputs.appendChild(wrap);
  }
}

function schedulePersistQuickVars() {
  clearTimeout(state.quickVarSaveTimer);
  state.quickVarSaveTimer = setTimeout(async () => {
    try {
      await apiFetch("quick-vars", {
        method: "PUT",
        body: JSON.stringify(state.quickVars),
      });
    } catch {
      // Quietly degrade if offline; local values remain usable in session.
    }
  }, 450);
}

function renderRailAndCounts() {
  const totalCopies = state.commands.reduce((sum, c) => sum + (c.count || 0), 0);
  els.railTotalCommands.textContent = String(state.commands.length);
  els.railTotalCopies.textContent = String(totalCopies);

  const customCmds = state.commands.filter((c) => c.routeId === "custom");
  const navItems = [
    { id: "section-top", label: "高频常用榜", meta: totalCopies },
    { divider: true },
    ...state.routes.map((r) => {
      const count = state.commands.filter((c) => c.routeId === r.id).length;
      return { id: `group-${r.id}`, label: `${r.badge} ${r.shortName || r.name}`, full: `${r.badge} ${r.name}`, meta: count };
    }),
  ];
  if (customCmds.length > 0) {
    navItems.push({ divider: true });
    navItems.push({ id: "group-custom", label: "自定义指令", meta: customCmds.length });
  }

  els.railNav.innerHTML = "";
  els.mobileRouteBar.innerHTML = "";

  for (const item of navItems) {
    if (item.divider) {
      const div = document.createElement("div");
      div.className = "rail-divider";
      els.railNav.appendChild(div);
      continue;
    }

    const link = document.createElement("a");
    link.href = `#${item.id}`;
    link.className = `rail-link${state.activeAnchor === item.id ? " active" : ""}`;
    link.title = item.full || item.label;
    link.innerHTML = `<span>${escapeHtml(item.label)}</span><span class="rail-badge-count">${item.meta}</span>`;
    link.addEventListener("click", () => {
      state.activeAnchor = item.id;
      renderRailAndCounts();
    });
    els.railNav.appendChild(link);

    const chip = document.createElement("a");
    chip.href = `#${item.id}`;
    chip.className = `mobile-route-chip${state.activeAnchor === item.id ? " active" : ""}`;
    chip.textContent = item.label;
    chip.addEventListener("click", () => {
      state.activeAnchor = item.id;
      renderRailAndCounts();
    });
    els.mobileRouteBar.appendChild(chip);
  }
}

function renderTopBoard() {
  const routeMap = routeMetaMap();
  const sortedAll = [...state.commands].sort(compareByFrequency);
  const used = sortedAll.filter((c) => (c.count || 0) > 0);

  if (used.length === 0 && !state.showFullRank) {
    els.btnToggleFullRank.hidden = true;
    els.topBoard.innerHTML = `<div class="top-empty">尚未产生复制记录。点击下方任意指令的「复制」后，最常用的指令会自动排到这里。</div>`;
    return;
  }

  els.btnToggleFullRank.hidden = sortedAll.length <= TOP_LIMIT;
  els.btnToggleFullRank.textContent = state.showFullRank ? "收起至前 6 项" : `展开完整排行（${sortedAll.length}）`;

  const displayList = state.showFullRank ? sortedAll : used.slice(0, TOP_LIMIT);
  els.topBoard.innerHTML = "";

  displayList.forEach((cmd, idx) => {
    const row = document.createElement("div");
    row.className = "top-row";
    if (state.lastPulsedId === cmd.id) {
      row.classList.add("pulse-updated");
      setTimeout(() => row.classList.remove("pulse-updated"), 900);
    }

    const rankEl = document.createElement("div");
    rankEl.className = "top-rank";
    rankEl.textContent = `#${idx + 1}`;

    const infoEl = document.createElement("div");
    infoEl.className = "top-info";

    const titleLink = document.createElement("a");
    titleLink.className = "top-title";
    titleLink.href = `#cmd-${cmd.id}`;
    titleLink.textContent = cmd.title;

    const previewEl = document.createElement("div");
    previewEl.className = "top-preview";
    previewEl.textContent = renderResolvedText(cmd);

    infoEl.append(titleLink, previewEl);

    const routeTag = document.createElement("span");
    routeTag.className = "route-tag";
    const rMeta = routeMap.get(cmd.routeId);
    routeTag.textContent = rMeta ? rMeta.badge : "自定义";

    const countEl = document.createElement("div");
    countEl.className = "count-metric";
    countEl.dataset.cmdCount = cmd.id;
    countEl.innerHTML = `${cmd.count || 0}<span>次</span>`;

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "btn-copy";
    copyBtn.textContent = "复制";
    copyBtn.addEventListener("click", () => handleCopyCommand(cmd, copyBtn));

    row.append(rankEl, infoEl, routeTag, countEl, copyBtn);
    els.topBoard.appendChild(row);
  });

  state.lastPulsedId = null;
}

function buildCommandTemplateNode(cmd) {
  const box = document.createElement("div");
  box.className = "command-box";

  const text = cmd.template;
  let cursor = 0;
  for (const match of text.matchAll(VAR_REGEX)) {
    const start = match.index;
    const key = match[1];
    if (start > cursor) {
      box.appendChild(document.createTextNode(text.slice(cursor, start)));
    }
    const resolved = resolveVarValue(cmd, key);
    const tokenBtn = document.createElement("button");
    tokenBtn.type = "button";
    tokenBtn.className = `var-token${resolved.filled ? " is-filled" : ""}`;
    tokenBtn.textContent = resolved.value;
    tokenBtn.title = `点击调整变量「${getVarLabel(cmd, key)}」`;
    tokenBtn.addEventListener("click", () => {
      if (state.openVarPanels.has(cmd.id)) {
        state.openVarPanels.delete(cmd.id);
      } else {
        state.openVarPanels.add(cmd.id);
      }
      renderRoutesContainer();
      const targetInput = document.querySelector(`#card-var-${CSS.escape(cmd.id)}-${CSS.escape(key)}`);
      if (targetInput) targetInput.focus();
    });
    box.appendChild(tokenBtn);
    cursor = start + match[0].length;
  }

  if (cursor < text.length) {
    box.appendChild(document.createTextNode(text.slice(cursor)));
  }
  return box;
}

function buildCommandSheet(cmd) {
  const sheet = document.createElement("article");
  sheet.className = "command-sheet";
  sheet.id = `cmd-${cmd.id}`;

  const head = document.createElement("div");
  head.className = "command-head";

  const headMain = document.createElement("div");
  headMain.className = "command-head-main";

  const titleLine = document.createElement("div");
  titleLine.className = "command-title-line";

  const titleEl = document.createElement("h4");
  titleEl.className = "command-title";
  titleEl.textContent = cmd.title;
  titleLine.appendChild(titleEl);

  if (cmd.source === "custom") {
    const pill = document.createElement("span");
    pill.className = "source-pill";
    pill.textContent = "自定义";
    titleLine.appendChild(pill);
  }

  headMain.appendChild(titleLine);

  if (cmd.trigger) {
    const triggerEl = document.createElement("p");
    triggerEl.className = "command-trigger";
    triggerEl.textContent = `何时用：${cmd.trigger}`;
    headMain.appendChild(triggerEl);
  }

  const headActions = document.createElement("div");
  headActions.className = "command-head-actions";

  const countEl = document.createElement("div");
  countEl.className = "count-metric";
  countEl.dataset.cmdCount = cmd.id;
  countEl.innerHTML = `${cmd.count || 0}<span>次</span>`;

  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "btn-copy";
  copyBtn.textContent = "复制";
  copyBtn.addEventListener("click", () => handleCopyCommand(cmd, copyBtn));

  headActions.append(countEl, copyBtn);
  head.append(headMain, headActions);
  sheet.appendChild(head);

  // Command text with interactive variable tokens
  sheet.appendChild(buildCommandTemplateNode(cmd));

  // Inline variable overrides (when expanded)
  const varKeys = extractVarsFromText(cmd.template);
  if (varKeys.length > 0 && state.openVarPanels.has(cmd.id)) {
    const panel = document.createElement("div");
    panel.className = "card-vars-panel";

    for (const key of varKeys) {
      const item = document.createElement("div");
      item.className = "card-var-item";
      const label = document.createElement("label");
      label.setAttribute("for", `card-var-${cmd.id}-${key}`);
      label.textContent = getVarLabel(cmd, key);

      const input = document.createElement("input");
      input.id = `card-var-${cmd.id}-${key}`;
      input.type = "text";
      input.placeholder = state.quickVars[key] || getVarFallback(cmd, key);
      input.value = (state.cardVarOverrides[cmd.id] && state.cardVarOverrides[cmd.id][key]) || "";
      input.addEventListener("input", () => {
        if (!state.cardVarOverrides[cmd.id]) state.cardVarOverrides[cmd.id] = {};
        state.cardVarOverrides[cmd.id][key] = input.value;
        // Re-render only the command text box and top preview cleanly
        const prevBox = sheet.querySelector(".command-box");
        const nextBox = buildCommandTemplateNode(cmd);
        prevBox.replaceWith(nextBox);
        renderTopBoard();
      });

      item.append(label, input);
      panel.appendChild(item);
    }

    const clearCardBtn = document.createElement("button");
    clearCardBtn.type = "button";
    clearCardBtn.className = "btn-link";
    clearCardBtn.textContent = "复位本条变量";
    clearCardBtn.addEventListener("click", () => {
      delete state.cardVarOverrides[cmd.id];
      renderRoutesContainer();
      renderTopBoard();
    });
    panel.appendChild(clearCardBtn);
    sheet.appendChild(panel);
  }

  // Footer
  const footer = document.createElement("div");
  footer.className = "command-footer";

  const outputEl = document.createElement("div");
  outputEl.className = "command-output";
  if (cmd.output) {
    outputEl.innerHTML = `<strong>预期产出：</strong>${escapeHtml(cmd.output)}`;
  }

  const tools = document.createElement("div");
  tools.className = "command-tools";

  if (varKeys.length > 0) {
    const varBtn = document.createElement("button");
    varBtn.type = "button";
    varBtn.className = "btn btn-ghost btn-sm";
    varBtn.textContent = state.openVarPanels.has(cmd.id) ? "收起变量" : "调整变量";
    varBtn.addEventListener("click", () => {
      if (state.openVarPanels.has(cmd.id)) state.openVarPanels.delete(cmd.id);
      else state.openVarPanels.add(cmd.id);
      renderRoutesContainer();
    });
    tools.appendChild(varBtn);
  }

  if (cmd.guardrail) {
    const guardBtn = document.createElement("button");
    guardBtn.type = "button";
    guardBtn.className = "btn btn-ghost btn-sm";
    guardBtn.textContent = state.openGuardrails.has(cmd.id) ? "收起红线" : "规则与红线";
    guardBtn.addEventListener("click", () => {
      if (state.openGuardrails.has(cmd.id)) state.openGuardrails.delete(cmd.id);
      else state.openGuardrails.add(cmd.id);
      renderRoutesContainer();
    });
    tools.appendChild(guardBtn);
  }

  if (cmd.source === "builtin") {
    const forkBtn = document.createElement("button");
    forkBtn.type = "button";
    forkBtn.className = "btn btn-ghost btn-sm";
    forkBtn.textContent = "另存变体";
    forkBtn.addEventListener("click", () => openEditorModal(null, cmd));
    tools.appendChild(forkBtn);
  } else {
    const editBtn = document.createElement("button");
    editBtn.type = "button";
    editBtn.className = "btn btn-ghost btn-sm";
    editBtn.textContent = "编辑";
    editBtn.addEventListener("click", () => openEditorModal(cmd, null));
    tools.appendChild(editBtn);

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn btn-danger-ghost btn-sm";
    delBtn.textContent = "删除";
    delBtn.addEventListener("click", () => {
      state.pendingConfirm = { type: "delete", id: cmd.id };
      renderRoutesContainer();
    });
    tools.appendChild(delBtn);
  }

  if ((cmd.count || 0) > 0) {
    const resetBtn = document.createElement("button");
    resetBtn.type = "button";
    resetBtn.className = "btn btn-ghost btn-sm";
    resetBtn.textContent = "清零次数";
    resetBtn.addEventListener("click", () => {
      state.pendingConfirm = { type: "reset", id: cmd.id };
      renderRoutesContainer();
    });
    tools.appendChild(resetBtn);
  }

  footer.append(outputEl, tools);
  sheet.appendChild(footer);

  if (cmd.guardrail && state.openGuardrails.has(cmd.id)) {
    const guardBox = document.createElement("div");
    guardBox.className = "guardrail-box";
    guardBox.innerHTML = `<strong>注意红线：</strong>${escapeHtml(cmd.guardrail)}`;
    sheet.appendChild(guardBox);
  }

  // Inline non-blocking confirmation bar
  if (state.pendingConfirm && state.pendingConfirm.id === cmd.id) {
    const isDelete = state.pendingConfirm.type === "delete";
    const bar = document.createElement("div");
    bar.className = "inline-confirm";
    bar.innerHTML = `<span>${isDelete ? "确认删除这条自定义指令及其计数？" : "确认将这条指令的复制次数清零？"}</span>`;

    const actions = document.createElement("div");
    actions.className = "inline-confirm-actions";

    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "btn btn-ghost btn-sm";
    cancelBtn.textContent = "取消";
    cancelBtn.addEventListener("click", () => {
      state.pendingConfirm = null;
      renderRoutesContainer();
    });

    const okBtn = document.createElement("button");
    okBtn.type = "button";
    okBtn.className = "btn btn-primary btn-sm";
    okBtn.textContent = isDelete ? "确认删除" : "确认清零";
    okBtn.addEventListener("click", async () => {
      state.pendingConfirm = null;
      if (isDelete) {
        await performDeleteCustomCommand(cmd.id);
      } else {
        await performResetCount(cmd);
      }
    });

    actions.append(cancelBtn, okBtn);
    bar.appendChild(actions);
    sheet.appendChild(bar);
  }

  return sheet;
}

function renderRoutesContainer() {
  const query = state.searchQuery.trim();
  const filtered = state.commands.filter((c) => matchesSearch(c, query));

  if (query) {
    els.searchMeta.hidden = false;
    els.searchMeta.textContent = `搜索「${query}」命中 ${filtered.length} 条指令（按 Esc 清空）`;
  } else {
    els.searchMeta.hidden = true;
  }

  els.routesContainer.innerHTML = "";

  if (filtered.length === 0) {
    els.routesContainer.innerHTML = `<div class="empty-state">没有匹配的指令。可以换个关键词，或点击顶栏「新建指令」沉淀一条自己的口令。</div>`;
    return;
  }

  const routeMap = routeMetaMap();
  const orderedGroupIds = [...state.routes.map((r) => r.id), "custom"];

  for (const routeId of orderedGroupIds) {
    let groupCmds = filtered.filter((c) => c.routeId === routeId);
    if (groupCmds.length === 0) continue;

    if (state.groupSortMode === "freq") {
      groupCmds = [...groupCmds].sort(compareByFrequency);
    }

    const meta = routeMap.get(routeId);
    const groupEl = document.createElement("section");
    groupEl.className = "route-group";
    groupEl.id = `group-${routeId}`;

    const header = document.createElement("div");
    header.className = "route-header";
    header.innerHTML = `
      <div class="route-heading-line">
        <span class="route-badge${routeId === "custom" ? " is-custom" : ""}">${escapeHtml(meta.badge)}</span>
        <h3 class="route-name">${escapeHtml(meta.name)}</h3>
      </div>
      <p class="route-summary">${escapeHtml(meta.summary)}</p>
    `;

    const list = document.createElement("div");
    list.className = "command-list";
    for (const cmd of groupCmds) {
      list.appendChild(buildCommandSheet(cmd));
    }

    groupEl.append(header, list);
    els.routesContainer.appendChild(groupEl);
  }
}

function renderAll() {
  renderSharedVarsBar();
  renderRailAndCounts();
  renderTopBoard();
  renderRoutesContainer();
}

async function performResetCount(cmd) {
  try {
    const res = await apiFetch(`commands/${encodeURIComponent(cmd.id)}/reset-count`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    cmd.count = res.count;
    cmd.lastCopiedAt = res.lastCopiedAt;
    renderTopBoard();
    renderRailAndCounts();
    renderRoutesContainer();
    showToast("已清零该条复制次数");
  } catch (err) {
    showToast(`清零失败：${err.message}`);
  }
}

async function performDeleteCustomCommand(cmdId) {
  try {
    await apiFetch(`custom-commands/${encodeURIComponent(cmdId)}`, { method: "DELETE" });
    state.commands = state.commands.filter((c) => c.id !== cmdId);
    renderAll();
    showToast("已删除自定义指令");
  } catch (err) {
    showToast(`删除失败：${err.message}`);
  }
}

/* Editor Drawer */

function populateEditorRouteSelect(selectedRouteId) {
  els.editorRoute.innerHTML = "";
  const options = [
    { id: "custom", label: "自定义指令（独立分组）" },
    ...state.routes.map((r) => ({ id: r.id, label: `${r.badge} ${r.name}` })),
  ];
  for (const opt of options) {
    const el = document.createElement("option");
    el.value = opt.id;
    el.textContent = opt.label;
    if (opt.id === selectedRouteId) el.selected = true;
    els.editorRoute.appendChild(el);
  }
}

function updateEditorVarsPreview() {
  const keys = extractVarsFromText(els.editorTemplate.value);
  if (keys.length === 0) {
    els.editorVarsPreview.textContent = "未检测到变量槽位（可用 {{project}} 格式插入变量）";
    return;
  }
  els.editorVarsPreview.innerHTML =
    `<span>已识别槽位：</span>` +
    keys.map((k) => `<span class="vars-preview-chip">{{${escapeHtml(k)}}}</span>`).join("");
}

function openEditorModal(editCmd = null, cloneFrom = null) {
  els.editorError.hidden = true;
  if (editCmd) {
    els.editorTitle.textContent = "编辑自定义指令";
    els.editorId.value = editCmd.id;
    els.editorCmdTitle.value = editCmd.title;
    populateEditorRouteSelect(editCmd.routeId);
    els.editorTrigger.value = editCmd.trigger || "";
    els.editorTemplate.value = editCmd.template || "";
    els.editorOutput.value = editCmd.output || "";
    els.editorGuardrail.value = editCmd.guardrail || "";
  } else if (cloneFrom) {
    els.editorTitle.textContent = "基于内置指令另存变体";
    els.editorId.value = "";
    els.editorCmdTitle.value = `${cloneFrom.title}（个人变体）`;
    populateEditorRouteSelect(cloneFrom.routeId);
    els.editorTrigger.value = cloneFrom.trigger || "";
    els.editorTemplate.value = cloneFrom.template || "";
    els.editorOutput.value = cloneFrom.output || "";
    els.editorGuardrail.value = cloneFrom.guardrail || "";
  } else {
    els.editorTitle.textContent = "新建自定义指令";
    els.editorId.value = "";
    els.editorCmdTitle.value = "";
    populateEditorRouteSelect("custom");
    els.editorTrigger.value = "";
    els.editorTemplate.value = "";
    els.editorOutput.value = "";
    els.editorGuardrail.value = "";
  }
  updateEditorVarsPreview();
  els.editorBackdrop.hidden = false;
  setTimeout(() => els.editorCmdTitle.focus(), 20);
}

function closeEditorModal() {
  els.editorBackdrop.hidden = true;
}

/* Backup Drawer */

function openBackupModal() {
  state.importParsedPayload = null;
  els.importFileInput.value = "";
  els.importFileLabel.textContent = "选择备份 JSON 文件";
  els.btnImportJson.disabled = true;
  els.backupStatus.hidden = true;
  els.backupError.hidden = true;
  els.backupBackdrop.hidden = false;
}

function closeBackupModal() {
  els.backupBackdrop.hidden = true;
}

async function loadBootstrap() {
  const data = await apiFetch("bootstrap", { method: "GET" });
  state.routes = data.routes || [];
  state.sharedVars = data.sharedVars || [];
  state.commands = data.commands || [];
  state.quickVars = data.quickVars || {};
  state.authRequired = Boolean(data.authRequired);
  state.authenticated = true;
  showAppShell();
  renderAll();
}

async function init() {
  try {
    const auth = await apiFetch("auth/status", { method: "GET" });
    state.authRequired = Boolean(auth.authRequired);
    if (auth.authenticated) {
      await loadBootstrap();
    } else {
      showLockScreen();
    }
  } catch (err) {
    showLockScreen();
    els.loginError.textContent = `无法连接后端服务：${err.message}`;
    els.loginError.hidden = false;
  }
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/* Event Wiring */

els.loginForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const passcode = els.passcodeInput.value;
  if (!passcode) {
    els.loginError.textContent = "请输入访问口令。";
    els.loginError.hidden = false;
    return;
  }
  els.loginError.hidden = true;
  els.loginSubmit.disabled = true;
  els.loginSubmit.textContent = "验证中...";
  try {
    await apiFetch("auth/login", {
      method: "POST",
      body: JSON.stringify({ passcode }),
    });
    await loadBootstrap();
  } catch (err) {
    els.loginError.textContent = err.message;
    els.loginError.hidden = false;
    els.passcodeInput.select();
  } finally {
    els.loginSubmit.disabled = false;
    els.loginSubmit.textContent = "解锁工作台";
  }
});

els.btnLogout.addEventListener("click", async () => {
  try {
    await apiFetch("auth/logout", { method: "POST", body: JSON.stringify({}) });
  } catch {
    // Even if request fails, clear local view to lock screen.
  }
  state.commands = [];
  state.authenticated = false;
  showLockScreen();
});

els.searchInput.addEventListener("input", () => {
  state.searchQuery = els.searchInput.value;
  els.searchClear.hidden = !state.searchQuery;
  renderRoutesContainer();
});

els.searchClear.addEventListener("click", () => {
  state.searchQuery = "";
  els.searchInput.value = "";
  els.searchClear.hidden = true;
  renderRoutesContainer();
  els.searchInput.focus();
});

els.btnClearVars.addEventListener("click", () => {
  for (const def of state.sharedVars) {
    state.quickVars[def.key] = "";
  }
  state.cardVarOverrides = {};
  renderAll();
  schedulePersistQuickVars();
  showToast("已清空全部变量");
});

els.btnToggleFullRank.addEventListener("click", () => {
  state.showFullRank = !state.showFullRank;
  renderTopBoard();
});

[els.sortScene, els.sortFreq].forEach((btn) => {
  btn.addEventListener("click", () => {
    state.groupSortMode = btn.dataset.mode;
    els.sortScene.classList.toggle("active", state.groupSortMode === "scene");
    els.sortFreq.classList.toggle("active", state.groupSortMode === "freq");
    renderRoutesContainer();
  });
});

els.btnNewCommand.addEventListener("click", () => openEditorModal(null, null));
els.editorClose.addEventListener("click", closeEditorModal);
els.editorCancel.addEventListener("click", closeEditorModal);
els.editorBackdrop.addEventListener("click", (e) => {
  if (e.target === els.editorBackdrop) closeEditorModal();
});
els.editorTemplate.addEventListener("input", updateEditorVarsPreview);

els.editorForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const payload = {
    title: els.editorCmdTitle.value.trim(),
    routeId: els.editorRoute.value,
    trigger: els.editorTrigger.value.trim(),
    template: els.editorTemplate.value.trim(),
    output: els.editorOutput.value.trim(),
    guardrail: els.editorGuardrail.value.trim(),
  };
  if (!payload.title || !payload.template) {
    els.editorError.textContent = "请填写指令标题与指令正文。";
    els.editorError.hidden = false;
    return;
  }

  els.editorError.hidden = true;
  els.editorSubmit.disabled = true;
  const editingId = els.editorId.value;
  try {
    if (editingId) {
      const updated = await apiFetch(`custom-commands/${encodeURIComponent(editingId)}`, {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      state.commands = state.commands.map((c) => (c.id === editingId ? updated : c));
      showToast("已保存修改");
    } else {
      const created = await apiFetch("custom-commands", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      state.commands.push(created);
      showToast("已保存自定义指令");
    }
    closeEditorModal();
    renderAll();
  } catch (err) {
    els.editorError.textContent = err.message;
    els.editorError.hidden = false;
  } finally {
    els.editorSubmit.disabled = false;
  }
});

els.btnOpenBackup.addEventListener("click", openBackupModal);
els.backupClose.addEventListener("click", closeBackupModal);
els.backupBackdrop.addEventListener("click", (e) => {
  if (e.target === els.backupBackdrop) closeBackupModal();
});

els.btnExportJson.addEventListener("click", async () => {
  try {
    const snapshot = await apiFetch("state/export", { method: "GET" });
    const blob = new Blob([JSON.stringify(snapshot, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    const stamp = new Date().toISOString().slice(0, 10);
    a.href = url;
    a.download = `prompt-data-backup-${stamp}.json`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    showToast("已导出备份文件");
  } catch (err) {
    els.backupError.textContent = `导出失败：${err.message}`;
    els.backupError.hidden = false;
  }
});

els.importFileInput.addEventListener("change", async () => {
  const file = els.importFileInput.files && els.importFileInput.files[0];
  els.backupError.hidden = true;
  els.backupStatus.hidden = true;
  if (!file) {
    state.importParsedPayload = null;
    els.btnImportJson.disabled = true;
    return;
  }
  try {
    const text = await file.text();
    const parsed = JSON.parse(text);
    if (!parsed || typeof parsed !== "object" || !("stats" in parsed)) {
      throw new Error("文件内容不符合 Prompt Data 备份格式。");
    }
    state.importParsedPayload = parsed;
    els.importFileLabel.textContent = file.name;
    const customLen = Array.isArray(parsed.customCommands) ? parsed.customCommands.length : 0;
    const statLen = parsed.stats && typeof parsed.stats === "object" ? Object.keys(parsed.stats).length : 0;
    els.backupStatus.textContent = `已解析备份：${customLen} 条自定义指令，${statLen} 条复制统计。`;
    els.backupStatus.hidden = false;
    els.btnImportJson.disabled = false;
  } catch (err) {
    state.importParsedPayload = null;
    els.btnImportJson.disabled = true;
    els.backupError.textContent = `无法解析文件：${err.message}`;
    els.backupError.hidden = false;
  }
});

els.btnImportJson.addEventListener("click", async () => {
  if (!state.importParsedPayload) return;
  const modeInput = document.querySelector('input[name="import-mode"]:checked');
  const mode = modeInput ? modeInput.value : "merge";
  els.backupError.hidden = true;
  els.btnImportJson.disabled = true;
  try {
    const res = await apiFetch("state/import", {
      method: "POST",
      body: JSON.stringify({ mode, data: state.importParsedPayload }),
    });
    await loadBootstrap();
    closeBackupModal();
    showToast(`已恢复 ${res.importedCustomCommands} 条自定义指令与 ${res.importedStats} 条统计`);
  } catch (err) {
    els.backupError.textContent = `恢复失败：${err.message}`;
    els.backupError.hidden = false;
    els.btnImportJson.disabled = false;
  }
});

// Keyboard shortcuts: / focuses search, Esc clears search or closes drawers
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (!els.editorBackdrop.hidden) {
      closeEditorModal();
      return;
    }
    if (!els.backupBackdrop.hidden) {
      closeBackupModal();
      return;
    }
    if (state.searchQuery) {
      state.searchQuery = "";
      els.searchInput.value = "";
      els.searchClear.hidden = true;
      renderRoutesContainer();
      els.searchInput.blur();
    }
    return;
  }

  if (
    e.key === "/" &&
    !els.appShell.hidden &&
    els.editorBackdrop.hidden &&
    els.backupBackdrop.hidden &&
    !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)
  ) {
    e.preventDefault();
    els.searchInput.focus();
  }
});

init();
