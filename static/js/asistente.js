/* BAKELY · Asistente escrito y por voz */
(() => {
  const raiz = document.getElementById("asistente");
  if (!raiz) return;

  let sugerenciasIniciales = [];
  try {
    sugerenciasIniciales = JSON.parse(raiz.dataset.sugerencias || "[]");
  } catch (e) {
    console.warn("No se pudieron parsear data-sugerencias:", e);
  }

  const cfg = {
    modulo: raiz.dataset.modulo || "",
    titulo: raiz.dataset.titulo || "Asistente BAKELY",
    url: raiz.dataset.url || "",
    historial: raiz.dataset.historial || "",
    reiniciar: raiz.dataset.reiniciar || "",
    sugerencias: Array.isArray(sugerenciasIniciales) ? sugerenciasIniciales : [],
  };

  const $ = (s) => raiz.querySelector(s);
  const panel = $(".asis");
  const lanzador = $(".asis-lanzador");
  const log = $(".asis-log");
  const entrada = $("textarea");
  const mic = $(".asis-mic");
  const estado = $(".asis-estado");
  const btnVoz = $("[data-accion='voz']");
  const btnDetener = $("[data-accion='detener']");
  const sugerencias = $(".asis-sugerencias");
  const btnCerrar = $("[data-accion='cerrar']");
  const btnReiniciar = $("[data-accion='reiniciar']");
  const form = $("form");

  if (!panel || !lanzador) return;

  const guardar = (k, v) => { try { localStorage.setItem(k, v); } catch (e) {} };
  const leer = (k) => { try { return localStorage.getItem(k); } catch (e) { return null; } };
  let leerEnVoz = leer("bakely-voz") === "1";
  let cargado = false;

  function csrf() {
    const m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : "";
  }

  function el(tag, attrs = {}, texto) {
    const n = document.createElement(tag);
    Object.entries(attrs).forEach(([k, v]) => n.setAttribute(k, v));
    if (texto !== undefined) n.textContent = texto;
    return n;
  }

  function pintar(m) {
    if (!log) return;
    const usuario = m.autor === "USUARIO";
    const caja = el("div", { class: `msg ${usuario ? "usuario" : "asist"}${m.pendiente ? " pendiente" : ""}` });
    if (usuario && m.canal === "VOZ") caja.appendChild(el("span", { class: "canal" }, "Dictado por voz"));
    caja.appendChild(document.createTextNode(m.texto || ""));

    if (m.tabla && Array.isArray(m.tabla.filas) && m.tabla.filas.length) {
      const wrap = el("div", { class: "tabla-wrap" });
      const t = el("table");
      const thead = el("thead");
      const tr = el("tr");
      (m.tabla.columnas || []).forEach((c) => tr.appendChild(el("th", {}, c)));
      thead.appendChild(tr);
      t.appendChild(thead);

      const tb = el("tbody");
      m.tabla.filas.forEach((f) => {
        const r = el("tr");
        f.forEach((c) => r.appendChild(el("td", {}, c == null ? "—" : String(c))));
        tb.appendChild(r);
      });
      t.appendChild(tb);
      wrap.appendChild(t);
      caja.appendChild(wrap);
    }

    if (Array.isArray(m.enlaces) && m.enlaces.length) {
      const e = el("div", { class: "enlaces" });
      m.enlaces.filter((x) => x && x.url).forEach((x) => e.appendChild(el("a", { href: x.url }, x.texto || x.url)));
      caja.appendChild(e);
    }

    if (m.pendiente && m.ultimo) {
      const c = el("div", { class: "confirmar" });
      const si = el("button", { class: "btn-bk sm ok", type: "button" }, "Sí, registrar");
      const no = el("button", { class: "btn-bk sm", type: "button" }, "No");
      si.onclick = () => { c.remove(); enviar("sí", "TEXTO"); };
      no.onclick = () => { c.remove(); enviar("no", "TEXTO"); };
      c.append(si, no);
      caja.appendChild(c);
    }

    log.appendChild(caja);
    log.scrollTop = log.scrollHeight;
  }

  async function cargarHistorial() {
    if (cargado || !cfg.historial) return;
    cargado = true;
    try {
      const r = await fetch(cfg.historial, { credentials: "same-origin" });
      const d = await r.json();
      if (d.mensajes && d.mensajes.length) d.mensajes.forEach(pintar);
      else pintar({ autor: "ASIST", texto: `Hola, soy el ${cfg.titulo}. Escríbeme o pulsa el micrófono y habla.` });
    } catch (e) {
      pintar({ autor: "ASIST", texto: "No pude cargar el historial. Revisa la conexión." });
    }
  }

  let ocupado = false;
  async function enviar(texto, canal) {
    texto = (texto || "").trim();
    if (!texto || ocupado || !cfg.url) return;
    ocupado = true;
    pintar({ autor: "USUARIO", texto, canal });
    if (entrada) entrada.value = "";
    if (estado) estado.textContent = "Consultando…";
    try {
      const r = await fetch(cfg.url, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
        body: JSON.stringify({ texto, canal }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || d.detail || `Error ${r.status}`);
      if (log) log.querySelectorAll(".confirmar").forEach((n) => n.remove());
      pintar({ autor: "ASIST", ...d, ultimo: true });
      if (estado) estado.textContent = d.pendiente ? "Esperando tu confirmación: di o escribe «sí» o «no»." : "";
      hablar(d.voz || d.texto);
    } catch (e) {
      pintar({ autor: "ASIST", texto: `No se pudo procesar: ${e.message}` });
      if (estado) estado.textContent = "";
    } finally {
      ocupado = false;
    }
  }

  const sintesis = "speechSynthesis" in window ? window.speechSynthesis : null;
  function vozEspanol() {
    const voces = sintesis ? sintesis.getVoices() : [];
    return voces.find((v) => /es[-_](EC|CO|PE|MX|419|US)/i.test(v.lang)) || voces.find((v) => /^es/i.test(v.lang));
  }
  function hablar(texto) {
    if (!leerEnVoz || !sintesis || !texto) return;
    sintesis.cancel();
    const u = new SpeechSynthesisUtterance(texto.slice(0, 600));
    const v = vozEspanol();
    if (v) u.voice = v;
    u.lang = v ? v.lang : "es-EC";
    u.rate = 1.02;
    sintesis.speak(u);
  }
  function pintarBotonVoz() {
    if (!btnVoz) return;
    btnVoz.setAttribute("aria-pressed", leerEnVoz ? "true" : "false");
    btnVoz.title = leerEnVoz ? "Silenciar respuestas" : "Leer respuestas en voz alta";
    btnVoz.innerHTML = `<i data-lucide="${leerEnVoz ? "volume-2" : "volume-x"}"></i>`;
    if (window.lucide && typeof window.lucide.createIcons === "function") {
      window.lucide.createIcons();
    }
  }

  if (btnVoz || btnDetener) {
    if (!sintesis) {
      if (btnVoz) { btnVoz.disabled = true; btnVoz.title = "Este navegador no puede leer en voz alta"; }
      if (btnDetener) btnDetener.disabled = true;
    } else {
      if (btnVoz) {
        btnVoz.addEventListener("click", () => {
          leerEnVoz = !leerEnVoz;
          guardar("bakely-voz", leerEnVoz ? "1" : "0");
          if (!leerEnVoz) sintesis.cancel();
          pintarBotonVoz();
        });
      }
      if (btnDetener) btnDetener.addEventListener("click", () => sintesis.cancel());
      pintarBotonVoz();
    }
  }

  const Reconocimiento = window.SpeechRecognition || window.webkitSpeechRecognition;
  let rec = null, escuchando = false, textoFinal = "";
  if (mic) {
    if (!Reconocimiento) {
      mic.disabled = true;
      mic.title = "Tu navegador no permite dictado. Usa Chrome o Edge, o escribe tu consulta.";
    } else if (!window.isSecureContext) {
      mic.disabled = true;
      mic.title = "El dictado requiere HTTPS (o localhost).";
    } else {
      rec = new Reconocimiento();
      rec.lang = "es-EC";
      rec.interimResults = true;
      rec.continuous = false;
      rec.onstart = () => {
        escuchando = true;
        textoFinal = "";
        mic.classList.add("escuchando");
        if (estado) estado.textContent = "Escuchando… habla ahora.";
        if (sintesis) sintesis.cancel();
      };
      rec.onresult = (ev) => {
        let parcial = "";
        for (let i = ev.resultIndex; i < ev.results.length; i++) {
          if (ev.results[i].isFinal) textoFinal += ev.results[i][0].transcript;
          else parcial += ev.results[i][0].transcript;
        }
        if (entrada) entrada.value = (textoFinal + " " + parcial).trim();
      };
      rec.onerror = (ev) => {
        const motivos = {
          "not-allowed": "Permiso de micrófono denegado.",
          "no-speech": "No se escuchó nada.",
          "audio-capture": "No se encontró un micrófono.",
          network: "Sin conexión con el servicio de voz.",
        };
        if (estado) estado.textContent = motivos[ev.error] || `Error de dictado: ${ev.error}`;
      };
      rec.onend = () => {
        escuchando = false;
        mic.classList.remove("escuchando");
        if (textoFinal.trim()) {
          if (estado) estado.textContent = "";
          enviar(textoFinal, "VOZ");
        } else if (estado && !estado.textContent.startsWith("Error") && !estado.textContent.includes("micrófono")) {
          estado.textContent = "";
        }
      };
    }

    mic.addEventListener("click", () => {
      if (!rec) return;
      if (escuchando) rec.stop();
      else { try { rec.start(); } catch (e) {} }
    });
  }

  function abrir() {
    panel.hidden = false;
    lanzador.hidden = true;
    cargarHistorial();
    if (entrada) entrada.focus();
  }

  function cerrar() {
    panel.hidden = true;
    lanzador.hidden = false;
    if (rec && escuchando) rec.stop();
    if (sintesis) sintesis.cancel();
    lanzador.focus();
  }

  lanzador.addEventListener("click", abrir);
  if (btnCerrar) btnCerrar.addEventListener("click", cerrar);
  panel.addEventListener("keydown", (e) => { if (e.key === "Escape") cerrar(); });

  if (btnReiniciar) {
    btnReiniciar.addEventListener("click", async () => {
      if (!cfg.reiniciar) return;
      await fetch(cfg.reiniciar, { method: "POST", credentials: "same-origin", headers: { "X-CSRFToken": csrf() } });
      if (log) log.innerHTML = "";
      cargado = false;
      cargarHistorial();
    });
  }

  if (form) form.addEventListener("submit", (e) => { e.preventDefault(); enviar(entrada ? entrada.value : "", "TEXTO"); });
  if (entrada) {
    entrada.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        enviar(entrada.value, "TEXTO");
      }
    });
  }

  if (sugerencias) {
    sugerencias.innerHTML = "";
    cfg.sugerencias.slice(0, 4).forEach((s) => {
      const b = el("button", { type: "button" }, s);
      b.onclick = () => enviar(s, "TEXTO");
      sugerencias.appendChild(b);
    });
  }

  if (sintesis && sintesis.onvoiceschanged !== undefined) sintesis.onvoiceschanged = () => {};
})();
