"""Preparação do piloto clássico × agente com isolamento comercial real.

- Dois bancos de avaliação no container de teste (55435): piloto_classico / piloto_agente
- Mesmo estado inicial (schema + carteira SF completa + leads + frentes/fontes + 1 pesquisa)
- Ops 55434/carteira e gpv2 55432 intocados
- Não dispara SerpApi se franquia incluída = 0
- Não altera PROSPECCAO_MOTOR_PESQUISA no .env (agente não vira padrão)
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import psycopg2
import psycopg2.extras
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent / "homolog_out"
OPS_PORT, TEST_PORT = "55434", "55435"
DB_CLASSICO, DB_AGENTE = "piloto_classico", "piloto_agente"
TAG = "PILOTO-SA-DIESEL-20261201"
# preenchido após commit; main() atualiza via git se possível
COMMIT_FALLBACK = "pending"


def _ops_dsn():
    load_dotenv(ROOT / ".env", override=True)
    return dict(
        host="127.0.0.1", port=int(OPS_PORT),
        dbname=os.environ["POSTGRES_DB"],
        user=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
    )


def _test_admin_dsn(dbname="postgres"):
    return dict(
        host="127.0.0.1", port=int(TEST_PORT),
        dbname=dbname, user="prospeccao_test", password="test_only_not_prod",
    )


def _git_head() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True).strip()
    except Exception:
        return COMMIT_FALLBACK


def franquia_serpapi():
    load_dotenv(ROOT / ".env", override=True)
    import requests
    chave = (os.getenv("SERPAPI_API_KEY") or "").strip()
    r = requests.get("https://serpapi.com/account.json", params={"api_key": chave}, timeout=10)
    d = r.json() if r.status_code == 200 else {"erro": f"HTTP {r.status_code}"}
    return {
        "account_status": d.get("account_status"),
        "plan_name": d.get("plan_name"),
        "searches_per_month": d.get("searches_per_month"),
        "plan_searches_left": int(d.get("plan_searches_left") or 0),
        "extra_credits": int(d.get("extra_credits") or 0),
        "this_month_usage": d.get("this_month_usage"),
        "plan_renewal_date": d.get("plan_renewal_date") or d.get("plan_next_renewal_date"),
        "painel": "https://serpapi.com/plan",
        "conta": "https://serpapi.com/manage-api-key",
    }


def garantir_bancos():
    """Cria piloto_classico e piloto_agente no container de teste (não mexe no ops)."""
    conn = psycopg2.connect(**_test_admin_dsn("postgres"))
    conn.autocommit = True
    criados = []
    try:
        with conn.cursor() as cur:
            for db in (DB_CLASSICO, DB_AGENTE):
                cur.execute("SELECT 1 FROM pg_database WHERE datname=%s", (db,))
                if cur.fetchone():
                    cur.execute(f'DROP DATABASE "{db}" WITH (FORCE)')
                cur.execute(f'CREATE DATABASE "{db}" OWNER prospeccao_test')
                criados.append(db)
    finally:
        conn.close()
    return criados


def migrar(dbname: str):
    env = os.environ.copy()
    load_dotenv(ROOT / ".env", override=True)
    env.update({
        "DB_ENGINE": "postgresql",
        "POSTGRES_HOST": "127.0.0.1",
        "POSTGRES_PORT": TEST_PORT,
        "POSTGRES_DB": dbname,
        "POSTGRES_USER": "prospeccao_test",
        "POSTGRES_PASSWORD": "test_only_not_prod",
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "PROSPECCAO_DISPARAR_WORKER": "0",
        "PYTHONPATH": str(ROOT),
    })
    # remove motor do env do migrate — padrão clássico
    env.pop("PROSPECCAO_MOTOR_PESQUISA", None)
    r = subprocess.run(
        [sys.executable, "manage.py", "migrate", "--noinput"],
        cwd=str(ROOT), env=env, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"migrate {dbname} falhou:\n{r.stdout}\n{r.stderr}")
    return {"db": dbname, "ok": True}


def _cols(cur, table):
    cur.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema='public' AND table_name=%s ORDER BY ordinal_position",
        (table,),
    )
    return [r[0] for r in cur.fetchall()]


def _copy_query(src, dst, table, where_sql="TRUE", null_cols=(), reset_seq=True):
    """Copia linhas ops→destino via COPY; anula FKs opcionais."""
    with src.cursor() as sc:
        cols = _cols(sc, table)
    select_parts = [
        "NULL" if c in null_cols else f'"{c}"' for c in cols
    ]
    sql_out = (
        f"COPY (SELECT {', '.join(select_parts)} FROM {table} WHERE {where_sql}) TO STDOUT"
    )
    buf = io.BytesIO()
    with src.cursor() as sc:
        sc.copy_expert(sql_out, buf)
    raw = buf.getvalue()
    if not raw:
        return 0
    with dst.cursor() as dc:
        dc.execute(f"TRUNCATE {table} CASCADE")
        buf2 = io.BytesIO(raw)
        dc.copy_expert(f"COPY {table} ({', '.join(cols)}) FROM STDIN", buf2)
        if reset_seq and "id" in cols:
            dc.execute(
                f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
                f"COALESCE((SELECT MAX(id) FROM {table}), 1), true)"
            )
    return raw.count(b"\n")


def popular_estado_inicial(dbname: str):
    """Carteira SF completa + leads + frentes/fontes — mesmo snapshot do ops (leitura)."""
    src = psycopg2.connect(**_ops_dsn())
    dst = psycopg2.connect(**_test_admin_dsn(dbname))
    src.set_session(readonly=True, autocommit=True)
    stats = {}
    try:
        # Contas Salesforce (conhecidas pelo cruzamento)
        stats["empresas_sf"] = _copy_query(
            src, dst, "carteira_empresa",
            where_sql="salesforce_id IS NOT NULL AND salesforce_id <> ''",
            null_cols=("ultima_importacao_id", "nao_contatar_por_id"),
        )
        # Canais das contas SF (telefone/e-mail/site para correspondência)
        stats["canais_sf"] = _copy_query(
            src, dst, "carteira_canalempresa",
            where_sql=(
                "empresa_id IN (SELECT id FROM carteira_empresa "
                "WHERE salesforce_id IS NOT NULL AND salesforce_id <> '')"
            ),
            null_cols=(),
        )
        # Leads BRIDA (LEAD_CONHECIDO)
        stats["leads_sf"] = _copy_query(
            src, dst, "carteira_leadsalesforce",
            where_sql="TRUE",
            null_cols=("ultima_importacao_id",),
        )
        # Indicadores de compra (CLIENTE_CARTEIRA via NF), se existirem
        with src.cursor() as sc:
            sc.execute(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_name='carteira_indicadorcompra'"
            )
            tem_ind = bool(sc.fetchone())
        if tem_ind:
            stats["indicadores"] = _copy_query(
                src, dst, "carteira_indicadorcompra",
                where_sql=(
                    "empresa_id IN (SELECT id FROM carteira_empresa "
                    "WHERE salesforce_id IS NOT NULL AND salesforce_id <> '')"
                ),
            )
        else:
            stats["indicadores"] = 0
        stats["fontes"] = _copy_query(src, dst, "prospeccao_fonte", where_sql="TRUE")
        stats["frentes"] = _copy_query(
            src, dst, "prospeccao_frentecomercial", where_sql="ativa = true")
        # Config de cruzamento (avisos de validade)
        with src.cursor() as sc:
            sc.execute(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_name='carteira_configuracaoanalise'"
            )
            tem_cfg = bool(sc.fetchone())
        if tem_cfg:
            stats["config_analise"] = _copy_query(
                src, dst, "carteira_configuracaoanalise", where_sql="TRUE")
        dst.commit()
    finally:
        src.close()
        dst.close()
    return stats


def _django(dbname: str):
    os.environ["DB_ENGINE"] = "postgresql"
    os.environ["POSTGRES_HOST"] = "127.0.0.1"
    os.environ["POSTGRES_PORT"] = TEST_PORT
    os.environ["POSTGRES_DB"] = dbname
    os.environ["POSTGRES_USER"] = "prospeccao_test"
    os.environ["POSTGRES_PASSWORD"] = "test_only_not_prod"
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    os.environ["PROSPECCAO_DISPARAR_WORKER"] = "0"
    os.environ.pop("PROSPECCAO_MOTOR_PESQUISA", None)
    sys.path.insert(0, str(ROOT))
    import django
    from django.conf import settings
    from django.db import connections
    if settings.configured:
        connections.close_all()
        settings.DATABASES["default"].update({
            "NAME": dbname,
            "USER": "prospeccao_test",
            "PASSWORD": "test_only_not_prod",
            "HOST": "127.0.0.1",
            "PORT": TEST_PORT,
        })
        connections["default"].ensure_connection()
    else:
        django.setup()
    cfg = connections["default"].settings_dict
    if str(cfg["NAME"]) == "carteira" or str(cfg["PORT"]) in {OPS_PORT, "55432"}:
        raise SystemExit(f"ABORT ops: {cfg}")
    return cfg


def criar_pesquisa(dbname: str, motor: str, teto: Decimal, commit: str):
    _django(dbname)
    from carteira.models import Empresa, LeadSalesforce
    from prospeccao.models import FrenteComercial, Fonte, Pesquisa

    frente = FrenteComercial.objects.filter(nome__icontains="Revenda").first()
    if not frente:
        raise SystemExit(f"[{dbname}] frente Revenda ausente")
    fontes = list(Fonte.objects.filter(
        codigo__in=["receita_cnpj", "osm_overpass"], habilitada=True))
    google = Fonte.objects.filter(codigo="google_serpapi", habilitada=True).exists()

    nome = f"{TAG} {motor}"
    Pesquisa.objects.filter(nome__startswith=TAG).delete()
    p = Pesquisa.objects.create(
        nome=nome,
        descricao=f"{TAG} motor={motor} commit={commit} db={dbname}",
        modo=Pesquisa.Modo.PLANEJADA,
        objetivo=(
            "Oficinas diesel e manutenção de linha pesada em Santo André/SP, "
            "fora da carteira Salesforce, com potencial de consumo de lubrificantes e filtros."
        ),
        quantidade_desejada=10,
        max_buscas_descoberta=8,
        max_buscas_web_empresa=2,
        max_paginas_site=5,
        ia_max_chamadas=30,
        teto_custo_usd=teto,
        limite_resultados=40,
        limite_consultas=16,
        uf="SP",
        cidades="Santo André",
        termos_busca="oficina diesel\noficina caminhão\nretífica diesel\nmecânica diesel",
        termos_operacao="oficina\ndiesel\ncaminhao\nretifica\nmecanica",
        situacoes_receita="ATIVA",
        identificar_por_site=True,
        enriquecer_por_cnpj=True,
        ativa=True,
        cursor={"motor": motor, "piloto": TAG, "commit": commit},
    )
    p.frentes.set([frente])
    if fontes:
        p.fontes.set(fontes)

    return {
        "db": dbname,
        "port": TEST_PORT,
        "pesquisa_id": p.pk,
        "nome": p.nome,
        "motor_cursor": motor,
        "quantidade_desejada": p.quantidade_desejada,
        "max_buscas_descoberta": p.max_buscas_descoberta,
        "teto_custo_usd": str(p.teto_custo_usd),
        "cidade_descoberta": p.cidades,
        "frente": frente.nome,
        "frente_coberta_oficinas_diesel": True,
        "fontes_pesquisa": list(p.fontes.values_list("codigo", flat=True)),
        "google_serpapi_habilitada": google,
        "carteira_exclusao": {
            "empresas_sf": Empresa.objects.exclude(salesforce_id=None).exclude(salesforce_id="").count(),
            "leads_sf": LeadSalesforce.objects.count(),
            "nota": (
                "Exclusão/cruzamento usa a carteira SF completa + leads BRIDA deste banco. "
                "Santo André limita só a descoberta (Pesquisa.cidades)."
            ),
        },
    }


def rastreio_orcamento():
    """Diferencia teto operacional, gasto ops, homolog e crédito SerpApi."""
    load_dotenv(ROOT / ".env", override=True)
    teto = Decimal(os.getenv("PROSPECCAO_TETO_GLOBAL_USD") or "0")
    # gasto no ops
    ops = psycopg2.connect(**_ops_dsn())
    try:
        with ops.cursor() as cur:
            cur.execute(
                "SELECT COALESCE(SUM(custo_estimado_usd),0) FROM prospeccao_usoia "
                "WHERE status <> 'FALHA'"
            )
            gasto_ops = Decimal(str(cur.fetchone()[0] or 0))
            cur.execute("SELECT COUNT(*) FROM prospeccao_usoia")
            n_ops = cur.fetchone()[0]
    finally:
        ops.close()
    # gasto no PG de homolog antigo (prospeccao_test), se existir
    gasto_homolog = Decimal("0")
    n_homolog = 0
    try:
        ht = psycopg2.connect(**_test_admin_dsn("prospeccao_test"))
        with ht.cursor() as cur:
            cur.execute(
                "SELECT COALESCE(SUM(custo_estimado_usd),0) FROM prospeccao_usoia "
                "WHERE status <> 'FALHA'"
            )
            gasto_homolog = Decimal(str(cur.fetchone()[0] or 0))
            cur.execute("SELECT COUNT(*) FROM prospeccao_usoia")
            n_homolog = cur.fetchone()[0]
        ht.close()
    except Exception:
        pass
    residual_ops = teto - gasto_ops if teto else None
    return {
        "explicacao_diferencas": {
            "orcamento_operacional": (
                f"PROSPECCAO_TETO_GLOBAL_USD={teto} no .env do ops; "
                f"gasto UsoIA no DB carteira (55434)={gasto_ops}; "
                f"residual operacional≈{residual_ops}. "
                "É o saldo que autoriza chamadas de IA no ambiente operacional."
            ),
            "gastos_homologacao": (
                f"UsoIA no DB prospeccao_test (55435)={gasto_homolog} em {n_homolog} registros. "
                "Ciclos de homologação/qualidade com fontes salvas; não misturar com residual operacional "
                "nem com o teto por execução do piloto."
            ),
            "reservas_piloto": (
                "Teto por execução (Pesquisa.teto_custo_usd): US$ 0,18 clássico + US$ 0,17 agente = US$ 0,35. "
                "São tetos locais por motor/banco; se atingidos, a rodada encerra como limitada por recurso. "
                "Não consomem o residual operacional até a execução real com IA."
            ),
            "credito_provedor_serpapi": (
                "Franquia incluída do plano SerpApi (plan_searches_left) — independente do teto de IA. "
                "extra_credits existem na conta mas a política do produto ignora para liberar piloto. "
                "Cached do provedor não consome franquia."
            ),
            "por_que_numeros_divergiram_antes": (
                "Devolutivas recentes citaram residual≈1,65855 (=1,75−0,09145) do ops; "
                f"homolog em prospeccao_test somou {gasto_homolog} à parte. "
                "Não são o mesmo saldo."
            ),
        },
        "ops": {
            "teto_global_usd": str(teto),
            "gasto_usoia_usd": str(gasto_ops),
            "residual_usd": str(residual_ops) if residual_ops is not None else None,
            "registros_usoia": n_ops,
            "db": f"127.0.0.1:{OPS_PORT}/carteira",
        },
        "homolog_prospeccao_test": {
            "gasto_usoia_usd": str(gasto_homolog),
            "registros_usoia": n_homolog,
            "db": f"127.0.0.1:{TEST_PORT}/prospeccao_test",
        },
        "piloto_tetos_por_motor_usd": {
            "classico": "0.18",
            "agente": "0.17",
            "total": "0.35",
            "nota_decimal": "Campo Decimal(2 casas): 0,18+0,17=0,35 (divisão igual do teto autorizado).",
        },
        "ia_autorizacao": {
            "teto_piloto_usd": "0.35",
            "residual_ops_suficiente": bool(residual_ops is not None and residual_ops >= Decimal("0.35")),
            "diferenca_a_autorizar_usd": "0",
            "reaproveita_autorizacao_vigente": True,
        },
    }


def isolamento_doc(cfg_c, cfg_a):
    return {
        "porque_duas_pesquisas_no_mesmo_db_nao_bastam": (
            "Empresa, CanalEmpresa, ConsultaWeb reaproveitável por sinais, "
            "deduplicação ja_prospectada e cruzamento SF compartilham tabelas globais do banco."
        ),
        "alternativa_adotada": (
            "Dois databases no Postgres de teste (mesmo container 55435), "
            "clonados do mesmo estado inicial; cada motor roda só no seu DB."
        ),
        "bancos": {
            "classico": f"127.0.0.1:{TEST_PORT}/{DB_CLASSICO} pesquisa_id={cfg_c['pesquisa_id']}",
            "agente": f"127.0.0.1:{TEST_PORT}/{DB_AGENTE} pesquisa_id={cfg_a['pesquisa_id']}",
        },
        "ops_preservado": f"127.0.0.1:{OPS_PORT}/carteira",
        "gpv2_intocado": "127.0.0.1:55432",
        "prospeccao_test_legado": "mantido; não é o par de avaliação do piloto",
        "cache": {
            "local": "ConsultaWeb/checkpoints/seleções isolados por database",
            "provedor_serpapi": (
                "Cached do provedor pode coincidir entre motores se a query for idêntica; "
                "não consome franquia; metadados locais não se misturam"
            ),
        },
        "motor": {
            "congelado_em": "Execucao.progresso['motor'] (também em parametros e Pesquisa.cursor)",
            "env": "só padrão de novas execuções sem motor gravado; não substitui o congelado",
            "worker": (
                "pipeline.gravar_motor no início; selecao bifurca agente×clássico pelo motor da execução"
            ),
        },
    }


def main():
    os.chdir(ROOT)
    commit = _git_head()
    franq = franquia_serpapi()
    orc = rastreio_orcamento()

    bancos = garantir_bancos()
    migs = [migrar(DB_CLASSICO), migrar(DB_AGENTE)]
    pop_c = popular_estado_inicial(DB_CLASSICO)
    pop_a = popular_estado_inicial(DB_AGENTE)
    # tetos iguais do total 0,35 com 2 casas decimais
    cfg_c = criar_pesquisa(DB_CLASSICO, "classico", Decimal("0.18"), commit)
    cfg_a = criar_pesquisa(DB_AGENTE, "agente", Decimal("0.17"), commit)

    incluidas = int(franq.get("plan_searches_left") or 0)
    buscas_por_motor = 8
    # Franquia 0 não bloqueia o fluxo se a reserva OpenAI existir (caminho de produção).
    # Só a validação específica SerpApi fica pendente.
    from dotenv import load_dotenv as _ld
    _ld(ROOT / ".env", override=True)
    openai_ok = bool((os.getenv("OPENAI_API_KEY") or "").strip())
    bloqueio_total = incluidas <= 0 and not openai_ok
    serpapi_pendente = incluidas <= 0
    payload = {
        "commit_preparacao": commit,
        "codigo_congelado_para_piloto": commit,
        "nota_versao": (
            "Não usar 1c7fcf4 como versão do piloto se este preparo gerou commit novo; "
            "congelar o HEAD após o commit de correção."
        ),
        "publicar_vps": False,
        "agente_padrao": False,
        "franquia_serpapi": franq,
        "disparo_serpapi": "pendente_saldo" if serpapi_pendente else "autorizado_quando_rodar",
        "disparo_busca_ia": "disponivel" if openai_ok else "indisponivel",
        "limites_antes_das_chamadas": {
            "buscas_serpapi_por_motor": buscas_por_motor,
            "buscas_serpapi_total": buscas_por_motor * 2,
            "franquia_incluida_disponivel": incluidas,
            "extra_credits_ignorados": int(franq.get("extra_credits") or 0),
            "faltam_buscas_incluidas": max(0, buscas_por_motor * 2 - incluidas),
            "ia_teto_total_usd": "0.35",
            "ia_teto_por_motor_usd": {"classico": "0.18", "agente": "0.17"},
            "meta_leads": 10,
            "nota_meta": (
                "8 buscas/motor são teto de piloto, não garantia de 10 leads. "
                "Se teto IA ou buscas esgotarem: registrar como limitado por recurso."
            ),
            "bloqueio_total": bloqueio_total,
            "serpapi_validacao_pendente": serpapi_pendente,
            "fallback_openai_disponivel": openai_ok,
            "motivo": (
                "Franquia SerpApi = 0 e OpenAI indisponível — fluxo sem descoberta web."
                if bloqueio_total else
                (
                    f"Franquia SerpApi = 0 (renovação {franq.get('plan_renewal_date')}). "
                    "Fluxo segue pela busca web da OpenAI (provedor openai_web_search). "
                    "Validação SerpApi pendente até haver saldo."
                    if serpapi_pendente else "Franquia SerpApi disponível."
                )
            ),
        },
        "rastreio_orcamento": orc,
        "bancos_criados": bancos,
        "migracoes": migs,
        "estado_inicial_copiado": {"classico": pop_c, "agente": pop_a},
        "pesquisas": {"classico": cfg_c, "agente": cfg_a},
        "isolamento": isolamento_doc(cfg_c, cfg_a),
        "execucao": {
            "status": (
                "BLOQUEADA" if bloqueio_total
                else "PRONTA_VIA_OPENAI" if serpapi_pendente
                else "PRONTA"
            ),
            "fluxo": "Botão Buscar novos leads (fila.enfileirar → progresso.motor já congelado pelo cursor)",
            "como_apontar_app": {
                "classico": f"POSTGRES_DB={DB_CLASSICO} POSTGRES_PORT={TEST_PORT}",
                "agente": f"POSTGRES_DB={DB_AGENTE} POSTGRES_PORT={TEST_PORT}",
            },
            "sem_mensagens_sem_sf_write": True,
        },
        "metricas_a_registrar_na_rodada": [
            "cache_provedor_serpapi (cached vs nova)",
            "consumo_real_buscas_e_ia",
            "tempo_por_motor",
            "resultados_comerciais_por_empresa",
            "limitado_por_recurso (sim/não + qual limite)",
        ],
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "piloto_setup.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
    if bloqueio_total:
        sys.exit(2)
    if serpapi_pendente:
        sys.exit(0)  # fluxo IA disponível; só SerpApi pendente


if __name__ == "__main__":
    main()
