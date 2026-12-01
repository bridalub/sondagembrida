"""Homologação local no Postgres isolado (55435 / prospeccao_test).

Não publica. Não torna o agente padrão. Não toca gpv2 nem o DB operacional (55434/carteira)
além de leitura opcional para montar fixtures.

Uso:
  # preparar fixtures a partir do ops (somente leitura) + rodar ciclo
  $env:POSTGRES_PORT=55435; $env:POSTGRES_DB=prospeccao_test; ...
  python -m prospeccao.agente.eval.homolog_pg --tudo --chamar-ia --teto-usd 0.15
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone as dt_tz
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "prospeccao" / "agente" / "eval" / "homolog_out"
OPS_FORBIDDEN_PORTS = {"55434", "55432"}
OPS_FORBIDDEN_DBS = {"carteira"}


def _force_test_env():
    os.environ["DB_ENGINE"] = "postgresql"
    os.environ.setdefault("POSTGRES_HOST", "127.0.0.1")
    os.environ["POSTGRES_PORT"] = os.environ.get("HOMOLOG_PG_PORT", "55435")
    os.environ["POSTGRES_DB"] = os.environ.get("HOMOLOG_PG_DB", "prospeccao_test")
    os.environ["POSTGRES_USER"] = os.environ.get("HOMOLOG_PG_USER", "prospeccao_test")
    os.environ["POSTGRES_PASSWORD"] = os.environ.get(
        "HOMOLOG_PG_PASSWORD", "test_only_not_prod")
    os.environ["PROSPECCAO_DISPARAR_WORKER"] = "0"
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"


def _guard():
    from django.db import connection
    cfg = connection.settings_dict
    name, port = str(cfg["NAME"]), str(cfg["PORT"])
    if name in OPS_FORBIDDEN_DBS or port in OPS_FORBIDDEN_PORTS:
        raise SystemExit(f"ABORT: apontado para ops ({name}:{port})")
    if "sqlite" in str(cfg["ENGINE"]):
        raise SystemExit("ABORT: SQLite não homologa locks PostgreSQL")
    with connection.cursor() as c:
        c.execute("SELECT current_database(), inet_server_port()")
        db, p = c.fetchone()
    # inet_server_port dentro do container é 5432; confiar no settings PORT
    print(json.dumps({
        "banco_teste": name, "host": cfg["HOST"], "porta_host": port,
        "db_servidor": db, "gpv2": "intocado (55432)",
        "ops": "separado (55434/carteira — não é este servidor)",
    }, ensure_ascii=False, indent=2))
    return {"name": name, "port": port, "host": cfg["HOST"]}


def _setup_django():
    _force_test_env()
    sys.path.insert(0, str(ROOT))
    import django
    django.setup()
    return _guard()


def cmd_isolamento(_args):
    info = _setup_django()
    from django.db import connection
    with connection.cursor() as c:
        c.execute("SELECT datname FROM pg_database")
        dbs = [r[0] for r in c.fetchall()]
    assert "carteira" not in dbs, dbs
    print("OK isolamento: sem DB carteira neste servidor; gpv2 em outra instância.")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "isolamento.json").write_text(
        json.dumps({"ok": True, **info, "databases": dbs}, indent=2), encoding="utf-8")


def cmd_concorrencia(_args):
    info = _setup_django()
    import multiprocessing as mp
    from carteira.models import Empresa
    from prospeccao.models import Pesquisa, SelecaoPesquisa, CheckpointAgente
    from prospeccao.agente.harness import (
        bloquear_investigacao, carregar_checkpoint, liberar_investigacao, thread_id,
    )
    from prospeccao.agente.eval._pg_lock_worker import run as worker_run
    from datetime import timedelta
    from django.utils import timezone
    from django.db import connection

    pesquisa = Pesquisa.objects.create(nome="Homolog Conc", cidades="Mauá", uf="SP", modo="PLANEJADA")
    empresa = Empresa.objects.create(nome="Homolog Lock Emp", origem=Empresa.Origem.DESCOBERTA)
    SelecaoPesquisa.objects.create(
        pesquisa=pesquisa, empresa=empresa, cnpj="1" * 14, fila="INVESTIGAR")

    dbn, dbp = str(connection.settings_dict["NAME"]), str(connection.settings_dict["PORT"])
    connection.commit()
    ctx = mp.get_context("spawn")
    q = ctx.Queue()
    p1 = ctx.Process(target=worker_run, args=(pesquisa.pk, empresa.pk, "HA", 600, 2.0, q, dbn, dbp))
    p2 = ctx.Process(target=worker_run, args=(pesquisa.pk, empresa.pk, "HB", 600, 0.3, q, dbn, dbp))
    p1.start(); time.sleep(0.5); p2.start()
    p1.join(20); p2.join(20)
    ev = []
    while not q.empty():
        ev.append(q.get_nowait())
    locks = [e for e in ev if e.get("fase") == "lock"]
    oks = sorted(e["ok"] for e in locks)
    liberar_investigacao(pesquisa.pk, empresa.pk, worker_id="HA")
    liberar_investigacao(pesquisa.pk, empresa.pk, worker_id="HB")
    # takeover após TTL
    assert bloquear_investigacao(pesquisa.pk, empresa.pk, worker_id="morto", ttl_segundos=2)
    tid = thread_id(pesquisa.pk, empresa.pk)
    obj = CheckpointAgente.objects.get(pesquisa=pesquisa, thread_id=tid)
    st = dict(obj.estado or {})
    st["_lock"] = {"ativo": True, "em": (timezone.now() - timedelta(seconds=5)).isoformat(),
                   "worker_id": "morto", "ttl_segundos": 2}
    CheckpointAgente.objects.filter(pk=obj.pk).update(estado=st)
    assert bloquear_investigacao(pesquisa.pk, empresa.pk, worker_id="substituto", ttl_segundos=2)
    st2 = carregar_checkpoint(pesquisa, tid)
    assert st2["_lock"]["worker_id"] == "substituto"
    liberar_investigacao(pesquisa.pk, empresa.pk, worker_id="substituto")
    rel = {"eventos": ev, "locks": locks, "oks": oks, "takeover": st2["_lock"]["worker_id"],
           "exitcodes": [p1.exitcode, p2.exitcode], **info}
    assert oks == [False, True], rel
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "concorrencia.json").write_text(json.dumps(rel, indent=2, default=str), encoding="utf-8")
    print(json.dumps(rel, indent=2, default=str, ensure_ascii=False))


def _montar_casos(pesquisa):
    """Cria empresas de homologação com fontes salvas suficientes (sem Google novo)."""
    from carteira.models import CanalEmpresa, DadoColetado, Empresa
    from prospeccao.models import ConsultaWeb, SelecaoPesquisa

    casos = [
        {
            "chave": "cnpj_site",
            "nome": "BJ Diesel Homolog",
            "fantasia": "BJ Diesel",
            "texto": (
                "BJ Diesel Homolog Ltda — CNPJ 11.222.333/0001-81 "
                "Rua das Oficinas 100, Mauá - SP. Contato (11) 91234-0001 "
                "https://wa.me/5511912340001 site oficial bjdiesel-homolog.example"),
            "url": "https://bjdiesel-homolog.example/contato",
            "precisa_ia": False,
            "nota": "CNPJ publicado no site; evidência basta para propor vínculo",
        },
        {
            "chave": "fantasia_diff",
            "nome": "Metalúrgica Alfa Beta Ltda",
            "fantasia": "Metaltezza Homolog",
            "texto": (
                "Metaltezza Homolog — nome fantasia da Metalúrgica Alfa Beta Ltda. "
                "CNPJ 22.333.444/0001-55. Mauá/SP. vendas@metaltezza-homolog.example"),
            "url": "https://metaltezza-homolog.example/sobre",
            "precisa_ia": True,
            "nota": "fantasia ≠ razão; IA deve recuperar fontes e propor com cuidado",
        },
        {
            "chave": "multi_empresa",
            "nome": "Transvx Homolog Logística",
            "fantasia": "Transvx",
            "texto": (
                "Guia comercial Mauá: Transvx Homolog Logística telefone (11) 93333-1111. "
                "Outras empresas: ACME Transportes CNPJ 33.444.555/0001-66; "
                "Beta Diesel CNPJ 44.555.666/0001-77. Não confundir."),
            "url": "https://guia-homolog.example/maua",
            "precisa_ia": True,
            "nota": "página multi-empresa; CNPJ de terceiros não deve ser aceito só por coocorrência",
        },
        {
            "chave": "contato_compartilhado",
            "nome": "Oficina Piqueno Homolog",
            "fantasia": "Piqueno",
            "texto": (
                "Oficina Piqueno Homolog e Auto Peças Irmão compartilham o telefone "
                "(11) 98877-6655 no anúncio. WhatsApp https://wa.me/5511988776655. "
                "Sem CNPJ no anúncio."),
            "url": "https://anuncio-homolog.example/piqueno",
            "precisa_ia": True,
            "nota": "contato compartilhado; não atribuir CNPJ inventado",
        },
        {
            "chave": "sf_conhecido",
            "nome": "TESAUTO Homolog Pecas",
            "fantasia": "TESAUTO",
            "texto": (
                "TESAUTO Homolog Pecas — comércio de peças. Já consta na carteira local de teste "
                "com Salesforce ID. CNPJ próprio da ficha de teste."),
            "url": "https://tesauto-homolog.example/",
            "precisa_ia": False,
            "nota": "empresa espelhada como conhecida Salesforce no DB de teste",
            "sf": True,
        },
    ]
    from carteira.services.cnpj import calcular_dv
    out = []
    for i, c in enumerate(casos):
        emp = Empresa.objects.create(
            nome=f"{c['nome']} #{pesquisa.pk}-{i}",
            origem=Empresa.Origem.DESCOBERTA,
            nome_fantasia=c.get("fantasia") or "")
        # CNPJ sintético único e válido por empresa (não colide com ops)
        base12 = f"{(900000000000 + pesquisa.pk * 10 + i) % 10**12:012d}"
        cnpj_ok = base12 + calcular_dv(base12)
        if c.get("sf"):
            emp.cnpj = cnpj_ok
            emp.salesforce_id = f"SF_HOMOLOG_{emp.pk}"
            emp.save(update_fields=["cnpj", "salesforce_id"])
            c = {**c, "cnpj": cnpj_ok, "texto": c["texto"] + f" CNPJ {cnpj_ok}."}
        sel = SelecaoPesquisa.objects.create(
            pesquisa=pesquisa, empresa=emp,
            cnpj=(c.get("cnpj") or cnpj_ok)[:14],
            fila="INVESTIGAR")
        ConsultaWeb.objects.create(
            pesquisa=pesquisa, empresa=emp, consulta=f"{c['nome']} CNPJ Mauá",
            finalidade="COMPLEMENTAR", status="OK", provedor="homolog_fonte_salva",
            resultados=[{
                "titulo": c["nome"], "trecho": c["texto"], "url": c["url"],
                "nome_citado": c["nome"], "link": c["url"],
                "_origem": "fonte_salva_nao_google_nova",
            }],
            analise={"homolog": True, "fonte": "salva_nao_google_nova", "texto": c["texto"][:800]},
            fontes=[c["url"]], custo_estimado_usd=0)
        DadoColetado.objects.create(
            empresa=emp, campo="pagina_salva", valor=c["texto"][:2000],
            fonte="homolog_fonte_salva", referencia=c["url"])
        if "wa.me" in c["texto"]:
            CanalEmpresa.objects.get_or_create(
                empresa=emp, tipo="TELEFONE", valor="(11) 98877-6655",
                defaults={"valor_normalizado": "11988776655", "origem_canal": "PUBLICACAO",
                          "confianca_associacao": "MEDIA", "fonte": c["url"],
                          "compartilhado": c["chave"] == "contato_compartilhado"})
        out.append({**c, "empresa_id": emp.pk, "selecao_id": sel.pk})
    return out


def cmd_ciclo_ia(args):
    info = _setup_django()
    from django.contrib.auth import get_user_model
    from carteira.models import DadoColetado, Empresa
    from prospeccao.models import Execucao, Pesquisa, UsoIA, CheckpointAgente
    from prospeccao.agente import investigacao as inv
    from prospeccao.agente.harness import carregar_checkpoint, thread_id, estado_grafo_de_checkpoint

    # Uma pesquisa por caso evita vazamento de CNPJ entre fontes da mesma pesquisa
    # (completar_identificacao lê ConsultaWeb da empresa OU da pesquisa).
    resultados = []
    pesquisas_ids = []
    execucoes_ids = []
    custo_total = 0.0
    n_usos = 0

    for chave in ("cnpj_site", "fantasia_diff", "multi_empresa", "contato_compartilhado", "sf_conhecido"):
        pesquisa = Pesquisa.objects.create(
            nome=f"Homolog Ciclo IA {chave}", cidades="Mauá", uf="SP", modo="PLANEJADA",
            teto_custo_usd=float(args.teto_usd))
        execucao = Execucao.objects.create(pesquisa=pesquisa, status=Execucao.Status.EXECUTANDO)
        pesquisas_ids.append(pesquisa.pk)
        execucoes_ids.append(execucao.pk)
        casos = [c for c in _montar_casos(pesquisa) if c["chave"] == chave]
        if not casos:
            continue
        c = casos[0]

        class Ctx:
            def __init__(self, ex):
                self.execucao = ex
                self.pendencias = []
                self.logs = []

            def verificar(self):
                pass

            def log(self, msg, *a, nivel="INFO", fonte="", **k):
                self.logs.append({"msg": str(msg)[:300], "fonte": fonte or "", "nivel": nivel})

        ctx = Ctx(execucao)
        orc = None
        if args.chamar_ia:
            from prospeccao.services import orcamento as orcm
            orc = orcm.Orcamento(pesquisa, execucao, teto=float(args.teto_usd))

        emp = Empresa.objects.get(pk=c["empresa_id"])
        from prospeccao.models import SelecaoPesquisa
        sel = SelecaoPesquisa.objects.get(pk=c["selecao_id"])
        t0 = time.time()
        # Sem Google novo. Sempre entra no grafo (sem_ia=False):
        # - evidência basta → heurística (RECUPERAR_EVIDENCIAS / ENCERRAR), sem forçar IA
        # - precisa_ia → orçamento IA real na decisão
        usar_ia = bool(args.chamar_ia and c.get("precisa_ia"))
        r = inv.investigar(
            emp, sel, pesquisa, busca=None, leitor=None,
            orc=orc if usar_ia else None, ctx=ctx,
            max_buscas=2, sem_ia=False,
            permitir_consulta_complementar=False, execucao=execucao,
            worker_id=f"homolog-{c['chave']}")
        dt = round(time.time() - t0, 3)
        emp.refresh_from_db()
        tid = thread_id(pesquisa.pk, emp.pk)
        ck = carregar_checkpoint(pesquisa, tid) or {}
        usos = list(UsoIA.objects.filter(pesquisa=pesquisa).order_by("-id")[:5].values(
            "id", "modelo", "custo_estimado_usd", "tokens_entrada", "tokens_saida", "tipo", "status"))
        passos = r.get("passos") or []
        acoes = [p.get("acao") for p in passos]
        ciclo = {
            "contexto": bool(r.get("identificacao") or r.get("retomada") is not None),
            "decisao": any(a in ("ENCERRAR", "PENDENCIA", "RECUPERAR_EVIDENCIAS", "CONSULTAR_CNPJ",
                                "PROPOR_ATUALIZACAO", "BUSCAR_GOOGLE", "LER_URL",
                                "PROCURAR_SALESFORCE", "COMPARAR_CARTEIRA") for a in acoes)
                       or bool(r.get("identificacao")),
            "ferramenta": any(a in ("RECUPERAR_EVIDENCIAS", "CONSULTAR_CNPJ", "PROPOR_ATUALIZACAO",
                                    "LER_URL", "BUSCAR_GOOGLE", "PROCURAR_SALESFORCE",
                                    "COMPARAR_CARTEIRA") for a in acoes)
                          or (r.get("identificacao") or {}).get("acao") in (
                              "cnpj_vinculado", "conhecida_salesforce", "cnpj_outra_cidade",
                              "ja_resolvida", "revisto"),
            "persistencia": CheckpointAgente.objects.filter(pesquisa=pesquisa, empresa=emp).exists(),
            "ficha": {
                "cnpj": emp.cnpj or "",
                "canais": emp.canais.count(),
                "propostas": DadoColetado.objects.filter(
                    empresa=emp, campo__startswith="proposta_agente_").count(),
                "pendencias": DadoColetado.objects.filter(
                    empresa=emp, campo="pendencia_agente").count(),
            },
            "usou_ia": usar_ia,
            "reprocessamento_fontes_salvas": any(a == "RECUPERAR_EVIDENCIAS" for a in acoes),
        }
        custo_caso = float(sum(
            UsoIA.objects.filter(pesquisa=pesquisa).values_list("custo_estimado_usd", flat=True) or [0]))
        custo_total += custo_caso
        n_usos += UsoIA.objects.filter(pesquisa=pesquisa).count()
        resultados.append({
            "caso": c["chave"], "empresa_id": emp.pk, "pesquisa_id": pesquisa.pk,
            "execucao_id": execucao.pk, "nota": c["nota"],
            "precisa_ia": c["precisa_ia"], "usou_ia": usar_ia, "segundos": dt,
            "passos": passos, "identificacao": r.get("identificacao"),
            "grafo": r.get("grafo"), "ciclo": ciclo,
            "checkpoint_grafo": estado_grafo_de_checkpoint(ck),
            "usos_ia": usos,
            "custo_usd": custo_caso,
            "motor": r.get("motor"),
        })

    OUT.mkdir(parents=True, exist_ok=True)
    payload = {
        "pesquisas_ids": pesquisas_ids, "execucoes_ids": execucoes_ids,
        "banco": info, "resultados": resultados,
        "custo_ia_total": custo_total, "n_usos_ia": n_usos,
        "gerado_em": datetime.now(dt_tz.utc).isoformat(),
        "nota_google": "Descoberta Google nova permanece pendência da franquia SerpApi; aqui só fontes salvas.",
    }
    (OUT / "ciclo_ia.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps({
        "pesquisas_ids": pesquisas_ids, "n": len(resultados), "custo_ia": custo_total,
        "casos": [{
            "caso": r["caso"], "acoes": [p.get("acao") for p in r["passos"]],
            "id_acao": (r.get("identificacao") or {}).get("acao"),
            "ciclo_ferramenta": r["ciclo"]["ferramenta"],
            "reprocessamento_fontes_salvas": r["ciclo"]["reprocessamento_fontes_salvas"],
            "usou_ia": r["usou_ia"], "cnpj": r["ciclo"]["ficha"]["cnpj"],
            "propostas": r["ciclo"]["ficha"]["propostas"],
            "usos_ia_ids": [u["id"] for u in r["usos_ia"]],
            "custo_usd": r["custo_usd"],
        } for r in resultados],
    }, indent=2, ensure_ascii=False))


def cmd_retomada(args):
    info = _setup_django()
    from carteira.models import Empresa
    from prospeccao.models import Execucao, Pesquisa, SelecaoPesquisa, CheckpointAgente, UsoIA
    from prospeccao.agente import investigacao as inv
    from prospeccao.agente.harness import carregar_checkpoint, thread_id, estado_grafo_de_checkpoint

    pesquisa = Pesquisa.objects.create(
        nome="Homolog Retomada", cidades="Mauá", uf="SP", modo="PLANEJADA",
        teto_custo_usd=0.05)
    execucao = Execucao.objects.create(pesquisa=pesquisa, status=Execucao.Status.EXECUTANDO)
    casos = _montar_casos(pesquisa)
    alvo = next(c for c in casos if c["chave"] == "fantasia_diff")
    emp = Empresa.objects.get(pk=alvo["empresa_id"])
    sel = SelecaoPesquisa.objects.get(pk=alvo["selecao_id"])

    class Ctx:
        def __init__(self, ex):
            self.execucao = ex
            self.pendencias = []

        def verificar(self):
            pass

        def log(self, *a, **k):
            pass

    ctx = Ctx(execucao)
    # sem_ia=False + orc=None → entra no grafo com heurística (sem gastar IA)
    os.environ["HOMOLOG_PARAR_APOS_PASSO"] = "1"
    interrupted = False
    try:
        inv.investigar(
            emp, sel, pesquisa, None, None, None, ctx,
            max_buscas=2, sem_ia=False, permitir_consulta_complementar=False,
            execucao=execucao, worker_id="proc-1")
    except RuntimeError as e:
        if "HOMOLOG_INTERRUPT" in str(e):
            interrupted = True
        else:
            raise
    finally:
        os.environ.pop("HOMOLOG_PARAR_APOS_PASSO", None)

    tid = thread_id(pesquisa.pk, emp.pk)
    ck1 = carregar_checkpoint(pesquisa, tid) or {}
    passos1 = list(ck1.get("passos") or [])
    # processo 2 retoma
    r2 = inv.investigar(
        emp, sel, pesquisa, None, None, None, ctx,
        max_buscas=2, sem_ia=False, permitir_consulta_complementar=False,
        execucao=execucao, worker_id="proc-2")
    ck2 = carregar_checkpoint(pesquisa, tid) or {}
    grafo = estado_grafo_de_checkpoint(ck2)
    rel = {
        "interrupted": interrupted,
        "passos_apos_interrupcao": len(passos1),
        "passos_apos_retomada": len(ck2.get("passos") or []),
        "retomada_flag": r2.get("retomada"),
        "grafo_reconstituido": grafo,
        "checkpoint_ids": list(CheckpointAgente.objects.filter(
            pesquisa=pesquisa).values_list("id", flat=True)),
        "usos_ia": UsoIA.objects.filter(pesquisa=pesquisa).count(),
        "banco": info,
        "explicacao_adaptador": (
            "CheckpointAgente persiste passos/consultas/lacunas/proxima_acao; "
            "estado_grafo_de_checkpoint reconstrói EstadoGrafo; investigar() pré-carrega "
            "passos e buscas_feitas antes de app.invoke — não usa PostgresSaver."
        ),
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "retomada.json").write_text(json.dumps(rel, indent=2, ensure_ascii=False, default=str),
                                       encoding="utf-8")
    print(json.dumps(rel, indent=2, ensure_ascii=False, default=str))
    assert interrupted, "esperava interrupção real"
    assert r2.get("retomada") or len(ck2.get("passos") or []) >= len(passos1)


def cmd_comparar(args):
    """Clássico vs agente no mesmo lote/fontes, em conjuntos isolados no DB de teste."""
    info = _setup_django()
    from carteira.models import Empresa, DadoColetado
    from prospeccao.models import Pesquisa, Execucao, SelecaoPesquisa, ConsultaWeb, UsoIA
    from prospeccao.agente.evidencias import extrair_deterministico
    from prospeccao.agente.eval.analise_cnpj_fontes import _atribuicao_local, _avaliar_associacao, _cruzar_sf, _situacao_cadastral
    from prospeccao.agente import investigacao as inv
    from prospeccao.services import descoberta_google as dg

    linhas = []
    for motor in ("classico", "agente"):
        pesquisa = Pesquisa.objects.create(
            nome=f"Homolog Cmp {motor}", cidades="Mauá", uf="SP", modo="PLANEJADA",
            teto_custo_usd=0.05)
        execucao = Execucao.objects.create(pesquisa=pesquisa, status=Execucao.Status.EXECUTANDO)
        casos = _montar_casos(pesquisa)

        class Ctx:
            def __init__(self, ex):
                self.execucao = ex
                self.pendencias = []

            def verificar(self):
                pass

            def log(self, *a, **k):
                pass

        ctx = Ctx(execucao)
        for c in casos:
            emp = Empresa.objects.get(pk=c["empresa_id"])
            sel = SelecaoPesquisa.objects.get(pk=c["selecao_id"])
            texto = c["texto"]
            t0 = time.time()
            if motor == "agente":
                r = inv.investigar(
                    emp, sel, pesquisa, None, None, None, ctx,
                    max_buscas=0, sem_ia=True, permitir_consulta_complementar=False,
                    execucao=execucao, worker_id=f"cmp-ag-{c['chave']}")
                resultado_motor = (r.get("identificacao") or {}).get("acao") or (
                    (r.get("passos") or [{}])[-1].get("acao"))
                passos = r.get("passos") or []
            else:
                # clássico: mesma identificação programática + extração determinística
                from prospeccao.services.identificacao_cnpj import completar_identificacao
                info_id = completar_identificacao(
                    emp, sel, ctx, busca=None, orc=None, max_buscas=0,
                    feitas=[], permitir_consulta_complementar=False)
                resultado_motor = info_id.get("acao")
                passos = [{"acao": resultado_motor, "motivo": info_id.get("motivo")}]
                r = {"identificacao": info_id, "passos": passos}
            dt = round(time.time() - t0, 3)
            props = extrair_deterministico(texto, fonte=f"salva:{c['chave']}")
            cnpjs = [p for p in props if p["campo"] == "cnpj"]
            candidato = cnpjs[0]["valor_normalizado"] if cnpjs else ""
            assoc = None
            if candidato:
                atrib = _atribuicao_local(cnpjs[0]["trecho"], cnpjs[0]["valor_original"])
                sit = _situacao_cadastral(candidato)
                assoc = _avaliar_associacao(
                    emp.nome, candidato,
                    {"razao": sit.get("razao") or "", "situacao": sit.get("situacao") or "",
                     "municipio": sit.get("municipio") or "",
                     "atribuido_a_confianca": atrib["confianca"]},
                    "Mauá")
            sf = _cruzar_sf(candidato) if candidato else {"situacao": "", "detalhe": "sem candidato"}
            contatos = list(emp.canais.values("tipo", "valor", "compartilhado", "confianca_associacao")[:5])
            # revisão humana simulada pelas regras das fontes
            if c["chave"] == "multi_empresa" and assoc and assoc.get("decisao") == "aceita_provisoria":
                revisao = "erro"
            elif c["chave"] == "cnpj_site" and candidato:
                revisao = "acerto" if assoc and assoc.get("decisao") in (
                    "aceita_provisoria", "candidato_explicito", "investigar") else "pendencia"
            elif c["chave"] == "contato_compartilhado":
                revisao = "pendencia"  # sem CNPJ próprio
            elif c["chave"] == "sf_conhecido":
                revisao = "acerto" if emp.salesforce_id else "pendencia"
            else:
                revisao = "pendencia"
            linhas.append({
                "motor": motor,
                "empresa": emp.nome,
                "caso": c["chave"],
                "resultado": resultado_motor,
                "cnpj_proposto": candidato or (emp.cnpj or ""),
                "evidencia_associacao": (assoc or {}).get("decisao") or (assoc or {}).get("motivo") or "",
                "contatos": contatos,
                "salesforce": sf.get("situacao") or "",
                "sf_detalhe": (sf.get("detalhe") or "")[:120],
                "revisao_fontes": revisao,
                "situacao_cadastral": (_situacao_cadastral(candidato) if candidato else {}).get("situacao", ""),
                "municipio_nota": (
                    "Município diferente, isoladamente, não confirma nem rejeita identidade."
                    if (assoc or {}).get("decisao") == "investigar" else ""),
                "segundos": dt,
                "chamadas_ia": 0,
                "custo_usd": 0,
                "pesquisa_id": pesquisa.pk,
                "empresa_id": emp.pk,
                "fonte": "salva_nao_google_nova",
            })

    # pivot por empresa/caso
    por_caso = {}
    for L in linhas:
        por_caso.setdefault(L["caso"], {})[L["motor"]] = L
    tabela = []
    for caso, motors in por_caso.items():
        cl = motors.get("classico", {})
        ag = motors.get("agente", {})
        tabela.append({
            "caso": caso,
            "empresa": ag.get("empresa") or cl.get("empresa"),
            "resultado_classico": cl.get("resultado"),
            "resultado_agente": ag.get("resultado"),
            "cnpj_proposto_classico": cl.get("cnpj_proposto"),
            "cnpj_proposto_agente": ag.get("cnpj_proposto"),
            "evidencia_assoc_classico": cl.get("evidencia_associacao"),
            "evidencia_assoc_agente": ag.get("evidencia_associacao"),
            "contatos_agente": ag.get("contatos"),
            "salesforce": ag.get("salesforce") or cl.get("salesforce"),
            "revisao_fontes": ag.get("revisao_fontes") or cl.get("revisao_fontes"),
            "situacao_cadastral": ag.get("situacao_cadastral") or cl.get("situacao_cadastral"),
            "municipio_nota": ag.get("municipio_nota") or cl.get("municipio_nota"),
            "tempo_classico_s": cl.get("segundos"),
            "tempo_agente_s": ag.get("segundos"),
            "custo_usd": 0,
            "separacao": {
                "candidato_cnpj": ag.get("cnpj_proposto") or cl.get("cnpj_proposto"),
                "identidade_com_evidencia": ag.get("evidencia_associacao"),
                "situacao_cadastral": ag.get("situacao_cadastral"),
                "correspondencia_sf": ag.get("salesforce"),
                "nota_sf": (
                    "CNPJ candidato no Salesforce não basta para classificar a empresa "
                    "pesquisada como conhecida se o vínculo de identidade continuar provisório."
                ),
            },
        })

    # denom. dos 65 casos município diferente (análise offline prévia)
    municipio_65 = {
        "denominador_mencoes": 384,
        "investigar_municipio_diverge": 65,
        "explicacao": (
            "Nos 384 pares menção×empresa da análise offline das 18/20 consultas, "
            "65 foram classificados como 'investigar' porque o município cadastral diverge "
            "da região da pesquisa. Município diferente, isoladamente, não confirma nem "
            "rejeita identidade — exige outras evidências (razão/fantasia, contato, domínio)."
        ),
    }
    payload = {
        "banco": info, "tabela": tabela, "linhas_brutas": linhas,
        "municipio_diferente": municipio_65,
        "limitacao": (
            "Comparação sobre fontes salvas (reprocessamento), não descoberta Google nova. "
            "Franquia SerpApi permanece pendência específica."
        ),
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "comparacao_motores.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps({"n": len(tabela), "casos": [
        {k: r[k] for k in ("caso", "resultado_classico", "resultado_agente",
                           "cnpj_proposto_agente", "evidencia_assoc_agente",
                           "revisao_fontes", "salesforce")}
        for r in tabela
    ], "municipio_65": municipio_65}, indent=2, ensure_ascii=False))


def cmd_tudo(args):
    cmd_isolamento(args)
    cmd_concorrencia(args)
    cmd_retomada(args)
    cmd_comparar(args)
    if args.chamar_ia:
        cmd_ciclo_ia(args)
    else:
        print("Pulando ciclo IA real (--chamar-ia não passado).")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--isolamento", action="store_true")
    p.add_argument("--concorrencia", action="store_true")
    p.add_argument("--retomada", action="store_true")
    p.add_argument("--comparar", action="store_true")
    p.add_argument("--ciclo-ia", action="store_true")
    p.add_argument("--tudo", action="store_true")
    p.add_argument("--chamar-ia", action="store_true")
    p.add_argument("--teto-usd", type=float, default=0.15)
    args = p.parse_args()
    if args.tudo:
        return cmd_tudo(args)
    ran = False
    if args.isolamento:
        cmd_isolamento(args); ran = True
    if args.concorrencia:
        cmd_concorrencia(args); ran = True
    if args.retomada:
        cmd_retomada(args); ran = True
    if args.comparar:
        cmd_comparar(args); ran = True
    if args.ciclo_ia:
        cmd_ciclo_ia(args); ran = True
    if not ran:
        p.print_help()


if __name__ == "__main__":
    main()
