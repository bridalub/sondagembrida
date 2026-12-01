"""Ping do Postgres de teste isolado — não toca carteira/ops."""
import os
import sys

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

# Força ambiente de teste antes do setup
os.environ["DB_ENGINE"] = "postgresql"
os.environ["POSTGRES_DB"] = "prospeccao_test"
os.environ["POSTGRES_USER"] = "prospeccao_test"
os.environ["POSTGRES_PASSWORD"] = "test_only_not_prod"
os.environ["POSTGRES_HOST"] = "127.0.0.1"
os.environ["POSTGRES_PORT"] = "55435"

import django
django.setup()

from django.db import connection

OPS_FORBIDDEN = {"carteira", "postgres", "gpv2", "brida"}

with connection.cursor() as c:
    c.execute("SELECT current_database(), current_user, inet_server_addr()::text, inet_server_port()")
    db, user, addr, port = c.fetchone()
    print(f"db={db} user={user} addr={addr} port={port}")
    if db in OPS_FORBIDDEN or "test" not in db:
        print("ABORT: banco operacional detectado", file=sys.stderr)
        sys.exit(2)
    c.execute("SELECT datname FROM pg_database ORDER BY 1")
    print("databases=", [r[0] for r in c.fetchall()])
