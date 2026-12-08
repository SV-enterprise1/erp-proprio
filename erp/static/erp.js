// Comportamentos gerais (sem script dentro das páginas: a CSP só aceita arquivos do próprio site)
document.addEventListener("submit", function (e) {
  var msg = e.submitter && e.submitter.dataset.confirma || e.target.dataset.confirma;
  if (msg && !confirm(msg)) e.preventDefault();
});
document.addEventListener("click", function (e) {
  var t = e.target.closest("[data-imprimir]");
  if (t) { e.preventDefault(); window.print(); }
  var m = e.target.closest(".abrir-menu");
  if (m) document.querySelector(".menu").classList.toggle("aberto");
  var c = e.target.closest("[data-copiar]");
  if (c) {
    var alvo = document.getElementById(c.dataset.copiar);
    navigator.clipboard.writeText(alvo.value || alvo.textContent).then(function () { c.textContent = "Copiado!"; });
  }
});
// prazos só aparecem quando a forma é a prazo
document.querySelectorAll("select[data-forma]").forEach(function (sel) {
  var campo = document.getElementById(sel.dataset.forma);
  function ver() { campo.hidden = !["boleto", "prazo"].includes(sel.value); }
  sel.addEventListener("change", ver); ver();
});
// CEP: preenche rua, bairro, cidade, código IBGE e UF (ViaCEP, pelo servidor)
document.querySelectorAll("[data-cep]").forEach(function (campo) {
  campo.addEventListener("change", function () {
    var cep = campo.value.replace(/\D/g, "");
    if (cep.length !== 8) return;
    fetch(campo.dataset.cep.replace("00000000", cep)).then(function (r) { return r.json(); }).then(function (d) {
      if (!d.cod_municipio) return;
      ["logradouro", "bairro", "municipio", "cod_municipio", "uf"].forEach(function (k) {
        var alvo = document.getElementById(k);
        if (alvo && (k === "cod_municipio" || k === "uf" || !alvo.value)) alvo.value = d[k] || alvo.value;
      });
    });
  });
});
// aplicativo (PWA): guarda os arquivos estáticos e a tela "sem conexão"; botão "Instalar agora" quando o navegador oferece
if ("serviceWorker" in navigator) {
  window.addEventListener("load", function () { navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(function () {}); });
}
if (window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone) {
  document.documentElement.classList.add("modo-app");
}
var pedidoInstalar = null;
window.addEventListener("beforeinstallprompt", function (e) {
  e.preventDefault();
  pedidoInstalar = e;
  document.querySelectorAll("#instalar-app").forEach(function (b) { b.hidden = false; });
});
document.addEventListener("click", function (e) {
  var b = e.target.closest("#instalar-app");
  if (!b || !pedidoInstalar) return;
  pedidoInstalar.prompt();
  pedidoInstalar.userChoice.then(function () { pedidoInstalar = null; b.hidden = true; });
});
// celular: tocar fora do menu aberto fecha o menu
document.addEventListener("click", function (e) {
  var menu = document.querySelector(".menu.aberto");
  if (menu && !menu.contains(e.target) && !e.target.closest(".abrir-menu")) menu.classList.remove("aberto");
});
// ao sair, apaga do aparelho as listas do modo campo (a fila de cada usuário continua guardada até ser enviada)
document.addEventListener("submit", function (e) {
  if (e.target.action && /\/sair$/.test(e.target.action)) { try { localStorage.removeItem("campo:dados"); } catch (x) {} }
});
// foto direto da câmera: escolheu, envia (o servidor reduz a foto)
document.addEventListener("change", function (e) {
  var campo = e.target.closest("input[data-enviar-ao-escolher]");
  if (campo && campo.files && campo.files.length) { campo.form.submit(); }
});

// orçamento: botão que acrescenta mais uma linha em branco (itens ou taxas)
document.addEventListener("click", function (e) {
  var b = e.target.closest("button[data-mais-linha]");
  if (!b) { return; }
  var form = b.form, grupo = b.getAttribute("data-mais-linha");
  var linhas = form.querySelectorAll('tr.linha-nova[data-grupo="' + grupo + '"]');
  var cont = form.querySelector('input[name="' + b.getAttribute("data-contador") + '"]');
  if (!linhas.length || !cont) { return; }
  var n = parseInt(cont.value, 10) || 0;
  if (n >= 60) { return; }
  var ult = linhas[linhas.length - 1], nova = ult.cloneNode(true);
  nova.querySelectorAll("[name]").forEach(function (c) {
    c.name = c.name.replace(/_(\d+)_/, "_" + n + "_");
    if (c.tagName === "INPUT") { c.value = ""; c.removeAttribute("placeholder"); }
  });
  ult.parentNode.insertBefore(nova, ult.nextSibling);
  cont.value = n + 1;
  var primeiro = nova.querySelector("input");
  if (primeiro) { primeiro.focus(); }
});
