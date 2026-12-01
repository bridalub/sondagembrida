"""Uso efetivo de langchain-core neste projeto.

LangGraph depende de langchain-core. Aqui tipamos as ferramentas do agente com
StructuredTool (langchain_core.tools) para esquema/descrição estáveis — sem
instalar o metapacote `langchain` nem LangSmith.

A chamada ao modelo NÃO passa por ChatOpenAI do LangChain: usa o cliente OpenAI
já existente em `prospeccao.services.ia` (Responses API + json_schema estrito),
com reserva de orçamento em `orcamento.executar_ia`. A validação literal das
propostas continua determinística em `descoberta_google.validar_sintese`.
"""
from __future__ import annotations

from typing import Any, Callable

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field


class BuscarGoogleArgs(BaseModel):
    consulta: str = Field(..., description="Consulta Google (uma atividade/objetivo por vez)")
    modalidade: str = Field("organico", description="local | organico")
    inicio: int = Field(0, description="Offset de paginação SerpApi")


class LerUrlArgs(BaseModel):
    url: str
    motivo: str = ""


class ConsultarCnpjArgs(BaseModel):
    cnpj: str


def ferramentas_langchain(kit) -> list[StructuredTool]:
    """Expõe o KitFerramentas como StructuredTool (langchain-core)."""

    def _wrap(nome: str, desc: str, fn: Callable, args_schema=None):
        return StructuredTool.from_function(
            func=fn, name=nome, description=desc, args_schema=args_schema)

    def buscar_google(consulta: str, modalidade: str = "organico", inicio: int = 0):
        r = kit.buscar_google(consulta, modalidade=modalidade, inicio=inicio)
        return r.dados if r.ok else {"erro": r.erro, "pendencia": r.pendencia}

    def ler_url(url: str, motivo: str = ""):
        r = kit.ler_url(url, motivo)
        return r.dados if r.ok else {"erro": r.erro}

    def consultar_situacao_cadastral(cnpj: str):
        r = kit.consultar_situacao_cadastral(cnpj)
        return r.dados if r.ok else {"erro": r.erro, "pendencia": r.pendencia}

    return [
        _wrap("buscar_google",
              "Busca web pelo conector ativo da execução (SerpApi ou reserva OpenAI). "
              "A origem real vem no campo provedor — não assumir Google.",
              buscar_google, BuscarGoogleArgs),
        _wrap("ler_url", "Ler URL pública com o leitor seguro da aplicação.",
              ler_url, LerUrlArgs),
        _wrap("consultar_situacao_cadastral",
              "Consultar situação cadastral (base local ou BrasilAPI).",
              consultar_situacao_cadastral, ConsultarCnpjArgs),
    ]


def descrever_uso() -> dict[str, Any]:
    return {
        "langchain_core": [
            "langchain_core.tools.StructuredTool — tipagem/descrição das ferramentas",
            "pydantic BaseModel (já dependência do LangGraph) — schemas de argumentos",
        ],
        "langgraph": [
            "langgraph.graph.StateGraph — planejamento de consultas e investigação por empresa",
            "START/END + conditional_edges — laço avaliar→decidir→executar",
        ],
        "nao_usado": [
            "metapacote langchain",
            "LangSmith / rastreamento externo",
            "ChatOpenAI / LCEL chains",
            "langgraph-checkpoint-postgres (usamos CheckpointAgente próprio)",
        ],
        "chamada_modelo": "prospeccao.services.ia.AnalisadorOpenAI._gerar + descoberta_google._ia",
        "validacao": "descoberta_google.validar_sintese / aplicar_sintese (determinística)",
    }
