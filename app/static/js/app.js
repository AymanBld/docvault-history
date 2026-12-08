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
    initCharts();
    if ("serviceWorker" in navigator && location.pathname.startsWith("/ui")) {
      navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
    }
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
    const routes = { d: "/ui", i: "/ui/importer", l: "/ui/documents" };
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

  // ------------------------------------------------------------- Graphiques
  function initCharts() {
    $$("[data-chart]").forEach((chart) => {
      const svg = $("svg", chart), tip = $(".chart-tip", chart);
      const unit = chart.dataset.unit;
      const show = (hit) => {
        let values = [];
        try { values = JSON.parse(hit.dataset.values || "[]"); } catch { values = []; }
        tip.replaceChildren();
        const title = document.createElement("div"); title.className = "t"; title.textContent = hit.dataset.label; tip.appendChild(title);
        values.forEach((v) => {
          const row = document.createElement("div"); row.className = "r";
          const name = document.createElement("span"); const key = document.createElement("i");
          key.style.background = `var(--series-${v.classe === "s2" ? 2 : 1})`;
          name.append(key, document.createTextNode(v.nom));
          const val = document.createElement("b"); val.textContent = unit === "DA" ? money(v.valeur) : String(v.valeur);
          row.append(name, val); tip.appendChild(row);
        });
        const box = svg.getBoundingClientRect(), vb = svg.viewBox.baseVal;
        const scale = box.width / vb.width;
        const cx = parseFloat(hit.dataset.cx);
        tip.style.display = "block";
        let left = cx * scale + 14;
        if (left + tip.offsetWidth > box.width) left = cx * scale - tip.offsetWidth - 14;
        tip.style.left = `${Math.max(0, left)}px`; tip.style.top = "8px";
        $$(".colbar", chart).forEach((b) => b.classList.remove("hover"));
      };
      const hide = () => { tip.style.display = "none"; };
      $$(".hit", chart).forEach((hit) => {
        hit.addEventListener("pointerenter", () => show(hit));
        hit.addEventListener("focus", () => show(hit));
        hit.addEventListener("blur", hide);
      });
      svg.addEventListener("pointerleave", hide);
    });
  }

  // -------------------------------------------------------------- Import
  function formatSize(n) {
    if (n < 1024) return `${n} o`;
    if (n < 1048576) return `${(n / 1024).toFixed(1)} Ko`;
    return `${(n / 1048576).toFixed(1)} Mo`;
  }

  async function pollDocument(id) {
    for (let attempt = 0; attempt < 400; attempt++) {
      await new Promise((r) => setTimeout(r, attempt < 6 ? 800 : 1500));
      let doc;
      try { doc = await api("GET", `/api/v1/documents/${id}`); } catch { continue; }
      if (doc.statut !== "en_traitement") return doc;
    }
    throw new Error("Délai de traitement dépassé");
  }

  function initUpload() {
    const zone = $("#dropzone");
    if (!zone) return;
    const queue = $("#queue"), tpl = $("#queue-item"), card = $("#queue-card"), summary = $("#queue-summary");
    let running = 0;
    const setStep = (item, step, state) => {
      const el = $(`[data-step="${step}"]`, item);
      if (el) { el.classList.remove("doing", "done", "fail", "wait"); if (state) el.classList.add(state); }
    };
    const update = () => { summary.textContent = running ? `${running} ${T("en cours")}…` : T("Termine"); };

    const render = (item, doc) => {
      const result = $(".qi-result", item), status = $(".qi-status", item);
      result.replaceChildren();
      const link = document.createElement("a"); link.href = `/ui/documents/${doc.id}`; link.className = "ref"; link.textContent = doc.reference;
      result.appendChild(link);
      if (doc.statut === "erreur") {
        setStep(item, "ocr", "fail"); setStep(item, "classify", null); setStep(item, "archive", null);
        item.classList.add("error");
        result.append(" · ", doc.erreur || "Échec");
        status.innerHTML = `<span class="badge badge-danger">${escapeHtml(T("Erreur"))}</span>`;
        return;
      }
      setStep(item, "ocr", "done"); setStep(item, "classify", "done");
      const chip = document.createElement("span"); chip.className = `chip chip-${doc.categorie}`; chip.textContent = doc.categorie_libelle;
      result.append(chip);
      const bits = [];
      if (doc.confiance != null) bits.push(`${Math.round(doc.confiance * 100)} %`);
      if (doc.numero) bits.push(`n° ${doc.numero}`);
      if (doc.montant_affiche) bits.push(doc.montant_affiche);
      bits.push(`${doc.metadonnees_nombre} métadonnées`);
      result.append(" " + bits.join(" · "));
      if (doc.statut === "archive") {
        setStep(item, "archive", "done"); item.classList.add("success");
        status.innerHTML = `<span class="badge badge-success"><svg><use href="#i-check"/></svg>${escapeHtml(T("Archivé"))}</span>`;
      } else {
        setStep(item, "archive", "wait");
        status.innerHTML = `<a class="btn btn-sm btn-secondary" href="/ui/documents/${doc.id}">${escapeHtml(T("Valider →"))}</a>`;
      }
    };

    async function processOne(file, item) {
      const form = new FormData();
      form.append("files", file);
      form.append("etiquettes", ($("#upload-tags") || {}).value || "");
      try {
        const data = await api("POST", "/api/v1/documents", form);
        if (data.refuses && data.refuses.length) throw Object.assign(new Error(data.refuses[0].erreur), { data: data.refuses[0] });
        const doc = data.acceptes[0];
        setStep(item, "upload", "done"); setStep(item, "ocr", "doing"); setStep(item, "classify", "doing");
        const done = doc.statut === "en_traitement" ? await pollDocument(doc.id) : doc;
        render(item, done);
        if (done.statut === "archive") toast(`${done.reference} — ${done.categorie_libelle}`, "success");
      } catch (err) {
        setStep(item, "upload", "fail"); item.classList.add("error");
        const result = $(".qi-result", item);
        result.textContent = err.message;
        const existing = err.data && (err.data.document_id || (err.data.refuses && err.data.refuses[0] && err.data.refuses[0].document_id));
        if (existing) { const a = document.createElement("a"); a.href = `/ui/documents/${existing}`; a.textContent = T("Voir le document existant"); result.append(" · ", a); }
        $(".qi-status", item).innerHTML = `<span class="badge badge-danger">${escapeHtml(T("Refusé"))}</span>`;
      }
    }

    function handle(files) {
      const list = Array.from(files).slice(0, 20);
      if (!list.length) return;
      card.classList.remove("hidden");
      list.forEach((file) => {
        const item = tpl.content.firstElementChild.cloneNode(true);
        $(".qi-name", item).textContent = file.name;
        $(".qi-size", item).textContent = formatSize(file.size);
        $(".qi-status", item).innerHTML = '<span class="spinner"></span>';
        queue.prepend(item);
        setStep(item, "upload", "doing");
        running++; update();
        processOne(file, item).finally(() => { running--; update(); });
      });
    }

    ["#file-input", "#camera-input"].forEach((sel) => {
      const input = $(sel);
      if (input) input.addEventListener("change", () => { handle(input.files); input.value = ""; });
    });
    // Glisser-déposer n'importe où sur la page
    const overlay = document.createElement("div");
    overlay.className = "drop-overlay";
    overlay.innerHTML = `<div><svg><use href="#i-upload"/></svg><span></span></div>`;
    $("span", overlay).textContent = $("strong", zone).textContent;
    document.body.appendChild(overlay);
    let depth = 0;
    window.addEventListener("dragenter", (e) => { if (e.dataTransfer?.types?.includes("Files")) { depth++; document.body.classList.add("dragging"); } });
    window.addEventListener("dragleave", () => { depth = Math.max(0, depth - 1); if (!depth) document.body.classList.remove("dragging"); });
    window.addEventListener("dragover", (e) => e.preventDefault());
    window.addEventListener("drop", (e) => { e.preventDefault(); depth = 0; document.body.classList.remove("dragging"); if (e.dataTransfer?.files?.length) handle(e.dataTransfer.files); });
  }

  // ------------------------------------------- Liste : sélection et actions groupées
  function initBulk() {
    const scope = $("[data-bulk-scope]"), bar = $("#bulkbar");
    if (!scope || !bar) return;
    const boxes = () => $$("input[data-select]", scope);
    const selected = () => boxes().filter((b) => b.checked).map((b) => b.value);
    const refresh = () => {
      const ids = selected();
      $("#bulk-count").textContent = ids.length;
      bar.classList.toggle("hidden", !ids.length);
      boxes().forEach((b) => b.closest("tr").classList.toggle("selected", b.checked));
    };
    scope.addEventListener("change", (e) => {
      if (e.target.matches("[data-select-all]")) boxes().forEach((b) => (b.checked = e.target.checked));
      refresh();
    });
    $("[data-bulk-clear]", bar).addEventListener("click", () => { boxes().forEach((b) => (b.checked = false)); $("[data-select-all]", scope).checked = false; refresh(); });
    $$("[data-bulk]", bar).forEach((btn) => btn.addEventListener("click", busy(btn, async () => {
      const ids = selected();
      if (!ids.length) return toast(T("Sélectionnez au moins un document"));
      const action = btn.dataset.bulk;
      const body = { ids, action };
      if (action === "etiqueter") {
        const value = await confirmDialog("Étiquettes à ajouter aux documents sélectionnés", { inputLabel: "Étiquettes (séparées par des virgules)" });
        if (!value) return;
        body.etiquettes = value.split(",").map((s) => s.trim()).filter(Boolean);
      } else if (action === "supprimer" && !(await confirmDialog(`Supprimer définitivement ${ids.length} document(s) non archivé(s) ?`, { danger: true, okLabel: "Supprimer" }))) return;
      else if (action === "archiver" && !(await confirmDialog(`Valider et archiver ${ids.length} document(s) ? Ils deviendront non modifiables.`))) return;
      const res = await api("POST", "/api/v1/documents/bulk", body);
      toast(`${res.traites.length} traité(s)${res.erreurs.length ? `, ${res.erreurs.length} en erreur : ${res.erreurs[0].erreur}` : ""}`, res.erreurs.length ? "error" : "success", 6000);
      setTimeout(() => location.reload(), 900);
    })));
  }

  /** Mise à jour en direct (Server-Sent Events) des documents affichés. */
  function initLiveUpdates() {
    const rows = $$("tr[data-doc-id]");
    if (!rows.length || !window.EventSource) return;
    const ids = new Set(rows.map((r) => r.dataset.docId));
    const pending = rows.some((r) => r.dataset.status === "en_traitement");
    if (!pending) return;
    const source = new EventSource("/api/v1/events");
    source.addEventListener("documents", (e) => {
      let docs = [];
      try { docs = JSON.parse(e.data); } catch { return; }
      if (docs.some((d) => ids.has(d.id) && d.statut !== "en_traitement")) {
        source.close();
        if (!$$("input[data-select]:checked").length) { toast(T("Traitement terminé"), "success", 1800); setTimeout(() => location.reload(), 900); }
      }
    });
  }

  // ------------------------------------------------------ Fiche document
  function initDocument() {
    const head = $("#doc-head");
    if (!head) return;
    const id = head.dataset.docId, reference = head.dataset.reference;
    const form = $("#meta-form");

    const poll = $("[data-poll-document]");
    if (poll) pollDocument(id).then(() => location.reload()).catch(() => {});

    // --- Visionneuse
    const viewer = $("#viewer"), img = $("#viewer-img"), pageBox = $("#viewer-page");
    let page = 1, zoom = 1.5, fit = true;
    pageBox.classList.add("fit");
    const pages = parseInt(viewer.dataset.pages || "1", 10) || 1;
    const showPage = (n, highlights = []) => {
      page = Math.min(Math.max(1, n), pages);
      $("#viewer-pageinfo").textContent = `${page} / ${pages}`;
      $$(".hl", pageBox).forEach((h) => h.remove());
      const draw = () => highlights.filter((z) => z.page === page).forEach((z) => {
        const el = document.createElement("span"); el.className = "hl";
        el.style.left = `${z.x * 100}%`; el.style.top = `${z.y * 100}%`; el.style.width = `${z.l * 100}%`; el.style.height = `${z.h * 100}%`;
        pageBox.appendChild(el);
        if (highlights[0] === z) el.scrollIntoView({ block: "center", inline: "center", behavior: "smooth" });
      });
      const src = `/api/v1/documents/${id}/pages/${page}?zoom=${zoom}`;
      if (img.getAttribute("src") !== src) { img.onload = draw; img.src = src; } else draw();
    };
    if (viewer) {
      img.onerror = () => { pageBox.replaceChildren(Object.assign(document.createElement("p"), { className: "muted", textContent: "Aperçu indisponible" })); };
      showPage(1);
      $$("[data-viewer]", viewer).forEach((b) => b.addEventListener("click", () => {
        const a = b.dataset.viewer;
        if (a === "prev") showPage(page - 1);
        if (a === "next") showPage(page + 1);
        if (a === "zoom-in") { if (fit) { fit = false; } else { zoom = Math.min(2.6, zoom + 0.25); } pageBox.classList.toggle("fit", fit); showPage(page); }
        if (a === "zoom-out") { if (!fit && zoom <= 1.5) { fit = true; } else { zoom = Math.max(1, zoom - 0.25); } pageBox.classList.toggle("fit", fit); showPage(page); }
      }));
    }
    $$("[data-locate]").forEach((btn) => btn.addEventListener("click", busy(btn, async (e) => {
      e.preventDefault();
      const res = await api("GET", `/api/v1/documents/${id}/locate?champ=${encodeURIComponent(btn.dataset.locate)}`);
      if (!res.zones.length) return toast("Valeur introuvable telle quelle dans le document (lecture OCR ou format différent).");
      showPage(res.zones[0].page, res.zones);
    })));

    // --- Suivi des modifications
    const cat = $("#category-select"), saveButton = $("#save-metadata");
    const editButton = $('[data-action="edit-metadata"]'), editNote = $("#metadata-edit-note");
    const newField = $("#new-field-key"), added = $("#metadata-added");
    const originalOptions = newField ? Array.from(newField.options, (opt) => opt.cloneNode(true)) : [];
    const changed = () => $$(".meta-field .changed", form);
    const categoryChanged = () => cat && cat.value !== cat.dataset.initial;
    const pending = () => changed().length + (categoryChanged() ? 1 : 0);
    const updateCount = () => {
      const count = pending();
      const badge = $("#changes-count");
      if (badge) badge.textContent = count ? `${T("Modifications en attente")} · ${count}` : "";
      if (saveButton) saveButton.disabled = !count;
    };
    if (form) {
      $$("[name]", form).forEach((el) => {
        el.dataset.initial = el.value;
      });
      form.addEventListener("input", (event) => {
        const el = event.target;
        if (!el.name) return;
        el.classList.toggle("changed", el.value !== el.dataset.initial);
        updateCount();
      });
      window.addEventListener("beforeunload", (e) => { if (pending()) { e.preventDefault(); e.returnValue = ""; } });
    }
    if (cat) {
      cat.dataset.initial = cat.value;
      cat.addEventListener("change", () => {
        cat.classList.toggle("changed", cat.value !== cat.dataset.initial);
        updateCount();
        if (cat.value !== cat.dataset.initial) toast("Les métadonnées seront ré-extraites pour la nouvelle catégorie à l'enregistrement.");
      });
    }
    if (newField) newField.addEventListener("change", () => {
      const key = newField.value;
      if (!key) return;
      const wrap = document.createElement("label");
      wrap.className = "meta-field meta-field-added";
      const span = document.createElement("span"); span.className = "meta-field-head";
      span.textContent = newField.options[newField.selectedIndex].textContent;
      const input = document.createElement("input"); input.name = key; input.dataset.initial = "";
      input.dir = "auto";
      wrap.append(span, input);
      $(".meta-grid", added).appendChild(wrap);
      added.classList.remove("hidden");
      input.focus();
      newField.querySelector(`option[value="${CSS.escape(key)}"]`).remove();
      newField.value = ""; updateCount();
    });

    const save = async () => {
      const body = { metadonnees: {} };
      changed().forEach((el) => { body.metadonnees[el.name] = el.tagName === "SELECT" ? el.value === "true" : el.value; });
      if (categoryChanged()) body.categorie = cat.value;
      if (!Object.keys(body.metadonnees).length && !body.categorie) { toast(T("Aucune modification à enregistrer")); return; }
      await api("PATCH", `/api/v1/documents/${id}`, body);
      changed().forEach((el) => el.classList.remove("changed"));
      if (cat) cat.dataset.initial = cat.value;
      toast(T("Enregistré"), "success");
      setTimeout(() => location.reload(), 500);
    };
    if (saveButton) form.addEventListener("submit", (e) => {
      e.preventDefault();
      if (form.dataset.locked === "false" && !saveButton.disabled) busy(saveButton, save)().finally(updateCount);
    });
    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s" && saveButton && form.dataset.locked === "false") {
        e.preventDefault();
        if (!saveButton.disabled) form.requestSubmit();
      }
    });

    const actions = {
      "edit-metadata"(btn) {
        form.dataset.locked = "false";
        btn.classList.add("hidden");
        editNote.classList.remove("hidden");
        ($(".meta-field [name]", form) || newField).focus();
      },
      "cancel-metadata"() {
        form.reset();
        changed().forEach((el) => el.classList.remove("changed"));
        $(".meta-grid", added).replaceChildren();
        added.classList.add("hidden");
        newField.replaceChildren(...originalOptions.map((opt) => opt.cloneNode(true)));
        form.dataset.locked = "true";
        editNote.classList.add("hidden");
        editButton.classList.remove("hidden");
        updateCount();
        editButton.focus();
      },
      async archive() {
        if (pending()) { toast("Enregistrez d'abord vos corrections."); return; }
        if (!(await confirmDialog(T("Archiver ce document ? Le fichier deviendra non modifiable.")))) return;
        const doc = await api("POST", `/api/v1/documents/${id}/archive`);
        toast(`${T("Document archivé")} (${doc.archive.stockage})`, "success");
        setTimeout(() => location.reload(), 600);
      },
      async reprocess() { await api("POST", `/api/v1/documents/${id}/reprocess`); toast("Nouveau traitement lancé"); setTimeout(() => location.reload(), 500); },
      async split() {
        if (!(await confirmDialog("Découper ce PDF en plusieurs documents ? Chaque partie sera traitée séparément."))) return;
        const res = await api("POST", `/api/v1/documents/${id}/split`);
        toast(`${res.parties.length} documents créés`, "success");
        setTimeout(() => (location.href = "/ui/documents"), 800);
      },
      async delete() {
        if (!(await confirmDialog(T("Supprimer ce document ? Cette action est définitive."), { danger: true, okLabel: T("Supprimer") }))) return;
        await api("DELETE", `/api/v1/documents/${id}`); location.href = "/ui/documents";
      },
      async integrity() {
        const r = await api("GET", `/api/v1/documents/${id}/integrity`);
        const box = $("#integrity-result");
        box.innerHTML = `<div class="alert ${r.integre ? "alert-success" : "alert-danger"}"><svg><use href="#i-${r.integre ? "shield" : "alert"}"/></svg><div class="alert-body"><strong></strong><br><small class="hash"></small></div></div>`;
        $("strong", box).textContent = r.integre ? "Intégrité vérifiée" : "Intégrité compromise";
        $("small", box).textContent = `${r.detail} · SHA-256 ${(r.sha256_calcule || "-").slice(0, 40)}…`;
        box.scrollIntoView({ block: "nearest", behavior: "smooth" });
      },
      async "legal-hold"(btn) {
        const on = btn.dataset.value === "true";
        const reason = on ? await confirmDialog("Placer ce document sous gel juridique ? Il ne pourra pas être détruit.", { inputLabel: "Motif (litige, contrôle…)" }) : await confirmDialog("Lever le gel juridique ?");
        if (reason === false) return;
        await api("POST", `/api/v1/documents/${id}/legal-hold`, { actif: on, motif: typeof reason === "string" ? reason : "" });
        location.reload();
      },
      async destroy() {
        const value = await confirmDialog(`Destruction définitive (durée de conservation échue). Saisissez la référence ${reference} pour confirmer.`, { inputLabel: "Référence du document", danger: true, okLabel: "Détruire" });
        if (!value) return;
        await api("POST", `/api/v1/documents/${id}/destroy`, { confirmation: value.trim() });
        location.href = "/ui/documents";
      },
    };
    $$("[data-action]").forEach((btn) => {
      if (!actions[btn.dataset.action]) return;
      btn.addEventListener("click", busy(btn, () => { btn.closest("details")?.removeAttribute("open"); return actions[btn.dataset.action](btn); }));
    });

    $$("[data-workflow]").forEach((btn) => btn.addEventListener("click", busy(btn, async () => {
      let comment = "";
      if (btn.dataset.workflow === "rejeter") {
        comment = await confirmDialog("Rejeter cette facture ?", { inputLabel: "Motif du rejet", danger: true, okLabel: "Rejeter" });
        if (!comment) return;
      }
      await api("POST", `/api/v1/documents/${id}/workflow`, { action: btn.dataset.workflow, commentaire: comment });
      toast(T("Enregistré"), "success"); setTimeout(() => location.reload(), 500);
    })));
    $$("[data-revoke]").forEach((btn) => btn.addEventListener("click", busy(btn, async () => {
      if (!(await confirmDialog("Révoquer ce lien ? Il ne fonctionnera plus immédiatement."))) return;
      await api("DELETE", `/api/v1/shares/${btn.dataset.revoke}`); location.reload();
    })));

    const tagsForm = $("#tags-form");
    if (tagsForm) tagsForm.addEventListener("submit", (e) => { e.preventDefault(); busy($("button", tagsForm), async () => {
      const tags = $("#tags-input").value.split(",").map((s) => s.trim()).filter(Boolean);
      await api("PUT", `/api/v1/documents/${id}/tags`, { etiquettes: tags });
      toast(T("Enregistré"), "success"); setTimeout(() => location.reload(), 500);
    })(); });

    const commentForm = $("#comment-form");
    if (commentForm) commentForm.addEventListener("submit", (e) => { e.preventDefault(); busy($("button", commentForm), async () => {
      const text = $("#comment-text").value.trim();
      if (!text) return;
      const c = await api("POST", `/api/v1/documents/${id}/comments`, { texte: text });
      $("#no-comment")?.remove();
      const el = document.createElement("div"); el.className = "comment";
      el.innerHTML = '<span class="avatar"></span><div class="body"><strong></strong> <small></small><p></p></div>';
      $(".avatar", el).textContent = c.auteur.slice(0, 2); $("strong", el).textContent = c.auteur;
      $("small", el).textContent = "à l'instant"; $("p", el).textContent = c.texte;
      $("#comments").appendChild(el); $("#comment-text").value = "";
    })(); });

    const shareForm = $("#share-form");
    if (shareForm) shareForm.addEventListener("submit", (e) => { e.preventDefault(); busy($("#share-submit"), async () => {
      const fd = new FormData(shareForm);
      const body = { jours: parseInt(fd.get("jours"), 10) || 7, mot_de_passe: fd.get("mot_de_passe") || null,
        max_telechargements: parseInt(fd.get("max_telechargements"), 10) || null };
      const link = await api("POST", `/api/v1/documents/${id}/shares`, body);
      $("#share-url").value = link.url.startsWith("http") ? link.url : location.origin + link.url;
      $("#share-result").classList.remove("hidden");
      $("#share-submit").classList.add("hidden");
      toast("Lien créé", "success");
      shareForm.closest("dialog").addEventListener("close", () => location.reload(), { once: true });
    })(); });

    const versionForm = $("#version-form");
    if (versionForm) versionForm.addEventListener("submit", (e) => { e.preventDefault(); busy($("button[type=submit]", versionForm), async () => {
      const doc = await api("POST", `/api/v1/documents/${id}/versions`, new FormData(versionForm));
      toast(`Version ${doc.version} déposée`, "success");
      setTimeout(() => (location.href = `/ui/documents/${doc.id}`), 600);
    })(); });

    const filter = $("#ocr-filter"), pre = $("#ocr-text");
    if (filter && pre) {
      const original = pre.textContent;
      filter.addEventListener("input", () => {
        const term = filter.value.trim();
        if (term.length < 2) { pre.textContent = original; return; }
        const re = new RegExp(term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi");
        pre.innerHTML = escapeHtml(original).replace(re, (m) => `<mark>${m}</mark>`);
      });
    }
  }

  // ----------------------------------------------------------- Paramètres
  function initSettings() {
    const form = $("#settings-form");
    if (!form || form.dataset.readonly === "true") return;
    form.addEventListener("submit", (e) => { e.preventDefault(); busy($("button[type=submit]", form), async () => {
      const body = {};
      $$("input", form).forEach((el) => {
        if (!el.name) return;
        if (el.type === "checkbox") body[el.name] = el.checked;
        else if (el.dataset.type === "integer") body[el.name] = parseInt(el.value, 10);
        else if (el.dataset.type === "number") body[el.name] = parseFloat(el.value);
        else body[el.name] = el.value;
      });
      const saved = await api("PUT", "/api/v1/settings", body);
      const nif = form.elements.namedItem("nif_entreprise");
      if (nif && nif.value === body.nif_entreprise) nif.value = saved.valeurs.nif_entreprise;
      toast(T("Enregistré"), "success");
    })(); });
  }


  function initAdmin() {
    $$("[data-admin-action]").forEach((btn) => btn.addEventListener("click", busy(btn, async () => {
      const r = await api("POST", `/api/v1/admin/${btn.dataset.adminAction}`);
      toast(r.remis_en_file !== undefined ? `${r.remis_en_file} document(s) remis en file` : "Tâches exécutées", "success");
      setTimeout(() => location.reload(), 900);
    })));
  }

  document.addEventListener("DOMContentLoaded", () => {
    initGlobal();
    initUpload();
    initBulk();
    initLiveUpdates();
    initDocument();
    initSettings();
    
    initAdmin();
  });
})();
