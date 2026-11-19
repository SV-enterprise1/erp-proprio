(function () {
  var raiz = document.getElementById("pdv");
  if (!raiz) return;
  var $ = function (id) { return document.getElementById(id); };
  var itens = [];          // {id, nome, preco, unidade, qtd}
  var cliente = null;      // {id, nome}
  var forma = document.querySelector("#formas button.on").dataset.forma;
  var achados = [], sel = 0, timer = null;

  function n(t) { t = String(t || "").replace(/R\$|\s/g, ""); if (t.indexOf(",") >= 0) t = t.replace(/\./g, "").replace(",", "."); var v = parseFloat(t); return isNaN(v) ? 0 : v; }
  function brl(v) { return "R$ " + v.toFixed(2).replace(".", ",").replace(/\B(?=(\d{3})+(?!\d))/g, "."); }
  function esc(s) { var d = document.createElement("div"); d.textContent = s; return d.innerHTML; }
  function subtotal() { return itens.reduce(function (s, i) { return s + i.preco * i.qtd; }, 0); }
  function total() { return Math.max(subtotal() - n($("desconto").value), 0); }
  function msg(t, tipo) { $("msg").textContent = t || ""; $("msg").className = "pdv-msg " + (tipo || ""); }

  function desenhar() {
    var corpo = $("itens");
    if (!itens.length) { corpo.innerHTML = '<tr><td colspan="5" class="mute">Nenhum item. Leia o código de barras ou busque pelo nome.</td></tr>'; }
    else corpo.innerHTML = itens.map(function (i, k) {
      return "<tr><td>" + esc(i.nome) + "</td><td><input data-k='" + k + "' class='qtd' value='" + String(i.qtd).replace(".", ",") + "' size='5'> " + esc(i.unidade) +
        "</td><td class='num'>" + brl(i.preco) + "</td><td class='num'>" + brl(i.preco * i.qtd) +
        "</td><td><button type='button' class='btn perigo peq' data-tirar='" + k + "'>×</button></td></tr>";
    }).join("");
    $("total").textContent = brl(total());
    troco();
  }
  function troco() {
    var r = n($("recebido").value);
    $("troco").textContent = forma === "dinheiro" && r ? (r >= total() ? "Troco: " + brl(r - total()) : "Falta: " + brl(total() - r)) : "";
  }
  function adicionar(p, qtd) {
    var i = itens.find(function (x) { return x.id === p.id; });
    if (i) i.qtd = +(i.qtd + qtd).toFixed(3);
    else itens.push({ id: p.id, nome: p.nome, preco: parseFloat(p.preco), unidade: p.unidade, qtd: qtd });
    desenhar(); msg("");
  }
  function lista(caixa, dados, rotulo) {
    if (!dados.length) { caixa.hidden = true; return; }
    caixa.innerHTML = dados.map(function (d, k) {
      return "<button type='button' data-i='" + k + "' class='" + (k === sel ? "sel" : "") + "'><span>" + esc(d.nome) + "</span><span class='mute'>" + esc(rotulo(d)) + "</span></button>";
    }).join("");
    caixa.hidden = false;
  }
  function separar(texto) {
    var m = texto.match(/^(\d+(?:[.,]\d+)?)\s*\*\s*(.+)$/);
    return m ? { qtd: n(m[1]), termo: m[2] } : { qtd: 1, termo: texto };
  }
  function buscar(enter) {
    var s = separar($("busca").value.trim());
    if (!s.termo) { $("resultados").hidden = true; return; }
    fetch(raiz.dataset.buscar + "?q=" + encodeURIComponent(s.termo)).then(function (r) { return r.json(); }).then(function (d) {
      achados = d; sel = 0;
      if (enter && d.length === 1) { escolher(0); return; }
      if (enter && !d.length) { msg("Produto não encontrado.", "erro"); }
      lista($("resultados"), d, function (p) { return brl(parseFloat(p.preco)) + " · est. " + p.estoque; });
    });
  }
  function escolher(k) {
    var s = separar($("busca").value.trim());
    adicionar(achados[k], s.qtd);
    $("busca").value = ""; $("resultados").hidden = true; $("busca").focus();
  }

  $("busca").addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(function () { buscar(false); }, 250); });
  $("busca").addEventListener("keydown", function (e) {
    var vis = !$("resultados").hidden && achados.length;
    if (e.key === "ArrowDown" && vis) { sel = Math.min(sel + 1, achados.length - 1); lista($("resultados"), achados, function (p) { return brl(parseFloat(p.preco)); }); e.preventDefault(); }
    else if (e.key === "ArrowUp" && vis) { sel = Math.max(sel - 1, 0); lista($("resultados"), achados, function (p) { return brl(parseFloat(p.preco)); }); e.preventDefault(); }
    else if (e.key === "Enter") { e.preventDefault(); clearTimeout(timer); if (vis) escolher(sel); else buscar(true); }
    else if (e.key === "Escape") { $("busca").value = ""; $("resultados").hidden = true; }
  });
  $("resultados").addEventListener("click", function (e) { var b = e.target.closest("button"); if (b) escolher(+b.dataset.i); });

  $("itens").addEventListener("change", function (e) {
    if (!e.target.classList.contains("qtd")) return;
    var v = n(e.target.value), k = +e.target.dataset.k;
    if (v > 0) itens[k].qtd = v; else itens.splice(k, 1);
    desenhar();
  });
  $("itens").addEventListener("click", function (e) { var b = e.target.closest("[data-tirar]"); if (b) { itens.splice(+b.dataset.tirar, 1); desenhar(); } });
  $("desconto").addEventListener("input", desenhar);
  $("recebido").addEventListener("input", troco);

  var clientes = [];
  $("cliente").addEventListener("input", function () {
    var q = this.value.trim();
    clearTimeout(timer);
    timer = setTimeout(function () {
      fetch(raiz.dataset.clientes + "?q=" + encodeURIComponent(q)).then(function (r) { return r.json(); }).then(function (d) {
        clientes = d; sel = -1; lista($("res-clientes"), d, function (c) { return c.documento || ""; });
      });
    }, 250);
  });
  $("res-clientes").addEventListener("click", function (e) {
    var b = e.target.closest("button"); if (!b) return;
    cliente = clientes[+b.dataset.i];
    if (cliente.documento && !$("cpf").value) $("cpf").value = cliente.documento;
    $("cliente-sel").innerHTML = "Cliente: <b>" + esc(cliente.nome) + "</b> <button type='button' class='btn sec peq' id='tirar-cliente'>trocar</button>";
    $("cliente").value = ""; $("res-clientes").hidden = true;
  });
  $("cliente-sel").addEventListener("click", function (e) { if (e.target.id === "tirar-cliente") { cliente = null; $("cliente-sel").textContent = "Consumidor"; } });

  $("formas").addEventListener("click", function (e) {
    var b = e.target.closest("button"); if (!b) return;
    document.querySelectorAll("#formas button").forEach(function (x) { x.classList.toggle("on", x === b); });
    forma = b.dataset.forma;
    $("campo-recebido").hidden = forma !== "dinheiro";
    $("campo-prazo-pdv").hidden = ["boleto", "prazo"].indexOf(forma) < 0;
    troco();
  });

  function finalizar() {
    if (!itens.length) { msg("Inclua pelo menos um item.", "erro"); return; }
    $("finalizar").disabled = true; msg("Gravando...");
    fetch(raiz.dataset.finalizar, {
      method: "POST", headers: { "Content-Type": "application/json", "X-CSRF": raiz.dataset.token },
      body: JSON.stringify({ itens: itens.map(function (i) { return { id: i.id, qtd: i.qtd }; }), cliente_id: cliente && cliente.id,
        forma: forma, prazo: $("prazo").value, desconto: n($("desconto").value), recebido: forma === "dinheiro" ? (n($("recebido").value) || total()) : null,
        nfce: $("nfce").checked, cpf: $("cpf").value })
    }).then(function (r) { return r.json(); }).then(function (d) {
      $("finalizar").disabled = false;
      if (d.erro) { msg(d.erro, "erro"); return; }
      var t = "Venda #" + d.numero + " gravada: " + brl(parseFloat(d.total)) + (parseFloat(d.troco) > 0 ? " · troco " + brl(parseFloat(d.troco)) : "");
      var html = esc(t) + " · <a href='" + d.cupom + "' target='_blank'>imprimir" + (d.nfce_ok ? " cupom fiscal" : "") + "</a>";
      if (d.nfce_msg) html += "<br><span class='" + (d.nfce_ok && !d.contingencia ? "" : "pdv-alerta") + "'>" + esc(d.nfce_msg) + "</span>" +
        (d.nfce_ok ? "" : " · <a href='" + d.venda + "'>abrir a venda</a>");
      $("msg").innerHTML = html; $("msg").className = "pdv-msg ok";
      if (d.nfce_ok) window.open(d.cupom, "_blank");
      itens = []; cliente = null; $("cpf").value = ""; $("cliente-sel").textContent = "Consumidor"; $("desconto").value = "0"; $("recebido").value = "";
      desenhar(); $("busca").focus();
    }).catch(function () { $("finalizar").disabled = false; msg("Sem conexão com o servidor.", "erro"); });
  }
  $("finalizar").addEventListener("click", finalizar);
  document.addEventListener("keydown", function (e) {
    if (e.key === "F2") { e.preventDefault(); $("busca").focus(); }
    if (e.key === "F4") { e.preventDefault(); $("cliente").focus(); }
    if (e.key === "F9") { e.preventDefault(); finalizar(); }
  });
  desenhar();
})();
