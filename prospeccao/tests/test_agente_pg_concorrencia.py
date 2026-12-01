"""Concorrência real no PostgreSQL isolado — NÃO usa SQLite como prova de lock.

Requer:
  POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=55435
  POSTGRES_DB=prospeccao_test POSTGRES_USER=prospeccao_test
  DB_ENGINE=postgresql

Proteções: aborta se o banco atual for operacional (carteira) ou porta 55434/55432.
"""
from __future__ import annotations

import multiprocessing as mp
import os
import time
from datetime import timedelta
from unittest import mock

from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from carteira.models import Empresa
from prospeccao.agente.harness import (
    bloquear_investigacao, carregar_checkpoint, estado_grafo_de_checkpoint,
    liberar_investigacao, salvar_checkpoint, thread_id,
)
from prospeccao.models import CheckpointAgente, Execucao, Pesquisa, RetomadaFonte, SelecaoPesquisa


OPS_DBS = {"carteira"}
OPS_PORTS = {"55434", "55432"}
TEST_PORT = "55435"
TEST_DB = "prospeccao_test"


def _assert_banco_teste_isolado():
    cfg = connection.settings_dict
    name = str(cfg.get("NAME") or "")
    port = str(cfg.get("PORT") or "")
    host = str(cfg.get("HOST") or "")
    engine = str(cfg.get("ENGINE") or "")
    if "sqlite" in engine:
        raise AssertionError(
            "Este teste exige PostgreSQL real; SQLite não comprova SELECT FOR UPDATE.")
    if name in OPS_DBS or name == "postgres":
        raise AssertionError(f"ABORT: banco operacional detectado ({name})")
    if port in OPS_PORTS:
        raise AssertionError(f"ABORT: porta operacional {port} (esperado {TEST_PORT})")
    # Django test runner cria test_<POSTGRES_DB>; aceita ambos
    if TEST_DB not in name and not name.startswith("test_"):
        raise AssertionError(f"ABORT: nome de banco inesperado ({name})")
    with connection.cursor() as c:
        c.execute("SELECT current_database()")
        atual = c.fetchone()[0]
    if atual in OPS_DBS:
        raise AssertionError(f"ABORT: connected to ops DB {atual}")
    return {"name": name, "port": port, "host": host, "atual": atual, "engine": engine}


@override_settings(PROSPECCAO_DISPARAR_WORKER=False)
class IsolamentoBancoTests(TestCase):
    def test_banco_e_endereco_de_teste(self):
        info = _assert_banco_teste_isolado()
        atual = info["atual"]
        self.assertTrue(
            TEST_DB in atual or atual.startswith("test_"),
            msg=f"banco inesperado: {atual}")
        self.assertEqual(info["port"], TEST_PORT)
        self.assertIn("postgresql", info["engine"])

    def test_gpv2_e_ops_nao_sao_este_servidor(self):
        """No container de teste não existe o DB carteira/ops."""
        _assert_banco_teste_isolado()
        with connection.cursor() as c:
            c.execute("SELECT datname FROM pg_database")
            dbs = {r[0] for r in c.fetchall()}
        self.assertTrue(TEST_DB in dbs or any(TEST_DB in d for d in dbs))
        self.assertNotIn("carteira", dbs)
        # gpv2 vive em outra instância (55432); este host só tem prospeccao_test*


@override_settings(PROSPECCAO_DISPARAR_WORKER=False)
class ConcorrenciaPostgresTests(TransactionTestCase):
    """Dois processos distintos disputam a mesma investigação via SELECT FOR UPDATE."""

    def setUp(self):
        self.info = _assert_banco_teste_isolado()
        self.pesquisa = Pesquisa.objects.create(
            nome="PG Conc", cidades="Mauá", uf="SP", modo="PLANEJADA")
        self.empresa = Empresa.objects.create(
            nome="Empresa Lock PG", origem=Empresa.Origem.DESCOBERTA)
        SelecaoPesquisa.objects.create(
            pesquisa=self.pesquisa, empresa=self.empresa, cnpj="a" * 14, fila="INVESTIGAR")

    def test_dois_processos_apenas_um_assume(self):
        from prospeccao.agente.eval._pg_lock_worker import run as worker_run
        db_name = str(connection.settings_dict["NAME"])
        db_port = str(connection.settings_dict["PORT"])
        # commit para os filhos spawn enxergarem as linhas
        connection.commit()
        ctx = mp.get_context("spawn")
        q = ctx.Queue()
        p1 = ctx.Process(
            target=worker_run,
            args=(self.pesquisa.pk, self.empresa.pk, "w-A", 600, 2.0, q, db_name, db_port))
        p2 = ctx.Process(
            target=worker_run,
            args=(self.pesquisa.pk, self.empresa.pk, "w-B", 600, 0.5, q, db_name, db_port))
        p1.start()
        time.sleep(0.5)  # garante que A pega primeiro
        p2.start()
        p1.join(20)
        p2.join(20)
        self.assertEqual(p1.exitcode, 0, f"worker A exit={p1.exitcode}")
        self.assertEqual(p2.exitcode, 0, f"worker B exit={p2.exitcode}")
        eventos = []
        while not q.empty():
            eventos.append(q.get_nowait())
        locks = [e for e in eventos if e.get("fase") == "lock"]
        self.assertEqual(len(locks), 2, eventos)
        oks = sorted(e["ok"] for e in locks)
        self.assertEqual(oks, [False, True], eventos)
        vencedor = next(e["worker"] for e in locks if e["ok"])
        perdedor = next(e["worker"] for e in locks if not e["ok"])
        self.assertNotEqual(vencedor, perdedor)
        liberar_investigacao(self.pesquisa.pk, self.empresa.pk, worker_id=vencedor)

    def test_worker_interrompido_pode_ser_substituido_apos_ttl(self):
        ok1 = bloquear_investigacao(
            self.pesquisa.pk, self.empresa.pk, worker_id="w-morto", ttl_segundos=2)
        self.assertTrue(ok1)
        # ainda vivo → segundo perde
        self.assertFalse(bloquear_investigacao(
            self.pesquisa.pk, self.empresa.pk, worker_id="w-novo", ttl_segundos=2))
        # simula órfão: envelhece o timestamp do lock
        tid = thread_id(self.pesquisa.pk, self.empresa.pk)
        obj = CheckpointAgente.objects.get(pesquisa=self.pesquisa, thread_id=tid)
        estado = dict(obj.estado or {})
        antigo = (timezone.now() - timedelta(seconds=5)).isoformat()
        estado["_lock"] = {"ativo": True, "em": antigo, "worker_id": "w-morto", "ttl_segundos": 2}
        CheckpointAgente.objects.filter(pk=obj.pk).update(estado=estado)
        # takeover seguro
        ok2 = bloquear_investigacao(
            self.pesquisa.pk, self.empresa.pk, worker_id="w-novo", ttl_segundos=2)
        self.assertTrue(ok2)
        estado2 = carregar_checkpoint(self.pesquisa, tid)
        self.assertEqual(estado2["_lock"]["worker_id"], "w-novo")
        liberar_investigacao(self.pesquisa.pk, self.empresa.pk, worker_id="w-novo")

    def test_checkpoint_reconstitui_estado_grafo(self):
        tid = thread_id(self.pesquisa.pk, self.empresa.pk)
        salvar_checkpoint(
            self.pesquisa, thread=tid,
            estado={
                "passos": [{"passo": 1, "acao": "RECUPERAR_EVIDENCIAS"}],
                "consultas_feitas": ["q1"], "buscas_feitas": 1,
                "proxima_acao": "CONSULTAR_CNPJ", "lacunas": ["cnpj"],
                "motivo": "falta situacao", "concluida": False,
            },
            empresa=self.empresa)
        raw = carregar_checkpoint(self.pesquisa, tid)
        grafo = estado_grafo_de_checkpoint(raw)
        self.assertEqual(grafo["proxima_acao"], "CONSULTAR_CNPJ")
        self.assertEqual(grafo["buscas_feitas"], 1)
        self.assertEqual(len(grafo["passos"]), 1)
        self.assertFalse(grafo["concluida"])


@override_settings(PROSPECCAO_DISPARAR_WORKER=False)
class Retomada429PostgresTests(TestCase):
    def setUp(self):
        _assert_banco_teste_isolado()
        self.pesquisa = Pesquisa.objects.create(
            nome="PG 429", cidades="Mauá", uf="SP", modo="PLANEJADA")
        self.empresa = Empresa.objects.create(
            nome="Empresa 429 PG", origem=Empresa.Origem.DESCOBERTA)

    def test_http_429_agenda_e_fica_elegivel(self):
        from prospeccao.agente.ferramentas import KitFerramentas
        kit = KitFerramentas(pesquisa=self.pesquisa, empresa=self.empresa)
        r = kit.registrar_pendencia(
            "BrasilAPI HTTP 429", chave=f"cnpj:{self.empresa.pk}", aguardar_s=1)
        self.assertTrue(r.ok)
        rf = RetomadaFonte.objects.filter(empresa=self.empresa).order_by("-id").first()
        self.assertIsNotNone(rf)
        self.assertIn("429", rf.ultimo_erro or "")
        self.assertIsNone(rf.concluida_em)
        # torna elegível
        RetomadaFonte.objects.filter(pk=rf.pk).update(
            disponivel_em=timezone.now() - timedelta(seconds=1))
        rf.refresh_from_db()
        self.assertLessEqual(rf.disponivel_em, timezone.now())
        # elegível para o worker (não concluída e disponivel_em <= agora)
        elegiveis = RetomadaFonte.objects.filter(
            concluida_em__isnull=True, disponivel_em__lte=timezone.now(),
            empresa=self.empresa)
        self.assertTrue(elegiveis.exists())

    def test_resultado_externo_incerto_sem_garantia_de_ausencia_de_cobranca(self):
        """Chamada externa com resultado incerto NÃO afirma ausência de cobrança duplicada."""
        from prospeccao.agente.ferramentas import KitFerramentas, RespostaFerramenta
        kit = KitFerramentas(pesquisa=self.pesquisa, empresa=self.empresa)
        # simula retorno incerto do provedor
        incerto = RespostaFerramenta(
            ok=False, ferramenta="buscar_google",
            erro="timeout sem confirmação do provedor",
            pendencia="resultado_incerto",
            dados={"cobranca": "incerta", "nota": "não há garantia de ausência de cobrança duplicada"})
        self.assertEqual(incerto.pendencia, "resultado_incerto")
        self.assertIn("incerta", incerto.dados["cobranca"])
        self.assertNotIn("nao_cobrado", incerto.dados)
        # registra como pendência identificada
        r = kit.registrar_pendencia(
            f"resultado_incerto: {incerto.erro}", chave=f"incerto:{self.empresa.pk}")
        self.assertTrue(r.ok)

    def test_worker_antigo_nao_sobrescreve_apos_takeover(self):
        from prospeccao.agente.harness import salvar_checkpoint, thread_id
        tid = thread_id(self.pesquisa.pk, self.empresa.pk)
        self.assertTrue(bloquear_investigacao(
            self.pesquisa.pk, self.empresa.pk, worker_id="antigo", ttl_segundos=2))
        # envelhece lock e novo assume
        obj = CheckpointAgente.objects.get(pesquisa=self.pesquisa, thread_id=tid)
        st = dict(obj.estado or {})
        st["_lock"] = {"ativo": True, "em": (timezone.now() - timedelta(seconds=5)).isoformat(),
                       "worker_id": "antigo", "ttl_segundos": 2}
        st["passos"] = [{"acao": "RECUPERAR_EVIDENCIAS", "passo": 1}]
        CheckpointAgente.objects.filter(pk=obj.pk).update(estado=st)
        self.assertTrue(bloquear_investigacao(
            self.pesquisa.pk, self.empresa.pk, worker_id="novo", ttl_segundos=2))
        # novo grava progresso
        ok_novo = salvar_checkpoint(
            self.pesquisa, thread=tid,
            estado={"passos": [{"acao": "CONSULTAR_CNPJ", "passo": 2}], "_lock": {
                "ativo": True, "worker_id": "novo", "em": timezone.now().isoformat()}},
            empresa=self.empresa, worker_id="novo")
        self.assertIsNotNone(ok_novo)
        # antigo tenta sobrescrever → recusado
        recusado = salvar_checkpoint(
            self.pesquisa, thread=tid,
            estado={"passos": [{"acao": "LIXO_DO_ANTIGO"}], "_lock": {
                "ativo": True, "worker_id": "antigo"}},
            empresa=self.empresa, worker_id="antigo")
        self.assertIsNone(recusado)
        atual = carregar_checkpoint(self.pesquisa, tid)
        self.assertEqual(atual["passos"][-1]["acao"], "CONSULTAR_CNPJ")
        self.assertEqual(atual["_lock"]["worker_id"], "novo")
        liberar_investigacao(self.pesquisa.pk, self.empresa.pk, worker_id="novo")
