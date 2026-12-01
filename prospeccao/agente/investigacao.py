"""Investigação adaptativa por empresa com LangGraph.

Reaproveita fontes salvas, regras de identificação do programa e ferramentas
estruturadas. Contato encontrado não encerra identificação de CNPJ.
"""
from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from prospeccao.agente.config import VERSAO_AGENTE, VERSAO_PROMPT
from prospeccao.agente import contexto as ctx_eng
from prospeccao.agente.ferramentas import KitFerramentas
from prospeccao.agente.harness import GuardaLoop, carregar_checkpoint, liberar_investigacao, bloquear_investigacao, \
    estado_grafo_de_checkpoint, marcar_etapa, salvar_checkpoint, thread_id
from prospeccao.services import descoberta_google as dg
import os


class EstadoGrafo(TypedDict, total=False):
    empresa_id: int
    selecao_id: int
    pesquisa_id: int
    execucao_id: int
    lacunas: list[str]
    passos: list[dict]
    proxima_acao: str
    motivo: str
    consulta: str
    url: str
    cnpj: str
    efeito: str
    concluida: bool
    pendencia: str
    buscas_feitas: int
    max_buscas: int
    sem_progresso: int
    resultado: dict


ACOES_VALIDAS = {
    "ABRIR_PAGINA", "BUSCAR_GOOGLE", "CONSULTAR_CNPJ", "COMPARAR_CARTEIRA",
    "RECUPERAR_EVIDENCIAS", "ENCERRAR", "PENDENCIA",
}


def _lacunas(empresa) -> list[str]:
    from prospeccao.services import contatos as ct
    faltando = []
    diretos = list(ct.canais_utilizaveis(empresa).values_list("tipo", flat=True))
    if "TELEFONE" not in diretos:
        faltando.append("telefone direto")
    if "EMAIL" not in diretos:
        faltando.append("e-mail direto")
    if not (empresa.cnpj or "").strip():
        faltando.append("CNPJ")
    if not (empresa.situacao_cadastral or "").strip() and (empresa.cnpj or "").strip():
        faltando.append("situação cadastral")
    return faltando


def _tem_fontes_salvas(pesquisa, empresa) -> bool:
    from prospeccao.models import ConsultaWeb
    return ConsultaWeb.objects.filter(
        pesquisa=pesquisa, empresa=empresa, status="OK").exists()


def _decidir_heuristica(empresa, faltando, urls, feitas, buscas, max_buscas,
                        *, pesquisa=None, evidencias_recuperadas=False,
                        sf_comparado=False) -> dict[str, str]:
    """Próxima ação sem IA, quando orçamento/IA indisponível ou regras já bastam."""
    # Fontes salvas primeiro — reprocessamento, não descoberta Google nova
    if pesquisa is not None and not evidencias_recuperadas and _tem_fontes_salvas(pesquisa, empresa):
        return {"acao": "RECUPERAR_EVIDENCIAS", "consulta": "", "url": "", "cnpj": "",
                "motivo": "reprocessar fontes salvas antes de busca nova"}
    if "CNPJ" in faltando and buscas < max_buscas:
        cidade = (empresa.cidade or "").strip()
        q = f'"{empresa.nome}" {cidade} CNPJ'.strip()
        if dg.norm_consulta(q) not in {dg.norm_consulta(x) for x in feitas}:
            return {"acao": "BUSCAR_GOOGLE", "consulta": q, "url": "", "cnpj": "",
                    "motivo": "busca dirigida de identidade pelo programa"}
    if urls:
        return {"acao": "ABRIR_PAGINA", "consulta": "", "url": urls[0], "cnpj": "",
                "motivo": "ler página conhecida ainda não usada"}
    if "CNPJ" in faltando:
        return {"acao": "PENDENCIA", "consulta": "", "url": "", "cnpj": "",
                "motivo": "CNPJ não identificado com os recursos disponíveis"}
    if "situação cadastral" in faltando and empresa.cnpj:
        return {"acao": "CONSULTAR_CNPJ", "consulta": "", "url": "", "cnpj": empresa.cnpj,
                "motivo": "CNPJ associado sem situação cadastral registrada"}
    if empresa.cnpj and not sf_comparado:
        return {"acao": "COMPARAR_CARTEIRA", "consulta": "", "url": "", "cnpj": empresa.cnpj,
                "motivo": "cruzar identidade associada com Salesforce local"}
    return {"acao": "ENCERRAR", "consulta": "", "url": "", "cnpj": empresa.cnpj or "",
            "motivo": "lacunas de contato/identidade tratadas"}


def investigar(empresa, sel, pesquisa, busca, leitor, orc, ctx, max_buscas=2, sem_ia=False,
               permitir_consulta_complementar=True, reler_sites=False, execucao=None,
               carga=None, municipios=None, worker_id="", lock_ttl_segundos=600):
    """API compatível com dg.investigar_dirigido."""
    from prospeccao.services import contatos as ct
    from prospeccao.services.identificacao_cnpj import completar_identificacao

    execucao = execucao or getattr(ctx, "execucao", None)
    tid = thread_id(pesquisa.pk, empresa.pk)
    worker_id = worker_id or os.getenv("PROSPECCAO_WORKER_ID", "") or f"pid:{os.getpid()}"
    if not bloquear_investigacao(pesquisa.pk, empresa.pk, worker_id=worker_id,
                                 ttl_segundos=lock_ttl_segundos):
        return {"site": None, "paginas": [], "tentativas": [], "novos_canais": 0, "revisar": [],
                "leitura": {"lock": "investigação já em andamento"}, "passos": [
                    {"passo": 0, "acao": "PENDENCIA", "motivo": "bloqueio anti-concorrência"}],
                "motor": VERSAO_AGENTE}

    try:
        if execucao is not None:
            marcar_etapa(execucao, "completando", empresa.nome[:40])

        ct.qualificar_cadastrais(empresa)
        antes_total = empresa.canais.count()
        nomes_alt = [n for n in empresa.candidatos.values_list("nome", flat=True) if n and n != empresa.nome][:5]
        prev = carregar_checkpoint(pesquisa, tid) or {}
        retomado = estado_grafo_de_checkpoint(prev)
        resultado = {
            "site": None, "paginas": [], "tentativas": [], "novos_canais": 0, "revisar": [],
            "leitura": {}, "aplica_a": "", "nomes_alt": nomes_alt, "busca_paga": "não chamada",
            "passos": list(retomado.get("passos") or []), "motor": VERSAO_AGENTE,
            "retomada": bool(retomado.get("passos") or retomado.get("consultas_feitas")),
            "evidencias_recuperadas": bool(prev.get("evidencias_recuperadas")),
            "sf_comparado": bool(prev.get("sf_comparado")),
        }
        kit = KitFerramentas(
            pesquisa=pesquisa, execucao=execucao, ctx=ctx, busca=busca, site=leitor, orc=orc,
            empresa=empresa, carga=carga, municipios=municipios)
        urls = dg._urls_conhecidas(empresa)
        feitas = list(ConsultaWeb_feitas(empresa))
        for q in retomado.get("consultas_feitas") or []:
            if q not in feitas:
                feitas.append(q)
        buscas = max(len(feitas), int(retomado.get("buscas_feitas") or 0))
        if resultado["retomada"] and ctx is not None:
            ctx.log(f"{empresa.nome[:40]}: retomada do CheckpointAgente "
                    f"({len(resultado['passos'])} passo(s), {len(feitas)} consulta(s))",
                    fonte="agente_investigacao")

        # 1) caminho gratuito: sites + identificação programática (não espera a IA)
        if leitor is not None and urls:
            from carteira.models import DadoColetado
            ja_lido = DadoColetado.objects.filter(empresa=empresa, campo="complemento_site").exclude(valor="").exists()
            falta_id = not empresa.cnpj or not empresa.canais.filter(whatsapp_explicito=True).exists()
            if not (ja_lido and not (reler_sites and falta_id)):
                if not dg._ler_sites(empresa, leitor, ctx, [(u, "agente:site indicado") for u in urls[:2]], resultado):
                    leitor = None
                    kit.site = None

        if execucao is not None and not (empresa.cnpj or "").strip():
            marcar_etapa(execucao, "identificando_cnpj", empresa.nome[:40])

        buscas_id = max(0, max_buscas - buscas) if (busca is not None and orc is not None) else 0
        try:
            info_id = completar_identificacao(
                empresa, sel, ctx, busca=busca if buscas_id else None, orc=orc, max_buscas=buscas_id,
                feitas=feitas, permitir_consulta_complementar=permitir_consulta_complementar)
        except Exception as e:  # falha isolada: não derruba o lote da execução
            from prospeccao.conectores.base import ExecucaoCancelada, ExecucaoPausada, PrazoEsgotado
            if isinstance(e, (ExecucaoCancelada, ExecucaoPausada, PrazoEsgotado)):
                raise
            info_id = {"acao": "erro_isolado", "motivo": f"{type(e).__name__}: {e}"[:300], "buscas_novas": 0}
            resultado["passos"].append({"passo": 0, "acao": "PENDENCIA", "motivo": info_id["motivo"]})
            if ctx is not None:
                ctx.log(f"{empresa.nome[:40]}: falha isolada {info_id['motivo']}", "AVISO", "agente_investigacao")
            kit.registrar_pendencia(info_id["motivo"], chave=f"erro:{empresa.pk}")
            _ckpt(pesquisa, execucao, empresa, resultado, feitas=feitas, worker_id=worker_id)
            resultado["novos_canais"] = empresa.canais.count() - antes_total
            return resultado
        buscas += info_id.get("buscas_novas", 0)
        feitas.extend(info_id.get("consultas_novas") or [])
        resultado["identificacao"] = info_id
        empresa.refresh_from_db()

        if empresa.cnpj and execucao is not None:
            marcar_etapa(execucao, "situacao_cadastral" if not empresa.situacao_cadastral else "comparando_carteira",
                         empresa.nome[:40])

        conclusivas = ("cnpj_vinculado", "cnpj_outra_cidade", "conhecida_salesforce", "ja_resolvida",
                       "revisto", "ambiguo", "pendente_busca")
        contato_publicado = ct.canais_utilizaveis(empresa).exclude(origem_canal="CADASTRAL").filter(
            confianca_associacao__in=["ALTA", "MEDIA"]).exists()
        if not sem_ia and info_id.get("acao") in conclusivas and contato_publicado:
            resultado["novos_canais"] = empresa.canais.count() - antes_total
            resultado["passos"].append({
                "passo": 0, "acao": "ENCERRAR" if empresa.cnpj else "PENDENCIA",
                "motivo": "agente/programa: identificação pelas regras + contato publicado; sem IA. "
                          + (info_id.get("motivo") or "")[:220]})
            _ckpt(pesquisa, execucao, empresa, resultado, worker_id=worker_id)
            return resultado
        if sem_ia:
            resultado["novos_canais"] = empresa.canais.count() - antes_total
            resultado["passos"].append({
                "passo": 0, "acao": "ENCERRAR" if empresa.cnpj else "PENDENCIA",
                "motivo": info_id.get("motivo") or "reprocessamento sem IA"})
            _ckpt(pesquisa, execucao, empresa, resultado, worker_id=worker_id)
            return resultado

        # 2) loop LangGraph: decidir → executar → avaliar
        guarda = GuardaLoop(max_sem_progresso=3, max_passos=max(1, max_buscas) + 3)
        prev = carregar_checkpoint(pesquisa, tid) or {}
        if prev.get("consultas_feitas"):
            for q in prev["consultas_feitas"]:
                if q not in feitas:
                    feitas.append(q)

        def node_avaliar(state: EstadoGrafo) -> EstadoGrafo:
            empresa.refresh_from_db()
            falt = _lacunas(empresa)
            # contato ok remove só lacunas de contato
            if contato_publicado or ct.canais_utilizaveis(empresa).exclude(origem_canal="CADASTRAL").filter(
                    confianca_associacao__in=["ALTA", "MEDIA"]).exists():
                falt = [f for f in falt if f not in ("telefone direto", "e-mail direto")]
                resultado["contato_encerrado"] = "contato direto publicado; a identificação cadastral continua"
            return {**state, "lacunas": falt,
                    "concluida": bool(empresa.cnpj and empresa.situacao_cadastral and not falt)}

        def node_decidir(state: EstadoGrafo) -> EstadoGrafo:
            empresa.refresh_from_db()
            falt = state.get("lacunas") or _lacunas(empresa)
            if state.get("concluida") and empresa.cnpj and empresa.situacao_cadastral:
                return {**state, "proxima_acao": "ENCERRAR",
                        "motivo": "CNPJ e situação cadastral registrados"}
            # Fontes salvas primeiro (reprocessamento) — evita gastar IA/SerpApi cedo demais
            if not resultado.get("evidencias_recuperadas") and _tem_fontes_salvas(pesquisa, empresa):
                return {**state, "proxima_acao": "RECUPERAR_EVIDENCIAS", "motivo":
                        "reprocessar fontes salvas antes de síntese/busca nova",
                        "consulta": "", "url": "", "cnpj": ""}
            # tenta síntese IA (reusa prompts/esquemas do motor clássico) com contexto compacto
            dec = None
            if orc is not None and not getattr(orc, "busca_bloqueada", ""):
                pedido_ctx = ctx_eng.montar_investigacao(
                    empresa, pesquisa, falt, feitas, max(0, max_buscas - buscas),
                    recursos={"ferramentas": [f["nome"] for f in __import__(
                        "prospeccao.agente.ferramentas", fromlist=["catalogo_ferramentas"]
                    ).catalogo_ferramentas()]})
                pedido = ctx_eng.pedido_ia(pedido_ctx)
                refs = {e["id"]: e.get("trecho", "") for e in pedido_ctx.get("evidencias") or []}
                # usa SISTEMA_SINTESE clássico + validação determinística
                bruto, uso = dg._ia(
                    orc, "SINTESE", dg.SISTEMA_SINTESE, pedido, dg.ESQUEMA_SINTESE,
                    "agente_sintese", pesquisa, empresa=empresa,
                    materiais=[{"versao": VERSAO_PROMPT, "refs": list(refs)[:12]}], max_saida=1200)
                if bruto:
                    aceitas, recusadas = dg.validar_sintese(bruto, refs)
                    dg.aplicar_sintese(empresa, aceitas)
                    if uso is not None:
                        uso.resultado = {**(uso.resultado or {}), "_aceitas": aceitas[:12],
                                         "_recusadas": recusadas[:12], "_motor": VERSAO_AGENTE}
                        uso.save(update_fields=["resultado"])
                    dec = {
                        "acao": bruto.get("proxima_acao") or bruto.get("acao") or "PENDENCIA",
                        "consulta": bruto.get("consulta") or "",
                        "url": bruto.get("url") or "",
                        "cnpj": bruto.get("cnpj") or "",
                        "motivo": bruto.get("motivo") or "",
                    }
            if not dec:
                dec = _decidir_heuristica(
                    empresa, falt, [u for u in dg._urls_conhecidas(empresa) if dg._abrivel(u)],
                    feitas, buscas, max_buscas, pesquisa=pesquisa,
                    evidencias_recuperadas=bool(resultado.get("evidencias_recuperadas")),
                    sf_comparado=bool(resultado.get("sf_comparado")))
            acao = dec["acao"] if dec["acao"] in ACOES_VALIDAS else "PENDENCIA"
            # telefone/e-mail NÃO encerram CNPJ
            if acao == "ENCERRAR" and not (empresa.cnpj or "").strip():
                acao = "PENDENCIA"
                dec["motivo"] = ("agente: contato não encerra identificação. " + (dec.get("motivo") or ""))[:300]
            return {**state, "proxima_acao": acao, "motivo": dec.get("motivo") or "",
                    "consulta": dec.get("consulta") or "", "url": dec.get("url") or "",
                    "cnpj": dec.get("cnpj") or ""}

        def node_executar(state: EstadoGrafo) -> EstadoGrafo:
            nonlocal buscas, leitor
            acao = state.get("proxima_acao") or "PENDENCIA"
            efeito = ""
            progressou = False
            empresa.refresh_from_db()
            if acao == "ABRIR_PAGINA":
                u = state.get("url") or ""
                if leitor is None or not u or not dg._abrivel(u):
                    efeito = "recusada: URL/leitor inválidos"
                else:
                    antes = empresa.canais.count()
                    if not dg._ler_sites(empresa, leitor, ctx, [(u, f"agente: {state.get('motivo', '')[:60]}")],
                                         resultado):
                        leitor = None
                        kit.site = None
                    progressou = empresa.canais.count() > antes
                    from carteira.services.normalizacao import dominio_de_url
                    efeito = resultado["leitura"].get(dominio_de_url(u), "lida")[:160]
            elif acao == "BUSCAR_GOOGLE":
                q = (state.get("consulta") or "").strip()
                if not q or dg.norm_consulta(q) in {dg.norm_consulta(x) for x in feitas} or buscas >= max_buscas:
                    efeito = "recusada: vazia, repetida ou sem saldo de buscas"
                else:
                    r = kit.buscar_google(q, modalidade="organico", finalidade="COMPLEMENTAR")
                    buscas += 1
                    feitas.append(q)
                    if r.ok:
                        progressou = r.dados.get("n", 0) > 0
                        efeito = f"{r.dados.get('n', 0)} resultado(s)"
                        # pistas de contato
                        from prospeccao.services import contatos as ct2
                        ct2.registrar_pistas(empresa, r.dados.get("itens") or [], "", resultado["leitura"])
                    else:
                        efeito = r.erro[:200]
                        if r.pendencia == "429":
                            kit.registrar_pendencia(r.erro, chave=f"serpapi:{empresa.pk}", aguardar_s=120)
                            if execucao is not None:
                                marcar_etapa(execucao, "aguardando", r.erro[:60])
            elif acao == "CONSULTAR_CNPJ":
                c = state.get("cnpj") or empresa.cnpj or ""
                if execucao is not None:
                    marcar_etapa(execucao, "situacao_cadastral", c[:18])
                r = kit.consultar_situacao_cadastral(c)
                if r.ok and r.dados.get("dados") and not empresa.cnpj:
                    from prospeccao.services.identificacao_cnpj import resolver_candidato
                    dados = r.dados["dados"]
                    rc = resolver_candidato(empresa, sel, r.dados["cnpj"], dados, None, ctx, "agente")
                    efeito = ((rc or {}).get("motivo") or "avaliado")[:300]
                    progressou = bool(rc)
                elif r.ok:
                    efeito = f"situação via {r.dados.get('fonte')}: {r.dados.get('status', 'ok')}"[:200]
                    progressou = True
                else:
                    efeito = r.erro[:200]
                    if r.pendencia:
                        kit.registrar_pendencia(r.erro, chave=f"cnpj:{c}", aguardar_s=180)
            elif acao == "COMPARAR_CARTEIRA":
                if execucao is not None:
                    marcar_etapa(execucao, "comparando_carteira", empresa.nome[:40])
                from carteira.services.normalizacao import dominio_de_url
                tels = list(empresa.canais.filter(tipo="TELEFONE").values_list("valor", flat=True)[:4])
                emails = list(empresa.canais.filter(tipo="EMAIL").values_list("valor", flat=True)[:4])
                doms = [dominio_de_url(u) for u in dg._urls_conhecidas(empresa)[:3]]
                r = kit.procurar_salesforce_local(nome=empresa.nome, telefones=tels, emails=emails,
                                                  dominios=doms, cnpj=empresa.cnpj or "")
                resultado["sf_comparado"] = True
                efeito = str(r.dados)[:300]
                progressou = bool(r.dados.get("correspondencias") or r.dados.get("situacao"))
            elif acao == "RECUPERAR_EVIDENCIAS":
                from prospeccao.agente.evidencias import extrair_deterministico
                r = kit.recuperar_fontes_salvas(empresa=empresa, limite=6)
                n = int(r.dados.get("n", 0) or 0)
                propostas = []
                for row in r.dados.get("consultas") or []:
                    texto = " ".join(
                        f"{it.get('titulo') or ''} {it.get('trecho') or ''} {it.get('nome_citado') or ''}"
                        for it in (row.get("resultados") or []) if isinstance(it, dict))
                    texto += " " + str((row.get("analise") or {}).get("texto") or "")
                    props = extrair_deterministico(
                        texto, fonte=f"ConsultaWeb#{row.get('pk')}:fonte_salva")
                    if props:
                        pr = kit.propor_atualizacao(propostas=props, empresa=empresa)
                        propostas.extend(pr.dados.get("gravadas") or [])
                resultado["evidencias_recuperadas"] = True
                efeito = f"{n} fonte(s) salva(s); {len(propostas)} proposta(s)"
                progressou = n > 0 or bool(propostas)
            elif acao == "ENCERRAR":
                efeito = state.get("motivo") or "encerrada"
            else:
                acao = "PENDENCIA"
                efeito = state.get("motivo") or "pendência registrada"
                kit.registrar_pendencia(efeito, chave=f"emp:{empresa.pk}")

            passo = {
                "passo": len(resultado["passos"]) + 1, "acao": acao,
                "consulta": state.get("consulta") or "", "url": state.get("url") or "",
                "cnpj": state.get("cnpj") or "", "motivo": (state.get("motivo") or "")[:300],
                "resultado": efeito[:300], "faltando": state.get("lacunas") or [],
            }
            resultado["passos"].append(passo)
            if ctx is not None:
                ctx.log(f"{empresa.nome[:40]}: passo {passo['passo']} {acao} → {efeito[:120]}",
                        fonte="agente_investigacao")
            # Checkpoint intermediário — permite interrupção real e retomada
            _ckpt(pesquisa, execucao, empresa, resultado, feitas=feitas, extras={
                "buscas_feitas": buscas, "proxima_acao": acao, "lacunas": state.get("lacunas") or [],
                "worker_id": worker_id, "concluida": False,
                "evidencias_recuperadas": bool(resultado.get("evidencias_recuperadas")),
                "sf_comparado": bool(resultado.get("sf_comparado")),
            })
            parar_apos = int(os.getenv("HOMOLOG_PARAR_APOS_PASSO") or "0")
            if parar_apos and len([p for p in resultado["passos"] if p.get("acao") not in ("",)]) >= parar_apos:
                raise RuntimeError(f"HOMOLOG_INTERRUPT apos_passo={parar_apos}")
            stop = guarda.registrar(acao, state.get("url") or state.get("consulta") or state.get("cnpj") or "",
                                    progressou)
            out = {**state, "efeito": efeito, "buscas_feitas": buscas}
            if acao in ("ENCERRAR", "PENDENCIA") or stop:
                out["concluida"] = True
                out["pendencia"] = stop or (efeito if acao == "PENDENCIA" else "")
                if stop:
                    resultado["passos"].append({
                        "passo": passo["passo"] + 1, "acao": "PENDENCIA", "motivo": stop})
                    kit.registrar_pendencia(stop, chave=f"loop:{empresa.pk}")
            return out

        # grafo: avaliar lacunas → decidir → executar → (loop|fim)
        g = StateGraph(EstadoGrafo)
        g.add_node("avaliar", node_avaliar)
        g.add_node("decidir", node_decidir)
        g.add_node("executar", node_executar)
        g.add_edge(START, "avaliar")
        g.add_edge("avaliar", "decidir")
        g.add_edge("decidir", "executar")

        def apos_executar(state: EstadoGrafo) -> str:
            if state.get("concluida"):
                return "fim"
            acao = state.get("proxima_acao")
            if acao in ("ENCERRAR", "PENDENCIA"):
                return "fim"
            if guarda.passos >= guarda.max_passos:
                return "fim"
            return "continuar"

        g.add_conditional_edges("executar", apos_executar, {"continuar": "avaliar", "fim": END})
        app = g.compile()
        inicial: EstadoGrafo = {
            "empresa_id": empresa.pk, "selecao_id": sel.pk if sel else 0,
            "pesquisa_id": pesquisa.pk,
            "execucao_id": execucao.pk if execucao else 0,
            "buscas_feitas": buscas, "max_buscas": max_buscas,
            "passos": list(resultado["passos"]), "lacunas": _lacunas(empresa),
            "proxima_acao": retomado.get("proxima_acao") or "",
            "motivo": retomado.get("motivo") or "",
        }
        final = app.invoke(inicial)
        resultado["grafo"] = {
            "acao_final": final.get("proxima_acao"), "pendencia": final.get("pendencia") or "",
            "passos": len(resultado["passos"]),
            "retomada": resultado.get("retomada"),
        }
        resultado["novos_canais"] = empresa.canais.count() - antes_total
        resultado["busca_paga"] = f"{buscas} busca(s) no motor agente"
        _ckpt(pesquisa, execucao, empresa, resultado, feitas=feitas, extras={
            "buscas_feitas": buscas, "concluida": True,
            "proxima_acao": final.get("proxima_acao") or "", "pendencia": final.get("pendencia") or "",
            "lacunas": final.get("lacunas") or [], "worker_id": worker_id,
            "evidencias_recuperadas": bool(resultado.get("evidencias_recuperadas")),
            "sf_comparado": bool(resultado.get("sf_comparado")),
        })
        return resultado
    finally:
        liberar_investigacao(pesquisa.pk, empresa.pk, worker_id=worker_id)


def ConsultaWeb_feitas(empresa):
    from prospeccao.models import ConsultaWeb
    return ConsultaWeb.objects.filter(
        empresa=empresa, finalidade="COMPLEMENTAR", status="OK").values_list("consulta", flat=True)


def _ckpt(pesquisa, execucao, empresa, resultado, feitas=None, extras=None, worker_id=""):
    estado = {
        "passos": resultado.get("passos") or [],
        "identificacao": resultado.get("identificacao") or {},
        "consultas_feitas": list(feitas or [])[-20:],
        "motor": VERSAO_AGENTE,
        "versao_prompt": VERSAO_PROMPT,
    }
    if extras:
        estado.update(extras)
    wid = worker_id or (extras or {}).get("worker_id") or ""
    obj = salvar_checkpoint(
        pesquisa, thread=thread_id(pesquisa.pk, empresa.pk),
        estado=estado, execucao=execucao, empresa=empresa, tipo="INVESTIGACAO",
        worker_id=wid)
    if obj is None and wid:
        raise RuntimeError(f"CHECKPOINT_RECUSADO: worker {wid} perdeu a posse da investigação")
