"""Utilitário de avaliação offline (fontes salvas) — não grava no cadastro operacional.

Uso (sqlite/isolado):
  python -m prospeccao.agente.eval.baseline --pesquisa ID
"""
from __future__ import annotations

import argparse
import json


def avaliar_consulta_web(cw) -> dict:
    from prospeccao.agente.contexto import qualidade_consulta
    from prospeccao.agente.evidencias import extrair_deterministico

    itens = [r for r in (cw.resultados or []) if isinstance(r, dict) and not str(r.keys())[0].startswith("_")]
    texto = " ".join(
        f"{r.get('titulo', '')} {r.get('trecho', '')} {r.get('nome_citado', '')}" for r in itens)[:8000]
    props = extrair_deterministico(texto, fonte=f"consulta:{cw.pk}")
    lote = (cw.analise or {}).get("lote") or {}
    qlt = qualidade_consulta(lote, itens, cw.analise or {})
    return {
        "consulta_web_id": cw.pk,
        "consulta": cw.consulta,
        "provedor": cw.provedor,
        "n_itens": len(itens),
        "propostas": len(props),
        "campos": sorted({p["campo"] for p in props}),
        "qualidade": qlt,
        "ai_overview": bool((cw.analise or {}).get("ai_overview")),
    }


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--pesquisa", type=int, required=True)
    parser.add_argument("--limite", type=int, default=30)
    args = parser.parse_args(argv)

    import django
    import os
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()
    from prospeccao.models import ConsultaWeb, Pesquisa

    p = Pesquisa.objects.get(pk=args.pesquisa)
    rows = []
    for cw in ConsultaWeb.objects.filter(pesquisa=p, status="OK").order_by("pk")[:args.limite]:
        rows.append(avaliar_consulta_web(cw))
    print(json.dumps({"pesquisa": p.pk, "n": len(rows), "avaliacoes": rows}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
