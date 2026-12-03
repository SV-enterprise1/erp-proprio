"""Achados do ensaio geral da virada: conta apagada com lembrete da régua e extrato conciliado; link que a função
não pode abrir não aparece."""
from datetime import timedelta
from decimal import Decimal

from erp.models import CobrancaLembrete, Colaborador, ContaBancaria, ExtratoLinha, Lancamento, db
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestEnsaioGeral(BaseAlmox):
    def test_apagar_conta_com_lembrete_e_extrato(self):
        with usar_empresa(self.e1):
            l = Lancamento(tipo="receber", descricao="Parcela 1", valor=Decimal("500"), vencimento=hoje())
            cb = ContaBancaria(nome="Banco")
            db.session.add_all([l, cb])
            db.session.flush()
            db.session.add(CobrancaLembrete(lancamento_id=l.id, dias=-3, canal="email"))
            x = ExtratoLinha(conta_id=cb.id, fitid="F1", data=hoje() - timedelta(days=1), valor=Decimal("500"),
                             status="conciliada", lancamento_id=l.id, automatica=True)
            db.session.add(x)
            db.session.commit()
            db.session.delete(l)
            db.session.commit()
            self.assertEqual(CobrancaLembrete.query.count(), 0)
            db.session.refresh(x)
            self.assertEqual((x.status, x.lancamento_id), ("pendente", None))

    def test_financeiro_nao_ve_link_de_epi(self):
        with usar_empresa(self.e1):
            self.usuario("financeiro", "fin@x.com")
            c = Colaborador(nome="Zé")
            db.session.add(c)
            db.session.commit()
            cid = c.id
        tela = self.cliente_http("fin@x.com", "senha12345").get(f"/pessoas/{cid}")
        if tela.status_code == 200:
            self.assertNotIn(f"/seguranca/colaborador/{cid}", tela.get_data(as_text=True))
        dono = self.cliente_http("um@x.com").get(f"/pessoas/{cid}").get_data(as_text=True)
        self.assertIn(f"/seguranca/colaborador/{cid}", dono)
