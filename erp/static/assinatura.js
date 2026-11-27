// Quadro de assinatura com o dedo (ou o mouse): desenha no canvas e, ao enviar, manda a imagem PNG.
(function () {
  "use strict";
  var form = document.querySelector("form[data-assinatura]");
  if (!form) return;
  var canvas = form.querySelector("canvas");
  var ctx = canvas.getContext("2d");
  var campo = form.querySelector("input[name=assinatura]");
  var desenhou = false, ativo = false, ultimo = null;
  ctx.lineWidth = 4; ctx.lineCap = "round"; ctx.lineJoin = "round"; ctx.strokeStyle = "#0A2A6B";

  function ponto(e) {
    var r = canvas.getBoundingClientRect();
    return { x: (e.clientX - r.left) * canvas.width / r.width, y: (e.clientY - r.top) * canvas.height / r.height };
  }
  canvas.addEventListener("pointerdown", function (e) {
    e.preventDefault(); ativo = true; ultimo = ponto(e);
    canvas.setPointerCapture(e.pointerId);
  });
  canvas.addEventListener("pointermove", function (e) {
    if (!ativo) return;
    e.preventDefault();
    var p = ponto(e);
    ctx.beginPath(); ctx.moveTo(ultimo.x, ultimo.y); ctx.lineTo(p.x, p.y); ctx.stroke();
    ultimo = p; desenhou = true;
  });
  ["pointerup", "pointercancel", "pointerleave"].forEach(function (t) {
    canvas.addEventListener(t, function () { ativo = false; });
  });
  form.querySelector("[data-limpar-assinatura]").addEventListener("click", function () {
    ctx.clearRect(0, 0, canvas.width, canvas.height); desenhou = false;
  });
  form.addEventListener("submit", function (e) {
    if (!desenhou) { e.preventDefault(); window.alert("Assine no quadro antes de confirmar."); return; }
    campo.value = canvas.toDataURL("image/png");
  });
})();
