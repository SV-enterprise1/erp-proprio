// Modo campo: funciona sem internet. Dados (OS, colaboradores, materiais) e a fila de lançamentos ficam no
// aparelho (localStorage), separados por usuário; a fila sobe sozinha quando a conexão volta.
(function () {
  "use strict";
  var CHAVE_DADOS = "campo:dados";
  var dados = null;
  var enviando = false;

  function ler(chave, padrao) {
    try { var v = localStorage.getItem(chave); return v ? JSON.parse(v) : padrao; } catch (e) { return padrao; }
  }
  function gravar(chave, valor) {
    try { localStorage.setItem(chave, JSON.stringify(valor)); return true; } catch (e) { return false; }
  }
  function chaveFila() { return dados ? "campo:fila:" + dados.usuario.id : null; }
  function fila() { return chaveFila() ? ler(chaveFila(), []) : []; }
  function salvarFila(f) { if (chaveFila()) gravar(chaveFila(), f); }
  function $(sel) { return document.querySelector(sel); }
  function $$(sel) { return Array.prototype.slice.call(document.querySelectorAll(sel)); }
  function novaChave() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 12);
  }
  function hojeISO() {
    var d = new Date(); d.setMinutes(d.getMinutes() - d.getTimezoneOffset());
    return d.toISOString().slice(0, 10);
  }
  function quando(iso) {
    try { return new Date(iso).toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }); }
    catch (e) { return iso; }
  }
  function aviso(texto, tipo) {
    var a = $("#aviso");
    a.textContent = texto; a.className = "flash " + (tipo || "ok"); a.hidden = !texto;
  }

  // ---------- conexão ----------
  function online() { return navigator.onLine !== false; }
  function mostrarConexao() {
    var c = $("#conexao");
    c.textContent = online() ? "com internet" : "sem internet";
    c.className = "tag " + (online() ? "verde" : "amarela");
  }

  // ---------- dados de referência ----------
  function preencher() {
    var info = $("#info-dados");
    if (!dados) {
      info.textContent = online() ? "Baixando os dados…" : "Abra esta tela uma vez com internet para baixar as OS e os materiais.";
      return;
    }
    info.textContent = dados.usuario.nome + " · dados de " + quando(dados.gerado_em) + " · " + dados.os.length + " OS abertas";
    $$(".lista-os").forEach(function (sel) {
      var atual = sel.value;
      sel.innerHTML = "";
      sel.appendChild(new Option("Escolha a OS", ""));
      dados.os.forEach(function (o) { sel.appendChild(new Option("OS " + o.numero + " · " + o.descricao, o.id)); });
      sel.value = atual;
    });
    var dl = $("#colaboradores"); dl.innerHTML = "";
    dados.colaboradores.forEach(function (n) { var op = document.createElement("option"); op.value = n; dl.appendChild(op); });
    $("#aba-horas").hidden = !dados.usuario.apontar;
    $("#aba-saida").hidden = !dados.usuario.saida;
    if (!dados.usuario.apontar && dados.usuario.saida) abrirAba("saida");
    filtrarMateriais();
  }

  function baixarDados() {
    if (!online()) return Promise.resolve(false);
    return fetch("/api/campo/dados", { credentials: "same-origin", cache: "no-store" }).then(function (r) {
      if (r.status === 401) {
        aviso("Entre no sistema para baixar os dados e enviar os lançamentos.", "erro");
        mostrarEntrar(); return false;
      }
      if (!r.ok) return false;
      return r.json().then(function (d) {
        dados = d; gravar(CHAVE_DADOS, d); preencher(); mostrarFila(); return true;
      });
    }).catch(function () { return false; });
  }

  function mostrarEntrar() {
    var a = $("#aviso");
    var link = document.createElement("a");
    link.href = "/entrar?proximo=/campo"; link.textContent = " Entrar"; link.className = "btn peq";
    a.appendChild(link);
  }

  // ---------- material (busca) ----------
  function filtrarMateriais() {
    var sel = $("#lista-materiais");
    if (!sel || !dados) return;
    var termo = ($("#busca-material").value || "").toLowerCase().trim();
    var partes = termo.split(/\s+/).filter(Boolean);
    sel.innerHTML = "";
    var n = 0;
    var exato = dados.produtos.filter(function (p) { return termo && (p.ean === termo || (p.codigo || "").toLowerCase() === termo); });
    if (exato.length === 1) {  // código de barras ou código exato: escolhe direto
      sel.appendChild(new Option(exato[0].nome + " (" + exato[0].unidade + ")", exato[0].id));
      sel.selectedIndex = 0; escolheuMaterial(); return;
    }
    dados.produtos.forEach(function (p) {
      if (n >= 60) return;
      var texto = (p.nome + " " + p.codigo + " " + (p.ean || "")).toLowerCase();
      if (partes.every(function (t) { return texto.indexOf(t) >= 0; })) {
        sel.appendChild(new Option(p.nome + " (" + p.unidade + ")", p.id)); n++;
      }
    });
    if (n === 1) sel.selectedIndex = 0;
    escolheuMaterial();
  }
  function produto(id) { return (dados ? dados.produtos : []).filter(function (p) { return String(p.id) === String(id); })[0]; }
  function escolheuMaterial() {
    var p = produto($("#lista-materiais").value);
    $("#unidade-material").textContent = p ? "(" + p.unidade + ")" : "";
    var retirada = (document.querySelector("input[name=tipo]:checked") || {}).value !== "devolucao";
    $("#campo-gasto").hidden = !(p && p.troca && retirada);
  }

  // ---------- lançar ----------
  function os(id) { return (dados ? dados.os : []).filter(function (o) { return String(o.id) === String(id); })[0]; }

  function lancar(tipo, campos, resumo) {
    if (!dados) { aviso("Abra esta tela com internet uma vez para baixar os dados.", "erro"); return; }
    var f = fila();
    f.push({ chave: novaChave(), tipo: tipo, dados: campos, feito_em: new Date().toISOString(),
             situacao: "pendente", mensagem: "", resumo: resumo });
    salvarFila(f);
    mostrarFila();
    aviso(online() ? "Lançado. Enviando…" : "Guardado no aparelho. Vai subir quando a internet voltar.", "ok");
    enviar();
  }

  function formHoras(e) {
    e.preventDefault();
    var f = e.target, o = os(f.os.value);
    if (!o || !f.colaborador.value.trim() || !f.horas.value.trim()) { aviso("Preencha OS, quem trabalhou e as horas.", "erro"); return; }
    lancar("apontamento", { os: f.os.value, colaborador: f.colaborador.value.trim(), horas: f.horas.value.trim(),
                            data: f.data.value || hojeISO(), descricao: f.descricao.value.trim() },
           f.horas.value.trim() + " h · " + f.colaborador.value.trim() + " · OS " + o.numero);
    f.horas.value = ""; f.descricao.value = "";
  }

  function formSaida(e) {
    e.preventDefault();
    var f = e.target, o = os(f.os.value), p = produto(f.produto.value);
    var tipo = (f.querySelector("input[name=tipo]:checked") || {}).value || "retirada";
    if (!o || !p || !f.quantidade.value.trim() || !f.quem.value.trim()) {
      aviso("Preencha OS, material, quantidade e quem retirou.", "erro"); return;
    }
    lancar(tipo, { os: f.os.value, produto: f.produto.value, quantidade: f.quantidade.value.trim(),
                   gasto_devolvido: f.gasto_devolvido.value.trim(), quem: f.quem.value.trim(), obs: f.obs.value.trim() },
           (tipo === "devolucao" ? "Devolução: " : "Saída: ") + f.quantidade.value.trim() + " " + p.unidade + " " +
           p.nome + " · OS " + o.numero);
    f.quantidade.value = ""; f.gasto_devolvido.value = ""; f.obs.value = "";
  }

  // ---------- fila ----------
  function mostrarFila() {
    var f = fila(), ul = $("#fila");
    var pendentes = f.filter(function (x) { return x.situacao === "pendente"; }).length;
    var recusados = f.filter(function (x) { return x.situacao === "recusado"; }).length;
    $("#n-fila").textContent = pendentes + recusados;
    $("#n-fila").className = "tag " + (recusados ? "verm" : (pendentes ? "amarela" : ""));
    $("#info-fila").textContent = pendentes ? pendentes + " para enviar" : (recusados ? "" : "Tudo enviado.");
    ul.innerHTML = "";
    f.slice().reverse().forEach(function (x) {
      var li = document.createElement("li");
      var tag = document.createElement("span");
      tag.className = "tag " + ({ ok: "verde", recusado: "verm", pendente: "amarela" })[x.situacao];
      tag.textContent = ({ ok: "enviado", recusado: "recusado", pendente: "aguardando" })[x.situacao];
      var texto = document.createElement("div");
      var b = document.createElement("b"); b.textContent = x.resumo; texto.appendChild(b);
      var sub = document.createElement("small"); sub.className = "mute";
      sub.textContent = " · " + quando(x.feito_em) + (x.mensagem && x.situacao === "recusado" ? " · " + x.mensagem : "");
      texto.appendChild(sub);
      li.appendChild(tag); li.appendChild(texto);
      if (x.situacao !== "ok") {
        var tirar = document.createElement("button");
        tirar.type = "button"; tirar.className = "btn sec peq"; tirar.textContent = "Tirar";
        tirar.dataset.tirar = x.chave;
        li.appendChild(tirar);
      }
      ul.appendChild(li);
    });
  }

  function tirar(chave) {
    if (!window.confirm("Tirar este lançamento da fila? Ele não será enviado.")) return;
    salvarFila(fila().filter(function (x) { return x.chave !== chave; }));
    mostrarFila();
  }

  function limparAntigos() {
    var limite = Date.now() - 3 * 24 * 3600 * 1000;
    salvarFila(fila().filter(function (x) { return x.situacao !== "ok" || new Date(x.feito_em).getTime() > limite; }));
  }

  function enviar(tentouDeNovo) {
    if (enviando || !dados || !online()) return Promise.resolve();
    var pendentes = fila().filter(function (x) { return x.situacao === "pendente"; });
    if (!pendentes.length) return Promise.resolve();
    enviando = true;
    var corpo = { itens: pendentes.map(function (x) { return { chave: x.chave, tipo: x.tipo, dados: x.dados, feito_em: x.feito_em }; }) };
    return fetch("/api/campo/enviar", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF": dados.csrf }, body: JSON.stringify(corpo)
    }).then(function (r) {
      if (r.status === 401) { aviso("Sua sessão expirou: entre de novo para enviar a fila.", "erro"); mostrarEntrar(); return; }
      if (r.status === 400 && !tentouDeNovo) {  // formulário expirado: baixa o código novo e tenta mais uma vez
        enviando = false;
        return baixarDados().then(function (ok) { if (ok) return enviar(true); });
      }
      if (!r.ok) { aviso("O servidor não aceitou o envio agora; tento de novo daqui a pouco.", "erro"); return; }
      return r.json().then(function (resp) {
        var porChave = {};
        resp.resultados.forEach(function (x) { porChave[x.chave] = x; });
        var f = fila(), ok = 0, rec = 0;
        f.forEach(function (x) {
          var res = porChave[x.chave];
          if (res) { x.situacao = res.situacao; x.mensagem = res.mensagem; if (res.situacao === "ok") ok++; else rec++; }
        });
        salvarFila(f); mostrarFila();
        if (rec) aviso(rec + " lançamento(s) recusado(s): veja o motivo na Fila e lance de novo corrigido.", "erro");
        else if (ok) aviso(ok + " lançamento(s) enviado(s).", "ok");
      });
    }).catch(function () { /* caiu a conexão no meio: fica na fila */ })
      .then(function () { enviando = false; });
  }

  // ---------- abas ----------
  function abrirAba(nome) {
    $$(".aba").forEach(function (b) { b.classList.toggle("on", b.dataset.aba === nome); });
    $$(".painel-aba").forEach(function (p) { p.hidden = p.dataset.painel !== nome; });
  }

  // ---------- início ----------
  document.addEventListener("click", function (e) {
    var aba = e.target.closest("[data-aba]");
    if (aba) abrirAba(aba.dataset.aba);
    var t = e.target.closest("[data-tirar]");
    if (t) tirar(t.dataset.tirar);
    if (e.target.closest("#enviar-agora")) {
      if (!online()) aviso("Sem internet agora: a fila sobe quando a conexão voltar.", "erro");
      else baixarDados().then(function () { return enviar(); });
    }
  });
  $("#form-horas").addEventListener("submit", formHoras);
  $("#form-saida").addEventListener("submit", formSaida);
  $("#busca-material").addEventListener("input", filtrarMateriais);
  $("#lista-materiais").addEventListener("change", escolheuMaterial);
  $$("input[name=tipo]").forEach(function (r) { r.addEventListener("change", escolheuMaterial); });
  $("#form-horas").data.value = hojeISO();
  window.addEventListener("online", function () { mostrarConexao(); baixarDados().then(function () { return enviar(); }); });
  window.addEventListener("offline", mostrarConexao);
  setInterval(function () { enviar(); }, 30000);

  dados = ler(CHAVE_DADOS, null);
  mostrarConexao();
  limparAntigos();
  preencher();
  mostrarFila();
  baixarDados().then(function () { return enviar(); });
  if (location.hash === "#saida") abrirAba("saida");
  if (location.hash === "#fila") abrirAba("fila");
})();
