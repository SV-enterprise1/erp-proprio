// Conectar banco pela Pluggy (Open Finance): pede um token ao servidor, abre o widget Pluggy Connect e, quando o
// banco é autorizado, avisa o servidor (que liga as contas e traz o extrato).
(function () {
  var caixa = document.getElementById("pluggy");
  if (!caixa) return;
  var msg = document.getElementById("pluggy-msg");

  function aviso(texto, tipo) {
    msg.textContent = texto;
    msg.className = "pdv-msg " + (tipo || "");
  }

  function postar(url, corpo, json) {
    var opcoes = {method: "POST", credentials: "same-origin", headers: {"X-CSRF": caixa.dataset.csrf}};
    if (json) {
      opcoes.headers["Content-Type"] = "application/json";
      opcoes.body = JSON.stringify(corpo);
    } else {
      opcoes.body = new URLSearchParams(corpo);
    }
    return fetch(url, opcoes).then(function (r) { return r.json(); });
  }

  document.addEventListener("click", function (e) {
    var botao = e.target.closest("[data-pluggy-conectar]");
    if (!botao) return;
    if (typeof PluggyConnect === "undefined") {
      aviso("Não consegui carregar o widget da Pluggy (sem internet ou bloqueado pela rede).", "erro");
      return;
    }
    aviso("Abrindo a conexão com o banco...");
    postar(caixa.dataset.tokenUrl, {conta: botao.dataset.conta || ""}).then(function (d) {
      if (!d.ok) { aviso(d.erro, "erro"); return; }
      var opcoes = {
        connectToken: d.token,
        includeSandbox: !!d.sandbox,
        language: "pt",
        onSuccess: function (dados) {
          aviso("Banco autorizado. Buscando as contas e o extrato...");
          postar(caixa.dataset.itemUrl, {item: dados.item.id}, true).then(function (r) {
            if (r.ok) { window.location.reload(); } else { aviso(r.erro, "erro"); }
          });
        },
        onError: function (erro) { aviso((erro && erro.message) || "A conexão não foi concluída.", "erro"); },
        onClose: function () { if (!msg.className.match(/erro/)) aviso(""); }
      };
      if (d.item) opcoes.updateItem = d.item;
      new PluggyConnect(opcoes).init();
    }).catch(function () { aviso("Sem resposta do servidor.", "erro"); });
  });
})();
