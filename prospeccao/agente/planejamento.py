"""Planejamento adaptativo de consultas (LangGraph) — uma atividade principal por vez."""
from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from prospeccao.agente.config import VERSAO_PROMPT, atividades_agente
from prospeccao.agente.contexto import qualidade_consulta
from prospeccao.models import linhas
from prospeccao.services import escopo as esc
from carteira.services.normalizacao import normalizar_texto


class EstadoPlano(TypedDict, total=False):
    frente_nome: str
    uf: str
    cidades: list[str]
    consultas_feitas: list[str]
    coberturas: dict[str, int]
    stats: dict[str, int]
    qualidade_ultima: dict[str, Any]
    propostas: list[str]
    motivo: str
    versao_prompt: str


def _norm_q(q: str) -> str:
    return " ".join(sorted(normalizar_texto((q or "").replace('"', " ")).split()))


def _node_cobrir_atividades(estado: EstadoPlano) -> EstadoPlano:
    perfil = esc.perfil_da_frente(estado.get("frente_nome") or "")
    cidades = estado.get("cidades") or [""]
    uf = (estado.get("uf") or "SP").upper()
    feitas = {_norm_q(q) for q in estado.get("consultas_feitas") or []}
    cob = dict(estado.get("coberturas") or {})
    # prioriza cidade menos coberta
    cidade = min(cidades, key=lambda c: cob.get(c, 0)) if cidades else ""
    propostas = []
    for ativ in atividades_agente(perfil):
        q = f"{ativ} {cidade} {uf}".strip()
        if _norm_q(q) not in feitas:
            propostas.append(q)
        if len(propostas) >= 4:
            break
    return {**estado, "propostas": propostas, "motivo": "cobertura de atividades × município",
            "versao_prompt": VERSAO_PROMPT}


def _node_adaptar_qualidade(estado: EstadoPlano) -> EstadoPlano:
    """Se a última consulta foi fraca (só conhecidas/repetidas), sugere sinônimos/alternativas."""
    qlt = estado.get("qualidade_ultima") or {}
    propostas = list(estado.get("propostas") or [])
    if qlt.get("boa") and qlt.get("pertinentes", 0) >= 2:
        return {**estado, "motivo": (estado.get("motivo") or "") + "; última consulta útil"}
    # reforça alternativas ainda não usadas
    perfil = esc.perfil_da_frente(estado.get("frente_nome") or "")
    cidades = estado.get("cidades") or [""]
    uf = (estado.get("uf") or "SP").upper()
    feitas = {_norm_q(q) for q in estado.get("consultas_feitas") or []}
    feitas |= {_norm_q(q) for q in propostas}
    extras = {
        "REVENDA_OFICINA": ["mecânica diesel pesada", "injeção diesel", "bomba injetora"],
        "INDUSTRIA": ["tornearia", "ferramentaria", "manutenção de compressores"],
        "FROTA": ["transporte de cargas", "garagem de ônibus", "frota própria oficina"],
        "AGRO_MAQUINAS": ["mecanização agrícola", "implementos agrícolas", "colheitadeira manutenção"],
    }
    cidade = min(cidades, key=lambda c: (estado.get("coberturas") or {}).get(c, 0)) if cidades else ""
    for ativ in extras.get(perfil, []):
        q = f"{ativ} {cidade} {uf}".strip()
        if _norm_q(q) not in feitas:
            propostas.insert(0, q)
        if len(propostas) >= 6:
            break
    motivo = "adaptação: poucas empresas pertinentes na última consulta"
    if qlt.get("causa_vazia"):
        motivo = f"adaptação após resposta vazia ({qlt['causa_vazia']})"
    return {**estado, "propostas": propostas[:6], "motivo": motivo}


def _node_filtrar(estado: EstadoPlano) -> EstadoPlano:
    """Remove consultas equivalentes já feitas; não acrescenta exigências comerciais não pedidas."""
    feitas = {_norm_q(q) for q in estado.get("consultas_feitas") or []}
    saida, vistos = [], set()
    for q in estado.get("propostas") or []:
        # sem exigir frota própria / parque próprio
        baixo = q.lower()
        if "frota própria" in baixo or "parque próprio" in baixo:
            continue
        k = _norm_q(q)
        if not k or k in feitas or k in vistos:
            continue
        vistos.add(k)
        saida.append(q)
    return {**estado, "propostas": saida}


def construir_grafo_plano():
    g = StateGraph(EstadoPlano)
    g.add_node("cobrir", _node_cobrir_atividades)
    g.add_node("adaptar", _node_adaptar_qualidade)
    g.add_node("filtrar", _node_filtrar)
    g.add_edge(START, "cobrir")
    g.add_edge("cobrir", "adaptar")
    g.add_edge("adaptar", "filtrar")
    g.add_edge("filtrar", END)
    return g.compile()


_GRAFO = None


def grafo_plano():
    global _GRAFO
    if _GRAFO is None:
        _GRAFO = construir_grafo_plano()
    return _GRAFO


def propor_consultas(frente, pesquisa, *, consultas_feitas=None, coberturas=None,
                     stats=None, qualidade_ultima=None) -> dict[str, Any]:
    estado: EstadoPlano = {
        "frente_nome": getattr(frente, "nome", "") or str(frente),
        "uf": pesquisa.uf,
        "cidades": linhas(pesquisa.cidades),
        "consultas_feitas": list(consultas_feitas or []),
        "coberturas": dict(coberturas or {}),
        "stats": dict(stats or {}),
        "qualidade_ultima": dict(qualidade_ultima or {}),
    }
    out = grafo_plano().invoke(estado)
    return {
        "consultas": out.get("propostas") or [],
        "motivo": out.get("motivo") or "",
        "versao_prompt": out.get("versao_prompt") or VERSAO_PROMPT,
        "qualidade": qualidade_consulta(stats or {}, [], qualidade_ultima),
    }


def consultas_iniciais(frente, cfg, pesquisa, deslocamento=0) -> list[str]:
    """Fila inicial do agente: atividades do agente + plano, sem restrições extras."""
    from prospeccao.services import descoberta_google as dg
    from prospeccao.services import selecao as sl
    perfil = esc.perfil_da_frente(frente.nome)
    cidades = linhas(pesquisa.cidades) or [""]
    base = [f"{a} {c} {pesquisa.uf}".strip() for a in atividades_agente(perfil) for c in cidades]
    plano = [dg.consulta_sem_restricao(q, pesquisa)
             for q in sl.consultas_descoberta(cfg, pesquisa, limite=6, frente=frente)]
    palavras_base = {w for q in base for w in normalizar_texto(q).split()}

    def util(q):
        fora = {w for c in cidades for w in normalizar_texto(c).split()} | {pesquisa.uf.upper()}
        termo = [w for w in normalizar_texto(q).split() if w not in fora]
        if not termo:
            return False
        t0 = termo[0]
        return (len(" ".join(termo)) >= 6
                and not any(w != t0 and w.startswith(t0) for w in palavras_base)
                and not (len(termo) == 1 and t0 in palavras_base))

    plano = [q for q in plano if util(q)]
    saida, vistos = [], set()
    misturado = [x for par in zip(base, plano + [""] * len(base)) for x in par if x] + plano[len(base):]
    # deslocamento só altera o ponto de partida entre frentes, sem reordenar cidades do usuário
    if deslocamento and misturado:
        misturado = misturado[deslocamento % len(misturado):] + misturado[:deslocamento % len(misturado)]
    for q in misturado:
        k = dg.norm_consulta(q)
        if q and k not in vistos:
            vistos.add(k)
            saida.append(q)
    return saida
