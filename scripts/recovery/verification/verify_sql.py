import datetime
import json
import pathlib
import subprocess
import time

import argparse

_parser = argparse.ArgumentParser()
_parser.add_argument("--workdir", required=True)
_parser.add_argument("--kubeconfig", required=True)
_arguments = _parser.parse_args()

ROOT = pathlib.Path(_arguments.workdir)
setup = json.loads((ROOT / "connection-setup.json").read_text())
run = json.loads((ROOT / "run.json").read_text())
assert setup["target"] == run["target"]
assert setup["endpoint"] != run["sourceEndpointUnchanged"]
K = ["kubectl", "--kubeconfig", _arguments.kubeconfig, "--request-timeout=60s"]


def sql(statement, readonly=True, timeout=100):
    query = (
        "SET statement_timeout='60s';\n"
        + ("BEGIN READ ONLY;\n" if readonly else "")
        + statement
        + ("\nCOMMIT;" if readonly else "")
    )
    command = K + [
        "exec",
        "-i",
        "-n",
        "barofit-recovery-verification",
        setup["sqlVerifierPod"],
        "--",
        "env",
        "PGCONNECT_TIMEOUT=5",
        "psql",
        "-X",
        "-qAt",
        "--set",
        "ON_ERROR_STOP=1",
        "-h",
        setup["endpoint"],
    ]
    response = subprocess.run(
        command, input=query, text=True, capture_output=True, timeout=timeout
    )
    if response.returncode:
        # SQL that creates the disposable role contains its password; never print stderr.
        raise RuntimeError(
            "SQL verification failed; command output is kept private and not published"
        )
    return [
        json.loads(line)
        for line in response.stdout.splitlines()
        if line.startswith(("{", "["))
    ]


def qi(name):
    return '"' + name.replace('"', '""') + '"'


def literal(value):
    return "'" + value.replace("'", "''") + "'"


for attempt in range(40):
    try:
        connection = sql(
            "SELECT json_build_object('database',current_database(),'serverIp',inet_server_addr(),'tls',ssl,'tlsVersion',version,'cipher',cipher) FROM pg_stat_ssl WHERE pid=pg_backend_pid();"
        )[0]
        assert connection["tls"] is True
        assert connection["serverIp"] in setup["resolvedPrivateIps"]
        first_sql = datetime.datetime.now(datetime.timezone.utc).isoformat()
        break
    except (RuntimeError, subprocess.TimeoutExpired):
        print(
            "Waiting for restored password/TLS connectivity, attempt "
            + str(attempt + 1),
            flush=True,
        )
        time.sleep(10)
else:
    raise SystemExit("No TLS SQL connection to restored copy")

schemas = ["analytics", "coach", "identity", "report", "routine", "workout"]
schema_filter = ",".join(literal(s) for s in schemas)
tables = sql(
    "SELECT coalesce(json_agg(row_to_json(t)),'[]'::json) FROM (SELECT table_schema,table_name FROM information_schema.tables WHERE table_type='BASE TABLE' AND table_schema IN ("
    + schema_filter
    + ") ORDER BY table_schema,table_name) t;"
)[0]
assert set(t["table_schema"] for t in tables) == set(schemas)
counts = []
for table in tables:
    schema, name = table["table_schema"], table["table_name"]
    counts.append(
        "SELECT "
        + literal(schema)
        + " AS schema_name,"
        + literal(name)
        + " AS table_name,count(*)::bigint AS row_count FROM "
        + qi(schema)
        + "."
        + qi(name)
    )
row_counts = sql(
    "SELECT json_agg(row_to_json(t)) FROM (" + " UNION ALL ".join(counts) + ") t;"
)[0]

foreign_keys = sql(
    """
SELECT coalesce(json_agg(row_to_json(t)),'[]'::json) FROM (
 SELECT c.conname, c.convalidated, ns.nspname AS child_schema, child.relname AS child_table,
        pn.nspname AS parent_schema, parent.relname AS parent_table,
        ARRAY(SELECT a.attname FROM unnest(c.conkey) WITH ORDINALITY AS k(attnum,ord) JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.attnum ORDER BY k.ord) AS child_columns,
        ARRAY(SELECT a.attname FROM unnest(c.confkey) WITH ORDINALITY AS k(attnum,ord) JOIN pg_attribute a ON a.attrelid=c.confrelid AND a.attnum=k.attnum ORDER BY k.ord) AS parent_columns
 FROM pg_constraint c JOIN pg_class child ON child.oid=c.conrelid
 JOIN pg_namespace ns ON ns.oid=child.relnamespace JOIN pg_class parent ON parent.oid=c.confrelid
 JOIN pg_namespace pn ON pn.oid=parent.relnamespace
 WHERE c.contype='f' AND ns.nspname IN ('analytics','coach','identity','report','routine','workout')
) t;
"""
)[0]
orphan_queries = []
for fk in foreign_keys:
    join = " AND ".join(
        "c." + qi(c) + "=p." + qi(p)
        for c, p in zip(fk["child_columns"], fk["parent_columns"])
    )
    present = " AND ".join("c." + qi(c) + " IS NOT NULL" for c in fk["child_columns"])
    orphan_queries.append(
        "SELECT "
        + literal(fk["conname"])
        + " AS constraint_name,count(*)::bigint AS orphans FROM "
        + qi(fk["child_schema"])
        + "."
        + qi(fk["child_table"])
        + " c LEFT JOIN "
        + qi(fk["parent_schema"])
        + "."
        + qi(fk["parent_table"])
        + " p ON "
        + join
        + " WHERE "
        + present
        + " AND p."
        + qi(fk["parent_columns"][0])
        + " IS NULL"
    )
orphans = (
    sql(
        "SELECT json_agg(row_to_json(t)) FROM ("
        + " UNION ALL ".join(orphan_queries)
        + ") t;"
    )[0]
    if orphan_queries
    else []
)
assert sum(row["orphans"] for row in orphans) == 0
migration_queries = []
for table in tables:
    if table["table_name"] == "flyway_schema_history":
        migration_queries.append(
            "SELECT "
            + literal(table["table_schema"])
            + " AS schema_name,count(*) AS migrations,count(*) FILTER (WHERE NOT success) AS failed,max(installed_rank) AS latest_rank FROM "
            + qi(table["table_schema"])
            + ".flyway_schema_history"
        )
migrations = (
    sql(
        "SELECT json_agg(row_to_json(t)) FROM ("
        + " UNION ALL ".join(migration_queries)
        + ") t;"
    )[0]
    if migration_queries
    else []
)
assert all(row["failed"] == 0 for row in migrations)
result = {
    "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "firstSqlConnectedAt": first_sql,
    "connection": connection,
    "schemas": schemas,
    "tableCount": len(tables),
    "rowCounts": row_counts,
    "totalRows": sum(x["row_count"] for x in row_counts),
    "foreignKeysChecked": len(orphans),
    "orphanRows": 0,
    "foreignKeyResults": orphans,
    "migrations": migrations,
    "userRecordValuesExported": False,
    "readOnlyTransactions": True,
    "sourceDatabaseQueried": False,
}
(ROOT / "sql-verification.json").write_text(json.dumps(result, indent=2))
print(
    json.dumps(
        {
            key: value
            for key, value in result.items()
            if key not in ["rowCounts", "foreignKeyResults", "migrations"]
        }
    ),
    flush=True,
)

credentials = json.loads((ROOT / "private/verification-credentials.json").read_text())
role = "recovery_verify_" + run["run"]
statement = (
    "CREATE ROLE "
    + qi(role)
    + " LOGIN PASSWORD "
    + literal(credentials["appPassword"])
    + ";\nGRANT CONNECT ON DATABASE barofit TO "
    + qi(role)
    + ";\nGRANT USAGE ON SCHEMA routine TO "
    + qi(role)
    + ";\nGRANT SELECT ON ALL TABLES IN SCHEMA routine TO "
    + qi(role)
    + ";\nALTER ROLE "
    + qi(role)
    + " SET default_transaction_read_only=on;\nALTER ROLE "
    + qi(role)
    + " SET search_path=routine,public;"
)
sql(statement, readonly=False)
(ROOT / "readonly-app-role.json").write_text(
    json.dumps(
        {
            "role": role,
            "schema": "routine",
            "selectOnly": True,
            "defaultTransactionReadOnly": True,
            "createdOnRestoredCopyOnly": True,
        },
        indent=2,
    )
)
print("Disposable read-only application role created on restored copy")
