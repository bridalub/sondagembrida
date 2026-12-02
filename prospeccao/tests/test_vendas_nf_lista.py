"""Lista de vendas confirmadas por nota fiscal: Performance (cartão abre a lista) e Painel de captação (fim da tela)."""
from datetime import date, datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from carteira.models import Abordagem, Empresa, NotaFiscal
from prospeccao.models import Oportunidade
from prospeccao.services import bi_captacao as bi


def quando(dia):
    return timezone.make_aware(datetime(2026, 11, dia, 10, 0))


class VendasNfListaTests(TestCase):
    def setUp(self):
        U = get_user_model()
        self.adm = U.objects.create_user("chefe", password="x", is_staff=True, is_superuser=True)
        self.ana = U.objects.create_user("ana", password="x", first_name="Ana")
        self.ana.groups.add(Group.objects.get_or_create(name="Inside Sales")[0])
        self.bia = U.objects.create_user("bia", password="x", first_name="Bia")
        self.bia.groups.add(Group.objects.get_or_create(name="Inside Sales")[0])
        self.lead_ana = self._lead("Auto Peças Reis", "11222333000181", self.ana, [(12, "1001", "800"), (12, "1002", "200"),
                                                                                  (20, "1050", "500")])
        self.lead_bia = self._lead("Frota Sul", "45997418000153", self.bia, [(15, "2001", "300")])
        self.ini, self.fim, _ = bi.periodo_do_mes("2026-11")

    def _lead(self, nome, cnpj, dono, notas):
        e = Empresa.objects.create(nome=nome, nome_fantasia=nome, cnpj=cnpj, origem=Empresa.Origem.DESCOBERTA)
        Oportunidade.objects.create(empresa=e, tipo=Oportunidade.Tipo.NOVA_EXTERNA, responsavel=dono,
                                    status=Oportunidade.Status.JA_CLIENTE)
        a = Abordagem.objects.create(empresa=e, usuario=dono, canal="TELEFONE", resultado="CONVERSA_INTERESSE",
                                     cnpj_confirmado=cnpj, data_hora=quando(5))
        Abordagem.objects.filter(pk=a.pk).update(criado_em=quando(5))
        for dia, numero, valor in notas:
            NotaFiscal.objects.create(id_origem=f"NF-{numero}", tipo="VENDA", empresa=e, numero=numero,
                                      data_emissao=date(2026, 11, dia), valor_total=Decimal(valor))
        return e

    def test_agrupa_por_cliente_com_notas_dias_e_quem_atendeu(self):
        v = bi.calcular(self.ini, self.fim)["vendas"]
        self.assertEqual([(x["nome"], x["valor"], x["dias"], len(x["notas"]), x["quem"]) for x in v],
                         [("Auto Peças Reis", Decimal("1500"), 2, 3, "Ana"), ("Frota Sul", Decimal("300"), 1, 1, "Bia")])
        self.assertEqual(v[0]["cnpj_formatado"], "11.222.333/0001-81")

    def test_performance_do_inside_sales_mostra_so_as_vendas_dele(self):
        self.client.force_login(self.ana)
        html = self.client.get(reverse("prospeccao:minha_performance"), {"mes": "2026-11"}).content.decode()
        self.assertIn('id="mp-vendas-btn" aria-expanded="false" aria-controls="mp-vendas"', html)
        self.assertIn('id="mp-vendas" aria-labelledby="t-mp-vendas" hidden', html)
        self.assertIn("Auto Peças Reis", html)
        self.assertIn("1050", html)
        self.assertNotIn("Frota Sul", html)

    def test_performance_do_admin_mostra_a_equipe_com_quem_vendeu(self):
        self.client.force_login(self.adm)
        url = reverse("prospeccao:minha_performance")
        html = self.client.get(url, {"mes": "2026-11"}).content.decode()
        self.assertIn("Vendas confirmadas (NF) · equipe", html)
        self.assertIn("R$ 1.800,00", html)  # 1.500 da Ana + 300 da Bia
        self.assertIn("toda a equipe", html)
        self.assertIn("atendido por <b>Ana</b>", html)
        self.assertIn("atendido por <b>Bia</b>", html)
        html = self.client.get(url, {"mes": "2026-11", "vendedor": "bia"}).content.decode()  # ADMIN escolhe a pessoa
        self.assertIn("Frota Sul", html)
        self.assertNotIn("Auto Peças Reis", html)

    def test_inside_sales_nao_ve_vendas_de_outros_nem_pelo_parametro(self):
        self.client.force_login(self.ana)
        html = self.client.get(reverse("prospeccao:minha_performance"), {"mes": "2026-11", "vendedor": "bia"}).content.decode()
        self.assertIn("Auto Peças Reis", html)
        self.assertNotIn("Frota Sul", html)
        self.assertNotIn("· equipe", html)

    def test_painel_lista_todas_as_vendas_do_mes_e_respeita_filtro(self):
        self.client.force_login(self.adm)
        url = reverse("prospeccao:captacao")
        html = self.client.get(url, {"mes": "2026-11"}).content.decode()
        self.assertIn('id="vendas-mes"', html)
        self.assertIn('class="vnf-lista lista-rolagem" data-max-itens="10"', html)  # 10 à vista, o resto rola
        self.assertIn("Auto Peças Reis", html)
        self.assertIn("Frota Sul", html)
        self.assertIn("atendido por <b>Bia</b>", html)
        html = self.client.get(url, {"mes": "2026-11", "vendedor": "bia"}).content.decode()
        self.assertIn("Frota Sul", html)
        self.assertNotIn("Auto Peças Reis", html)
        html = self.client.get(url, {"mes": "2026-10"}).content.decode()
        self.assertIn("Nenhuma venda confirmada por nota fiscal neste mês", html)

    def test_scripts_da_pagina_bem_fechados(self):
        """Toda <script> aberta é fechada (um script sem fechamento quebra o JavaScript comum: menu, avisos...)."""
        self.client.force_login(self.adm)
        for url in (reverse("prospeccao:captacao"), reverse("prospeccao:minha_performance"), reverse("carteira:empresas")):
            html = self.client.get(url).content.decode()
            self.assertEqual(html.count("<script"), html.count("</script>"), url)
