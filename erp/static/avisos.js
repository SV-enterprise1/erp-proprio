// Ativa/desativa as notificações neste aparelho (Web Push pelo service worker do app).
(function () {
  "use strict";
  var caixa = document.getElementById("push");
  if (!caixa) return;
  var situacao = document.getElementById("push-situacao");
  var ativar = document.getElementById("push-ativar");
  var desativar = document.getElementById("push-desativar");
  var csrf = (document.querySelector("input[name=_csrf]") || {}).value || "";
  var ios = /iphone|ipad|ipod/i.test(navigator.userAgent);
  var instalado = window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone;

  function chave() {
    var b = caixa.dataset.chave.replace(/-/g, "+").replace(/_/g, "/");
    var bruto = atob(b + "===".slice((b.length + 3) % 4));
    var saida = new Uint8Array(bruto.length);
    for (var i = 0; i < bruto.length; i++) saida[i] = bruto.charCodeAt(i);
    return saida;
  }
  function nomeAparelho() {
    var ua = navigator.userAgent, so = /android/i.test(ua) ? "Android" : (ios ? "iPhone/iPad" : (/windows/i.test(ua) ? "Windows" : (/mac/i.test(ua) ? "Mac" : "Linux")));
    var nav = /edg\//i.test(ua) ? "Edge" : (/chrome|crios/i.test(ua) ? "Chrome" : (/firefox|fxios/i.test(ua) ? "Firefox" : (/safari/i.test(ua) ? "Safari" : "navegador")));
    return so + " · " + nav + (instalado ? " (app)" : "");
  }
  function post(url, corpo) {
    return fetch(url, { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF": csrf }, body: JSON.stringify(corpo) })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { if (!r.ok) throw new Error(j.mensagem || "erro " + r.status); return j; }); });
  }
  function mostrar(texto, podeAtivar, ativo) {
    situacao.textContent = texto; ativar.hidden = !podeAtivar; desativar.hidden = !ativo;
  }

  function verificar() {
    if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
      if (ios && !instalado) document.getElementById("push-iphone").hidden = false;
      mostrar(ios && !instalado ? "Instale o app na Tela de Início para receber notificações." :
              "Este navegador não recebe notificações.", false, false);
      return;
    }
    if (Notification.permission === "denied") {
      mostrar("As notificações estão bloqueadas para este site. Libere nas configurações do navegador (cadeado ao lado do endereço → Notificações).", false, false);
      return;
    }
    navigator.serviceWorker.ready.then(function (reg) { return reg.pushManager.getSubscription(); }).then(function (sub) {
      if (sub) {
        mostrar("Notificações ativadas neste aparelho.", false, true);
        post("/avisos/inscrever", { inscricao: sub.toJSON(), aparelho: nomeAparelho() }).catch(function () {});
      } else {
        mostrar("Notificações desativadas neste aparelho.", true, false);
      }
    });
  }

  ativar.addEventListener("click", function () {
    ativar.disabled = true;
    Notification.requestPermission().then(function (p) {
      if (p !== "granted") throw new Error("Permissão não concedida.");
      return navigator.serviceWorker.ready;
    }).then(function (reg) {
      return reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: chave() });
    }).then(function (sub) {
      return post("/avisos/inscrever", { inscricao: sub.toJSON(), aparelho: nomeAparelho() });
    }).then(function () { location.reload(); })
      .catch(function (e) { mostrar("Não deu para ativar: " + e.message, true, false); })
      .then(function () { ativar.disabled = false; });
  });

  desativar.addEventListener("click", function () {
    navigator.serviceWorker.ready.then(function (reg) { return reg.pushManager.getSubscription(); }).then(function (sub) {
      if (!sub) return;
      var endpoint = sub.endpoint;
      return sub.unsubscribe().then(function () { return post("/avisos/desinscrever", { endpoint: endpoint }); });
    }).then(function () { location.reload(); });
  });

  verificar();
})();
