"""Ativação controlada do motor de pesquisa com LangGraph.

Nunca execute os dois motores na mesma pesquisa por acidente: a escolha é lida
uma vez por execução e gravada em Execucao.progresso['motor'].
"""
from __future__ import annotations

import os

MOTOR_CLASSICO = "classico"
MOTOR_AGENTE = "agente"
MOTORES = (MOTOR_CLASSICO, MOTOR_AGENTE)
ENV_MOTOR = "PROSPECCAO_MOTOR_PESQUISA"
VERSAO_AGENTE = "agente-sondagem-v1"
VERSAO_PROMPT = "agente-prompt-v1"


def motor_configurado() -> str:
    """Padrão do processo para *novas* execuções ainda sem motor congelado."""
    v = (os.getenv(ENV_MOTOR) or MOTOR_CLASSICO).strip().lower()
    return v if v in MOTORES else MOTOR_CLASSICO


def ativo() -> bool:
    return motor_configurado() == MOTOR_AGENTE


def _norm_motor(valor) -> str | None:
    v = (valor or "").strip().lower()
    return v if v in MOTORES else None


def motor_preferido_pesquisa(pesquisa) -> str | None:
    """Preferência gravada na pesquisa (cursor['motor']), sem olhar o ambiente."""
    cur = getattr(pesquisa, "cursor", None) or {}
    if isinstance(cur, dict):
        return _norm_motor(cur.get("motor"))
    return None


def motor_inicial(execucao) -> str:
    """Resolve o motor a congelar: progresso > parametros > cursor da pesquisa > env."""
    prog = getattr(execucao, "progresso", None) or {}
    gravado = _norm_motor(prog.get("motor"))
    if gravado:
        return gravado
    params = getattr(execucao, "parametros", None) or {}
    via_param = _norm_motor(params.get("motor"))
    if via_param:
        return via_param
    pesquisa = getattr(execucao, "pesquisa", None)
    if pesquisa is not None:
        pref = motor_preferido_pesquisa(pesquisa)
        if pref:
            return pref
    return motor_configurado()


def motor_da_execucao(execucao) -> str:
    """Motor efetivo: o congelado manda; env só preenche se ainda não houver escolha."""
    return motor_inicial(execucao)


def gravar_motor(execucao, motor: str | None = None) -> str:
    """Congela o motor no progresso. Idempotente: env nunca substitui o já gravado."""
    prog = dict(execucao.progresso or {})
    ja = _norm_motor(prog.get("motor"))
    if ja:
        return ja
    escolhido = _norm_motor(motor) or motor_inicial(execucao)
    prog["motor"] = escolhido
    prog["motor_versao"] = VERSAO_AGENTE if escolhido == MOTOR_AGENTE else "google-v1"
    type(execucao).objects.filter(pk=execucao.pk).update(progresso=prog)
    execucao.progresso = prog
    return escolhido


def atividades_agente(perfil: str) -> list[str]:
    """Famílias de consulta do agente (uma atividade principal por vez).

    Amplia o clássico sem exigir frota/parque próprio. Perfis desconhecidos
    devolvem lista vazia (o plano da pesquisa continua valendo).
    """
    base = {
        "REVENDA_OFICINA": [
            "oficina mecânica diesel",
            "oficina de caminhões",
            "retífica de motores",
            "autopeças",
            "peças para linha pesada",
            "auto center",
            "rolamentos e retentores",
        ],
        "INDUSTRIA": [
            "usinagem",
            "caldeiraria",
            "manutenção industrial",
            "metalúrgica",
            "injeção de plástico",
            "fabricante de máquinas",
            "redutores",
        ],
        "FROTA": [
            "transportadora",
            "fretamento de ônibus",
            "empresa de ônibus",
            "logística e armazenagem",
            "coleta de resíduos",
        ],
        "AGRO_MAQUINAS": [
            "terraplenagem",
            "locação de máquinas",
            "locação de equipamentos",
            "caminhão munck",
            "oficina agrícola",
            "manutenção de tratores",
            "peças agrícolas",
            "produtor rural máquinas",
        ],
    }
    return list(base.get(perfil or "", []))
