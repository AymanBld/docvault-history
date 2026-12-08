/* DocVault — interactions de l'interface (aucune dépendance, compatible CSP stricte). */
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const CSRF = { "X-Requested-With": "DocVault" };
  let MESSAGES = {};
  try { MESSAGES = JSON.parse(($("#i18n") || {}).textContent || "{}"); } catch { MESSAGES = {}; }
  const T = (key) => MESSAGES[key] || key;
  const escapeHtml = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const money = (v) => v == null ? "-" : new Intl.NumberFormat("fr-DZ", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(v).replace(/ | /g, " ") + " DA";

  // ------------------------------------------------------------------ API
  async function api(method, url, body, opts = {}) {
    const init = { method, headers: { ...CSRF }, credentials: "same-origin" };
    if (body instanceof FormData) init.body = body;
    else if (body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(body); }
    const res = await fetch(url, init);
    if (res.status === 401 && !opts.noRedirect) { window.location.href = "/ui/connexion"; throw new Error("Session expirée"); }
    let payload;
    try { payload = await res.json(); } catch { throw new Error(`Réponse invalide (HTTP ${res.status})`); }
    if (payload.status !== "ok") { const err = new Error(payload.error || T("Erreur")); err.data = payload.data; throw err; }
    return payload.data;
  }

  function toast(message, kind = "info", ms = 4500) {
    const box = $("#toasts");
    if (!box) return;
    const icon = kind === "success" ? "check" : kind === "error" ? "alert" : "info";
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.innerHTML = `<svg><use href="#i-${icon}"/></svg><span></span>`;
    el.querySelector("span").textContent = message;
    box.appendChild(el);
    setTimeout(() => { el.classList.add("leaving"); setTimeout(() => el.remove(), 220); }, ms);
  }

  function busy(button, fn) {
    return async (...args) => {
      if (button) { button.disabled = true; button.setAttribute("aria-busy", "true"); }
      try { return await fn(...args); }
      catch (err) { toast(T(err.message), "error", 6500); }
      finally { if (button) { button.disabled = false; button.removeAttribute("aria-busy"); } }
    };
  }

  /** Fenêtre de confirmation accessible (remplace window.confirm). Retourne true, la saisie, ou false. */
  function confirmDialog(message, { inputLabel = null, okLabel = null, danger = false } = {}) {
    const dlg = $("#confirm-dialog");
    if (!dlg || !dlg.showModal) return Promise.resolve(window.confirm(message));
    $("#confirm-message", dlg).textContent = message;
    const wrap = $("#confirm-input-wrap", dlg), input = $("#confirm-input", dlg), ok = $("#confirm-ok", dlg);
    wrap.classList.toggle("hidden", !inputLabel);
    $("#confirm-input-label", dlg).textContent = inputLabel || "";
    input.value = "";
    ok.textContent = okLabel || T("Confirmer");
    ok.className = `btn ${danger ? "btn-danger" : "btn-primary"}`;
    dlg.showModal();
    if (inputLabel) input.focus();
    return new Promise((resolve) => {
      dlg.addEventListener("close", () => {
        if (dlg.returnValue !== "ok") return resolve(false);
        resolve(inputLabel ? input.value : true);
      }, { once: true });
    });
  }

  // --------------------------------------------------- Comportements globaux
  function initGlobal() {
    $$("[data-toggle-theme]").forEach((btn) => btn.addEventListener("click", toggleTheme));
    updateThemeIcons();
    const toggle = $("[data-toggle-sidebar]");
    if (toggle) toggle.addEventListener("click", () => $("#sidebar").classList.toggle("open"));

    $$("tr[data-href]").forEach((row) => row.addEventListener("click", (e) => {
      if (e.target.closest("a, button, input, label, select")) return;
      window.location.href = row.dataset.href;
    }));

    // Onglets (fiche document) et segments (connexion)
    $$(".tabs, .segmented").forEach((tabs) => {
      const scope = tabs.parentElement;
      $$("[data-tab]", tabs).forEach((tab) => tab.addEventListener("click", () => {
        $$("[data-tab]", tabs).forEach((t) => t.classList.toggle("active", t === tab));
        $$(":scope > .tab-panel", scope).forEach((p) => p.classList.toggle("hidden", p.dataset.panel !== tab.dataset.tab));
      }));
    });

    $$("[data-open-dialog]").forEach((btn) => btn.addEventListener("click", () => {
      const dlg = document.getElementById(btn.dataset.openDialog);
      if (dlg) { btn.closest("details")?.removeAttribute("open"); dlg.showModal(); }
    }));
    $$("[data-close-dialog]").forEach((btn) => btn.addEventListener("click", () => btn.closest("dialog").close()));
    $$("[data-copy]").forEach((btn) => btn.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText($(btn.dataset.copy).textContent); toast(T("Texte copié"), "success", 2000); }
      catch { toast("Copie impossible", "error"); }
    }));
    $$("[data-copy-input]").forEach((btn) => btn.addEventListener("click", async () => {
      const input = $(btn.dataset.copyInput);
      input.select();
      try { await navigator.clipboard.writeText(input.value); toast(T("Lien copié"), "success", 2000); } catch { document.execCommand("copy"); }
    }));
    document.addEventListener("click", (e) => {
      $$("details.menu[open]").forEach((m) => { if (!m.contains(e.target)) m.removeAttribute("open"); });
    });

    initPalette();
    initShortcuts();
  }

  function toggleTheme() {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    try { localStorage.setItem("docvault-theme", next); } catch { /* ignore */ }
    updateThemeIcons();
  }
  function updateThemeIcons() {
    const dark = document.documentElement.getAttribute("data-theme") === "dark";
    $$("[data-toggle-theme] use").forEach((u) => u.setAttribute("href", dark ? "#i-sun" : "#i-moon"));
  }

  // ------------------------------------------------ Palette de commandes
  function initPalette() {
    const dlg = $("#palette");
    if (!dlg) return;
    const input = $("#palette-input"), items = $$("#palette-list li");
    let index = 0;
    const visible = () => items.filter((li) => !li.classList.contains("hidden"));
    const highlight = () => visible().forEach((li, i) => li.classList.toggle("active", i === index));
    const open = () => { input.value = ""; filter(); dlg.showModal(); input.focus(); };
    const filter = () => {
      const q = input.value.trim().toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "");
      items.forEach((li) => {
        const hay = (li.textContent + " " + (li.dataset.k || "")).toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "");
        li.classList.toggle("hidden", q.length > 0 && !q.split(/\s+/).every((w) => hay.includes(w)));
      });
      index = 0; highlight();
    };
    const run = (li) => {
      if (!li) { // aucune commande : recherche plein texte / langage naturel
        const q = input.value.trim();
        if (q) window.location.href = `/ui/documents?q=${encodeURIComponent(q)}`;
        return;
      }
      if (li.dataset.action === "theme") { dlg.close(); toggleTheme(); return; }
      window.location.href = li.dataset.href;
    };
    $$("[data-open-palette]").forEach((b) => b.addEventListener("click", open));
    input.addEventListener("input", filter);
    input.addEventListener("keydown", (e) => {
      const vis = visible();
      if (e.key === "ArrowDown") { e.preventDefault(); index = Math.min(index + 1, vis.length - 1); highlight(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); index = Math.max(index - 1, 0); highlight(); }
      else if (e.key === "Enter") {
        e.preventDefault();
        const q = input.value.trim();
        const exact = vis.length && q.split(/\s+/).length <= 2 ? vis[index] : null;
        run(exact);
      }
    });
    items.forEach((li) => li.addEventListener("click", () => run(li)));
    dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
    window.__openPalette = open;
  }

  function initShortcuts() {
    let pendingG = 0;
    const routes = { l: "/ui/documents" };
    document.addEventListener("keydown", (e) => {
      const tag = (e.target.tagName || "").toLowerCase();
      const typing = ["input", "textarea", "select"].includes(tag) || e.target.isContentEditable;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); window.__openPalette && window.__openPalette(); return; }
      if (typing || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "/") { e.preventDefault(); window.__openPalette && window.__openPalette(); }
      else if (e.key === "?") { const d = $("#shortcuts"); if (d) d.showModal(); }
      else if (e.key.toLowerCase() === "g") { pendingG = Date.now(); }
      else if (pendingG && Date.now() - pendingG < 1200 && routes[e.key.toLowerCase()]) { window.location.href = routes[e.key.toLowerCase()]; pendingG = 0; }
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    initGlobal();
    
  });
})();
