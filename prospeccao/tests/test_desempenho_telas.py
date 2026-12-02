"""Desempenho na navegação: sem chamada externa ao abrir telas, lista sem consulta por linha, execução sem recarga."""
from datetime import date, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from carteira.models import DadoColetado, Empresa
from prospeccao.models import Candidato, Execucao, Oportunidade, Pesquisa, SelecaoPesquisa
from prospeccao.services import dimensoes as dm
from prospeccao.services import prontidao


class SemChamadaExternaAoAbrirTests(TestCase):
    def setUp(self):
        self.p = Pesquisa.objects.create(nome="P", modo="PLANEJADA", objetivo="oficinas", cidades="Guarulhos")

    def test_abrir_usa_ultima_leitura_e_executar_consulta_o_saldo(self):
        conta = {"plan_name": "Free", "plan_searches_left": 80, "searches_per_month": 100, "this_month_usage": 20,
                 "this_hour_searches": 0, "account_rate_limit_per_hour": 50, "extra_credits": 0}
        with mock.patch.dict("os.environ", {"PROSPECCAO_BUSCA_PROVEDOR": "google", "SERPAPI_API_KEY": "x"}), \
                mock.patch.object(prontidao, "em_teste", return_value=False), \
                mock.patch.object(prontidao, "_ler_conta_serpapi", return_value=conta) as ler:
            from django.core.cache import cache
            cache.delete(prontidao._CHAVE_FRANQUIA)
            info = " ".join(prontidao.conferir(self.p, consultar_franquia=False)["info"])
            self.assertEqual(ler.call_count, 0)  # abrir a tela: nenhuma chamada à SerpApi
            self.assertIn("conferido na hora de executar", info)
            prontidao.conferir(self.p)  # executar / worker: saldo real
            self.assertEqual(ler.call_count, 1)
            info = " ".join(prontidao.conferir(self.p, consultar_franquia=False)["info"])
            self.assertEqual(ler.call_count, 1)
            self.assertIn("última leitura", info)
            self.assertIn("80 de 100", info)

    def test_detalhe_da_pesquisa_nao_chama_a_serpapi(self):
        u = get_user_model().objects.create_user("adm", password="x", is_staff=True, is_superuser=True)
        self.client.force_login(u)
        with mock.patch.object(prontidao, "em_teste", return_value=False), \
                mock.patch.object(prontidao, "_ler_conta_serpapi") as ler:
            r = self.client.get(reverse("prospeccao:pesquisa_detalhe", args=[self.p.pk]))
        self.assertEqual(r.status_code, 200)
        ler.assert_not_called()


class ListaSemConsultaPorLinhaTests(TestCase):
    def setUp(self):
        self.u = get_user_model().objects.create_user("adm", password="x", is_staff=True, is_superuser=True)
        self.empresas = []
        for i in range(12):
            e = Empresa.objects.create(nome=f"Lead {i:02d}", origem=Empresa.Origem.DESCOBERTA,
                                       cnpj=f"1122233300{i:02d}81" if i % 2 else None,
                                       situacao_cadastral="ATIVA" if i % 2 else "",
                                       situacao_cadastral_referencia=date.today() if i % 4 == 1 else None)
            Oportunidade.objects.create(empresa=e, tipo=Oportunidade.Tipo.NOVA_EXTERNA, status=Oportunidade.Status.NOVA)
            self.empresas.append(e)
        DadoColetado.objects.create(empresa=self.empresas[0], campo="cnpj_candidato", valor="x")
        DadoColetado.objects.create(empresa=self.empresas[3], campo="verificacao_situacao", valor="FALHA na consulta")
        DadoColetado.objects.create(empresa=self.empresas[5], campo="cnpj_outra_cidade", valor="x|Mauá")

    def test_resumo_igual_com_e_sem_precarga(self):
        sem = [dm.resumo(Empresa.objects.get(pk=e.pk)) for e in self.empresas]
        com_objs = [Empresa.objects.get(pk=e.pk) for e in self.empresas]
        dm.precarregar(com_objs)
        com = [dm.resumo(e) for e in com_objs]
        self.assertEqual(sem, com)

    def test_consultas_nao_crescem_com_o_numero_de_linhas(self):
        self.client.force_login(self.u)
        url = reverse("prospeccao:oportunidades") + "?etapa=todas"
        self.client.get(url)
        with CaptureQueriesContext(connection) as poucas:
            self.client.get(url)
        for i in range(12, 24):
            e = Empresa.objects.create(nome=f"Lead {i:02d}", origem=Empresa.Origem.DESCOBERTA)
            Oportunidade.objects.create(empresa=e, tipo=Oportunidade.Tipo.NOVA_EXTERNA, status=Oportunidade.Status.NOVA)
        with CaptureQueriesContext(connection) as muitas:
            r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        self.assertLessEqual(len(muitas), len(poucas) + 2)  # o dobro de linhas, praticamente as mesmas consultas


class ExecucaoSemRecargaTests(TestCase):
    def test_execucao_ativa_atualiza_so_o_bloco(self):
        u = get_user_model().objects.create_user("adm", password="x", is_staff=True, is_superuser=True)
        p = Pesquisa.objects.create(nome="P", cidades="Guarulhos")
        ex = Execucao.objects.create(pesquisa=p, status=Execucao.Status.EXECUTANDO, iniciada_em=timezone.now())
        self.client.force_login(u)
        html = self.client.get(reverse("prospeccao:execucao_detalhe", args=[ex.pk])).content.decode()
        self.assertNotIn('http-equiv="refresh"', html)
        self.assertIn('<div id="ex-vivo" data-ativa="1">', html)
        Execucao.objects.filter(pk=ex.pk).update(status=Execucao.Status.CONCLUIDA, finalizada_em=timezone.now())
        html = self.client.get(reverse("prospeccao:execucao_detalhe", args=[ex.pk])).content.decode()
        self.assertIn('<div id="ex-vivo" data-ativa="0">', html)
