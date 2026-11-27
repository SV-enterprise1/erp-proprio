// Leitor de código de barras / QR pela câmera. Botão com data-ler-codigo="id-do-campo" abre a câmera; o código lido
// vai para o campo (e, com data-enviar, o formulário é enviado). Usa o leitor do navegador (Android/Chrome) e, onde
// ele não existe (iPhone), a biblioteca ZXing guardada no próprio sistema.
(function () {
  "use strict";
  var aberto = null;
  var FORMATOS = ["ean_13", "ean_8", "upc_a", "upc_e", "code_128", "code_39", "code_93", "itf", "codabar", "qr_code",
                  "data_matrix"];

  function temCamera() { return !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia); }
  if (!temCamera()) {
    document.querySelectorAll("[data-ler-codigo]").forEach(function (b) { b.hidden = true; });
    return;
  }

  function carregarZXing() {
    if (window.ZXing) return Promise.resolve(window.ZXing);
    return new Promise(function (ok, erro) {
      var s = document.createElement("script");
      s.src = "/static/vendor/zxing.min.js";
      s.onload = function () { ok(window.ZXing); };
      s.onerror = function () { erro(new Error("não carregou o leitor")); };
      document.head.appendChild(s);
    });
  }

  function fechar() {
    if (!aberto) return;
    aberto.parar();
    aberto.caixa.remove();
    aberto = null;
  }

  function lido(codigo) {
    var a = aberto;
    if (!a) return;
    var campo = document.getElementById(a.alvo);
    fechar();
    if (navigator.vibrate) navigator.vibrate(80);
    if (!campo) return;
    campo.value = codigo;
    campo.dispatchEvent(new Event("input", { bubbles: true }));
    campo.dispatchEvent(new Event("change", { bubbles: true }));
    if (a.enviar && campo.form) {
      var marca = campo.form.querySelector("input[name=lido]");
      if (marca) marca.value = "1";
      campo.form.submit();
    }
  }

  function abrir(alvo, enviar) {
    fechar();
    var caixa = document.createElement("div");
    caixa.className = "leitor";
    caixa.innerHTML = '<div class="leitor-janela"><video playsinline muted></video><div class="leitor-mira"></div>' +
      '<p class="leitor-texto">Aponte para o código de barras ou QR</p>' +
      '<button type="button" class="btn sec leitor-fechar">Cancelar</button></div>';
    document.body.appendChild(caixa);
    var video = caixa.querySelector("video"), texto = caixa.querySelector(".leitor-texto");
    var estado = { caixa: caixa, alvo: alvo, enviar: enviar, parar: function () {} };
    aberto = estado;

    function falhou(e) {
      texto.textContent = (e && e.name === "NotAllowedError")
        ? "Sem permissão para a câmera. Libere nas configurações do navegador."
        : "Não deu para abrir a câmera aqui. Digite o código.";
    }

    if ("BarcodeDetector" in window) {
      var detector;
      try { detector = new window.BarcodeDetector({ formats: FORMATOS }); } catch (e) { detector = new window.BarcodeDetector(); }
      navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false }).then(function (stream) {
        if (aberto !== estado) { stream.getTracks().forEach(function (t) { t.stop(); }); return; }
        video.srcObject = stream;
        video.play();
        var vivo = true;
        estado.parar = function () { vivo = false; stream.getTracks().forEach(function (t) { t.stop(); }); };
        (function procurar() {
          if (!vivo) return;
          if (video.readyState < 2) { setTimeout(procurar, 150); return; }
          detector.detect(video).then(function (r) {
            if (r && r.length && r[0].rawValue) lido(r[0].rawValue); else setTimeout(procurar, 150);
          }).catch(function () { setTimeout(procurar, 300); });
        })();
      }).catch(falhou);
    } else {
      carregarZXing().then(function (Z) {
        if (aberto !== estado) return;
        var leitor = new Z.BrowserMultiFormatReader();
        estado.parar = function () { try { leitor.reset(); } catch (e) {} };
        return leitor.decodeFromVideoDevice(undefined, video, function (r) {
          if (r && aberto === estado) lido(r.getText());
        });
      }).catch(falhou);
    }
  }

  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-ler-codigo]");
    if (b) { e.preventDefault(); abrir(b.dataset.lerCodigo, b.hasAttribute("data-enviar")); return; }
    if (e.target.closest(".leitor-fechar") || e.target.classList.contains("leitor")) fechar();
  });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") fechar(); });
})();
