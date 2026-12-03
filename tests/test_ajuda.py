"""Toda tela que chama ajuda('x') tem o texto 'x' em passos.AJUDA (senão a ajuda some sem aviso)."""
import glob
import os
import re
import unittest

from erp.services.passos import AJUDA

RAIZ = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "erp", "templates")


class TestAjuda(unittest.TestCase):
    def test_toda_ajuda_usada_existe(self):
        usadas = set()
        for f in glob.glob(os.path.join(RAIZ, "**", "*.html"), recursive=True):
            with open(f, encoding="utf-8") as h:
                usadas |= set(re.findall(r"ajuda\('([a-z_]+)'\)", h.read()))
        self.assertGreater(len(usadas), 30)
        self.assertEqual(sorted(usadas - set(AJUDA)), [])
        for k, itens in AJUDA.items():
            self.assertTrue(itens and all(len(t) < 260 for t in itens), k)  # curta: cabe no celular
