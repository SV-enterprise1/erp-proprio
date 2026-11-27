"""Pergunte ao ERP: assistente de IA que consulta os dados (nunca altera)."""
from flask import Blueprint, current_app, g, jsonify, render_template, request

from erp.seguranca import login_obrigatorio
from erp.services import assistente as svc
from erp.services.correspondencia import ErroIA, ia_ligada

bp = Blueprint("assistente", __name__)

SUGESTOES = [("os_ver", "Quais OS estão atrasadas?"), ("os", "Quais OS estão com a margem mais baixa este mês?"),
             ("financeiro", "Quanto tenho a receber nos próximos 7 dias?"), ("financeiro", "Quais contas a pagar estão vencidas?"),
             ("estoque_ver", "Quais materiais estão abaixo do estoque mínimo?"), ("compras_ver", "Quanto paguei na última compra de cantoneira?"),
             ("os", "Como está a taxa de aprovação das propostas?"), ("compras_ver", "Quais cotações estão esperando resposta?")]


@bp.get("/assistente")
@login_obrigatorio()
def inicio():
    return render_template("assistente.html", ia=ia_ligada(),
                           sugestoes=[t for area, t in SUGESTOES if g.usuario.pode(area)][:6])


@bp.post("/assistente/perguntar")
@login_obrigatorio()
def perguntar():
    dados = request.get_json(silent=True) or {}
    try:
        r = svc.perguntar(g.usuario, dados.get("pergunta"), dados.get("historico") or [])
    except ErroIA as e:
        return jsonify(ok=False, mensagem=str(e)), 400
    except Exception:
        current_app.logger.exception("assistente")
        return jsonify(ok=False, mensagem="Não consegui responder agora; tente de novo."), 500
    return jsonify(ok=True, texto=r["texto"], html=str(svc.formatar(r["texto"])), ferramentas=r["ferramentas"])
