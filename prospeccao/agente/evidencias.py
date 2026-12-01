"""Propostas de campo com rastreio de evidência (não confundir com cadastro consolidado)."""
from __future__ import annotations

import re
from typing import Any

from django.utils import timezone

from carteira.services.normalizacao import digitos_telefone
from prospeccao.agente.estado import PropostaCampo

RE_CNPJ = re.compile(r"\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b")
RE_EMAIL = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
RE_TEL = re.compile(r"(?:\+?55\s*)?(?:\(?\d{2}\)?\s*)?(?:9\s*)?\d{4}[-\s]?\d{4}")
# Alinhado ao leitor de site: wa.me, api.whatsapp.com, whatsapp.com/send (sem JS arbitrário)
RE_WA = re.compile(
    r"(?:wa\.me/|api\.whatsapp\.com/send/?\?[^\"'\s<>]*phone=|"
    r"whatsapp\.com/send/?\?[^\"'\s<>]*phone=|web\.whatsapp\.com/send/?\?[^\"'\s<>]*phone=)\+?(\d{10,15})",
    re.I)


def extrair_deterministico(texto: str, *, url: str = "", fonte: str = "") -> list[PropostaCampo]:
    """Localiza candidatos a telefone, e-mail, CNPJ e WhatsApp sem IA."""
    agora = timezone.now().isoformat()
    propostas: list[PropostaCampo] = []
    t = texto or ""

    for m in RE_CNPJ.finditer(t):
        bruto = m.group(0)
        dig = re.sub(r"\D", "", bruto)
        propostas.append({
            "campo": "cnpj",
            "valor_original": bruto,
            "valor_normalizado": dig,
            "fonte": fonte or url or "texto",
            "trecho": t[max(0, m.start() - 40): m.end() + 40][:180],
            "coletado_em": agora,
            "associacao": "candidato",
            "validacao": "formato",
        })

    for m in re.finditer(r"[a-zA-Z0-9._%+\-*…]{1,64}@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", t):
        email = m.group(0)
        if "*" in email or "…" in email or "..." in email:
            propostas.append({
                "campo": "email_mascarado",
                "valor_original": email,
                "valor_normalizado": "",
                "fonte": fonte or url or "texto",
                "trecho": t[max(0, m.start() - 20): m.end() + 20][:120],
                "coletado_em": agora,
                "associacao": "nao_utilizavel",
                "validacao": "mascarado",
            })
            continue
        propostas.append({
            "campo": "email",
            "valor_original": email,
            "valor_normalizado": email.lower(),
            "fonte": fonte or url or "texto",
            "trecho": t[max(0, m.start() - 20): m.end() + 20][:120],
            "coletado_em": agora,
            "associacao": "candidato",
            "validacao": "formato",
        })

    for m in RE_TEL.finditer(t):
        bruto = m.group(0)
        dig = digitos_telefone(bruto)
        if len(dig) not in (10, 11):
            continue
        propostas.append({
            "campo": "telefone",
            "valor_original": bruto,
            "valor_normalizado": dig,
            "fonte": fonte or url or "texto",
            "trecho": t[max(0, m.start() - 20): m.end() + 20][:120],
            "coletado_em": agora,
            "associacao": "candidato",
            "validacao": "formato",
            "conflito": "",
        })

    for m in RE_WA.finditer(t):
        dig = m.group(1)
        propostas.append({
            "campo": "whatsapp",
            "valor_original": m.group(0),
            "valor_normalizado": dig,
            "fonte": fonte or url or "texto",
            "trecho": t[max(0, m.start() - 10): m.end() + 10][:120],
            "coletado_em": agora,
            "associacao": "candidato",
            "validacao": "link_explicito",
        })

    return propostas


def proposta_segura(p: dict[str, Any], empresa_id: int | None = None) -> PropostaCampo:
    """Normaliza uma proposta sem “consertar” dígitos além da normalização canônica."""
    out: PropostaCampo = {
        "campo": str(p.get("campo") or ""),
        "valor_original": str(p.get("valor_original") or p.get("valor") or ""),
        "valor_normalizado": str(p.get("valor_normalizado") or ""),
        "empresa_id": empresa_id if empresa_id is not None else p.get("empresa_id"),
        "fonte": str(p.get("fonte") or "")[:300],
        "trecho": str(p.get("trecho") or "")[:300],
        "coletado_em": str(p.get("coletado_em") or timezone.now().isoformat()),
        "associacao": str(p.get("associacao") or "candidato"),
        "conflito": str(p.get("conflito") or ""),
        "validacao": str(p.get("validacao") or ""),
    }
    return out
