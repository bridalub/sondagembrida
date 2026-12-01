"""Motor de pesquisa e identificação (agente) — entrada do botão Buscar.

Preserva Django, PostgreSQL, Salesforce, histórico e contatos. A gravação
comercial continua nos serviços de domínio (processar_item, filas, etc.).
"""
from __future__ import annotations

from prospeccao.agente import config, planejamento
from prospeccao.agente.contexto import qualidade_consulta
from prospeccao.agente.harness import marcar_etapa, salvar_checkpoint, thread_id
from prospeccao.agente import investigacao as inv
from prospeccao.services import descoberta_google as dg


def descobrir(execucao, ctx, est, frentes, plano, carga, municipios, sits, busca, site, orc, on_lote, cota):
    """Mesma assinatura de dg.descobrir, com planejamento e investigação do agente."""
    config.gravar_motor(execucao, config.MOTOR_AGENTE)
    marcar_etapa(execucao, "planejando")
    ctx.log(f"Motor de pesquisa: agente LangGraph ({config.VERSAO_AGENTE})", fonte="agente")

    # Substitui a geração inicial de consultas e a investigação dirigida nesta execução.
    original_consultas = dg.consultas_frente
    original_investigar = dg.investigar_dirigido

    def consultas_frente_agente(frente, cfg, pesquisa, deslocamento=0):
        return planejamento.consultas_iniciais(frente, cfg, pesquisa, deslocamento=deslocamento)

    def investigar_agente(empresa, sel, pesquisa, busca_, leitor, orc_, ctx_, max_buscas=2, sem_ia=False,
                          permitir_consulta_complementar=True, reler_sites=False):
        return inv.investigar(
            empresa, sel, pesquisa, busca_, leitor, orc_, ctx_,
            max_buscas=max_buscas, sem_ia=sem_ia,
            permitir_consulta_complementar=permitir_consulta_complementar,
            reler_sites=reler_sites, execucao=execucao, carga=carga, municipios=municipios)

    # Planejamento + investigação do agente; laço/franquia/retomada permanecem no motor clássico.
    dg.consultas_frente = consultas_frente_agente
    dg.investigar_dirigido = investigar_agente

    try:
        marcar_etapa(execucao, "encontrando")
        stats = dg.descobrir(
            execucao, ctx, est, frentes, plano, carga, municipios, sits, busca, site, orc, on_lote, cota)
        _registrar_plano_adaptativo(execucao, ctx, est, frentes, plano, stats)
        salvar_checkpoint(
            execucao.pesquisa,
            thread=thread_id(execucao.pesquisa_id, kind="desc"),
            estado={"stats": stats, "motivo_fim": getattr(est, "motivo_fim", ""),
                    "motor": config.VERSAO_AGENTE},
            execucao=execucao, tipo="DESCOBERTA")
        return stats
    finally:
        dg.consultas_frente = original_consultas
        dg.investigar_dirigido = original_investigar


def _registrar_plano_adaptativo(execucao, ctx, est, frentes, plano, stats):
    from prospeccao.models import ConsultaWeb
    pesquisa = execucao.pesquisa
    feitas = list(ConsultaWeb.objects.filter(
        pesquisa=pesquisa, finalidade="DESCOBERTA").values_list("consulta", flat=True)[:80])
    cob = ((execucao.progresso or {}).get("cidades") or {}).get("pesquisadas") or {}
    qlt = qualidade_consulta(getattr(est, "stats_google", None) or stats or {}, [], {})
    sugeridas = {}
    for f in frentes:
        prop = planejamento.propor_consultas(
            f, pesquisa, consultas_feitas=feitas, coberturas=cob,
            stats=stats or {}, qualidade_ultima=qlt)
        if prop["consultas"]:
            sugeridas[str(f.pk)] = {
                "frente": f.nome, "consultas": prop["consultas"][:4], "motivo": prop["motivo"]}
            ctx.log(f"[{f.nome}] agente sugere próximas: {', '.join(prop['consultas'][:3])}",
                    fonte="agente")
    prog = dict(execucao.progresso or {})
    prog["agente_plano"] = sugeridas
    prog["agente_qualidade"] = qlt
    type(execucao).objects.filter(pk=execucao.pk).update(progresso=prog)
    execucao.progresso = prog


def complementar_identidade(execucao, ctx, est, busca, site, orc, pesquisa, limite=None,
                            buscas_por_empresa=None):
    """Complementação usando a investigação LangGraph."""
    original = dg.investigar_dirigido

    def _inv(*a, **k):
        k.setdefault("execucao", execucao)
        return inv.investigar(*a, **k)

    # adaptar assinatura: investigar_dirigido não recebe execucao
    def wrapper(empresa, sel, pesquisa_, busca_, leitor, orc_, ctx_, max_buscas=2, sem_ia=False,
                permitir_consulta_complementar=True, reler_sites=False):
        return inv.investigar(
            empresa, sel, pesquisa_, busca_, leitor, orc_, ctx_,
            max_buscas=max_buscas, sem_ia=sem_ia,
            permitir_consulta_complementar=permitir_consulta_complementar,
            reler_sites=reler_sites, execucao=execucao)

    dg.investigar_dirigido = wrapper
    try:
        marcar_etapa(execucao, "completando")
        return dg.complementar_identidade(
            execucao, ctx, est, busca, site, orc, pesquisa, limite=limite,
            buscas_por_empresa=buscas_por_empresa)
    finally:
        dg.investigar_dirigido = original
