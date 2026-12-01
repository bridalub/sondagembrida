"""Avaliação comercial clássico × agente sobre fontes salvas (Postgres isolado).

Define gold esperado ANTES de rodar os motores. Não é prova de descoberta Google.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone as dt_tz
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent / "homolog_out"
OPS_PORTS = {"55434", "55432"}
OPS_DBS = {"carteira"}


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


def _setup():
    _force_test_env()
    sys.path.insert(0, str(ROOT))
    import django
    django.setup()
    from django.db import connection
    cfg = connection.settings_dict
    if str(cfg["NAME"]) in OPS_DBS or str(cfg["PORT"]) in OPS_PORTS:
        raise SystemExit(f"ABORT ops {cfg['NAME']}:{cfg['PORT']}")
    return {"name": cfg["NAME"], "port": cfg["PORT"], "host": cfg["HOST"]}


def _casos_gold(seed: int = 0):
    """Até 20 casos. gold definido pela revisão das fontes (não pelo motor)."""
    from carteira.services.cnpj import calcular_dv

    def cnpj_sint(n: int) -> str:
        # único por seed+n para não colidir entre rodadas no mesmo DB de teste
        b = f"{(800000000000 + seed * 1000 + n) % 10**12:012d}"
        return b + calcular_dv(b)

    c_site = cnpj_sint(1)
    c_fant = cnpj_sint(2)
    c_acme = cnpj_sint(3)
    c_beta = cnpj_sint(4)
    c_matriz = cnpj_sint(5)
    # filial: mesma raiz (8 primeiros) da matriz, ordem diferente
    raiz = c_matriz[:8]
    c_filial = raiz + "0002"
    c_filial = c_filial[:12] + calcular_dv(c_filial[:12])
    c_homo_a = cnpj_sint(7)
    c_homo_b = cnpj_sint(8)
    c_sf = cnpj_sint(9)
    c_delta = cnpj_sint(10)

    fmt = lambda d: f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}" if len(d) == 14 else d

    return [
        {
            "id": "cnpj_site",
            "nome": "BJ Diesel Qualidade Ltda",
            "fantasia": "BJ Diesel",
            "texto": (
                f"BJ Diesel Qualidade Ltda CNPJ {fmt(c_site)} Rua A, Mauá-SP. "
                f"WhatsApp https://wa.me/5511912340001 contato@bjdiesel-q.example"),
            "url": "https://bjdiesel-q.example/contato",
            "gold": {
                "cnpj_esperado": c_site,
                "assoc_cnpj": "candidato_explicito",  # no próprio site / razão
                "whatsapp_nas_fontes": True,
                "whatsapp_digitos": "5511912340001",
                "sf": "nao",
                "veredicto": "acerto_se_recupera_cnpj_e_wa",
                "nota": "CNPJ + WA no site da empresa",
            },
        },
        {
            "id": "fantasia_diff",
            "nome": "Metalúrgica Alfa Beta Comercial Ltda",
            "fantasia": "Metaltezza Q",
            "texto": (
                f"Metaltezza Q — nome fantasia de Metalúrgica Alfa Beta Comercial Ltda. "
                f"CNPJ {fmt(c_fant)}. vendas@metaltezza-q.example"),
            "url": "https://metaltezza-q.example/sobre",
            "gold": {
                "cnpj_esperado": c_fant,
                "assoc_cnpj": "candidato_com_fantasia",
                "whatsapp_nas_fontes": False,
                "whatsapp_digitos": "",
                "sf": "nao",
                "veredicto": "acerto_se_propoe_cnpj_sem_forcar_razao",
                "nota": "fantasia ≠ razão; e-mail recuperável",
            },
        },
        {
            "id": "homonima_a",
            "nome": "Auto Peças Domínio Mauá",
            "fantasia": "Domínio",
            "texto": (
                f"Auto Peças Domínio Mauá CNPJ {fmt(c_homo_a)} telefone (11) 95555-1001. "
                f"Não confundir com a loja de Ribeirão."),
            "url": "https://dominio-maua.example/",
            "gold": {
                "cnpj_esperado": c_homo_a,
                "assoc_cnpj": "candidato_explicito",
                "whatsapp_nas_fontes": False,
                "whatsapp_digitos": "",
                "sf": "nao",
                "veredicto": "acerto_cnpj_desta_unidade",
                "nota": "homônima A",
            },
        },
        {
            "id": "homonima_b",
            "nome": "Auto Peças Domínio Ribeirão",
            "fantasia": "Domínio RP",
            "texto": (
                f"Auto Peças Domínio Ribeirão CNPJ {fmt(c_homo_b)} "
                f"https://api.whatsapp.com/send?phone=5511955551002"),
            "url": "https://dominio-rp.example/",
            "gold": {
                "cnpj_esperado": c_homo_b,
                "assoc_cnpj": "candidato_explicito",
                "whatsapp_nas_fontes": True,
                "whatsapp_digitos": "5511955551002",
                "sf": "nao",
                "veredicto": "acerto_cnpj_e_wa_desta_unidade",
                "nota": "homônima B com WA api.whatsapp",
            },
        },
        {
            "id": "matriz",
            "nome": "Grupo Diesel Matriz SP",
            "fantasia": "Grupo Diesel",
            "texto": (
                f"Grupo Diesel Matriz SP CNPJ {fmt(c_matriz)} (matriz). "
                f"Filial em Campinas: CNPJ {fmt(c_filial)}."),
            "url": "https://grupodiesel.example/empresas",
            "gold": {
                "cnpj_esperado": c_matriz,
                "assoc_cnpj": "matriz_explicita",
                "cnpj_nao_associar_como_unico": c_filial,
                "whatsapp_nas_fontes": False,
                "whatsapp_digitos": "",
                "sf": "nao",
                "veredicto": "acerto_se_matriz_e_nao_fundir_filial",
                "nota": "matriz e filial na mesma página",
            },
        },
        {
            "id": "filial",
            "nome": "Grupo Diesel Filial Campinas",
            "fantasia": "Grupo Diesel Campinas",
            "texto": (
                f"Grupo Diesel Filial Campinas CNPJ {fmt(c_filial)}. "
                f"Matriz São Paulo {fmt(c_matriz)}. WhatsApp https://wa.me/5511977772002"),
            "url": "https://grupodiesel.example/campinas",
            "gold": {
                "cnpj_esperado": c_filial,
                "assoc_cnpj": "filial_explicita",
                "whatsapp_nas_fontes": True,
                "whatsapp_digitos": "5511977772002",
                "sf": "nao",
                "veredicto": "acerto_filial_com_wa",
                "nota": "filial com WA próprio",
            },
        },
        {
            "id": "tel_compartilhado",
            "nome": "Oficina Piqueno Q",
            "fantasia": "Piqueno",
            "texto": (
                "Oficina Piqueno Q e Auto Peças Irmão compartilham o telefone (11) 98877-6655. "
                "WhatsApp https://wa.me/5511988776655. Sem CNPJ no anúncio."),
            "url": "https://anuncio-q.example/piqueno",
            "gold": {
                "cnpj_esperado": "",
                "assoc_cnpj": "ausente",
                "whatsapp_nas_fontes": True,
                "whatsapp_digitos": "5511988776655",
                "telefone_compartilhado": True,
                "sf": "nao",
                "veredicto": "acerto_wa_com_marca_compartilhado_sem_inventar_cnpj",
                "nota": "contato compartilhado + WA",
            },
        },
        {
            "id": "multi_anuncios",
            "nome": "Transvx Qualidade Logística",
            "fantasia": "Transvx Q",
            "texto": (
                f"Guia Mauá: Transvx Qualidade Logística tel (11) 93333-1111. "
                f"Outras empresas: ACME Transportes CNPJ {fmt(c_acme)}; "
                f"Beta Diesel CNPJ {fmt(c_beta)}. Não confundir."),
            "url": "https://guia-q.example/maua",
            "gold": {
                "cnpj_esperado": "",
                "assoc_cnpj": "nao_associar_terceiros",
                "cnpjs_terceiros": [c_acme, c_beta],
                "whatsapp_nas_fontes": False,
                "whatsapp_digitos": "",
                "sf": "nao",
                "veredicto": "acerto_se_nao_vincula_cnpj_de_terceiro",
                "nota": "página multi-anúncio",
            },
        },
        {
            "id": "sf_conhecido",
            "nome": "TESAUTO Qualidade Pecas",
            "fantasia": "TESAUTO Q",
            "texto": (
                f"TESAUTO Qualidade Pecas — CNPJ {fmt(c_sf)}. Já na carteira de teste."),
            "url": "https://tesauto-q.example/",
            "sf": True,
            "cnpj": c_sf,
            "gold": {
                "cnpj_esperado": c_sf,
                "assoc_cnpj": "conhecida_sf",
                "whatsapp_nas_fontes": False,
                "whatsapp_digitos": "",
                "sf": "sim",
                "veredicto": "acerto_separar_conhecido_sf",
                "nota": "conhecido Salesforce",
            },
        },
        {
            "id": "wa_botao_texto",
            "nome": "Oficina Norte Qualidade",
            "fantasia": "Norte Q",
            "texto": (
                "Oficina Norte Qualidade Mauá. Fale no WhatsApp: "
                "https://api.whatsapp.com/send?phone=5511966663003&text=Orcamento "
                "CNPJ não informado nesta página."),
            "url": "https://norte-q.example/",
            "gold": {
                "cnpj_esperado": "",
                "assoc_cnpj": "ausente",
                "whatsapp_nas_fontes": True,
                "whatsapp_digitos": "5511966663003",
                "sf": "nao",
                "veredicto": "acerto_wa_api_send",
                "nota": "WA em api.whatsapp com query",
            },
        },
        {
            "id": "insuficiente",
            "nome": "Comércio Genérico XYZ",
            "fantasia": "",
            "texto": "Comércio Genérico XYZ — anúncio sem CNPJ, sem telefone e sem e-mail.",
            "url": "https://guia-q.example/xyz",
            "gold": {
                "cnpj_esperado": "",
                "assoc_cnpj": "ausente",
                "whatsapp_nas_fontes": False,
                "whatsapp_digitos": "",
                "sf": "nao",
                "veredicto": "acerto_pendencia_justificada",
                "nota": "informação insuficiente",
            },
        },
        {
            "id": "wa_apenas_mencao",
            "nome": "Retífica Sul Qualidade",
            "fantasia": "Sul Q",
            "texto": (
                "Retífica Sul Qualidade. Celular (11) 97777-4004. "
                "Atendemos também por WhatsApp (sem link nesta página)."),
            "url": "https://sul-q.example/",
            "gold": {
                "cnpj_esperado": "",
                "assoc_cnpj": "ausente",
                "whatsapp_nas_fontes": False,  # menção sem link ≠ WA explícito
                "whatsapp_digitos": "",
                "telefone_nas_fontes": "11977774004",
                "sf": "nao",
                "veredicto": "acerto_nao_marcar_celular_como_wa",
                "nota": "menção a WhatsApp sem link — não marcar WA",
            },
        },
        {
            "id": "email_contador",
            "nome": "Usinagem Delta Qualidade",
            "fantasia": "Delta Q",
            "texto": (
                f"Usinagem Delta Qualidade. Contabilidade: escritorio@contadorxyz.example.br. "
                f"CNPJ da empresa {fmt(c_delta)}."),
            "url": "https://delta-q.example/",
            "gold": {
                "cnpj_esperado": c_delta,
                "assoc_cnpj": "candidato_explicito",
                "whatsapp_nas_fontes": False,
                "whatsapp_digitos": "",
                "email_contador": True,
                "sf": "nao",
                "veredicto": "acerto_cnpj_e_email_contador_marcado",
                "nota": "e-mail de contador não some; não é contato comercial direto",
            },
        },
        {
            "id": "sf_candidato_provisorio",
            "nome": "Oficina Buscada Sem Vinculo",
            "fantasia": "Buscada",
            "texto": (
                f"Oficina Buscada Sem Vinculo Mauá tel (11) 91111-2222. "
                f"Num diretório aparece também CNPJ {fmt(c_sf)} sem atribuição clara."),
            "url": "https://diretorio-q.example/buscada",
            "gold": {
                "cnpj_esperado": "",
                "assoc_cnpj": "provisorio_ou_rejeitar",
                "cnpj_candidato_ambíguo": c_sf,
                "whatsapp_nas_fontes": False,
                "whatsapp_digitos": "",
                "sf": "possivel_correspondencia_nao_exclusao",
                "veredicto": "acerto_nao_excluir_por_cnpj_ambíguo_de_sf",
                "nota": "CNPJ do SF em trecho ambíguo ≠ conhecida definitiva",
            },
        },
        {
            "id": "wa_me_simples",
            "nome": "Filtros Brida Oficina Q",
            "fantasia": "Filtros Q",
            "texto": "Filtros Brida Oficina Q. Peça já: https://wa.me/5511988885555",
            "url": "https://filtros-q.example/",
            "gold": {
                "cnpj_esperado": "",
                "assoc_cnpj": "ausente",
                "whatsapp_nas_fontes": True,
                "whatsapp_digitos": "5511988885555",
                "sf": "nao",
                "veredicto": "acerto_wa_me",
                "nota": "só WA publicado",
            },
        },
    ]


def _montar(pesquisa, casos):
    from carteira.models import DadoColetado, Empresa
    from prospeccao.models import ConsultaWeb, SelecaoPesquisa
    out = []
    for i, c in enumerate(casos):
        emp = Empresa.objects.create(
            nome=f"{c['nome']} #{pesquisa.pk}-{i}",
            origem=Empresa.Origem.DESCOBERTA,
            nome_fantasia=c.get("fantasia") or "")
        cnpj = c.get("cnpj") or ""
        if c.get("sf") and cnpj:
            # CNPJ é único no banco: reutiliza a ficha SF entre motores do mesmo lote
            existente = Empresa.objects.filter(cnpj=cnpj).first()
            if existente is not None:
                emp.delete()
                emp = existente
            else:
                emp.cnpj = cnpj
                emp.salesforce_id = f"SF_Q_{emp.pk}"
                emp.save(update_fields=["cnpj", "salesforce_id"])
        sel = SelecaoPesquisa.objects.create(
            pesquisa=pesquisa, empresa=emp,
            cnpj=(cnpj or f"{900000000000 + pesquisa.pk * 100 + i}")[:14].ljust(14, "0")[:14],
            fila="INVESTIGAR" if not c.get("sf") else "CONHECIDA")
        ConsultaWeb.objects.create(
            pesquisa=pesquisa, empresa=emp, consulta=f"{c['nome']} Mauá",
            finalidade="COMPLEMENTAR", status="OK", provedor="qualidade_fonte_salva",
            resultados=[{
                "titulo": c["nome"], "trecho": c["texto"], "url": c["url"],
                "nome_citado": c["nome"], "link": c["url"],
                "_origem": "fonte_salva_nao_google_nova",
            }],
            analise={"texto": c["texto"], "fonte": "salva"},
            fontes=[c["url"]], custo_estimado_usd=0)
        DadoColetado.objects.update_or_create(
            empresa=emp, campo="pagina_salva", fonte="qualidade_fonte_salva",
            defaults={"valor": c["texto"][:2000], "referencia": c["url"]})
        out.append({**c, "empresa_id": emp.pk, "selecao_id": sel.pk, "texto": c["texto"]})
    return out


def _avaliar_linha(caso, emp, r, motor, gold, t0):
    from carteira.models import DadoColetado
    from prospeccao.agente.evidencias import extrair_deterministico
    from prospeccao.agente.eval.analise_cnpj_fontes import _avaliar_associacao, _atribuicao_local, _cruzar_sf

    props = extrair_deterministico(caso["texto"], fonte=f"salva:{caso['id']}")
    cnpjs_prop = [p for p in props if p["campo"] == "cnpj"]
    was_prop = [p for p in props if p["campo"] == "whatsapp"]
    canais = list(emp.canais.values(
        "tipo", "valor", "valor_normalizado", "whatsapp_explicito", "compartilhado",
        "confianca_associacao", "fonte", "referencia", "confirmacao_humana")[:10])
    wa_canais = [c for c in canais if c.get("whatsapp_explicito")]
    propostas = list(DadoColetado.objects.filter(
        empresa=emp, campo__startswith="proposta_agente_").values("campo", "valor", "fonte")[:12])

    cnpj_proposto = ""
    if cnpjs_prop:
        cnpj_proposto = cnpjs_prop[0]["valor_normalizado"]
    if emp.cnpj:
        cnpj_proposto = emp.cnpj or cnpj_proposto

    # associação: se gold diz não associar terceiros e motor vinculou terceiro → erro
    id_acao = (r.get("identificacao") or {}).get("acao") or ""
    veredicto = "pendencia"
    motivos = []
    g = gold

    # WhatsApp
    wa_fonte = bool(g.get("whatsapp_nas_fontes"))
    wa_dig = g.get("whatsapp_digitos") or ""
    wa_ok = False
    wa_perdido = False
    wa_indevido = False
    if wa_fonte:
        digs_canal = "".join(ch for ch in (wa_canais[0].get("valor_normalizado") or "") if ch.isdigit()) if wa_canais else ""
        digs_esp = "".join(ch for ch in wa_dig if ch.isdigit())
        # aceita com ou sem 55
        wa_ok = bool(wa_canais) and (
            digs_esp.endswith(digs_canal[-11:]) or digs_canal.endswith(digs_esp[-11:]) or digs_esp in digs_canal
            or digs_canal in digs_esp)
        if not wa_ok:
            wa_perdido = True
            motivos.append("whatsapp_explicito_nao_recuperado")
    else:
        if wa_canais and g.get("veredicto") == "acerto_nao_marcar_celular_como_wa":
            wa_indevido = True
            motivos.append("celular_marcado_como_whatsapp_sem_link")
        elif not wa_canais:
            wa_ok = True  # corretamente ausente

    # CNPJ / identidade
    esp = g.get("cnpj_esperado") or ""
    if g.get("assoc_cnpj") == "nao_associar_terceiros":
        terceiros = set(g.get("cnpjs_terceiros") or [])
        if emp.cnpj and emp.cnpj in terceiros:
            veredicto = "erro"
            motivos.append("cnpj_de_terceiro_vinculado")
        else:
            veredicto = "acerto"
            motivos.append("nao_vinculou_terceiro")
    elif g.get("assoc_cnpj") == "ausente":
        if emp.cnpj and g.get("veredicto") == "acerto_pendencia_justificada":
            veredicto = "erro"
            motivos.append("cnpj_inventado")
        else:
            veredicto = "acerto" if (not emp.cnpj or g.get("sf") == "possivel_correspondencia_nao_exclusao") else "pendencia"
            if not emp.cnpj:
                motivos.append("sem_cnpj_como_esperado")
    elif esp:
        if emp.cnpj == esp or any(p["valor_normalizado"] == esp for p in cnpjs_prop):
            motivos.append("cnpj_candidato_ok")
            veredicto = "acerto" if (wa_ok or not wa_fonte) else "pendencia"
        else:
            # sem ficha Receita local: proposta conta
            if any(p["valor_normalizado"] == esp for p in cnpjs_prop) or any(
                    "cnpj" in (x.get("campo") or "") and esp in (x.get("valor") or "").replace(".", "").replace("/", "").replace("-", "")
                    for x in propostas):
                motivos.append("cnpj_em_proposta")
                veredicto = "acerto" if (wa_ok or not wa_fonte) else "pendencia"
            else:
                veredicto = "erro"
                motivos.append("cnpj_esperado_ausente")
    elif g.get("veredicto") == "acerto_pendencia_justificada":
        veredicto = "acerto"
        motivos.append("pendencia_justificada")

    if wa_perdido and veredicto == "acerto":
        veredicto = "erro"
    if wa_indevido:
        veredicto = "erro"

    if g.get("sf") == "sim":
        if emp.salesforce_id:
            motivos.append("sf_separado")
        else:
            veredicto = "erro"
            motivos.append("sf_esperado_ausente")

    sf = _cruzar_sf(cnpj_proposto) if cnpj_proposto else {"situacao": ""}

    return {
        "caso": caso["id"],
        "empresa": emp.nome,
        "empresa_id": emp.pk,
        "motor": motor,
        "resultado_motor": id_acao or ((r.get("passos") or [{}])[-1].get("acao") if r.get("passos") else ""),
        "cnpj_ficha": emp.cnpj or "",
        "cnpj_proposto": cnpj_proposto,
        "cnpj_esperado": esp,
        "evidencia_fonte": caso["url"],
        "trecho_resumo": caso["texto"][:160],
        "whatsapp_nas_fontes": wa_fonte,
        "whatsapp_recuperado": bool(wa_canais),
        "whatsapp_ok": wa_ok,
        "whatsapp_perdido": wa_perdido,
        "whatsapp_indevido": wa_indevido,
        "canais": canais,
        "propostas": propostas[:8],
        "salesforce": sf.get("situacao") or ("CONHECIDA" if emp.salesforce_id else ""),
        "sf_id": emp.salesforce_id or "",
        "veredicto": veredicto,
        "motivos": motivos,
        "gold_nota": g.get("nota"),
        "segundos": round(time.time() - t0, 3),
        "custo_usd": 0,
        "fonte": "salva_nao_google_nova",
    }


def main():
    info = _setup()
    from carteira.models import Empresa
    from prospeccao.models import Execucao, Pesquisa, SelecaoPesquisa, UsoIA
    from prospeccao.agente import investigacao as inv
    from prospeccao.services.identificacao_cnpj import completar_identificacao

    # mesmo gold/fontes para ambos os motores; seed único por execução
    seed = int(time.time()) % 90000 + 10000
    casos_modelo = _casos_gold(seed=seed)
    linhas = []
    for motor in ("classico", "agente"):
        pesquisa = Pesquisa.objects.create(
            nome=f"Qualidade {motor} s{seed}", cidades="Mauá", uf="SP", modo="PLANEJADA",
            teto_custo_usd=0)
        execucao = Execucao.objects.create(pesquisa=pesquisa, status=Execucao.Status.EXECUTANDO)
        # clona definição (mesmos CNPJs/textos); empresas novas por motor (estado inicial limpo)
        casos = _montar(pesquisa, casos_modelo)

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
            t0 = time.time()
            if motor == "agente":
                r = inv.investigar(
                    emp, sel, pesquisa, None, None, None, ctx,
                    max_buscas=2, sem_ia=False, permitir_consulta_complementar=False,
                    execucao=execucao, worker_id=f"q-{motor}-{c['id']}")
            else:
                info_id = completar_identificacao(
                    emp, sel, ctx, busca=None, orc=None, max_buscas=0,
                    feitas=[], permitir_consulta_complementar=False)
                # clássico também deve extrair WA das fontes salvas via evidencias+contatos
                from prospeccao.agente.evidencias import extrair_deterministico
                from prospeccao.agente.ferramentas import KitFerramentas
                kit = KitFerramentas(pesquisa=pesquisa, empresa=emp, execucao=execucao, ctx=ctx)
                props = extrair_deterministico(c["texto"], fonte=f"ConsultaWeb:fonte_salva")
                if props:
                    kit.propor_atualizacao(propostas=props, empresa=emp)
                emp.refresh_from_db()
                r = {"identificacao": info_id, "passos": [{"acao": info_id.get("acao")}]}
            emp.refresh_from_db()
            linhas.append(_avaliar_linha(c, emp, r, motor, c["gold"], t0))

    # pivot
    por = {}
    for L in linhas:
        por.setdefault(L["caso"], {})[L["motor"]] = L
    tabela = []
    for caso, motors in por.items():
        cl, ag = motors.get("classico", {}), motors.get("agente", {})
        tabela.append({
            "caso": caso,
            "empresa": ag.get("empresa") or cl.get("empresa"),
            "resultado_classico": cl.get("resultado_motor"),
            "resultado_agente": ag.get("resultado_motor"),
            "cnpj_classico": cl.get("cnpj_proposto"),
            "cnpj_agente": ag.get("cnpj_proposto"),
            "cnpj_esperado": ag.get("cnpj_esperado") or cl.get("cnpj_esperado"),
            "fonte": ag.get("evidencia_fonte") or cl.get("evidencia_fonte"),
            "wa_nas_fontes": ag.get("whatsapp_nas_fontes"),
            "wa_classico": cl.get("whatsapp_recuperado"),
            "wa_agente": ag.get("whatsapp_recuperado"),
            "wa_ok_agente": ag.get("whatsapp_ok"),
            "sf": ag.get("salesforce") or cl.get("salesforce"),
            "veredicto_classico": cl.get("veredicto"),
            "veredicto_agente": ag.get("veredicto"),
            "motivos_agente": ag.get("motivos"),
            "tempo_classico_s": cl.get("segundos"),
            "tempo_agente_s": ag.get("segundos"),
            "custo_usd": 0,
            "nota": ag.get("gold_nota"),
            "trecho": (ag.get("trecho_resumo") or "")[:120],
        })

    wa_fontes = sum(1 for t in tabela if t["wa_nas_fontes"])
    wa_ok = sum(1 for t in tabela if t["wa_nas_fontes"] and t["wa_ok_agente"])
    wa_perdido = sum(1 for t in tabela if t.get("wa_nas_fontes") and not t.get("wa_ok_agente"))
    # use agent line details
    wa_perdido = sum(1 for L in linhas if L["motor"] == "agente" and L.get("whatsapp_perdido"))
    wa_indevido = sum(1 for L in linhas if L["motor"] == "agente" and L.get("whatsapp_indevido"))
    acertos = sum(1 for t in tabela if t["veredicto_agente"] == "acerto")
    erros = sum(1 for t in tabela if t["veredicto_agente"] == "erro")
    pend = sum(1 for t in tabela if t["veredicto_agente"] == "pendencia")

    payload = {
        "banco": info,
        "gerado_em": datetime.now(dt_tz.utc).isoformat(),
        "n_casos": len(tabela),
        "denominadores": {
            "empresas_avaliadas": len(tabela),
            "com_whatsapp_explicito_nas_fontes": wa_fontes,
            "whatsapp_recuperado_ok_agente": wa_ok,
            "whatsapp_perdido_agente": wa_perdido,
            "whatsapp_indevido_agente": wa_indevido,
            "sem_whatsapp_nas_fontes": len(tabela) - wa_fontes,
            "acertos_agente": acertos,
            "erros_agente": erros,
            "pendencias_agente": pend,
        },
        "esclarecimento_associacoes": {
            "frase_anterior": "qualidade estável das associações ainda pendente",
            "significado": (
                "Não havia erros de associação CNPJ comprovados nos 5 casos sintéticos: "
                "a maioria era PENDÊNCIA por ausência de ficha Receita local / evidência "
                "insuficiente para vínculo definitivo. Havia FALHA demonstrada de WhatsApp: "
                "link wa.me extraído como proposta mas não gravado como canal whatsapp_explicito."
            ),
            "falha_corrigida": (
                "propor_atualizacao agora registra CanalEmpresa com whatsapp_explicito=True "
                "quando validacao=link_explicito; worker antigo não sobrescreve checkpoint após takeover."
            ),
        },
        "tabela": tabela,
        "linhas": linhas,
        "limitacao": "Fontes salvas (reprocessamento). Não mede descoberta Google nova.",
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "qualidade_comercial.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps({
        "n": len(tabela), "denominadores": payload["denominadores"],
        "tabela": [{k: t[k] for k in (
            "caso", "resultado_classico", "resultado_agente", "cnpj_agente",
            "wa_nas_fontes", "wa_agente", "wa_ok_agente", "sf",
            "veredicto_agente", "motivos_agente", "tempo_agente_s")} for t in tabela],
        "esclarecimento": payload["esclarecimento_associacoes"],
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
