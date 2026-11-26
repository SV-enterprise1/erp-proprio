"""Reserva de material: saldo livre, bloqueio para outras OS, consumo na retirada, liberação e orçamento."""
from decimal import Decimal

from werkzeug.datastructures import MultiDict

from erp.models import ReservaMaterial, db
from erp.services import almox, cotacao, orcamento as orc
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox


class TestReservas(BaseAlmox):
    def montar(self):
        p = self.material(nome="Tubo 40", codigo="T40", estoque=Decimal(20), custo_medio=Decimal(10))
        a = almox.nova_os("OS A", "Ana")
        b = almox.nova_os("OS B", "Ana")
        db.session.commit()
        return p, a, b

    def test_reserva_bloqueia_as_outras_os(self):
        with usar_empresa(self.e1):
            p, a, b = self.montar()
            almox.reservar(a, p, 15, "Ana")
            self.assertEqual((almox.disponivel(p, a), almox.disponivel(p, b), almox.disponivel(p)),
                             (Decimal(20), Decimal(5), Decimal(5)))
            with self.assertRaises(almox.ErroAlmox) as e:
                almox.retirar(b, p, 6, "João", "Ana")
            self.assertIn(f"OS {a.numero}", str(e.exception))
            almox.retirar(b, p, 5, "João", "Ana")  # o livre ela pode
            with self.assertRaises(almox.ErroAlmox):  # e não dá para reservar mais do que há livre
                almox.reservar(b, p, 1, "Ana")

    def test_retirada_consome_a_propria_reserva(self):
        with usar_empresa(self.e1):
            p, a, b = self.montar()
            almox.reservar(a, p, 10, "Ana")
            almox.retirar(a, p, 4, "João", "Ana")
            self.assertEqual(almox.reserva_de(a, p).quantidade, Decimal(6))
            almox.retirar(a, p, 8, "João", "Ana")  # passa da reserva: usa o livre também
            db.session.flush()
            self.assertIsNone(almox.reserva_de(a, p))
            self.assertIn("da reserva da OS", " ".join(e.texto for e in a.eventos))

    def test_encerrar_e_cancelar_liberam(self):
        with usar_empresa(self.e1):
            p, a, b = self.montar()
            almox.reservar(a, p, 10, "Ana")
            almox.reservar(b, p, 5, "Ana")
            almox.encerrar(a, "Ana")
            db.session.flush()
            self.assertEqual(ReservaMaterial.query.count(), 1)
            self.assertEqual(almox.disponivel(p), Decimal(15))
            almox.reservar(b, p, 0, "Ana")  # liberar à mão
            self.assertEqual(ReservaMaterial.query.count(), 0)

    def test_reservar_do_orcamento_e_cotacao_respeita(self):
        with usar_empresa(self.e1):
            p, a, b = self.montar()
            orc.salvar_orcamento(a, MultiDict({"novos": "1", "novo_0_grupo": "material", "novo_0_produto": "T40",
                                               "novo_0_qtd": "30"}))
            feitos, avisos = almox.reservar_do_orcamento(a, "Ana")
            self.assertEqual((feitos, almox.reserva_de(a, p).quantidade), (1, Decimal(20)))  # só há 20
            self.assertIn("precisa ser comprado", avisos[0])
            # a outra OS orça 8: nada livre, a cotação dela pede os 8
            orc.salvar_orcamento(b, MultiDict({"novos": "1", "novo_0_grupo": "material", "novo_0_produto": "T40",
                                               "novo_0_qtd": "8"}))
            c, _, _ = cotacao.do_orcamento(b, "Ana")
            self.assertEqual([i.quantidade for i in c.itens], [Decimal(8)])
            # a própria OS: a reserva dela conta como disponível; pede só os 10 que faltam
            c2, _, _ = cotacao.do_orcamento(a, "Ana")
            self.assertEqual([i.quantidade for i in c2.itens], [Decimal(10)])

    def test_tela(self):
        with usar_empresa(self.e1):
            p, a, b = self.montar()
            aid = a.id
            self.usuario("almoxarife", "almox@x.com")
            self.usuario("financeiro", "fin@x.com")
        c = self.cliente_http("almox@x.com")
        r = c.post(f"/os/{aid}/reservas", data={"acao": "reservar", "produto": orc.rotulo_produto(p),
                                                "quantidade": "7", "_csrf": c.token}, follow_redirects=True)
        html = r.get_data(as_text=True)
        self.assertIn("Material reservado.", html)
        self.assertIn("7 M", html)
        c.post(f"/os/{aid}/reservas", data={"acao": "liberar", "produto": f"#{p.id}", "_csrf": c.token})
        with usar_empresa(self.e1):
            self.assertEqual(ReservaMaterial.query.count(), 0)
        f = self.cliente_http("fin@x.com")  # vê a OS, mas não reserva
        f.post(f"/os/{aid}/reservas", data={"acao": "reservar", "produto": "T40", "quantidade": "1",
                                            "_csrf": f.token})
        with usar_empresa(self.e1):
            self.assertEqual(ReservaMaterial.query.count(), 0)
