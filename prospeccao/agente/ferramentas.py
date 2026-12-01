"""Ferramentas estruturadas do agente — adaptadores dos conectores existentes.

A IA não recebe acesso livre ao banco, shell ou credenciais. Gravação passa
pelos serviços de domínio. Sem mensagens, ligações ou escrita no Salesforce.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from django.utils import timezone

from prospeccao.agente.evidencias import extrair_deterministico
from prospeccao.models import ConsultaWeb


@dataclass
class RespostaFerramenta:
    ok: bool
    ferramenta: str
    dados: dict[str, Any] = field(default_factory=dict)
    erro: str = ""
    pendencia: str = ""
    retomada_em: str = ""


class KitFerramentas:
    """Kit por execução/investigação. Métodos retornam RespostaFerramenta."""

    def __init__(self, *, pesquisa, execucao=None, ctx=None, busca=None, site=None, orc=None,
                 empresa=None, carga=None, municipios=None):
        self.pesquisa = pesquisa
        self.execucao = execucao
        self.ctx = ctx
        self.busca = busca
        self.site = site
        self.orc = orc
        self.empresa = empresa
        self.carga = carga
        self.municipios = municipios or set()

    # ------------------------------------------------------------------ Google / SerpApi

    def buscar_google(self, consulta: str, *, modalidade: str = "organico", inicio: int = 0,
                     local: str = "", finalidade: str = "COMPLEMENTAR") -> RespostaFerramenta:
        """Busca web pelo conector ativo da execução (SerpApi ou reserva OpenAI).

        O nome histórico é buscar_google; a origem real é `provedor`/`codigo` do conector
        (ex.: google_serpapi ou openai_web_search). Nunca rotular OpenAI como Google.
        """
        from prospeccao.services import orcamento as orcm
        provedor = getattr(self.busca, "codigo", "") or "busca"
        acao = "buscar_web"
        if self.busca is None or self.orc is None:
            return RespostaFerramenta(False, acao, erro="busca indisponível", dados={"provedor": provedor})
        q = (consulta or "").strip()
        if not q:
            return RespostaFerramenta(False, acao, erro="consulta vazia", dados={"provedor": provedor})
        contexto = {"modalidade": modalidade, "inicio": int(inicio or 0)}
        if local:
            contexto["local"] = local
        try:
            res = orcm.buscar(
                self.busca, q, finalidade=finalidade, orc=self.orc, ctx=self.ctx,
                empresa=self.empresa, contexto=contexto,
                motivo=f"agente:{finalidade.lower()}:{modalidade}")
        except Exception as e:
            from prospeccao.conectores.base import FonteIndisponivel, OrcamentoEsgotado
            if isinstance(e, OrcamentoEsgotado):
                return RespostaFerramenta(False, acao, erro=str(e), pendencia="orcamento",
                                          dados={"provedor": provedor})
            if isinstance(e, FonteIndisponivel):
                ra = getattr(e, "retry_after", None) or getattr(e, "aguardar_segundos", None)
                return RespostaFerramenta(
                    False, acao, erro=str(e), pendencia="429",
                    retomada_em=str(ra or ""), dados={"provedor": provedor})
            return RespostaFerramenta(False, acao, erro=f"{type(e).__name__}: {e}"[:300],
                                      dados={"provedor": provedor})

        reg = getattr(self.orc, "ultimo_registro", None)
        itens = [r for r in res if isinstance(r, dict)]
        analise = dict(getattr(res, "analise", None) or {})
        if reg is not None:
            analise = {**analise, **(reg.analise or {})}
        provedor_reg = getattr(reg, "provedor", None) or provedor
        return RespostaFerramenta(True, acao, dados={
            "consulta": q,
            "provedor": provedor_reg,
            "rotulo": (
                "busca web da OpenAI" if provedor_reg == "openai_web_search"
                else "Google via SerpApi" if provedor_reg == "google_serpapi"
                else provedor_reg
            ),
            "modalidade": modalidade,
            "inicio": inicio,
            "itens": itens,
            "n": len(itens),
            "analise": analise,
            "consulta_web_id": getattr(reg, "pk", None),
            "request_id": ((reg.acoes or [{}])[0].get("request_id") if reg else ""),
            "status_registro": getattr(reg, "status", ""),
        })

    # ------------------------------------------------------------------ Leitura de URL

    def ler_url(self, url: str, motivo: str = "") -> RespostaFerramenta:
        if self.site is None:
            return RespostaFerramenta(False, "ler_url", erro="leitor indisponível")
        u = (url or "").strip()
        if not u.startswith(("http://", "https://")):
            return RespostaFerramenta(False, "ler_url", erro="URL inválida")
        # SSRF: o NavegadorSeguro do conector já bloqueia internos; reforço prévio.
        try:
            from prospeccao.conectores.http_seguro import validar_url
            validar_url(u)
        except Exception as e:
            return RespostaFerramenta(False, "ler_url", erro=f"URL bloqueada: {e}"[:300])
        try:
            ficha = self.site.analisar(u, self.ctx) if hasattr(self.site, "analisar") else None
        except Exception as e:
            return RespostaFerramenta(False, "ler_url", erro=f"{type(e).__name__}: {e}"[:300])
        if ficha is None:
            return RespostaFerramenta(False, "ler_url", erro="sem retorno do leitor")
        texto = ""
        if isinstance(ficha, dict):
            texto = " ".join(str(ficha.get(k) or "") for k in (
                "texto", "trecho", "conteudo", "rodape", "contato"))[:8000]
            props = extrair_deterministico(texto, url=u, fonte=motivo or "site")
            return RespostaFerramenta(True, "ler_url", dados={
                "url": u, "ficha": {k: ficha.get(k) for k in list(ficha)[:30]
                                    if k not in ("html_bruto", "raw", "headers")},
                "propostas": props, "motivo": motivo,
            })
        # alguns conectores devolvem objeto
        return RespostaFerramenta(True, "ler_url", dados={"url": u, "ficha": str(ficha)[:500]})

    # ------------------------------------------------------------------ Fontes salvas

    def recuperar_fontes_salvas(self, *, empresa=None, finalidade: str | None = None,
                                limite: int = 8) -> RespostaFerramenta:
        qs = ConsultaWeb.objects.filter(pesquisa=self.pesquisa, status="OK")
        emp = empresa or self.empresa
        if emp is not None:
            qs = qs.filter(empresa=emp)
        if finalidade:
            qs = qs.filter(finalidade=finalidade)
        rows = list(qs.order_by("-pk")[:limite].values(
            "pk", "consulta", "provedor", "finalidade", "resultados", "analise", "acoes", "criada_em"))
        # remove qualquer vestígio de chave
        for r in rows:
            for a in (r.get("acoes") or []):
                if isinstance(a, dict):
                    a.pop("api_key", None)
        return RespostaFerramenta(True, "recuperar_fontes_salvas", dados={"consultas": rows, "n": len(rows)})

    # ------------------------------------------------------------------ Base cadastral local

    def consultar_candidatos_locais(self, *, nome: str = "", telefones=None,
                                    endereco: str = "") -> RespostaFerramenta:
        from prospeccao.services.descoberta_google import identificar_na_receita
        cnpj, como = identificar_na_receita(
            self.carga, self.municipios, nome or (self.empresa.nome if self.empresa else ""),
            list(telefones or []), endereco)
        return RespostaFerramenta(True, "consultar_candidatos_locais", dados={
            "cnpj": cnpj or "", "como": como or "", "disponivel": self.carga is not None,
        })

    def consultar_situacao_cadastral(self, cnpj: str) -> RespostaFerramenta:
        dig = re.sub(r"\D", "", cnpj or "")
        if len(dig) != 14:
            return RespostaFerramenta(False, "consultar_situacao_cadastral", erro="CNPJ inválido")
        from prospeccao.conectores.receita import consultar_local
        from prospeccao.services.identificacao_cnpj import _consultar_cadastral
        dados, carga = consultar_local(dig)
        if dados is not None:
            campos = ("razao_social", "nome_fantasia", "situacao", "situacao_cadastral",
                      "municipio", "uf", "logradouro", "telefone", "email", "cnae_principal")
            if isinstance(dados, dict):
                payload = {k: dados.get(k) for k in campos}
            else:
                payload = {k: getattr(dados, k, None) for k in campos}
            return RespostaFerramenta(True, "consultar_situacao_cadastral", dados={
                "cnpj": dig, "fonte": "receita_local", "dados": payload,
            })
        status, extra = _consultar_cadastral(dig, self.empresa)
        if status == "ok":
            return RespostaFerramenta(True, "consultar_situacao_cadastral", dados={
                "cnpj": dig, "fonte": "brasilapi", "dados": extra or {},
            })
        if status in ("429", "rate_limit", "indisponivel"):
            return RespostaFerramenta(
                False, "consultar_situacao_cadastral",
                erro=f"consulta pendente ({status})", pendencia=status,
                dados={"cnpj": dig, "nota": "HTTP 429/indisponibilidade ≠ CNPJ inválido"})
        return RespostaFerramenta(True, "consultar_situacao_cadastral", dados={
            "cnpj": dig, "fonte": "nenhuma", "status": status,
            "nota": "ausência no provedor não prova que o CNPJ não existe",
        })

    # ------------------------------------------------------------------ Salesforce local / prospecção

    def procurar_salesforce_local(self, *, nome: str = "", telefones=None, emails=None,
                                  dominios=None, cnpj: str = "") -> RespostaFerramenta:
        from prospeccao.services import cruzamento as cz
        from prospeccao.services.descoberta_google import correspondencias_sf, cruzar_sinais
        dig = re.sub(r"\D", "", cnpj or "")
        if dig:
            sit = cz.situacao_empresa(dig)
            return RespostaFerramenta(True, "procurar_salesforce_local", dados={
                "por": "cnpj", "cnpj": dig, "situacao": sit,
            })
        corr = correspondencias_sf(
            nome or (self.empresa.nome if self.empresa else ""),
            list(telefones or []), list(emails or []), list(dominios or []))
        sinais = cruzar_sinais(list(telefones or []), list(emails or []), list(dominios or []))
        return RespostaFerramenta(True, "procurar_salesforce_local", dados={
            "correspondencias": [
                {"empresa_id": e.pk, "nome": e.nome[:80], "salesforce_id": e.salesforce_id, "sinal": s}
                for e, s in (corr or [])[:5]
            ],
            "sinais": sinais,
            "nota": "correspondência possível fica visível; sem união automática",
        })

    def procurar_prospeccao(self, *, nome: str = "", telefones=None, dominios=None,
                            cnpj: str = "") -> RespostaFerramenta:
        from prospeccao.services.descoberta_google import ja_prospectada
        from prospeccao.models import linhas
        hit = ja_prospectada(
            list(telefones or []), list(dominios or []), cnpj=cnpj,
            nome=nome or (self.empresa.nome if self.empresa else ""),
            cidades=tuple(linhas(self.pesquisa.cidades) if self.pesquisa else ()))
        return RespostaFerramenta(True, "procurar_prospeccao", dados={
            "encontrada": bool(hit),
            "empresa_id": getattr(hit, "pk", None),
            "nome": (getattr(hit, "nome", "") or "")[:80] if hit else "",
            "nota": "reencontrada mantém o mesmo cadastro e vínculos com todas as pesquisas",
        })

    # ------------------------------------------------------------------ Propostas / pendências

    def propor_atualizacao(self, propostas: list[dict], *, empresa=None) -> RespostaFerramenta:
        """Registra propostas via serviços de domínio; não sobrescreve confirmação humana.

        WhatsApp só vira canal utilizável com evidência de link explícito (wa.me / api.whatsapp).
        Não marca celular comum como WhatsApp. Não altera dígitos além da normalização canônica.
        """
        from carteira.models import CanalEmpresa
        from prospeccao.services import contatos as ct
        from prospeccao.services.enriquecimento import registrar_dado
        emp = empresa or self.empresa
        if emp is None:
            return RespostaFerramenta(False, "propor_atualizacao", erro="empresa ausente")
        gravadas = []
        for p in propostas or []:
            campo = (p.get("campo") or "")[:80]
            valor = (p.get("valor_original") or p.get("valor") or "")[:500]
            if not campo or not valor:
                continue
            # dados confirmados pela equipe: não sobrescrever
            if emp.dados_coletados.filter(campo=f"confirmado_{campo}").exclude(valor="").exists():
                gravadas.append({"campo": campo, "status": "protegido_equipe"})
                continue
            fonte = (p.get("fonte") or "agente")[:60]
            trecho = (p.get("trecho") or "")[:500]
            registrar_dado(emp, f"proposta_agente_{campo}", valor, fonte, trecho)
            item = {"campo": campo, "status": "proposta", "valor": valor[:80]}
            # Contato publicado: telefone/e-mail/WhatsApp explícito → CanalEmpresa
            if campo == "whatsapp" and (p.get("validacao") == "link_explicito" or "wa.me" in valor.lower()
                                        or "whatsapp.com" in valor.lower()):
                # número: preferir normalizado já extraído do link; sem “corrigir” dígitos
                numero = (p.get("valor_normalizado") or "") or valor
                link = valor if valor.startswith("http") else (
                    f"https://wa.me/{p.get('valor_normalizado')}" if p.get("valor_normalizado") else "")
                canal = ct.registrar(
                    emp, CanalEmpresa.Tipo.TELEFONE, numero,
                    fonte=fonte, url=(p.get("url") or link or "")[:500],
                    origem=CanalEmpresa.Origem.PUBLICACAO,
                    confianca=CanalEmpresa.Confianca.MEDIA,
                    aplica_a=CanalEmpresa.AplicaA.ESTABELECIMENTO,
                    evidencia=(trecho or f"link de WhatsApp publicado {link}")[:500],
                    whatsapp=True)
                if canal is not None:
                    item["status"] = "canal_whatsapp"
                    item["canal_id"] = canal.pk
                    item["whatsapp_explicito"] = True
                    # preserva link original como dado coletado (sem afirmar que o número está ativo)
                    if link:
                        registrar_dado(emp, "link_whatsapp_publicado", link[:300], fonte, trecho)
            elif campo == "telefone":
                canal = ct.registrar(
                    emp, CanalEmpresa.Tipo.TELEFONE,
                    p.get("valor_normalizado") or valor,
                    fonte=fonte, url=(p.get("url") or "")[:500],
                    origem=CanalEmpresa.Origem.PUBLICACAO,
                    confianca=CanalEmpresa.Confianca.MEDIA,
                    aplica_a=CanalEmpresa.AplicaA.ESTABELECIMENTO,
                    evidencia=trecho[:500], whatsapp=False)
                if canal is not None:
                    item["status"] = "canal_telefone"
                    item["canal_id"] = canal.pk
            elif campo == "email":
                canal = ct.registrar(
                    emp, CanalEmpresa.Tipo.EMAIL, valor,
                    fonte=fonte, url=(p.get("url") or "")[:500],
                    origem=CanalEmpresa.Origem.PUBLICACAO,
                    confianca=CanalEmpresa.Confianca.MEDIA,
                    aplica_a=CanalEmpresa.AplicaA.ESTABELECIMENTO,
                    evidencia=trecho[:500])
                if canal is not None:
                    item["status"] = "canal_email"
                    item["canal_id"] = canal.pk
            gravadas.append(item)
        return RespostaFerramenta(True, "propor_atualizacao", dados={"gravadas": gravadas})

    def registrar_pendencia(self, motivo: str, *, chave: str = "", aguardar_s: int = 0) -> RespostaFerramenta:
        from prospeccao.services import retomada
        motivo = (motivo or "pendência do agente")[:400]
        if self.empresa is not None:
            from prospeccao.services.enriquecimento import registrar_dado
            registrar_dado(self.empresa, "pendencia_agente", motivo, "agente", chave)
        if aguardar_s and chave:
            try:
                retomada.agendar(
                    "site_publico", chave, erro=motivo, retry_after=int(aguardar_s),
                    empresa=self.empresa)
            except Exception:
                pass
        if self.ctx is not None and hasattr(self.ctx, "pendencias"):
            self.ctx.pendencias.append(motivo)
        return RespostaFerramenta(True, "registrar_pendencia", dados={
            "motivo": motivo, "chave": chave, "aguardar_s": aguardar_s,
            "retomada_em": timezone.now().isoformat() if aguardar_s else "",
        })


def catalogo_ferramentas() -> list[dict[str, str]]:
    return [
        {"nome": "buscar_google", "desc": "Busca web pelo conector ativo (SerpApi ou OpenAI reserva); provedor real no retorno"},
        {"nome": "ler_url", "desc": "Ler uma URL pública com o leitor seguro"},
        {"nome": "recuperar_fontes_salvas", "desc": "Recuperar respostas/páginas já salvas"},
        {"nome": "consultar_candidatos_locais", "desc": "Candidatos na base cadastral local"},
        {"nome": "consultar_situacao_cadastral", "desc": "Situação cadastral (local ou BrasilAPI)"},
        {"nome": "procurar_salesforce_local", "desc": "Correspondências na carteira Salesforce local"},
        {"nome": "procurar_prospeccao", "desc": "Empresas já registradas na prospecção"},
        {"nome": "propor_atualizacao", "desc": "Propor atualização com evidências"},
        {"nome": "registrar_pendencia", "desc": "Registrar pendência e programar retomada"},
    ]
