"""Live, raw-row reads from production through the server's MCP endpoint.

`POST /api/mcp` (API.md 14.6) is a JSON-RPC endpoint whose tools are all read-only;
`query_read_only_sql` runs one SELECT against the server's table allowlist, which
covers every person table (KIN_DATA, ASSOC_DATA, POSTED_TO_OFFICE_DATA, ...) and
MERGED_PERSON_DATA. It is the only live source of *raw* rows: `/cbdbapi/person` is a
display format and `/api/v2/get` needs a row's full key before it can return it.

What it is for here: replacing the weekly snapshot's copy of a person's rows with
what production holds now, so that a plan is made from current data rather than
from a build that may predate writes made since - including this agent's own.

Rules this module keeps:

* Every call goes through `HttpClient` (AGENTS.md rule 2): rate-limited, audited.
* SQL is built here from table and column names this module names itself and from
  integer ids only (`_ints` refuses anything else), so nothing a sheet or a server
  response says can reach the SQL text.
* A read is complete or it fails. Pages are ordered by the table's key, wrapped in
  the query itself (`ORDER BY ... LIMIT ... OFFSET ...`, which MySQL honours inside a
  derived table, unlike a bare ORDER BY), and the total is checked against a COUNT
  taken before paging and again after it; a mismatch or a repeated row (the data
  moved under the pages) is retried once and then raised. A partial read would be a
  plan that silently leaves a row behind.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Iterable

MCP_PATH = "/api/mcp"
PAGE = 100  # the server's max_limit (config mcp.cbdb.max_limit)
ID_CHUNK = 200  # ids per IN (...) list

# Tables a person's own rows live in, and the column(s) that name a person in them.
# The key orders pages; it must be the table's full primary key so the order is total.
PERSON_TABLES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "BIOG_MAIN": (("c_personid",), ("c_personid",)),
    "ALTNAME_DATA": (("c_personid",), ("c_personid", "c_alt_name_chn", "c_alt_name_type_code")),
    "BIOG_ADDR_DATA": (("c_personid",), ("c_personid", "c_addr_id", "c_addr_type", "c_sequence")),
    "ENTRY_DATA": (("c_personid", "c_kin_id", "c_assoc_id"),
                   ("c_personid", "c_entry_code", "c_sequence", "c_kin_code", "c_assoc_code",
                    "c_kin_id", "c_year", "c_assoc_id", "c_inst_code", "c_inst_name_code")),
    "STATUS_DATA": (("c_personid",), ("c_personid", "c_sequence", "c_status_code")),
    "BIOG_TEXT_DATA": (("c_personid",), ("c_personid", "c_textid", "c_role_id")),
    "BIOG_SOURCE_DATA": (("c_personid",), ("c_personid", "c_textid", "c_pages")),
    "KIN_DATA": (("c_personid", "c_kin_id"), ("c_personid", "c_kin_id", "c_kin_code")),
    "ASSOC_DATA": (("c_personid", "c_assoc_id", "c_kin_id", "c_assoc_kin_id",
                    "c_tertiary_personid", "c_assoc_claimer_id"),
                   ("c_personid", "c_assoc_code", "c_assoc_id", "c_kin_code", "c_kin_id",
                    "c_assoc_kin_code", "c_assoc_kin_id", "c_text_title", "c_assoc_first_year")),
    "POSTED_TO_OFFICE_DATA": (("c_personid",), ("c_office_id", "c_posting_id")),
    "POSTED_TO_ADDR_DATA": (("c_personid",), ("c_posting_id", "c_office_id", "c_addr_id")),
    "EVENTS_DATA": (("c_personid",), ("c_personid", "c_sequence", "c_event_code")),
    "BIOG_INST_DATA": (("c_personid",), ("c_personid", "c_inst_code", "c_inst_name_code",
                                         "c_bi_role_code")),
    "MERGED_PERSON_DATA": (("c_personid", "c_merged_from_personid"),
                           ("c_personid", "c_merged_from_personid")),
}


# The server's soft-delete marker (BiogMainDeleteHandler::DELETE_MARKER). The weekly
# export leaves such persons out of BIOG_MAIN, and leaves out every row of any other
# table whose person column names one (ExportMysqlToSqlite::excludeSoftDeletedPersons).
# The planner was written against that view - a retired id is "absent", a retired
# keeper is "not in the database" - so the live overlay reproduces it.
DELETED_MARKER = "<待删除>"
_DELETED = f"SELECT c_personid FROM BIOG_MAIN WHERE c_name_chn = '{DELETED_MARKER}'"
# ...except here: a merge record naming a retired id is exactly what the planner looks
# for to tell "already merged into person1" from "merged somewhere else".
KEEP_ROWS_NAMING_DELETED = frozenset({"MERGED_PERSON_DATA"})


class McpError(RuntimeError):
    """The MCP endpoint answered, but not with the rows asked for."""


def _ints(ids: Iterable[Any]) -> list[int]:
    out = []
    for i in ids:
        if isinstance(i, bool) or not isinstance(i, int):
            raise TypeError(f"person ids must be int, got {i!r}")
        out.append(i)
    return sorted(set(out))


class McpReader:
    def __init__(self, client) -> None:
        self._client = client
        self._next_id = 0

    def call_tool(self, name: str, arguments: dict) -> Any:
        self._next_id += 1
        body = self._client.post(
            MCP_PATH,
            json_body={"jsonrpc": "2.0", "id": self._next_id, "method": "tools/call",
                       "params": {"name": name, "arguments": arguments}},
            mutating=False,
        )
        if not isinstance(body, dict) or "error" in body:
            raise McpError(f"{name}: {json.dumps(body, ensure_ascii=False)[:500]}")
        result = body.get("result") or {}
        content = result.get("content") or []
        text = content[0].get("text") if content and isinstance(content[0], dict) else None
        if result.get("isError") or text is None:
            raise McpError(f"{name}: {text or json.dumps(result, ensure_ascii=False)[:500]}")
        try:
            return json.loads(text)
        except ValueError as exc:
            raise McpError(f"{name}: response is not JSON: {text[:200]}") from exc

    def _sql(self, sql: str) -> list[dict]:
        out = self.call_tool("query_read_only_sql", {"sql": sql, "limit": PAGE, "offset": 0})
        rows = out.get("rows") if isinstance(out, dict) else None
        if not isinstance(rows, list):
            raise McpError(f"no rows in response to {sql[:120]}")
        return rows

    def _count(self, table: str, where: str) -> int:
        rows = self._sql(f"SELECT COUNT(*) AS n FROM {table} WHERE {where}")
        return int(rows[0]["n"])

    def select_where(self, table: str, where: str, order: tuple[str, ...]) -> list[dict]:
        """Every row of `table` matching `where` (built by the caller from trusted
        names and ints only), complete or an error.

        "Complete" is as strong as two COUNTs can make it: a row added or removed
        while the pages are read changes the count and the read is retried. One
        add and one delete between the two COUNTs leave it unchanged and can go
        unseen - which is why the merge runner's drift check and read-back, on
        /cbdbapi/person right around each write, still decide what is written."""
        for attempt in (1, 2):
            before = self._count(table, where)
            rows: list[dict] = []
            offset = 0
            while True:
                page = self._sql(f"SELECT * FROM {table} WHERE {where} "
                                 f"ORDER BY {', '.join(order)} LIMIT {PAGE} OFFSET {offset}")
                rows.extend(page)
                if len(page) < PAGE:
                    break
                offset += PAGE
            after = self._count(table, where)
            keys = {json.dumps(r, sort_keys=True, ensure_ascii=False, default=str) for r in rows}
            if before == after == len(rows) and len(keys) == len(rows):
                return rows
        raise McpError(f"{table}: read did not hold still ({before} before, {after} after, "
                       f"{len(rows)} fetched, {len(keys)} distinct)")

    def person_rows(self, table: str, ids: Iterable[int]) -> list[dict]:
        """Every row of `table` naming any of `ids` in any of its person columns, as the
        weekly export would have it: without soft-deleted persons or rows naming one."""
        cols, order = PERSON_TABLES[table]
        ids = _ints(ids)
        if table == "BIOG_MAIN":
            live = f"(c_name_chn IS NULL OR c_name_chn <> '{DELETED_MARKER}')"
        elif table in KEEP_ROWS_NAMING_DELETED:
            live = None
        else:
            # COALESCE: a NULL person column is "names nobody", not "names a deleted one"
            live = "NOT (" + " OR ".join(f"COALESCE({c} IN ({_DELETED}), 0)" for c in cols) + ")"
        seen: dict[str, dict] = {}
        for i in range(0, len(ids), ID_CHUNK):
            part = ",".join(str(x) for x in ids[i:i + ID_CHUNK])
            where = "(" + " OR ".join(f"{c} IN ({part})" for c in cols) + ")"
            if live:
                where += f" AND {live}"
            for r in self.select_where(table, where, order):
                # chunks overlap when a row names ids from two chunks
                seen[json.dumps(r, sort_keys=True, ensure_ascii=False, default=str)] = r
        return list(seen.values())


def overlay_live_rows(db: sqlite3.Connection, reader: McpReader, ids: Iterable[int],
                      progress=None) -> dict[str, int]:
    """Replace, in a writable copy of the snapshot, every row that names one of
    `ids` with what production holds now. Code tables are left as they are.

    `db` must be the in-memory copy (`_indexed_snapshot`), never the snapshot file:
    the file is opened read-only and stays the week's build."""
    ids = _ints(ids)
    counts: dict[str, int] = {}
    for table, (cols, _order) in PERSON_TABLES.items():
        live = reader.person_rows(table, ids)
        local_cols = [r[1] for r in db.execute(f"pragma table_info({table})")]
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            q = ",".join("?" * len(part))
            db.execute(f"delete from {table} where " + " or ".join(f"{c} in ({q})" for c in cols),
                       part * len(cols))
        for r in live:
            use = [c for c in local_cols if c in r]
            db.execute(f"insert into {table} ({', '.join(use)}) values ({', '.join('?' * len(use))})",
                       [r[c] for c in use])
        counts[table] = len(live)
        if progress:
            progress(f"  live {table}: {len(live)} row(s)")
    db.commit()
    return counts
