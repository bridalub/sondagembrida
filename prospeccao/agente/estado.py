"""Estados operacionais do agente (não são a carteira comercial)."""
from __future__ import annotations

from typing import Any, NotRequired, TypedDict


class LacunaCampo(TypedDict):
    campo: str
    motivo: str


class EvidenciaRef(TypedDict, total=False):
    id: str
    url: str
    trecho: str
    coletado_em: str
    fonte: str
    empresa_id: int | None


class PropostaCampo(TypedDict, total=False):
    campo: str
    valor_original: str
    valor_normalizado: str
    empresa_id: int | None
    fonte: str
    trecho: str
    coletado_em: str
    associacao: str
    conflito: str
    validacao: str


class EstadoInvestigacao(TypedDict, total=False):
    """Estado de uma investigação isolada por empresa."""
    pesquisa_id: int
    execucao_id: int
    empresa_id: int
    selecao_id: int
    objetivo: str
    municipio: str
    uf: str
    conhecidos: dict[str, Any]
    evidencias: list[EvidenciaRef]
    propostas: list[PropostaCampo]
    cnpjs_candidatos: list[dict[str, Any]]
    consultas_feitas: list[str]
    urls_lidas: list[str]
    acoes_recusadas: list[str]
    erros: list[str]
    lacunas: list[LacunaCampo]
    passos: list[dict[str, Any]]
    recursos: dict[str, Any]
    proxima_acao: str
    motivo_acao: str
    concluida: bool
    pendencia: str
    versao_prompt: str
    modelo: str
    etapa_ux: str


class EstadoDescoberta(TypedDict, total=False):
    """Estado operacional da rodada de descoberta (não duplica cadastro)."""
    pesquisa_id: int
    execucao_id: int
    frente_id: int
    frente_nome: str
    consultas_fila: list[dict[str, Any]]
    consultas_feitas: list[str]
    coberturas: dict[str, int]
    stats: dict[str, int]
    motivo_fim: str
    etapa_ux: str
    qualidade_ultima: dict[str, Any]
    recursos: dict[str, Any]


ETAPAS_UX = {
    "encontrando": "Encontrando empresas",
    "completando": "Completando informações",
    "identificando_cnpj": "Identificando CNPJ",
    "situacao_cadastral": "Consultando situação cadastral",
    "comparando_carteira": "Comparando com a carteira",
    "aguardando": "Aguardando nova tentativa",
    "planejando": "Planejando próximas consultas",
}
