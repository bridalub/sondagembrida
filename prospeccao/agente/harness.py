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
                      tipo: str = "INVESTIGACAO", worker_id: str = "") -> Any:
    """Persiste estado operacional. Não cria segunda carteira.

    Se outro worker detém o lock ativo, recusa a gravação (worker antigo após takeover
    não sobrescreve o trabalho do novo).
    """
    from prospeccao.models import CheckpointAgente
    limpo = _sem_segredos(estado)
    with transaction.atomic():
        obj = (CheckpointAgente.objects.select_for_update()
               .filter(pesquisa=pesquisa, thread_id=thread).first())
        if obj is not None:
            atual = dict(obj.estado or {})
            lock = dict(atual.get("_lock") or {})
            dono = (lock.get("worker_id") or "").strip()
            if lock.get("ativo") and dono and worker_id and dono != worker_id:
                return None  # posse perdida — não sobrescrever
            # preserva lock vigente se o gravador não trouxe _lock
            if "_lock" not in limpo and lock:
                limpo = {**limpo, "_lock": lock}
            CheckpointAgente.objects.filter(pk=obj.pk).update(
                execucao=execucao or obj.execucao,
                empresa=empresa or obj.empresa,
                tipo=tipo or obj.tipo,
                estado=limpo,
                versao_prompt=VERSAO_PROMPT,
                versao_agente=VERSAO_AGENTE,
                atualizado_em=timezone.now())
            obj.refresh_from_db()
            return obj
        obj = CheckpointAgente.objects.create(
            pesquisa=pesquisa, thread_id=thread, execucao=execucao, empresa=empresa,
            tipo=tipo, estado=limpo, versao_prompt=VERSAO_PROMPT, versao_agente=VERSAO_AGENTE)
    return obj


def carregar_checkpoint(pesquisa, thread: str) -> dict | None:
    from prospeccao.models import CheckpointAgente
    obj = CheckpointAgente.objects.filter(pesquisa=pesquisa, thread_id=thread).first()
    return dict(obj.estado) if obj else None


def bloquear_investigacao(pesquisa_id: int, empresa_id: int, *, worker_id: str = "",
                          ttl_segundos: int = 600) -> bool:
    """Evita execução concorrente duplicada da mesma investigação (lock no checkpoint).

    Em PostgreSQL usa SELECT FOR UPDATE. Lock órfão (ttl) pode ser assumido por outro worker.
    """
    from django.db import IntegrityError, transaction
    from prospeccao.models import CheckpointAgente

    tid = thread_id(pesquisa_id, empresa_id)
    agora = timezone.now()
    agora_iso = agora.isoformat()
    ttl = max(1, int(ttl_segundos or 600))
    try:
        with transaction.atomic():
            obj = (CheckpointAgente.objects.select_for_update()
                   .filter(pesquisa_id=pesquisa_id, thread_id=tid).first())
            if obj is not None:
                estado = dict(obj.estado or {})
                lock = estado.get("_lock") or {}
                if lock.get("ativo") and lock.get("em"):
                    try:
                        from datetime import datetime
                        em = datetime.fromisoformat(lock["em"])
                        if timezone.is_naive(em):
                            em = timezone.make_aware(em, timezone.get_current_timezone())
                        idade = (agora - em).total_seconds()
                        mesmo_worker = worker_id and lock.get("worker_id") == worker_id
                        if idade < ttl and not mesmo_worker:
                            return False
                    except Exception:
                        if not (worker_id and lock.get("worker_id") == worker_id):
                            return False
                estado["_lock"] = {"ativo": True, "em": agora_iso, "worker_id": worker_id or "",
                                  "ttl_segundos": ttl, "assumido_em": agora_iso}
                # preserva progresso já salvo ao reassumir
                CheckpointAgente.objects.filter(pk=obj.pk).update(estado=estado, atualizado_em=agora)
                return True
            CheckpointAgente.objects.create(
                pesquisa_id=pesquisa_id, thread_id=tid, tipo="INVESTIGACAO",
                estado={"_lock": {"ativo": True, "em": agora_iso, "worker_id": worker_id or "",
                                 "ttl_segundos": ttl}})
            return True
    except IntegrityError:
        return False


def liberar_investigacao(pesquisa_id: int, empresa_id: int, *, worker_id: str = "") -> None:
    from prospeccao.models import CheckpointAgente
    tid = thread_id(pesquisa_id, empresa_id)
    obj = CheckpointAgente.objects.filter(pesquisa_id=pesquisa_id, thread_id=tid).first()
    if not obj:
        return
    estado = dict(obj.estado or {})
    lock = dict(estado.get("_lock") or {})
    if worker_id and lock.get("worker_id") and lock.get("worker_id") != worker_id:
        return  # outro worker detém o lock
    estado["_lock"] = {"ativo": False, "em": timezone.now().isoformat(),
                       "worker_id": worker_id or lock.get("worker_id") or ""}
    CheckpointAgente.objects.filter(pk=obj.pk).update(estado=estado, atualizado_em=timezone.now())


def estado_grafo_de_checkpoint(estado: dict | None) -> dict:
    """Reconstitui campos do EstadoGrafo a partir do CheckpointAgente (adaptador próprio)."""
    if not estado:
        return {}
    return {
        "passos": list(estado.get("passos") or []),
        "buscas_feitas": int(estado.get("buscas_feitas") or len(estado.get("consultas_feitas") or [])),
        "consultas_feitas": list(estado.get("consultas_feitas") or []),
        "proxima_acao": estado.get("proxima_acao") or "",
        "motivo": estado.get("motivo") or "",
        "pendencia": estado.get("pendencia") or "",
        "concluida": bool(estado.get("concluida")),
        "lacunas": list(estado.get("lacunas") or []),
        "versao_prompt": estado.get("versao_prompt") or VERSAO_PROMPT,
        "motor": estado.get("motor") or VERSAO_AGENTE,
    }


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
