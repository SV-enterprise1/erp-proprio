// Pergunte ao ERP: envia a pergunta, mostra a resposta (HTML já escapado no servidor) e guarda o histórico da conversa.
(function () {
  "use strict";
  var form = document.getElementById("form-pergunta");
  if (!form) return;
  var conversa = document.getElementById("conversa");
  var campo = form.querySelector("textarea");
  var botao = form.querySelector("button");
  var csrf = form.querySelector("input[name=_csrf]").value;
  var historico = [];

  function bolha(classe, conteudo, html) {
    var d = document.createElement("div");
    d.className = "msg " + classe;
    var p = document.createElement("p");
    if (html) p.innerHTML = conteudo; else p.textContent = conteudo;
    d.appendChild(p);
    conversa.appendChild(d);
    d.scrollIntoView({ behavior: "smooth", block: "end" });
    return d;
  }

  function enviar(texto) {
    texto = (texto || "").trim();
    if (!texto) return;
    bolha("eu", texto);
    var espera = bolha("ia espera", "Consultando o sistema…");
    botao.disabled = true; campo.value = "";
    fetch("/assistente/perguntar", { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF": csrf },
      body: JSON.stringify({ pergunta: texto, historico: historico.slice(-6) }) })
      .then(function (r) { return r.json().catch(function () { return { ok: false, mensagem: "Erro " + r.status }; }); })
      .then(function (j) {
        espera.remove();
        if (j.ok) {
          bolha("ia", j.html, true);
          historico.push({ papel: "user", texto: texto }, { papel: "assistant", texto: j.texto });
        } else {
          bolha("ia erro", j.mensagem || "Não consegui responder agora.");
        }
      })
      .catch(function () { espera.remove(); bolha("ia erro", "Sem conexão com o servidor."); })
      .then(function () { botao.disabled = false; campo.focus(); });
  }

  form.addEventListener("submit", function (e) { e.preventDefault(); enviar(campo.value); });
  campo.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); enviar(campo.value); }
  });
  document.addEventListener("click", function (e) {
    var s = e.target.closest("[data-sugestao]");
    if (s) enviar(s.dataset.sugestao);
  });
})();
