(function () {
  "use strict";
  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
  const CSRF = ($('meta[name="csrf"]') || {}).content || "";

  /* ---------- online: il server non lavora in sottofondo, la coda la porta avanti questa pagina ---------- */
  let driving = false;
  window.addEventListener("beforeunload", (e) => { if (driving) { e.preventDefault(); e.returnValue = ""; } });
  const drive = (live, info) => {
    if (live.dataset.drive !== "1" || live.dataset.running !== "1") return;
    driving = true;
    let failures = 0;
    const next = async () => {
      try {
        const r = await fetch(live.dataset.step, { method: "POST", headers: { "X-CSRF": CSRF, Accept: "application/json" } });
        if (!r.ok) throw new Error(r.status);
        const d = await r.json();
        failures = 0;
        if (d.running) setTimeout(next, d.busy ? 4000 : 300); else driving = false;
      } catch (e) {
        if (++failures < 70) setTimeout(next, 6000);      // oltre il tempo dopo il quale il server dà l'elemento per interrotto
        else { driving = false; if (info) info.textContent = "Operazione ferma: ricarica la pagina."; }
      }
    };
    next();
  };
  const CTA = { SIGN_UP: "Iscriviti", APPLY_NOW: "Candidati ora", LEARN_MORE: "Scopri di più", GET_OFFER: "Ottieni offerta",
                CONTACT_US: "Contattaci", GET_QUOTE: "Richiedi preventivo", SUBSCRIBE: "Abbonati", SEE_DETAILS: "Vedi dettagli" };

  /* ---------- elenco palestre: filtri e ricerca ---------- */
  const gymtable = $("#gymtable");
  if (gymtable) {
    let filter = "all";
    const search = $("#gymsearch");
    const apply = () => {
      const q = (search.value || "").trim().toLowerCase();
      $$("tbody tr", gymtable).forEach((tr) => {
        const d = tr.dataset;
        const okF = filter === "all" || (filter === "attive" && d.standby === "0") || (filter === "standby" && d.standby === "1") ||
                    (filter === "noform" && d.noform === "1") || (filter === "review" && d.review === "1");
        tr.style.display = okF && (!q || d.name.includes(q)) ? "" : "none";
      });
    };
    $$("#gymfilters button").forEach((b) => b.addEventListener("click", () => {
      $$("#gymfilters button").forEach((x) => x.classList.remove("on"));
      b.classList.add("on"); filter = b.dataset.f; apply();
    }));
    search.addEventListener("input", apply);
  }

  /* ---------- nuova campagna: selezione palestre, anteprima, totale ---------- */
  const form = $("#newform");
  if (form) {
    const picks = () => $$("#gympick input[type=checkbox]:not(:disabled)");
    const count = () => {
      const n = picks().filter((c) => c.checked).length;
      $("#pickcount").textContent = n + " selezionate";
      total();
    };
    $$("[data-pick]").forEach((b) => b.addEventListener("click", () => {
      const m = b.dataset.pick;
      picks().forEach((c) => {
        const mode = c.closest("label").dataset.mode;
        c.checked = m === "all" || (m !== "none" && mode === m);
      });
      count();
    }));
    $("#gympick").addEventListener("change", count);

    const total = () => {
      const n = picks().filter((c) => c.checked).length;
      const b = parseFloat(($("#budget_eur").value || "").replace(",", "."));
      $("#budgettotal").textContent = n && b > 0
        ? "Budget giornaliero totale: € " + (b * n).toLocaleString("it-IT", { minimumFractionDigits: 2 }) + " (" + n + " palestre × € " + b.toLocaleString("it-IT") + ")"
        : "";
    };
    $("#budget_eur").addEventListener("input", total);

    /* ---- inserzioni: aggiungi / rimuovi; l'anteprima segue quella su cui stai lavorando ---- */
    const adsBox = $("#ads"), tpl = $("#adtpl");
    const maxAds = parseInt(adsBox.dataset.max, 10) || 10;
    let active = null;
    const cards = () => $$(".adcard", adsBox);
    const fld = (card, f) => $('[data-f="' + f + '"]', card);
    const clip = (s, n) => (s.length > n ? s.slice(0, n).trimEnd() + "… altro" : s);

    const preview = () => {
      const list = cards();
      const card = active && adsBox.contains(active) ? active : list[0];
      if (!card) return;
      list.forEach((c) => c.classList.toggle("active", list.length > 1 && c === card));
      $("#pv-which").textContent = list.length > 1 ? "· Inserzione " + (list.indexOf(card) + 1) : "";
      $("#pv-body").textContent = clip(fld(card, "body").value.trim() || "Il testo principale comparirà qui…", 180);
      $("#pv-title").textContent = fld(card, "title").value.trim() || "Titolo";
      $("#pv-desc").textContent = fld(card, "description").value.trim();
      const code = fld(card, "cta").value;       // notorietà: «Nessun pulsante» ha valore vuoto
      const cta = CTA[code] || "Iscriviti";
      $("#pv-cta").textContent = cta; $("#pv-cta2").textContent = cta;
      $("#pv-cta").hidden = !code; $("#pv-cta2").hidden = !code;
      $$(".previews .foot").forEach((f) => (f.hidden = !code));
      // notorietà: link, titolo e descrizione servono solo insieme al pulsante
      list.forEach((c) => {
        const link = $(".linkfield", c);
        if (link) { link.hidden = !fld(c, "cta").value; $(".titlerow", c).hidden = !fld(c, "cta").value; }
      });
      const feed = $("#pv-feed"), story = $("#pv-story");
      feed.style.backgroundImage = card.dataset.feedUrl ? "url(" + card.dataset.feedUrl + ")" : "";
      feed.textContent = card.dataset.feedUrl ? "" : "Grafica Feed";
      story.style.backgroundImage = card.dataset.storyUrl ? "url(" + card.dataset.storyUrl + ")" : "";
    };

    const renumber = () => {
      const list = cards();
      list.forEach((c, i) => {
        $(".adnum", c).textContent = i + 1;
        $(".adremove", c).style.display = list.length > 1 ? "" : "none";
      });
      $("#ad_keys").value = list.map((c) => c.dataset.key).join(",");
      $("#addad").disabled = list.length >= maxAds;
      $("#adcount").textContent = list.length + (list.length === 1 ? " inserzione" : " inserzioni") + " (massimo " + maxAds + ")";
      preview();
    };

    const setActive = (e) => { const c = e.target.closest(".adcard"); if (c && c !== active) { active = c; preview(); } };
    adsBox.addEventListener("focusin", setActive);
    adsBox.addEventListener("input", (e) => { setActive(e); preview(); });
    adsBox.addEventListener("change", (e) => {
      setActive(e);
      const card = e.target.closest(".adcard"), kind = e.target.dataset.f;
      if ((kind === "feed" || kind === "story") && card) {
        const f = e.target.files[0], key = kind + "Url";
        if (card.dataset[key]) URL.revokeObjectURL(card.dataset[key]);
        if (f) card.dataset[key] = URL.createObjectURL(f); else delete card.dataset[key];
      }
      preview();
    });
    adsBox.addEventListener("click", (e) => {
      const btn = e.target.closest(".adremove");
      if (!btn) return;
      const card = btn.closest(".adcard");
      if (cards().length > 1 && confirm("Rimuovere questa inserzione?")) { card.remove(); renumber(); }
    });
    $("#addad").addEventListener("click", () => {
      if (cards().length >= maxAds) return;
      const next = Math.max.apply(null, cards().map((c) => parseInt(c.dataset.key, 10) || 0)) + 1;
      const wrap = document.createElement("div");
      wrap.innerHTML = tpl.innerHTML.replace(/__K__/g, String(next));
      const card = wrap.firstElementChild;
      const first = cards()[0];
      if (first) fld(card, "cta").value = fld(first, "cta").value;      // stesso pulsante della prima, poi si cambia se serve
      adsBox.appendChild(card);
      active = card;
      renumber();
      card.scrollIntoView({ behavior: "smooth", block: "center" });
      fld(card, "body").focus({ preventScroll: true });
    });
    renumber();
    count();

    /* ---- invio: prima le grafiche, una alla volta, poi il resto del modulo ---- */
    const maxUpload = parseInt(form.dataset.maxUpload, 10);
    const fit = async (file) => {
      if (file.size <= maxUpload) return file;
      const img = await createImageBitmap(file);
      let scale = 1, quality = 0.92;
      for (let i = 0; i < 8; i++) {
        const c = document.createElement("canvas");
        c.width = Math.round(img.width * scale); c.height = Math.round(img.height * scale);
        const g = c.getContext("2d");
        g.fillStyle = "#fff"; g.fillRect(0, 0, c.width, c.height); g.drawImage(img, 0, 0, c.width, c.height);
        const blob = await new Promise((res) => c.toBlob(res, "image/jpeg", quality));
        if (blob && blob.size <= maxUpload) return new File([blob], file.name.replace(/\.\w+$/, "") + ".jpg", { type: "image/jpeg" });
        if (quality > 0.85) quality = 0.85; else scale *= 0.85;
      }
      return file;
    };
    let sending = false;
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (sending) return;
      sending = true;
      const btn = $('button[type="submit"]', form), label = btn.textContent;
      const inputs = $$('input[type="file"]', form).filter((i) => i.files.length);
      const added = [];
      const hidden = (name, value) => {
        const h = document.createElement("input");
        h.type = "hidden"; h.name = name; h.value = value;
        form.appendChild(h); added.push(h);
      };
      btn.disabled = true;
      try {
        for (let i = 0; i < inputs.length; i++) {
          btn.textContent = "Carico le grafiche… " + (i + 1) + " di " + inputs.length;
          const input = inputs[i], original = input.files[0];
          const file = await fit(original);
          const fd = new FormData();
          fd.append("kind", input.dataset.f);
          fd.append("file", file, file.name);
          const r = await fetch(form.dataset.upload, { method: "POST", headers: { "X-CSRF": CSRF }, body: fd });
          const d = await r.json().catch(() => ({}));
          if (!r.ok || !d.ok) throw new Error(original.name + ": " + (d.error || "caricamento non riuscito, riprova."));
          hidden(input.name + "_ref", d.file);
          hidden(input.name + "_name", original.name);
        }
        inputs.forEach((i) => (i.disabled = true));
        form.submit();
      } catch (e) {
        added.forEach((h) => h.remove());
        btn.disabled = false; btn.textContent = label; sending = false;
        alert(e.message);
      }
    });
    window.addEventListener("pageshow", (e) => { if (e.persisted) location.reload(); });
  }

  /* ---------- dettaglio campagna: selezione, conferma, aggiornamento stato ---------- */
  const act = $("#actform");
  if (act) {
    const all = $("#selall");
    if (all) all.addEventListener("change", () => $$(".itemcb", act).forEach((c) => (c.checked = all.checked)));

    act.addEventListener("submit", (ev) => {
      const btn = ev.submitter;
      if (!btn || btn.value !== "publish") return;
      const n = $$(".itemcb:checked", act).length;
      if (!n) { ev.preventDefault(); alert("Seleziona almeno una palestra da pubblicare."); return; }
      const budget = parseFloat((act.dataset.budget || "0").replace(",", ".")) * n;
      const real = act.dataset.mode === "reale";
      const na = parseInt(act.dataset.ads || "1", 10);
      const msg = (real ? "ATTENZIONE: modalità REALE.\n\n" : "Modalità simulazione.\n\n") +
        "Stai per pubblicare " + n + (n === 1 ? " campagna" : " campagne") + (na > 1 ? ", ciascuna con " + na + " inserzioni" : "") +
        ".\nBudget giornaliero totale: € " + budget.toLocaleString("it-IT", { minimumFractionDigits: 2 }) + (na > 1 ? " (condiviso tra le inserzioni di ogni palestra)" : "") +
        (real ? "\n\nLe inserzioni verranno attivate e inizieranno a spendere." : "") + "\n\nConfermi?";
      if (!confirm(msg)) { ev.preventDefault(); return; }
      $("#confirm_publish").value = "1";
    });

    const live = $("#live");
    let wasRunning = live && live.dataset.running === "1";
    const poll = async () => {
      try {
        const r = await fetch(live.dataset.url, { headers: { Accept: "application/json" } });
        const d = await r.json();
        d.items.forEach((it) => {
          const tr = $('tr[data-id="' + it.id + '"]', live);
          if (!tr) return;
          const st = $('[data-role="status"]', tr);
          st.textContent = it.label; st.className = "chip " + it.status;
          const er = $('[data-role="error"]', tr);
          er.textContent = it.error; er.style.display = it.error ? "" : "none"; er.className = it.error ? "flash error" : "";
          $('[data-role="note"]', tr).textContent = it.note;
        });
        $("#liveinfo").textContent = d.running ? "Operazione in corso…" + (live.dataset.drive === "1" ? " Tieni aperta questa pagina finché ha finito." : "") : "";
        if (wasRunning && !d.running) { location.reload(); return; }
        wasRunning = d.running;
        if (d.running) setTimeout(poll, 1800);
      } catch (e) { setTimeout(poll, 4000); }
    };
    if (wasRunning) setTimeout(poll, 1200);
    if (live) drive(live, $("#liveinfo"));
  }

  /* ---------- moduli contatti: domande del modello, creazione sulle Pagine ---------- */
  const specform = $("#specform");
  if (specform) {
    const box = $("#qrows"), tpl = $("#qtpl");
    const maxQ = parseInt(box.dataset.max, 10) || 12;
    const rows = () => $$(".qrow", box);
    const sync = () => {
      const list = rows();
      $("#q_keys").value = list.map((r) => r.dataset.key).join(",");
      list.forEach((r, i) => {
        const t = $(".qtype", r).value, custom = t === "CHOICE" || t === "TEXT";
        $(".qlabel", r).style.display = custom ? "" : "none";
        $(".qopts", r).style.display = t === "CHOICE" ? "" : "none";
        $(".qstd", r).style.display = custom ? "none" : "";
        $(".qup", r).disabled = i === 0;
        $(".qdown", r).disabled = i === list.length - 1;
        $(".qdel", r).disabled = list.length <= 1;
      });
      $("#addq").disabled = list.length >= maxQ;
      $("#qcount").textContent = list.length + (list.length === 1 ? " domanda" : " domande") + " (massimo " + maxQ + ")";
    };
    box.addEventListener("change", sync);
    box.addEventListener("click", (e) => {
      const row = e.target.closest(".qrow");
      if (!row) return;
      if (e.target.closest(".qup") && row.previousElementSibling) box.insertBefore(row, row.previousElementSibling);
      else if (e.target.closest(".qdown") && row.nextElementSibling) box.insertBefore(row.nextElementSibling, row);
      else if (e.target.closest(".qdel") && rows().length > 1) row.remove();
      sync();
    });
    $("#addq").addEventListener("click", () => {
      if (rows().length >= maxQ) return;
      const next = Math.max.apply(null, rows().map((r) => parseInt(r.dataset.key, 10) || 0)) + 1;
      const wrap = document.createElement("div");
      wrap.innerHTML = tpl.innerHTML.replace(/__K__/g, String(next));
      box.appendChild(wrap.firstElementChild);
      sync();
    });
    sync();
  }

  const createform = $("#createform");
  if (createform) {
    const gymcbs = () => $$(".gymcb", createform);
    $("#pickmissing").addEventListener("click", () => gymcbs().forEach((c) => (c.checked = true)));
    $("#pickno").addEventListener("click", () => gymcbs().forEach((c) => (c.checked = false)));
    createform.addEventListener("submit", (ev) => {
      const n = gymcbs().filter((c) => c.checked).length;
      if (!n) { ev.preventDefault(); alert("Seleziona almeno una palestra."); return; }
      if (createform.dataset.mode === "reale") {
        const ok = confirm("ATTENZIONE: modalità REALE.\n\nStai per creare " + n + (n === 1 ? " modulo" : " moduli") +
          " sulle Pagine Facebook delle palestre selezionate.\nI moduli sono subito attivi e non si possono cancellare, solo archiviare.\n\nConfermi?");
        if (!ok) { ev.preventDefault(); return; }
        $("#confirm_create").value = "1";
      }
    });

    const live = $("#formslive");
    let wasRunning = live && live.dataset.running === "1";
    const poll = async () => {
      try {
        const d = await (await fetch(live.dataset.url, { headers: { Accept: "application/json" } })).json();
        d.gyms.forEach((g) => {
          const tr = $('tr[data-slug="' + g.slug + '"]', live);
          if (!tr) return;
          const st = $('[data-role="status"]', tr);
          st.textContent = g.label; st.className = "chip " + g.status;
          const er = $('[data-role="error"]', tr);
          er.textContent = g.error; er.style.display = g.error ? "" : "none"; er.className = g.error ? "flash error" : "";
          $('[data-role="note"]', tr).textContent = g.note;
        });
        $("#formsinfo").textContent = d.running ? "Creazione in corso…" + (live.dataset.drive === "1" ? " Tieni aperta questa pagina finché ha finito." : "") : "";
        if (wasRunning && !d.running) { location.reload(); return; }
        wasRunning = d.running;
        if (d.running) setTimeout(poll, 1500);
      } catch (e) { setTimeout(poll, 4000); }
    };
    if (wasRunning) setTimeout(poll, 1000);
    drive(live, $("#formsinfo"));
  }
})();
