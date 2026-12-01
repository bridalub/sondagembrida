"""Agente lógico de pesquisa e identificação (Sondagem BRIDA).

Ativação: PROSPECCAO_MOTOR_PESQUISA=agente
Padrão: classico (motor atual em descoberta_google).

Nunca rode os dois motores na mesma execução: o motor é congelado em
Execucao.progresso['motor'] no início.
"""
from prospeccao.agente.config import (
    MOTOR_AGENTE, MOTOR_CLASSICO, ativo, gravar_motor, motor_configurado,
    motor_da_execucao, motor_inicial, motor_preferido_pesquisa,
)

__all__ = [
    "MOTOR_AGENTE", "MOTOR_CLASSICO", "ativo", "gravar_motor", "motor_configurado",
    "motor_da_execucao", "motor_inicial", "motor_preferido_pesquisa", "descobrir",
]


def descobrir(*args, **kwargs):
    from prospeccao.agente import motor
    return motor.descobrir(*args, **kwargs)
