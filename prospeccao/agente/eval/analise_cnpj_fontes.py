"""Análise READ-ONLY das consultas salvas que citam CNPJ no texto.

Não grava no cadastro operacional. Não trata n_consultas_com_cnpj como n_empresas_identificadas.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict

def _dig(v: str) -> str:
    return re.sub(r"\D", "", v or "")


def _cnpj_valido(c: str) -> bool:
    from carteira.services.cnpj import calcular_dv
    c = _dig(c)
    return len(c) == 14 and calcular_dv(c[:12]) == c[12:]


def _trecho_em_redor(texto: str, start: int, end: int, raio: int = 90) -> str:
    a = max(0, start - raio)
    b = min(len(texto), end + raio)
    return re.sub(r"\s+", " ", texto[a:b]).strip()


def _RE_CNPJ():
    from prospeccao.agente.evidencias import RE_CNPJ
    return RE_CNPJ


def _atribuicao_local(trecho: str, cnpj_bruto: str) -> dict:
    """Heurística determinística: a quem o trecho parece atribuir o CNPJ."""
    t = trecho
    # padrões comuns de diretório / multi-empresa
    if re.search(r"(empresas?\s+relacionad|outras?\s+empresas?|veja\s+tamb[eé]m|anunciante)", t, re.I):
        return {"atribuido_a": "bloco_ambíguo_multi_empresa", "confianca": "baixa"}
    # CNPJ imediatamente após razão / fantasia
    m = re.search(
        rf"([A-ZÁÉÍÓÚÂÊÔÃÕÇ0-9][A-Za-zÁÉÍÓÚÂÊÔÃÕÇáéíóúâêôãõç0-9 .,&/\-]{{3,80}})\s*"
        rf"(?:[-–—|:]\s*)?(?:CNPJ[:\s]*)?{re.escape(cnpj_bruto)}",
        t, re.I)
    if m:
        return {"atribuido_a": m.group(1).strip(" .-|"), "confianca": "media"}
    m2 = re.search(
        rf"{re.escape(cnpj_bruto)}\s*(?:[-–—|:]\s*)?"
        rf"([A-ZÁÉÍÓÚÂÊÔÃÕÇ0-9][A-Za-zÁÉÍÓÚÂÊÔÃÕÇáéíóúâêôãõç0-9 .,&/\-]{{3,80}})",
        t, re.I)
    if m2:
        return {"atribuido_a": m2.group(1).strip(" .-|"), "confianca": "media"}
    # título da página / item
    return {"atribuido_a": "não_claro_no_trecho", "confianca": "baixa"}


def _cruzar_sf(cnpj: str) -> dict:
    from carteira.models import Empresa
    dig = _dig(cnpj)
    if not dig:
        return {"situacao": "", "detalhe": ""}
    try:
        from carteira.models import empresa_por_cnpj
        e = empresa_por_cnpj(dig, Empresa.objects.filter(salesforce_id__isnull=False))
        if e is None:
            e = Empresa.objects.filter(cnpj=dig, salesforce_id__isnull=False).first()
        if e is None:
            return {"situacao": "NOVA", "detalhe": "CNPJ ausente da carteira Salesforce local"}
        from prospeccao.services import cruzamento as cz
        sit, detalhe, alertas = cz.situacao_empresa(e)
        return {
            "situacao": str(sit),
            "detalhe": (detalhe or "")[:160],
            "alertas": list(alertas or [])[:3],
            "empresa_id": e.pk,
            "nome": (e.nome or "")[:80],
        }
    except Exception as e:
        return {"situacao": "erro", "detalhe": f"{type(e).__name__}: {e}"[:160]}


def _situacao_cadastral(cnpj: str) -> dict:
    dig = _dig(cnpj)
    from prospeccao.conectores.receita import consultar_local
    dados, _ = consultar_local(dig)
    if dados:
        # DadosCNPJ (dataclass) — não é dict
        situacao = getattr(dados, "situacao_cadastral", "") or getattr(dados, "situacao", "") or ""
        return {
            "fonte": "receita_local",
            "situacao": situacao,
            "razao": (getattr(dados, "razao_social", "") or "")[:80],
            "municipio": (getattr(dados, "municipio", "") or "")[:40],
            "referencia": "EstabelecimentoReceita local",
        }
    return {
        "fonte": "ausente_local",
        "situacao": "",
        "razao": "",
        "municipio": "",
        "referencia": "não consultamos BrasilAPI nesta análise offline (sem gasto)",
    }


def _avaliar_associacao(candidato_nome: str, cnpj: str, cad: dict, municipio_pesquisa: str) -> dict:
    """Aceita/rejeita com regras conservadoras (não só coocorrência na resposta)."""
    from carteira.services.normalizacao import normalizar_texto
    dig = _dig(cnpj)
    if not _cnpj_valido(dig):
        return {"decisao": "rejeitada", "motivo": "CNPJ com dígito verificador inválido"}
    if not cad.get("razao") and not cad.get("situacao"):
        return {
            "decisao": "pendente",
            "motivo": "CNPJ formatado válido, mas sem ficha cadastral local para confrontar associação",
        }
    nome_n = normalizar_texto(candidato_nome)
    razao_n = normalizar_texto(cad.get("razao") or "")
    mun_n = normalizar_texto(cad.get("municipio") or "")
    mun_p = normalizar_texto(municipio_pesquisa or "")
    tokens = [w for w in nome_n.split() if len(w) > 2][:4]
    overlap = sum(1 for w in tokens if w and w in razao_n)
    if overlap >= 2 or (overlap >= 1 and tokens and tokens[0] in razao_n and len(tokens[0]) >= 5):
        if mun_p and mun_n and mun_p != mun_n:
            return {
                "decisao": "investigar",
                "motivo": f"nome compatível com razão, mas município cadastral {cad.get('municipio')} ≠ {municipio_pesquisa}",
            }
        return {"decisao": "aceita_provisoria", "motivo": "nome compatível com razão social local + CNPJ válido"}
    if cad.get("atribuido_a_confianca") == "baixa":
        return {"decisao": "rejeitada", "motivo": "trecho não atribui o CNPJ de forma clara à candidata"}
    return {
        "decisao": "rejeitada",
        "motivo": "CNPJ na mesma resposta/página sem evidência de associação ao nome da candidata",
    }


def analisar_pesquisa(pesquisa_id: int, limite: int = 40) -> dict:
    from carteira.services.normalizacao import normalizar_texto
    from prospeccao.models import ConsultaWeb, Pesquisa, linhas

    RE_CNPJ = _RE_CNPJ()
    p = Pesquisa.objects.get(pk=pesquisa_id)
    cidades = linhas(p.cidades)
    municipio = cidades[0] if cidades else ""
    cws = list(ConsultaWeb.objects.filter(pesquisa=p, status="OK").order_by("pk")[:limite])

    linhas_out = []
    por_empresa = defaultdict(list)
    consultas_com_cnpj = 0

    for cw in cws:
        itens = [r for r in (cw.resultados or []) if isinstance(r, dict) and not any(
            str(k).startswith("_") for k in r)]
        texto_consulta = " ".join(
            f"{r.get('nome_citado') or ''} {r.get('titulo') or ''} {r.get('trecho') or ''} "
            f"{r.get('endereco_citado') or ''}"
            for r in itens)
        matches = list(RE_CNPJ.finditer(texto_consulta))
        if not matches:
            # também varre itens individualmente (já coberto pelo join) — conta só se houver
            continue
        consultas_com_cnpj += 1
        for item in itens:
            nome = (item.get("nome_citado") or item.get("titulo") or "").strip()
            if not nome:
                continue
            bloco = " ".join(str(item.get(k) or "") for k in (
                "nome_citado", "titulo", "trecho", "endereco_citado", "cnpj_citado"))
            for m in RE_CNPJ.finditer(bloco):
                bruto = m.group(0)
                dig = _dig(bruto)
                trecho = _trecho_em_redor(bloco, m.start(), m.end())
                atrib = _atribuicao_local(trecho, bruto)
                cad = _situacao_cadastral(dig)
                cad["atribuido_a_confianca"] = atrib["confianca"]
                assoc = _avaliar_associacao(nome, dig, {**cad, **atrib}, municipio)
                # se o item já trouxe cnpj_citado explícito, reforça
                if _dig(item.get("cnpj_citado") or "") == dig and assoc["decisao"] == "rejeitada":
                    if atrib["confianca"] != "baixa":
                        assoc = {
                            "decisao": "candidato_explicito",
                            "motivo": "campo cnpj_citado no item da fonte; ainda exige regra de vínculo",
                        }
                sf = _cruzar_sf(dig) if _cnpj_valido(dig) else {"situacao": "", "detalhe": "CNPJ inválido"}
                row = {
                    "consulta_web_id": cw.pk,
                    "consulta": cw.consulta,
                    "empresa_candidata": nome[:120],
                    "fonte": f"ConsultaWeb#{cw.pk}/{item.get('modalidade') or item.get('tipo') or cw.provedor}",
                    "url": (item.get("url") or "")[:200],
                    "trecho_cnpj": trecho[:220],
                    "cnpj_encontrado": dig,
                    "cnpj_bruto": bruto,
                    "cnpj_valido": _cnpj_valido(dig),
                    "atribuicao_trecho": atrib["atribuido_a"],
                    "atribuicao_confianca": atrib["confianca"],
                    "associacao": assoc["decisao"],
                    "motivo_associacao": assoc["motivo"],
                    "situacao_cadastral": cad.get("situacao") or "",
                    "situacao_referencia": cad.get("referencia") or "",
                    "razao_cadastral": cad.get("razao") or "",
                    "municipio_cadastral": cad.get("municipio") or "",
                    "salesforce": sf.get("situacao") or "",
                    "salesforce_detalhe": sf.get("detalhe") or "",
                }
                linhas_out.append(row)
                por_empresa[normalizar_texto(nome)].append(row)

    # consolida por empresa candidata (não por consulta)
    empresas = []
    for chave, rows in por_empresa.items():
        decisoes = {r["associacao"] for r in rows}
        cnpjs = sorted({r["cnpj_encontrado"] for r in rows if r["cnpj_valido"]})
        empresas.append({
            "empresa_candidata": rows[0]["empresa_candidata"],
            "n_mencoes": len(rows),
            "cnpjs_distintos": cnpjs,
            "decisoes": sorted(decisoes),
            "melhor": next(
                (r for r in rows if r["associacao"] in (
                    "aceita_provisoria", "candidato_explicito", "investigar")),
                rows[0]),
        })

    return {
        "pesquisa_id": p.pk,
        "pesquisa_nome": p.nome,
        "consultas_avaliadas": len(cws),
        "consultas_com_cnpj_no_texto": consultas_com_cnpj,
        "mencoes_cnpj_empresa": len(linhas_out),
        "empresas_candidatas_distintas": len(empresas),
        "resumo_decisoes": {
            k: sum(1 for r in linhas_out if r["associacao"] == k)
            for k in sorted({r["associacao"] for r in linhas_out})
        },
        "empresas": empresas,
        "linhas": linhas_out,
        "nota": (
            "consultas_com_cnpj_no_texto ≠ empresas identificadas. "
            "Associação exige evidência de vínculo; coocorrência na resposta não basta."
        ),
    }


def main(argv=None):
    import argparse
    import os

    import django
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()
    parser = argparse.ArgumentParser()
    parser.add_argument("--pesquisa", type=int, required=True)
    parser.add_argument("--limite", type=int, default=40)
    parser.add_argument("--saida", default="")
    args = parser.parse_args(argv)
    out = analisar_pesquisa(args.pesquisa, args.limite)
    texto = json.dumps(out, ensure_ascii=False, indent=2)
    if args.saida:
        with open(args.saida, "w", encoding="utf-8") as f:
            f.write(texto)
        print(f"escrito {args.saida} empresas={out['empresas_candidatas_distintas']} "
              f"consultas_cnpj={out['consultas_com_cnpj_no_texto']} mencoes={out['mencoes_cnpj_empresa']}")
    else:
        print(texto[:12000])


if __name__ == "__main__":
    main()
