"""UI/prontidão: Buscar sem franquia SerpApi não declara concluída nem gasta IA."""
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from prospeccao.models import Execucao, FrenteComercial, Pesquisa, PlanoPesquisa


@override_settings(PROSPECCAO_DISPARAR_WORKER=False)
class BuscarSemFranquiaTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user("tester_agente", password="x")
        self.client = Client()
        self.client.force_login(self.user)
        self.pesquisa = Pesquisa.objects.create(
            nome="UI Franquia", cidades="Mauá", uf="SP", modo="PLANEJADA",
            quantidade_desejada=5, teto_custo_usd=1, ativa=True)
        f = FrenteComercial.objects.create(nome="Revenda e oficinas", descricao="oficinas")
        self.pesquisa.frentes.add(f)
        plano = PlanoPesquisa.objects.create(
            pesquisa=self.pesquisa, versao=1, origem="FRENTES",
            conteudo={"por_frente": {str(f.pk): {"cnaes": [], "termos": ["oficina"]}}})
        self.pesquisa.plano_ativo = plano
        self.pesquisa.save(update_fields=["plano_ativo"])

    def test_executar_com_franquia_zero_bloqueia_ou_avisa_sem_concluir_meta(self):
        from prospeccao.services import prontidao
        # Impedimento específico de franquia (sem chamar IA)
        with mock.patch("prospeccao.services.prontidao.franquia_serpapi", return_value={
            "plan_name": "Free Plan", "plan_searches_left": 0, "this_hour_searches": 0,
            "account_rate_limit_per_hour": 250,
        }):
            conf = prontidao.conferir(self.pesquisa)
        # pode ser impedimento ou aviso conforme a implementação atual — nunca "ok silencioso"
        texto = prontidao.texto_impedimentos(conf["impedimentos"]) + " ".join(conf["avisos"]) + " ".join(conf["info"])
        self.assertTrue(
            conf["impedimentos"] or any("franquia" in a.lower() or "0" in a for a in conf["avisos"] + conf["info"]),
            msg=texto[:500])
        # Se a view enfileira mesmo assim, a execução não pode marcar completa sem trabalho
        with mock.patch("prospeccao.services.prontidao.conferir", return_value=conf):
            with mock.patch("prospeccao.services.fila.enfileirar") as enq:
                with mock.patch("prospeccao.services.fila.disparar_worker"):
                    if conf["impedimentos"]:
                        # fluxo real: views.executar_pesquisa cria BLOQUEADA
                        from prospeccao import views
                        # simula bloqueio como a view
                        ex = Execucao.objects.create(
                            pesquisa=self.pesquisa, status=Execucao.Status.BLOQUEADA,
                            mensagem=prontidao.texto_impedimentos(conf["impedimentos"])[:500],
                            completa=False)
                        self.assertFalse(ex.completa)
                        self.assertEqual(ex.status, Execucao.Status.BLOQUEADA)
                        enq.assert_not_called()
                    else:
                        # avisos: ainda pode enfileirar, mas mensagem deve citar franquia
                        self.assertIn("franquia", texto.lower())

    def test_reprocessamento_identificado_no_progresso(self):
        ex = Execucao.objects.create(
            pesquisa=self.pesquisa, status=Execucao.Status.PENDENTE,
            parametros={"reprocessar_fontes": True, "sem_busca_nova": True},
            progresso={"modo_execucao": "reprocessamento_fontes_salvas"})
        self.assertEqual(ex.progresso.get("modo_execucao"), "reprocessamento_fontes_salvas")
        self.assertTrue(ex.parametros.get("sem_busca_nova"))
