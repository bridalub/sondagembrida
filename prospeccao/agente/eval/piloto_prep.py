"""Preparação do piloto real clássico × agente (sem executar se franquia=0)."""
from __future__ import annotations

import json
import os
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent / "homolog_out"
OPS_PORT = "55434"
TEST_PORT = "55435"


def _load_dotenv():
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=True)


def _as_ops():
    _load_dotenv()
    os.environ["DB_ENGINE"] = "postgresql"
    os.environ["POSTGRES_HOST"] = "127.0.0.1"
    os.environ["POSTGRES_PORT"] = OPS_PORT
    # credenciais vindas do .env (carteira)
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    os.environ["PROSPECCAO_DISPARAR_WORKER"] = "0"


def _as_test():
    _load_dotenv()
    os.environ["DB_ENGINE"] = "postgresql"
    os.environ["POSTGRES_HOST"] = "127.0.0.1"
    os.environ["POSTGRES_PORT"] = TEST_PORT
    os.environ["POSTGRES_DB"] = "prospeccao_test"
    os.environ["POSTGRES_USER"] = "prospeccao_test"
    os.environ["POSTGRES_PASSWORD"] = "test_only_not_prod"
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    os.environ["PROSPECCAO_DISPARAR_WORKER"] = "0"


def franquia():
    _as_ops()
    # força reimport limpo de settings se necessário
    import django
    if "django.db" in sys.modules:
        from django.db import connections
        connections.close_all()
    # settings may already be configured from previous call
    if not hasattr(django.conf.settings, "configured") or not django.conf.settings.configured:
        django.setup()
    else:
        try:
            django.setup()
        except RuntimeError:
            pass
    import requests
    chave = (os.getenv("SERPAPI_API_KEY") or "").strip()
    r = requests.get("https://serpapi.com/account.json", params={"api_key": chave}, timeout=10)
    d = r.json() if r.status_code == 200 else {"erro": f"HTTP {r.status_code}"}
    keep = [
        "account_status", "plan_id", "plan_name", "searches_per_month",
        "plan_searches_left", "extra_credits", "total_searches_left",
        "this_month_usage", "plan_renewal_date", "plan_next_renewal_date",
        "this_hour_searches", "account_rate_limit_per_hour", "erro",
    ]
    return {k: d.get(k) for k in keep if k in d or k == "erro"}


def frentes_e_orcamento():
    import django
    from django.conf import settings
    _as_ops()
    # reconnect with ops credentials from .env
    if settings.configured:
        from django.db import connections
        connections.close_all()
        # patch DATABASES for this process
        settings.DATABASES["default"].update({
            "NAME": os.environ["POSTGRES_DB"],
            "USER": os.environ["POSTGRES_USER"],
            "PASSWORD": os.environ["POSTGRES_PASSWORD"],
            "HOST": "127.0.0.1",
            "PORT": OPS_PORT,
        })
    else:
        django.setup()
    from django.db.models import Sum
    from prospeccao.models import FrenteComercial, Fonte, UsoIA, Pesquisa
    from prospeccao.services import orcamento as orcm

    frentes = []
    for f in FrenteComercial.objects.filter(ativa=True).order_by("nome"):
        frentes.append({
            "id": f.pk, "nome": f.nome,
            "termos": [t.strip() for t in (f.termos_operacao or "").splitlines() if t.strip()][:20],
            "sinais": [t.strip() for t in (f.sinais_operacionais or "").splitlines() if t.strip()][:12],
            "cnaes": [t.strip() for t in (f.cnaes_referencia or "").splitlines() if t.strip()][:12],
        })
    revenda = next((f for f in frentes if "oficina" in f["nome"].lower() or "revenda" in f["nome"].lower()), None)
    # cobertura textual
    blob = " ".join(
        f["nome"] + " " + " ".join(f["termos"]) + " " + " ".join(f["sinais"]) for f in frentes).lower()
    cobre_diesel = "diesel" in blob or "oficina" in blob
    cobre_sa = True  # cidade é parâmetro da pesquisa, não da frente

    gasto = UsoIA.objects.exclude(status="FALHA").aggregate(s=Sum("custo_estimado_usd"))["s"] or Decimal("0")
    teto = Decimal(os.getenv("PROSPECCAO_TETO_GLOBAL_USD") or "0")
    residual = (teto - gasto) if teto else None
    fontes = list(Fonte.objects.filter(tipo="DESCOBERTA").values("codigo", "nome", "habilitada"))

    # pesquisas existentes Santo André / diesel
    existentes = []
    for p in Pesquisa.objects.order_by("-id")[:50]:
        txt = f"{p.nome} {p.cidades} {p.uf}".lower()
        if "andr" in txt or "diesel" in txt or "oficina" in txt:
            existentes.append({"id": p.pk, "nome": p.nome, "cidades": p.cidades, "uf": p.uf,
                               "teto": str(p.teto_custo_usd or "")})

    return {
        "frentes": frentes,
        "frente_revenda_oficina": revenda,
        "atividade_oficinas_diesel_coberta": bool(revenda) and cobre_diesel,
        "cidade_parametro_pesquisa": "Santo André/SP — definida em Pesquisa.cidades, não na frente",
        "fontes_descoberta": fontes,
        "orcamento": {
            "teto_global_usd": str(teto),
            "gasto_ia_usd": str(gasto),
            "residual_usd": str(residual) if residual is not None else None,
            "preco_busca_serpapi": os.getenv("SERPAPI_PRECO_POR_BUSCA_USD") or "0",
        },
        "pesquisas_relacionadas": existentes[:10],
    }


def propor_limites(franq: dict, orc: dict):
    """Proposta de consumo do piloto 10 empresas × 2 motores, sem executar."""
    # Descoberta: ~1–2 buscas maps/local por motor para achar lote; complementar sob demanda
    # Conservador para 10 empresas: 4 descoberta + até 6 complementares por motor = 10/motor → 20 total
    buscas_por_motor = 8
    motores = 2
    total_buscas = buscas_por_motor * motores
    incluidas = int(franq.get("plan_searches_left") or 0)
    extras = int(franq.get("extra_credits") or 0)
    # política do produto: só franquia incluída (não extras)
    disponivel_incluido = incluidas
    faltam = max(0, total_buscas - disponivel_incluido)

    residual = Decimal(orc["orcamento"]["residual_usd"] or "0")
    # IA: síntese leve ~US$0.001–0.01/empresa no agente; clássico menos
    # teto proposto piloto: US$ 0.25 agente + US$ 0.10 clássico = 0.35
    teto_ia_proposto = Decimal("0.35")
    ia_a_pedir = max(Decimal("0"), teto_ia_proposto - residual) if residual is not None else teto_ia_proposto

    return {
        "objetivo": "oficinas diesel em Santo André/SP — meta 10 empresas / motor",
        "motores": ["classico", "agente"],
        "buscas_serpapi": {
            "por_motor": buscas_por_motor,
            "total_proposto": total_buscas,
            "franquia_incluida_disponivel": disponivel_incluido,
            "extra_credits_ignorados_pela_politica": extras,
            "faltam_para_executar": faltam,
            "preco_unitario_usd": orc["orcamento"]["preco_busca_serpapi"],
            "nota_cache": (
                "Respostas Cached da SerpApi não consomem franquia; "
                "cada motor usa pesquisa/execução isolada para não contaminar resultados. "
                "Cache do provedor pode coincidir se a mesma consulta for repetida."
            ),
        },
        "ia": {
            "teto_proposto_usd": str(teto_ia_proposto),
            "residual_global_usd": orc["orcamento"]["residual_usd"],
            "diferenca_a_autorizar_usd": str(ia_a_pedir),
            "reaproveita_residual": str(min(residual, teto_ia_proposto)) if residual else "0",
        },
        "bloqueio": faltam > 0 or disponivel_incluido <= 0,
        "motivo_bloqueio": (
            "Franquia SerpApi incluída esgotada (plan_searches_left=0). "
            "Piloto real não será executado até renovação ou saldo incluído > 0."
            if disponivel_incluido <= 0 else ""
        ),
    }


def main():
    fr = franquia()
    orc = frentes_e_orcamento()
    lim = propor_limites(fr, orc)
    painel = {
        "conta": "https://serpapi.com/manage-api-key",
        "plano_uso": "https://serpapi.com/plan",
        "account_api": "https://serpapi.com/account-api",
        "renovacao_observada_api": fr.get("plan_renewal_date") or fr.get("plan_next_renewal_date") or None,
        "nota_renovacao": (
            "Se plan_renewal_date vier nulo na Account API, a data aparece no painel autenticado /plan."
        ),
    }
    payload = {
        "commit": "1c7fcf4",
        "franquia_serpapi": fr,
        "painel_serpapi": painel,
        "config_comercial": {
            "atividade_solicitada": "oficinas diesel",
            "cidade": "Santo André/SP",
            "frente": orc.get("frente_revenda_oficina"),
            "coberta": orc.get("atividade_oficinas_diesel_coberta"),
            "cidade_nota": orc.get("cidade_parametro_pesquisa"),
            "fontes": orc.get("fontes_descoberta"),
            "pesquisas_relacionadas": orc.get("pesquisas_relacionadas"),
        },
        "orcamento_global": orc.get("orcamento"),
        "limites_piloto": lim,
        "infra": {
            "ops_pg": "127.0.0.1:55434/carteira (preservado)",
            "test_pg": "127.0.0.1:55435/prospeccao_test",
            "gpv2": "127.0.0.1:55432 (intocado)",
            "execucao": "bloqueada até franquia incluída > 0",
        },
        "preparacao_pendente_quando_houver_franquia": [
            "Criar 2 pesquisas isoladas (clássico / agente) Santo André + frente Revenda e oficinas",
            "meta/limite 10 empresas; mesmo estado inicial; motor flag por pesquisa",
            "cópia controlada da carteira SF no PG de teste para cruzamento",
            "executar pelo botão Buscar da UI com código congelado em 1c7fcf4",
        ],
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "piloto_prep.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    # django.setup uma vez com ops
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    _as_ops()
    import django
    django.setup()
    main()
