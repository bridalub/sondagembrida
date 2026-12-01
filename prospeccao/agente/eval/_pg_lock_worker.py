"""Worker isolado para prova de concorrência (spawn). Sem imports Django no topo."""
from __future__ import annotations

import os
import time


def run(pesquisa_id, empresa_id, worker_id, ttl, hold_s, q, db_name, db_port,
        db_user="prospeccao_test", db_password="test_only_not_prod"):
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    os.environ["DB_ENGINE"] = "postgresql"
    os.environ["POSTGRES_DB"] = str(db_name)
    os.environ["POSTGRES_PORT"] = str(db_port)
    os.environ["POSTGRES_HOST"] = "127.0.0.1"
    os.environ["POSTGRES_USER"] = db_user
    os.environ["POSTGRES_PASSWORD"] = db_password
    import django
    django.setup()
    from django.db import connection
    cfg = connection.settings_dict
    name, port = str(cfg.get("NAME")), str(cfg.get("PORT"))
    if name in {"carteira"} or port in {"55434", "55432"}:
        q.put({"worker": worker_id, "fase": "lock", "ok": False, "erro": "ops_db"})
        return
    from prospeccao.agente.harness import bloquear_investigacao, liberar_investigacao
    ok = bloquear_investigacao(
        int(pesquisa_id), int(empresa_id), worker_id=str(worker_id), ttl_segundos=int(ttl))
    q.put({"worker": worker_id, "fase": "lock", "ok": bool(ok), "db": name})
    if ok:
        time.sleep(float(hold_s))
        liberar_investigacao(int(pesquisa_id), int(empresa_id), worker_id=str(worker_id))
        q.put({"worker": worker_id, "fase": "unlock", "ok": True})
