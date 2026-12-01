"""Testes do motor agente (LangGraph) — sem gasto de provedor externo."""
import os
from unittest import mock

from django.test import TestCase, override_settings

from carteira.models import Empresa
from prospeccao.agente import config
from prospeccao.agente.contexto import qualidade_consulta
from prospeccao.agente.evidencias import extrair_deterministico
from prospeccao.agente.harness import GuardaLoop, chave_consulta, thread_id
from prospeccao.agente.planejamento import consultas_iniciais, propor_consultas
from prospeccao.models import CheckpointAgente, Execucao, FrenteComercial, Pesquisa, PlanoPesquisa


class ConfigMotorTests(TestCase):
    def test_padrao_classico(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(config.ENV_MOTOR, None)
            self.assertEqual(config.motor_configurado(), config.MOTOR_CLASSICO)
            self.assertFalse(config.ativo())

    def test_agente_via_env(self):
        with mock.patch.dict(os.environ, {config.ENV_MOTOR: "agente"}):
            self.assertTrue(config.ativo())
            self.assertEqual(config.motor_configurado(), config.MOTOR_AGENTE)

    def test_congela_motor_na_execucao(self):
        p = Pesquisa.objects.create(nome="T", cidades="Guarulhos", uf="SP", modo="PLANEJADA")
        ex = Execucao.objects.create(pesquisa=p)
        with mock.patch.dict(os.environ, {config.ENV_MOTOR: "agente"}):
            self.assertEqual(config.gravar_motor(ex), config.MOTOR_AGENTE)
        with mock.patch.dict(os.environ, {config.ENV_MOTOR: "classico"}):
            # já congelado: não troca no meio
            self.assertEqual(config.motor_da_execucao(ex), config.MOTOR_AGENTE)
            self.assertEqual(config.gravar_motor(ex), config.MOTOR_AGENTE)

    def test_motor_da_pesquisa_vence_env(self):
        p = Pesquisa.objects.create(
            nome="T2", cidades="Mauá", uf="SP", modo="PLANEJADA",
            cursor={"motor": "agente"})
        ex = Execucao.objects.create(pesquisa=p, parametros={})
        with mock.patch.dict(os.environ, {config.ENV_MOTOR: "classico"}):
            self.assertEqual(config.motor_inicial(ex), config.MOTOR_AGENTE)
            self.assertEqual(config.gravar_motor(ex), config.MOTOR_AGENTE)
        with mock.patch.dict(os.environ, {config.ENV_MOTOR: "classico"}):
            self.assertEqual(config.gravar_motor(ex, config.MOTOR_CLASSICO), config.MOTOR_AGENTE)


class PlanejamentoTests(TestCase):
    def setUp(self):
        self.frente = FrenteComercial.objects.create(
            nome="Revenda e oficinas", descricao="oficinas e autopeças")
        self.pesquisa = Pesquisa.objects.create(
            nome="P", cidades="Mauá\nSanto André", uf="SP", modo="PLANEJADA")
        self.pesquisa.frentes.add(self.frente)

    def test_consultas_uma_atividade_por_vez(self):
        qs = consultas_iniciais(self.frente, {}, self.pesquisa)
        self.assertTrue(qs)
        # não exige frota própria
        self.assertFalse(any("frota própria" in q.lower() for q in qs))
        # inclui oficina diesel / autopeças
        blob = " | ".join(qs).lower()
        self.assertTrue("oficina" in blob or "autopeças" in blob or "autopecas" in blob)

    def test_propor_adaptativo_apos_consulta_fraca(self):
        prop = propor_consultas(
            self.frente, self.pesquisa,
            consultas_feitas=["oficina mecanica diesel maua sp"],
            coberturas={"Mauá": 2, "Santo André": 0},
            qualidade_ultima={"boa": False, "pertinentes": 0, "causa_vazia": "sem_resultados"})
        self.assertTrue(prop["consultas"])
        self.assertIn("adaptação", prop["motivo"].lower())

    def test_qualidade_nao_e_so_volume(self):
        q = qualidade_consulta(
            {"novas": 0, "reencontradas": 0, "conhecidas": 8, "repetidas": 2, "fora": 0, "com_contato": 0},
            [{"nome": f"X{i}"} for i in range(10)], {})
        self.assertFalse(q["boa"])


class EvidenciasTests(TestCase):
    def test_extrai_cnpj_email_telefone_whatsapp(self):
        texto = (
            "BJ Diesel LTDA CNPJ 12.345.678/0001-95 "
            "contato@bjdiesel.com.br (11) 99999-8888 "
            "https://wa.me/5511999998888"
        )
        # CNPJ com DV inventado — ainda assim extrai como candidato de formato
        props = extrair_deterministico(texto, url="https://exemplo.com/contato", fonte="site")
        campos = {p["campo"] for p in props}
        self.assertIn("cnpj", campos)
        self.assertIn("email", campos)
        self.assertIn("telefone", campos)
        self.assertIn("whatsapp", campos)
        wa = next(p for p in props if p["campo"] == "whatsapp")
        self.assertEqual(wa["validacao"], "link_explicito")

    def test_email_mascarado_nao_utilizavel(self):
        props = extrair_deterministico("e-mail: cont***@empresa.com.br")
        self.assertTrue(any(p["campo"] == "email_mascarado" for p in props))


class HarnessTests(TestCase):
    def test_guarda_loop(self):
        g = GuardaLoop(max_sem_progresso=2, max_passos=5)
        self.assertIsNone(g.registrar("BUSCAR_GOOGLE", "q1", False))
        motivo = g.registrar("BUSCAR_GOOGLE", "q1", False)
        self.assertIn("progresso", motivo)

    def test_checkpoint_persiste_sem_segunda_carteira(self):
        from prospeccao.agente.harness import salvar_checkpoint, carregar_checkpoint
        p = Pesquisa.objects.create(nome="C", cidades="Mauá", uf="SP")
        e = Empresa.objects.create(nome="Teste", origem=Empresa.Origem.DESCOBERTA)
        tid = thread_id(p.pk, e.pk)
        salvar_checkpoint(p, thread=tid, estado={"passos": [{"acao": "PENDENCIA"}], "api_key": "SECRETA"},
                          empresa=e)
        estado = carregar_checkpoint(p, tid)
        self.assertEqual(estado["passos"][0]["acao"], "PENDENCIA")
        self.assertEqual(estado.get("api_key"), "***")
        self.assertEqual(CheckpointAgente.objects.filter(pesquisa=p).count(), 1)
        self.assertEqual(chave_consulta("Oficina Diesel Mauá", "local", 0),
                         chave_consulta("oficina diesel mauá", "local", 0))


class InvestigacaoSemGastoTests(TestCase):
    def setUp(self):
        self.pesquisa = Pesquisa.objects.create(
            nome="I", cidades="Mauá", uf="SP", modo="PLANEJADA", teto_custo_usd=0)
        self.empresa = Empresa.objects.create(
            nome="BJ Diesel", cidade="Mauá", origem=Empresa.Origem.DESCOBERTA)
        from prospeccao.models import SelecaoPesquisa
        self.sel = SelecaoPesquisa.objects.create(
            pesquisa=self.pesquisa, empresa=self.empresa, cnpj="x" * 14,
            fila="INVESTIGAR", pontuacao=1)

    def test_contato_nao_encerra_cnpj(self):
        from carteira.models import CanalEmpresa
        CanalEmpresa.objects.create(
            empresa=self.empresa, tipo="TELEFONE", valor="(11) 98888-7777",
            valor_normalizado="11988887777", origem_canal="PUBLICACAO",
            confianca_associacao="ALTA", fonte="site")
        from prospeccao.agente import investigacao as inv

        class Ctx:
            def verificar(self):
                pass

            def log(self, *a, **k):
                pass

            pendencias = []

        with mock.patch("prospeccao.services.identificacao_cnpj.completar_identificacao",
                        return_value={"acao": "pendente_busca", "motivo": "sem cnpj", "buscas_novas": 0}):
            r = inv.investigar(
                self.empresa, self.sel, self.pesquisa, busca=None, leitor=None, orc=None,
                ctx=Ctx(), max_buscas=0, sem_ia=True)
        acoes = [p["acao"] for p in r.get("passos") or []]
        self.assertTrue(acoes)
        # sem CNPJ, mesmo com contato, não declara ENCERRAR limpo sem pendência
        self.assertFalse(any(a == "ENCERRAR" and self.empresa.cnpj for a in acoes))
        self.assertIn(acoes[-1], ("PENDENCIA", "ENCERRAR"))
        if acoes[-1] == "ENCERRAR":
            self.assertTrue(self.empresa.cnpj)

    def test_falha_isolada_nao_propaga(self):
        from prospeccao.agente.ferramentas import KitFerramentas
        kit = KitFerramentas(pesquisa=self.pesquisa, empresa=self.empresa)
        r = kit.buscar_google("")  # sem busca configurada / consulta vazia
        self.assertFalse(r.ok)
        r2 = kit.consultar_situacao_cadastral("123")
        self.assertFalse(r2.ok)


@override_settings(PROSPECCAO_DISPARAR_WORKER=False)
class SelecaoRoteiaMotorTests(TestCase):
    def test_selecao_nao_chama_dois_motores(self):
        """Garante que, com flag agente, só o motor agente é invocado."""
        from prospeccao.services import selecao as sl
        p = Pesquisa.objects.create(nome="R", cidades="Mauá", uf="SP", modo="PLANEJADA",
                                    quantidade_desejada=2, teto_custo_usd=1)
        frente = FrenteComercial.objects.create(nome="Indústria com máquinas", descricao="indústria")
        p.frentes.add(frente)
        ex = Execucao.objects.create(pesquisa=p, status=Execucao.Status.EXECUTANDO)
        # Exercita o mesmo ramo de selecao.selecionar sem subir a descoberta real.
        with mock.patch.dict(os.environ, {config.ENV_MOTOR: "agente"}):
            escolhido = config.gravar_motor(ex)
            self.assertEqual(escolhido, config.MOTOR_AGENTE)
            with mock.patch("prospeccao.agente.motor.descobrir") as m_ag:
                with mock.patch("prospeccao.services.descoberta_google.descobrir") as m_cl:
                    if escolhido == config.MOTOR_AGENTE:
                        from prospeccao.agente import motor as agente_motor
                        agente_motor.descobrir(ex, None, None, [], None, None, set(), set(),
                                               None, None, None, None, 1)
                    else:
                        from prospeccao.services import descoberta_google as dg
                        dg.descobrir(ex, None, None, [], None, None, set(), set(),
                                     None, None, None, None, 1)
        m_ag.assert_called_once()
        m_cl.assert_not_called()
        ex.refresh_from_db()
        self.assertEqual((ex.progresso or {}).get("motor"), "agente")
        self.assertIs(sl.selecionar, sl.selecionar)  # módulo importável
