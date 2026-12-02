"""Empresas já conhecidas: só quem está há mais de 120 dias sem comprar ou nunca comprou (cliente ativo não aparece)."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from carteira.models import Empresa, IndicadorCompra


class ConhecidasSemCompraTests(TestCase):
    def setUp(self):
        hoje = timezone.localdate()
        self.adm = get_user_model().objects.create_user("chefe", password="x", is_staff=True, is_superuser=True)
        self.inside = get_user_model().objects.create_user("ana", password="x")

        def conta(n, nome, nf=None, cadastro=None):
            e = Empresa.objects.create(nome=nome, salesforce_id=f"001X{n}", ultima_compra_cadastro=cadastro)
            if nf:
                IndicadorCompra.objects.create(empresa=e, ultima_compra=nf)
            return e
        conta(1, "Nunca comprou")
        conta(2, "Comprou há 200 dias (NF)", nf=hoje - timedelta(days=200))
        conta(3, "Comprou há 121 dias (cadastro)", cadastro=hoje - timedelta(days=121))
        conta(4, "Ativo pela NF", nf=hoje - timedelta(days=10))
        conta(5, "Ativo pelo cadastro", nf=hoje - timedelta(days=300), cadastro=hoje - timedelta(days=30))
        conta(6, "Comprou há 120 dias", nf=hoje - timedelta(days=120))

    def _nomes(self, user):
        self.client.force_login(user)
        r = self.client.get(reverse("carteira:empresas"))
        return r, {e.nome for e in r.context["pagina"].object_list}

    def test_so_mais_de_120_dias_ou_nunca_comprou_para_todos(self):
        esperado = {"Nunca comprou", "Comprou há 200 dias (NF)", "Comprou há 121 dias (cadastro)"}
        for u in (self.adm, self.inside):
            r, nomes = self._nomes(u)
            self.assertEqual(nomes, esperado, u.username)
            self.assertEqual(r.context["total"], 3)
        self.assertContains(r, "sem compra há mais de 120 dias")
        self.assertNotIn("ativos=1", r.content.decode())
