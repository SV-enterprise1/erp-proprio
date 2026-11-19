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
