"""Harness: checkpoints, bloqueio, idempotência, progresso UX e proteção contra loops."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from django.db import transaction
from django.utils import timezone

from prospeccao.agente.config import VERSAO_AGENTE, VERSAO_PROMPT
from prospeccao.agente.estado import ETAPAS_UX


def thread_id(pesquisa_id: int, empresa_id: int | None = None, kind: str = "inv") -> str:
    if empresa_id:
        return f"p{pesquisa_id}:{kind}:e{empresa_id}"
    return f"p{pesquisa_id}:{kind}"


def chave_consulta(consulta: str, modalidade: str = "", inicio: int = 0) -> str:
    base = f"{(consulta or '').strip().lower()}|{modalidade}|{int(inicio or 0)}"
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:24]


def marcar_etapa(execucao, chave: str, detalhe: str = "") -> None:
    """Atualiza etapa legível na execução (refresh da tela a cada 5s)."""
    rotulo = ETAPAS_UX.get(chave, chave)
    if detalhe:
        rotulo = f"{rotulo}: {detalhe[:80]}"
    prog = dict(execucao.progresso or {})
    prog["etapa_ux"] = chave
    prog["etapa_ux_rotulo"] = rotulo
    prog["etapa_ux_em"] = timezone.now().isoformat()
    type(execucao).objects.filter(pk=execucao.pk).update(etapa=rotulo[:60], progresso=prog)
    execucao.etapa = rotulo[:60]
    execucao.progresso = prog


def salvar_checkpoint(pesquisa, *, thread: str, estado: dict, execucao=None, empresa=None,
                      tipo: str = "INVESTIGACAO") -> Any:
    """Persiste estado operacional. Não cria segunda carteira."""
    from prospeccao.models import CheckpointAgente
    limpo = _sem_segredos(estado)
    with transaction.atomic():
        obj, _ = CheckpointAgente.objects.update_or_create(
            pesquisa=pesquisa, thread_id=thread,
            defaults={
                "execucao": execucao,
                "empresa": empresa,
                "tipo": tipo,
                "estado": limpo,
                "versao_prompt": VERSAO_PROMPT,
                "versao_agente": VERSAO_AGENTE,
                "atualizado_em": timezone.now(),
            })
    return obj


def carregar_checkpoint(pesquisa, thread: str) -> dict | None:
    from prospeccao.models import CheckpointAgente
    obj = CheckpointAgente.objects.filter(pesquisa=pesquisa, thread_id=thread).first()
    return dict(obj.estado) if obj else None


def bloquear_investigacao(pesquisa_id: int, empresa_id: int) -> bool:
    """Evita execução concorrente duplicada da mesma investigação (lock no checkpoint)."""
    from django.db import IntegrityError, transaction
    from prospeccao.models import CheckpointAgente, Pesquisa

    tid = thread_id(pesquisa_id, empresa_id)
    agora = timezone.now().isoformat()
    try:
        with transaction.atomic():
            obj = (CheckpointAgente.objects.select_for_update()
                   .filter(pesquisa_id=pesquisa_id, thread_id=tid).first())
            if obj is not None:
                lock = (obj.estado or {}).get("_lock") or {}
                if lock.get("ativo") and lock.get("em"):
                    # lock antigo (>10 min) é considerado órfão
                    try:
                        from datetime import datetime
                        em = datetime.fromisoformat(lock["em"])
                        if (timezone.now() - em).total_seconds() < 600:
                            return False
                    except Exception:
                        return False
                estado = dict(obj.estado or {})
                estado["_lock"] = {"ativo": True, "em": agora}
                CheckpointAgente.objects.filter(pk=obj.pk).update(estado=estado, atualizado_em=timezone.now())
                return True
            CheckpointAgente.objects.create(
                pesquisa_id=pesquisa_id, thread_id=tid, tipo="INVESTIGACAO",
                estado={"_lock": {"ativo": True, "em": agora}})
            return True
    except IntegrityError:
        return False
    except Pesquisa.DoesNotExist:
        return False


def liberar_investigacao(pesquisa_id: int, empresa_id: int) -> None:
    from prospeccao.models import CheckpointAgente
    tid = thread_id(pesquisa_id, empresa_id)
    obj = CheckpointAgente.objects.filter(pesquisa_id=pesquisa_id, thread_id=tid).first()
    if not obj:
        return
    estado = dict(obj.estado or {})
    estado["_lock"] = {"ativo": False, "em": timezone.now().isoformat()}
    CheckpointAgente.objects.filter(pk=obj.pk).update(estado=estado, atualizado_em=timezone.now())


class GuardaLoop:
    """Proteção contra ações sem progresso."""

    def __init__(self, max_sem_progresso: int = 3, max_passos: int = 8):
        self.max_sem_progresso = max_sem_progresso
        self.max_passos = max_passos
        self.sem_progresso = 0
        self.passos = 0
        self.assinaturas: set[str] = set()

    def registrar(self, acao: str, alvo: str, progressou: bool) -> str | None:
        self.passos += 1
        sig = f"{acao}|{alvo}"
        if sig in self.assinaturas and not progressou:
            self.sem_progresso += 1
        elif not progressou:
            self.sem_progresso += 1
        else:
            self.sem_progresso = 0
        self.assinaturas.add(sig)
        if self.passos >= self.max_passos:
            return "limite de passos da investigação"
        if self.sem_progresso >= self.max_sem_progresso:
            return "ações sem progresso; proteção contra loop"
        return None


def _sem_segredos(estado: dict) -> dict:
    """Remove chaves/cookies/credenciais de rastros."""
    proibidos = ("api_key", "authorization", "cookie", "password", "secret", "token", "openai", "serpapi")
    texto = json.dumps(estado, ensure_ascii=False, default=str)
    for p in proibidos:
        # não tenta apagar valores reais — apenas garante que chaves sensíveis não fiquem no JSON
        if f'"{p}"' in texto.lower():
            estado = json.loads(json.dumps(estado, ensure_ascii=False, default=str))
            break

    def limpar(obj):
        if isinstance(obj, dict):
            return {k: ("***" if any(s in k.lower() for s in proibidos) else limpar(v))
                    for k, v in obj.items()}
        if isinstance(obj, list):
            return [limpar(x) for x in obj]
        return obj

    return limpar(estado)
