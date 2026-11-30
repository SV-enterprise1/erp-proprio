// Visita técnica: funciona sem internet. A visita (com fotos reduzidas e o croqui) fica no aparelho (IndexedDB) e
// sobe para o sistema quando a conexão volta. Os dados para escolher a OS e o token vêm de /api/campo/dados.
(function () {
  "use strict";
  var form = document.getElementById("form-visita");
  if (!form) return;
  var dados = null;
  var fotos = [];
  var desenhou = false;

  function $(id) { return document.getElementById(id); }
  function aviso(texto, tipo) {
    var a = $("aviso");
    a.textContent = texto;
    a.className = "flash " + (tipo || "ok");
    a.hidden = false;
    window.scrollTo(0, 0);
  }
  function online() { return navigator.onLine !== false; }
  function mostrarConexao() {
    var c = $("conexao");
    c.textContent = online() ? "online" : "sem internet";
    c.className = "tag " + (online() ? "verde" : "amarela");
  }
  function chave() {
    var a = new Uint8Array(12);
    (window.crypto || window.msCrypto).getRandomValues(a);
    return Array.prototype.map.call(a, function (x) { return ("0" + x.toString(16)).slice(-2); }).join("");
  }

  // ---------- banco no aparelho ----------
  function banco() {
    return new Promise(function (ok, erro) {
      var r = indexedDB.open("erp-visitas", 1);
      r.onupgradeneeded = function () { r.result.createObjectStore("visitas", { keyPath: "chave" }); };
      r.onsuccess = function () { ok(r.result); };
      r.onerror = function () { erro(r.error); };
    });
  }
  function operar(modo, fn) {
    return banco().then(function (db) {
      return new Promise(function (ok, erro) {
        var t = db.transaction("visitas", modo);
        var resultado = fn(t.objectStore("visitas"));
        t.oncomplete = function () { ok(resultado && resultado.result !== undefined ? resultado.result : resultado); };
        t.onerror = function () { erro(t.error); };
      });
    });
  }
  function guardar(v) { return operar("readwrite", function (s) { return s.put(v); }); }
  function apagar(k) { return operar("readwrite", function (s) { return s.delete(k); }); }
  function todas() { return operar("readonly", function (s) { return s.getAll(); }); }

  // ---------- dados do sistema ----------
  function carregarDados() {
    try { dados = JSON.parse(localStorage.getItem("visita:dados") || "null"); } catch (e) { dados = null; }
    preencherOS();
    if (!online()) return Promise.resolve();
    return fetch("/api/campo/dados", { credentials: "same-origin", cache: "no-store" }).then(function (r) {
      if (r.status === 401) { aviso("Entre no sistema (com internet) para enviar as visitas. Você pode salvar no aparelho mesmo assim.", "erro"); return; }
      if (!r.ok) return;
      return r.json().then(function (d) {
        dados = d;
        try { localStorage.setItem("visita:dados", JSON.stringify({ csrf: d.csrf, os: d.os, usuario: d.usuario })); } catch (e) { /* cheio */ }
        preencherOS();
      });
    }).catch(function () { /* sem conexão */ });
  }
  function preencherOS() {
    var sel = form.querySelector(".lista-os");
    while (sel.options.length > 1) sel.remove(1);
    ((dados && dados.os) || []).forEach(function (o) { sel.appendChild(new Option("OS " + o.numero + " · " + o.descricao, o.id)); });
  }

  // ---------- medidas ----------
  function novaMedida(m) {
    m = m || {};
    var linha = document.createElement("div");
    linha.className = "linha-medida";
    [["descricao", "o que (ex.: vão da escada)", 120], ["valor", "medida", 30], ["unidade", "m", 10]].forEach(function (c) {
      var i = document.createElement("input");
      i.name = "m_" + c[0];
      i.placeholder = c[1];
      i.maxLength = c[2];
      i.value = m[c[0]] || (c[0] === "unidade" ? "m" : "");
      if (c[0] === "valor") i.inputMode = "decimal";
      i.setAttribute("aria-label", c[1]);
      linha.appendChild(i);
    });
    var x = document.createElement("button");
    x.type = "button";
    x.className = "btn sec peq";
    x.textContent = "×";
    x.setAttribute("aria-label", "Tirar medida");
    x.addEventListener("click", function () { linha.remove(); });
    linha.appendChild(x);
    $("medidas").appendChild(linha);
  }
  $("mais-medida").addEventListener("click", function () { novaMedida(); });

  // ---------- fotos (reduzidas no aparelho) ----------
  function reduzir(arquivo) {
    return new Promise(function (ok, erro) {
      var leitor = new FileReader();
      leitor.onload = function () {
        var img = new Image();
        img.onload = function () {
          var max = 1600, w = img.width, h = img.height;
          if (w > max || h > max) { var f = max / Math.max(w, h); w = Math.round(w * f); h = Math.round(h * f); }
          var c = document.createElement("canvas");
          c.width = w; c.height = h;
          c.getContext("2d").drawImage(img, 0, 0, w, h);
          ok(c.toDataURL("image/jpeg", 0.72));
        };
        img.onerror = erro;
        img.src = leitor.result;
      };
      leitor.onerror = erro;
      leitor.readAsDataURL(arquivo);
    });
  }
  function mostrarFotos() {
    var box = $("previas");
    box.innerHTML = "";
    fotos.forEach(function (f, n) {
      var d = document.createElement("div");
      d.className = "previa";
      var img = document.createElement("img");
      img.src = f.imagem;
      img.alt = "Foto " + (n + 1);
      var leg = document.createElement("input");
      leg.placeholder = "legenda";
      leg.maxLength = 200;
      leg.value = f.legenda || "";
      leg.addEventListener("input", function () { f.legenda = leg.value; });
      var x = document.createElement("button");
      x.type = "button";
      x.className = "btn sec peq";
      x.textContent = "Tirar";
      x.addEventListener("click", function () { fotos.splice(n, 1); mostrarFotos(); });
      d.appendChild(img); d.appendChild(leg); d.appendChild(x);
      box.appendChild(d);
    });
  }
  $("fotos").addEventListener("change", function (e) {
    var arquivos = Array.prototype.slice.call(e.target.files || []).slice(0, 30 - fotos.length);
    Promise.all(arquivos.map(reduzir)).then(function (lista) {
      lista.forEach(function (img) { fotos.push({ imagem: img, legenda: "" }); });
      mostrarFotos();
      e.target.value = "";
    }).catch(function () { aviso("Não deu para ler uma das fotos.", "erro"); });
  });

  // ---------- croqui ----------
  var canvas = $("croqui");
  var ctx = canvas.getContext("2d");
  var ativo = false, ultimo = null;
  function limparCroqui() {
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    desenhou = false;
  }
  limparCroqui();
  ctx.lineWidth = 4; ctx.lineCap = "round"; ctx.lineJoin = "round"; ctx.strokeStyle = "#0A2A6B";
  function ponto(e) {
    var r = canvas.getBoundingClientRect();
    return { x: (e.clientX - r.left) * canvas.width / r.width, y: (e.clientY - r.top) * canvas.height / r.height };
  }
  canvas.addEventListener("pointerdown", function (e) { e.preventDefault(); ativo = true; ultimo = ponto(e); canvas.setPointerCapture(e.pointerId); });
  canvas.addEventListener("pointermove", function (e) {
    if (!ativo) return;
    e.preventDefault();
    var p = ponto(e);
    ctx.beginPath(); ctx.moveTo(ultimo.x, ultimo.y); ctx.lineTo(p.x, p.y); ctx.stroke();
    ultimo = p; desenhou = true;
  });
  ["pointerup", "pointercancel", "pointerleave"].forEach(function (t) { canvas.addEventListener(t, function () { ativo = false; }); });
  $("limpar-croqui").addEventListener("click", limparCroqui);

  // ---------- salvar e enviar ----------
  function hojeISO() {
    var d = new Date();
    return d.getFullYear() + "-" + ("0" + (d.getMonth() + 1)).slice(-2) + "-" + ("0" + d.getDate()).slice(-2);
  }
  form.elements.data.value = hojeISO();
  novaMedida();

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var f = form.elements;
    var medidas = Array.prototype.map.call(document.querySelectorAll(".linha-medida"), function (l) {
      return { descricao: l.querySelector("[name=m_descricao]").value, valor: l.querySelector("[name=m_valor]").value,
               unidade: l.querySelector("[name=m_unidade]").value };
    }).filter(function (m) { return m.descricao || m.valor; });
    if (!f.cliente_nome.value.trim() && !f.servico.value.trim()) { aviso("Informe o cliente ou o que ele quer.", "erro"); return; }
    var v = { chave: chave(), cliente_nome: f.cliente_nome.value, contato: f.contato.value, telefone: f.telefone.value,
              endereco: f.endereco.value, data: f.data.value, os_id: f.os_id.value, servico: f.servico.value,
              observacoes: f.observacoes.value, medidas: medidas, fotos: fotos.slice(),
              croqui: desenhou ? canvas.toDataURL("image/png") : "", salva_em: new Date().toISOString(), erro: "" };
    guardar(v).then(function () {
      form.reset();
      form.elements.data.value = hojeISO();
      $("medidas").innerHTML = ""; novaMedida();
      fotos = []; mostrarFotos(); limparCroqui();
      aviso("Visita salva no aparelho." + (online() ? " Enviando…" : " Sobe quando a internet voltar."));
      return mostrarPendentes().then(enviarTudo);
    }).catch(function () { aviso("Não deu para salvar no aparelho (sem espaço?). Tire algumas fotos e tente de novo.", "erro"); });
  });

  function mostrarPendentes() {
    return todas().then(function (lista) {
      $("n-pendentes").textContent = lista.length;
      var ul = $("pendentes");
      ul.innerHTML = "";
      lista.forEach(function (v) {
        var li = document.createElement("li");
        li.textContent = (v.cliente_nome || v.servico) + " · " + v.data + " · " + v.fotos.length + " foto(s)" + (v.erro ? " · " + v.erro : "");
        ul.appendChild(li);
      });
      return lista;
    });
  }

  var enviando = false;
  function enviarTudo() {
    if (enviando || !online()) return Promise.resolve();
    if (!dados || !dados.csrf) return carregarDados();
    enviando = true;
    return todas().then(function (lista) {
      return lista.reduce(function (p, v) {
        return p.then(function () {
          var corpo = Object.assign({}, v);
          delete corpo.erro; delete corpo.salva_em;
          return fetch("/api/visitas/enviar", { method: "POST", credentials: "same-origin",
            headers: { "Content-Type": "application/json", "X-CSRF": dados.csrf }, body: JSON.stringify(corpo) })
            .then(function (r) {
              return r.json().catch(function () { return {}; }).then(function (j) {
                if (r.ok) { aviso("Visita enviada: " + (v.cliente_nome || v.servico) + "."); return apagar(v.chave); }
                if (r.status === 401 || r.status === 400 && !j.mensagem) { dados = null; throw new Error("login"); }
                v.erro = j.mensagem || ("erro " + r.status);
                return guardar(v);
              });
            });
        });
      }, Promise.resolve());
    }).catch(function (e) {
      if (e && e.message === "login") aviso("Entre no sistema para enviar as visitas guardadas.", "erro");
    }).then(function () { enviando = false; return mostrarPendentes(); });
  }
  $("enviar-agora").addEventListener("click", function () { carregarDados().then(enviarTudo); });
  window.addEventListener("online", function () { mostrarConexao(); carregarDados().then(enviarTudo); });
  window.addEventListener("offline", mostrarConexao);
  mostrarConexao();
  carregarDados().then(mostrarPendentes).then(enviarTudo);
})();
