"""Initialize a private workstation trial. Local PostgreSQL listens on loopback only."""

import json
import os
import secrets
import subprocess as sp
import sys
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

root = Path(__file__).resolve().parents[2]
rt = root / ".trial"
rt.mkdir(exist_ok=True)
conf = rt / "config.json"
if not conf.exists():
    port = int(os.environ.get("PILOT_LOCAL_PG_PORT", "55447"))
    if not 1 <= port <= 65535:
        sys.exit("Choose a valid PostgreSQL port")
    config = dict(
        PILOT_SECRET=secrets.token_urlsafe(48),
        PGUSER="pilotdb",
        PGPASSWORD=secrets.token_urlsafe(32),
        PGDATABASE="puchuang",
        PGHOST="127.0.0.1",
        PGPORT=str(port),
        PILOT_HOSTS="localhost,127.0.0.1",
    )
    conf.write_text(json.dumps(config), encoding="utf8")
c = json.loads(conf.read_text(encoding="utf8"))


def db(name):
    return make_conninfo(
        dbname=name,
        user=c["PGUSER"],
        password=c["PGPASSWORD"],
        host=c["PGHOST"],
        port=c["PGPORT"],
        connect_timeout=2,
    )


bin = rt / "pg-bin/package/native/bin"
data = rt / "pgdata"
if not (data / "PG_VERSION").exists():
    if not (bin / "initdb.exe").exists():
        sys.exit("PostgreSQL native binaries missing. See pilot/README.md.")
    pwfile = rt / "pg-init.tmp"
    try:
        pwfile.write_text(c["PGPASSWORD"] + "\n", encoding="ascii")
        sp.run(
            [
                str(bin / "initdb.exe"),
                "-D",
                str(data),
                "-U",
                c["PGUSER"],
                "--auth=scram-sha-256",
                "--encoding=UTF8",
                "--locale=C",
                "--pwfile=" + str(pwfile),
            ],
            check=True,
        )
    finally:
        pwfile.unlink(missing_ok=True)
try:
    with psycopg.connect(db("postgres")):
        pass
except psycopg.OperationalError:
    if sp.run([str(bin / "pg_ctl.exe"), "-D", str(data), "status"], capture_output=True).returncode == 0:
        sys.exit(
            "PostgreSQL is already running but the current process cannot connect. Check local permissions, credentials and port."
        )
    sp.run(
        [
            str(bin / "pg_ctl.exe"),
            "-D",
            str(data),
            "-l",
            str(rt / "postgres.log"),
            "-o",
            "-p " + c["PGPORT"] + " -h 127.0.0.1",
            "-w",
            "start",
        ],
        check=True,
    )
with psycopg.connect(db("postgres"), autocommit=True) as conn:
    if not conn.execute("select 1 from pg_database where datname=%s", (c["PGDATABASE"],)).fetchone():
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(c["PGDATABASE"])))
print("PostgreSQL ready at loopback port " + c["PGPORT"])
