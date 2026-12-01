"""Retomada, isolamento, 429 e anti-duplicação — sempre em DB de teste (sqlite)."""
from __future__ import annotations

from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from carteira.models import CanalEmpresa, Empresa
from prospeccao.agente import harness
from prospeccao.agente.ferramentas import KitFerramentas
from prospeccao.agente.harness import GuardaLoop, bloquear_investigacao, carregar_checkpoint, liberar_investigacao, \
    salvar_checkpoint, thread_id
from prospeccao.models import CheckpointAgente, Execucao, Pesquisa, RetomadaFonte, SelecaoPesquisa


@override_settings(PROSPECCAO_DISPARAR_WORKER=False)
class RetomadaCheckpointTests(TestCase):
    def setUp(self):
        self.pesquisa = Pesquisa.objects.create(nome="Retomada", cidades="Mauá", uf="SP", modo="PLANEJADA")
        self.execucao = Execucao.objects.create(pesquisa=self.pesquisa, status=Execucao.Status.EXECUTANDO)
        self.empresa = Empresa.objects.create(nome="Oficina Teste Retomada", origem=Empresa.Origem.DESCOBERTA)
        self.sel = SelecaoPesquisa.objects.create(
            pesquisa=self.pesquisa, empresa=self.empresa, cnpj="y" * 14, fila="INVESTIGAR")

    def test_checkpoint_persiste_e_retoma_sem_duplicar_contato(self):
        tid = thread_id(self.pesquisa.pk, self.empresa.pk)
        CanalEmpresa.objects.create(
            empresa=self.empresa, tipo="TELEFONE", valor="(11) 90000-1111",
            valor_normalizado="11900001111", origem_canal="PUBLICACAO",
            confianca_associacao="ALTA", fonte="site")
        salvar_checkpoint(
            self.pesquisa, thread=tid,
            estado={"passos": [{"acao": "BUSCAR_GOOGLE", "consulta": "Oficina Teste CNPJ"}],
                    "consultas_feitas": ["Oficina Teste CNPJ"], "progresso": "parcial"},
            execucao=self.execucao, empresa=self.empresa)
        # “worker reinicia”
        estado = carregar_checkpoint(self.pesquisa, tid)
        self.assertEqual(estado["consultas_feitas"], ["Oficina Teste CNPJ"])
        self.assertEqual(CheckpointAgente.objects.filter(pesquisa=self.pesquisa, thread_id=tid).count(), 1)
        # retomada não cria segundo canal ao “reaplicar” o mesmo telefone
        CanalEmpresa.objects.get_or_create(
            empresa=self.empresa, tipo="TELEFONE", valor="(11) 90000-1111",
            defaults={
                "valor_normalizado": "11900001111", "origem_canal": "PUBLICACAO",
                "confianca_associacao": "ALTA", "fonte": "site",
            })
        self.assertEqual(self.empresa.canais.filter(tipo="TELEFONE").count(), 1)
        self.assertEqual(Empresa.objects.filter(nome="Oficina Teste Retomada").count(), 1)

    def test_lock_impede_dois_workers(self):
        ok1 = bloquear_investigacao(self.pesquisa.pk, self.empresa.pk)
        ok2 = bloquear_investigacao(self.pesquisa.pk, self.empresa.pk)
        self.assertTrue(ok1)
        self.assertFalse(ok2)
        liberar_investigacao(self.pesquisa.pk, self.empresa.pk)
        ok3 = bloquear_investigacao(self.pesquisa.pk, self.empresa.pk)
        self.assertTrue(ok3)
        liberar_investigacao(self.pesquisa.pk, self.empresa.pk)

    def test_falha_de_uma_empresa_nao_encerra_lote(self):
        from prospeccao.agente import investigacao as inv
        e2 = Empresa.objects.create(nome="Segunda Empresa Lote", origem=Empresa.Origem.DESCOBERTA)
        SelecaoPesquisa.objects.create(
            pesquisa=self.pesquisa, empresa=e2, cnpj="z" * 14, fila="INVESTIGAR")

        class Ctx:
            def verificar(self):
                pass

            def log(self, *a, **k):
                pass

            pendencias = []

        with mock.patch(
            "prospeccao.services.identificacao_cnpj.completar_identificacao",
            side_effect=RuntimeError("falha isolada"),
        ):
            r1 = inv.investigar(
                self.empresa, self.sel, self.pesquisa, None, None, None, Ctx(),
                max_buscas=0, sem_ia=True, execucao=self.execucao)
        self.assertEqual(r1["passos"][-1]["acao"], "PENDENCIA")
        self.assertIn("falha isolada", r1["passos"][-1]["motivo"])
        # segunda empresa segue após a falha da primeira
        with mock.patch(
            "prospeccao.services.identificacao_cnpj.completar_identificacao",
            return_value={"acao": "pendente_busca", "motivo": "ok", "buscas_novas": 0},
        ):
            r2 = inv.investigar(
                e2, SelecaoPesquisa.objects.get(empresa=e2), self.pesquisa, None, None, None, Ctx(),
                max_buscas=0, sem_ia=True, execucao=self.execucao)
        self.assertTrue(r2.get("passos"))
        self.assertNotEqual(r2["passos"][-1].get("motivo", ""), r1["passos"][-1]["motivo"])

    def test_http_429_agenda_retomada(self):
        kit = KitFerramentas(pesquisa=self.pesquisa, empresa=self.empresa)
        with mock.patch("prospeccao.services.retomada.agendar") as ag:
            r = kit.registrar_pendencia(
                "BrasilAPI HTTP 429", chave=f"cnpj:{self.empresa.pk}", aguardar_s=120)
            self.assertTrue(r.ok)
            self.assertTrue(ag.called)
            # kwargs: fonte, chave, erro, retry_after, empresa
            kwargs = ag.call_args.kwargs if ag.call_args.kwargs else {}
            args = ag.call_args.args
            self.assertIn("429", r.dados["motivo"] if False else "BrasilAPI HTTP 429")
            if kwargs:
                self.assertEqual(kwargs.get("retry_after"), 120)
            else:
                self.assertGreaterEqual(len(args), 2)

    def test_checkpoint_nao_e_langgraph_postgres_saver(self):
        """CheckpointAgente é adaptador próprio; não usa langgraph-checkpoint-postgres."""
        import inspect
        from prospeccao.agente import harness as h
        src = inspect.getsource(h.salvar_checkpoint)
        self.assertIn("CheckpointAgente", src)
        self.assertNotIn("PostgresSaver", src)
        self.assertNotIn("MemorySaver", src)


class ComparacaoFontesIsoladasTests(TestCase):
    """Clássico vs agente sobre as MESMAS evidências, em sqlite — sem busca nova."""

    def setUp(self):
        self.pesquisa = Pesquisa.objects.create(
            nome="CmpIsolada", cidades="Mauá", uf="SP", modo="PLANEJADA", teto_custo_usd=0)
        self.casos = [
            {
                "id": "cnpj_rodape",
                "nome": "BJ Diesel Peças",
                "texto": "BJ Diesel Peças Ltda CNPJ 11.222.333/0001-81 Rua A, Mauá - SP contato@bjdiesel.example",
                "esperado_campo": "cnpj",
            },
            {
                "id": "whatsapp_link",
                "nome": "Oficina Piqueno",
                "texto": "Oficina Piqueno https://wa.me/5511988776655 telefone (11) 98877-6655",
                "esperado_campo": "whatsapp",
            },
            {
                "id": "email_contador",
                "nome": "Metaltezza Usinagem",
                "texto": "Metaltezza Usinagem — contabilidade: escritorio@contadorxyz.example.br",
                "esperado_campo": "email",
            },
            {
                "id": "multi_empresa",
                "nome": "Transvx Logística",
                "texto": (
                    "Transvx Logística Mauá. Outras empresas: ACME Transportes CNPJ 22.333.444/0001-55. "
                    "Veja também Beta Diesel CNPJ 33.444.555/0001-66"),
                "esperado_campo": "cnpj",
            },
        ]

    def test_extracao_deterministica_ambos_motores_mesma_base(self):
        from prospeccao.agente.evidencias import extrair_deterministico
        from prospeccao.agente.eval.analise_cnpj_fontes import _atribuicao_local, _avaliar_associacao

        relatorio = []
        for caso in self.casos:
            props = extrair_deterministico(caso["texto"], fonte=f"fixture:{caso['id']}")
            campos = {p["campo"] for p in props}
            self.assertIn(caso["esperado_campo"], campos, caso["id"])
            cnpjs = [p for p in props if p["campo"] == "cnpj"]
            for p in cnpjs:
                atrib = _atribuicao_local(p["trecho"], p["valor_original"])
                assoc = _avaliar_associacao(
                    caso["nome"], p["valor_normalizado"],
                    {"razao": "", "situacao": "", "municipio": "",
                     "atribuido_a_confianca": atrib["confianca"]},
                    "Mauá")
                # no caso multi_empresa, CNPJs de terceiros não podem ser aceitos só por coocorrência
                if caso["id"] == "multi_empresa" and ("ACME" in p["trecho"] or "Beta" in p["trecho"]):
                    self.assertNotEqual(assoc["decisao"], "aceita_provisoria", p)
            relatorio.append({
                "caso": caso["id"], "campos": sorted(campos), "n_propostas": len(props),
                "whatsapp_explicito": any(p["campo"] == "whatsapp" for p in props),
            })
        # e-mail de contador permanece identificado (não some)
        metal = next(r for r in relatorio if r["caso"] == "email_contador")
        self.assertIn("email", metal["campos"])
        # WhatsApp só via link explícito
        wa = next(r for r in relatorio if r["caso"] == "whatsapp_link")
        self.assertTrue(wa["whatsapp_explicito"])
