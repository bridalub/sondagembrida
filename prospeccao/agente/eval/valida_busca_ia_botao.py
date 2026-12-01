"""Valida pelo fluxo do botão Buscar o caminho busca-web-IA (franquia SerpApi=0).

Motor clássico (padrão). Não rotula OpenAI como Google. Limites apertados.
Não publica; não muda .env permanente.
"""
from __future__ import annotations

import json
import os
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent / "homolog_out"
TAG = "VALIDA-BUSCA-IA-BOTAO"


def main():
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=True)
    os.environ["DB_ENGINE"] = "postgresql"
    os.environ["POSTGRES_HOST"] = "127.0.0.1"
    os.environ["POSTGRES_PORT"] = os.environ.get("POSTGRES_PORT") or "55434"
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    os.environ["PROSPECCAO_DISPARAR_WORKER"] = "0"
    # clássico padrão; fallback OpenAI já existente
    os.environ.pop("PROSPECCAO_MOTOR_PESQUISA", None)
    os.environ["PROSPECCAO_DESCOBERTA_RESERVA_MAX"] = "2"
    import django
    django.setup()

    from django.db import connection
    from prospeccao.models import (
        ConsultaWeb, Execucao, FrenteComercial, LogExecucao, Pesquisa,
    )
    from prospeccao.services import fila, prontidao
    from prospeccao.services.pipeline import executar
    from prospeccao.conectores.busca_web import openai_configurada, serpapi_configurada
    from prospeccao.agente import config as motor_cfg

    cfg = connection.settings_dict
    assert str(cfg["PORT"]) not in {"55432"}, "ABORT gpv2"
    # ops local permitido para validação do botão

    if not openai_configurada():
        payload = {"ok": False, "erro": "OPENAI_API_KEY ausente — fallback indisponível"}
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / "valida_busca_ia_botao.json").write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        sys.exit(1)

    frente = FrenteComercial.objects.filter(nome__icontains="Revenda").first()
    if not frente:
        raise SystemExit("frente Revenda ausente")

    # Não apaga pesquisas com Execucao protegida — reutiliza ou cria nova com sufixo.
    Execucao.objects.filter(pesquisa__nome__startswith=TAG, status__in=Execucao.ATIVOS).update(
        status=Execucao.Status.INTERROMPIDA)
    p = Pesquisa.objects.filter(nome=f"{TAG} classico").first()
    if p is None:
        p = Pesquisa.objects.create(
            nome=f"{TAG} classico",
            descricao="Validação do fallback OpenAI via botão Buscar (SerpApi=0 esperado)",
            modo=Pesquisa.Modo.PLANEJADA,
            objetivo=(
                "Oficinas diesel em Santo André/SP, fora da carteira Salesforce, "
                "com potencial de lubrificantes (validação curta do caminho IA)."
            ),
            quantidade_desejada=3,
            max_buscas_descoberta=2,
            max_buscas_web_empresa=1,
            max_paginas_site=3,
            ia_max_chamadas=8,
            teto_custo_usd=Decimal("0.20"),
            limite_resultados=15,
            limite_consultas=8,
            uf="SP",
            cidades="Santo André",
            termos_busca="oficina diesel\nmecânica diesel",
            situacoes_receita="ATIVA",
            identificar_por_site=True,
            enriquecer_por_cnpj=True,
            ativa=True,
            cursor={"motor": "classico", "validacao": TAG},
        )
        p.frentes.set([frente])
    else:
        p.teto_custo_usd = Decimal("0.20")
        p.max_buscas_descoberta = 2
        p.quantidade_desejada = 3
        p.cursor = {"motor": "classico", "validacao": TAG}
        p.ativa = True
        p.save()
        p.frentes.set([frente])

    conf = prontidao.conferir(p)
    if conf["impedimentos"]:
        payload = {
            "ok": False,
            "fase": "prontidao",
            "impedimentos": conf["impedimentos"],
            "avisos": conf["avisos"],
            "info": conf["info"],
            "motor_env": motor_cfg.motor_configurado(),
        }
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / "valida_busca_ia_botao.json").write_text(
            json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
        sys.exit(2)

    # Fluxo do botão: enfileirar + executar (worker síncrono; DISPARAR_WORKER=0).
    # Sync Salesforce no início pode travar minutos no ambiente local — stub só na validação
    # (produção continua sincronizando). O caminho sob teste é franquia 0 → OpenAI.
    from unittest import mock
    ex, nova = fila.enfileirar(p, Execucao.Gatilho.MANUAL)
    assert nova, "já havia execução ativa"
    motor = motor_cfg.gravar_motor(ex)  # congela clássico
    assert motor == motor_cfg.MOTOR_CLASSICO
    with mock.patch(
        "prospeccao.services.cruzamento.tentar_atualizar_carteira",
        return_value=(True, "Validação: sync SF omitido (carteira local já presente)"),
    ):
        executar(ex.pk)
    ex.refresh_from_db()

    cws = list(ConsultaWeb.objects.filter(execucao=ex).order_by("pk"))
    por = {}
    for cw in cws:
        por.setdefault(cw.provedor, {"n": 0, "ok": 0, "falha": 0, "finalidades": set()})
        por[cw.provedor]["n"] += 1
        por[cw.provedor]["finalidades"].add(cw.finalidade)
        if cw.status == "OK":
            por[cw.provedor]["ok"] += 1
        else:
            por[cw.provedor]["falha"] += 1
    for v in por.values():
        v["finalidades"] = sorted(v["finalidades"])

    logs = list(LogExecucao.objects.filter(execucao=ex).order_by("pk").values_list("fonte", "mensagem"))
    texto_logs = "\n".join(m for _, m in logs)
    openai_n = por.get("openai_web_search", {}).get("n", 0)
    google_n = por.get("google_serpapi", {}).get("n", 0)
    # Não apresentar OpenAI como Google
    rotulo_ok = "openai_web_search" in texto_logs.lower() or "busca web da openai" in texto_logs.lower() \
        or openai_n > 0
    # Se houve descoberta OpenAI, nenhum CW OpenAI deve estar marcado como google
    contaminacao = any(
        cw.provedor == "google_serpapi" and "openai" in (cw.modelo or "").lower()
        for cw in cws
    )

    payload = {
        "ok": ex.status in ("CONCLUIDA", "PARCIAL") and not contaminacao and (
            openai_n > 0 or "franquia" in texto_logs.lower()
        ),
        "db": {"name": cfg["NAME"], "port": cfg["PORT"]},
        "pesquisa_id": p.pk,
        "execucao_id": ex.pk,
        "status": ex.status,
        "completa": ex.completa,
        "motor_congelado": (ex.progresso or {}).get("motor"),
        "motor_env_padrao": motor_cfg.motor_configurado(),
        "mensagem": (ex.mensagem or "")[:300],
        "limites": ex.limites_atingidos,
        "consultas_campo_execucao": ex.consultas,
        "custo": str(ex.custo),
        "prontidao_avisos": conf["avisos"],
        "prontidao_info": conf["info"][:8],
        "serpapi_configurada": serpapi_configurada(),
        "openai_configurada": True,
        "consultaweb_por_provedor": por,
        "amostra_cw": [
            {
                "id": cw.pk, "provedor": cw.provedor, "finalidade": cw.finalidade,
                "status": cw.status, "consulta": (cw.consulta or "")[:100],
                "n_resultados": len(cw.resultados or []), "modelo": cw.modelo,
                "custo": str(cw.custo_estimado_usd), "erro": (cw.erro or "")[:120],
            }
            for cw in cws[:12]
        ],
        "logs_relevantes": [
            {"fonte": f, "msg": m[:220]} for f, m in logs
            if any(k in (m or "").lower() for k in (
                "openai", "franquia", "google", "serp", "motor", "descoberta", "teto"))
        ][:25],
        "checagens": {
            "openai_web_search_usado": openai_n > 0,
            "google_serpapi_chamadas_registradas": google_n,
            "log_cita_fallback_openai": "busca web da openai" in texto_logs.lower()
            or "openai" in texto_logs.lower(),
            "rotulo_nao_mistura_openai_como_google": not contaminacao and rotulo_ok,
            "serpapi_validacao_especifica": "pendente_ate_haver_saldo",
        },
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "valida_busca_ia_botao.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
    sys.exit(0 if payload["ok"] else 3)


if __name__ == "__main__":
    main()
