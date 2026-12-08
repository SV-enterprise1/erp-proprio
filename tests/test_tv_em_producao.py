"""Painel da TV: quadro "Em produção" com todas as OS abertas (sem data destacada; interna e encerrada fora)."""
from datetime import timedelta

from erp.models import Empresa, PecaOS, db
from erp.services import almox, painel_tv, producao
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestTvEmProducao(BaseAlmox):
    def test_em_producao(self):
        with usar_empresa(self.e1):
            sem = almox.nova_os("Portão sem data", "Ana")
            longe = almox.nova_os("Galpão longe", "Ana", previsao=hoje() + timedelta(days=40))
            atrasada = almox.nova_os("Escada atrasada", "Ana", previsao=hoje() - timedelta(days=2))
            interna = almox.nova_os("Manutenção da serra", "Ana", interna=True)
            fechada = almox.nova_os("Já entregue", "Ana")
            fechada.status = "encerrada"
            db.session.flush()
            producao.adicionar_pecas(longe, "V1; Viga; 2; 100", ["corte", "solda"])
            producao.avancar(PecaOS.query.one(), "corte", 2)
            e = db.session.get(Empresa, self.e1)
            painel_tv.garantir_token(e)
            db.session.commit()
            d = painel_tv.dados()
            nums = [x["o"].numero for x in d["em_producao"]]
            self.assertEqual(nums, [atrasada.numero, longe.numero, sem.numero])  # atrasada, longe, sem data no fim
            self.assertEqual(d["sem_data"], 1)
            token = e.tv_token
        html = self.app.test_client().get(f"/tv/{token}").get_data(as_text=True)
        self.assertIn("Em produção · 3 OS", html)
        self.assertIn("SEM DATA DE ENTREGA", html)
        self.assertIn("1 sem data de entrega", html)
        self.assertIn("50%", html)  # andamento das peças da OS longe
        self.assertNotIn("Manutenção da serra", html)
        self.assertNotIn("Já entregue", html)
        self.assertNotIn("style=", html)
