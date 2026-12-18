"""Live raw-row reads through MCP: complete or an error, never partial."""

import json
import re
import sqlite3

import pytest

from cbdb_agent.mcp_read import PAGE, McpError, McpReader, overlay_live_rows


class FakeClient:
    """Answers query_read_only_sql from an in-memory table, like the server would."""

    def __init__(self, rows_by_table, *, grow_after_count=None):
        self.rows = rows_by_table
        self.calls = []
        self.grow_after_count = grow_after_count  # (table, row) appended after 1st COUNT

    def post(self, path, *, json_body, mutating):
        assert path == "/api/mcp" and mutating is False
        args = json_body["params"]["arguments"]
        sql = args["sql"]
        self.calls.append(sql)
        table = re.search(r"FROM (\w+)", sql).group(1)
        ids = {int(x) for x in re.findall(r"\d+", sql.split("WHERE", 1)[1].split("ORDER")[0])}
        cols = re.findall(r"(\w+) IN \(", sql)
        match = [r for r in self.rows.get(table, []) if any(r.get(c) in ids for c in cols)]
        if sql.startswith("SELECT COUNT"):
            out = [{"n": len(match)}]
            if self.grow_after_count and self.grow_after_count[0] == table:
                self.rows[table].append(self.grow_after_count[1])
                self.grow_after_count = None
        else:
            limit, offset = map(int, re.search(r"LIMIT (\d+) OFFSET (\d+)", sql).groups())
            out = match[offset:offset + limit]
        text = json.dumps({"rows": out, "returned_rows": len(out)})
        return {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": text}]}}


def test_pages_until_a_short_page_and_checks_the_count():
    rows = [{"c_personid": 1, "c_kin_id": k, "c_kin_code": 75} for k in range(PAGE + 5)]
    client = FakeClient({"KIN_DATA": rows})
    got = McpReader(client).person_rows("KIN_DATA", [1])
    assert len(got) == PAGE + 5
    pages = [s for s in client.calls if not s.startswith("SELECT COUNT")]
    assert len(pages) == 2 and all("ORDER BY c_personid, c_kin_id, c_kin_code" in s for s in pages)


def test_rows_naming_the_person_in_any_person_column_are_read():
    rows = [{"c_personid": 1, "c_kin_id": 2, "c_kin_code": 75},
            {"c_personid": 3, "c_kin_id": 1, "c_kin_code": 180},
            {"c_personid": 3, "c_kin_id": 4, "c_kin_code": 180}]
    got = McpReader(FakeClient({"KIN_DATA": rows})).person_rows("KIN_DATA", [1])
    assert sorted((r["c_personid"], r["c_kin_id"]) for r in got) == [(1, 2), (3, 1)]


def test_a_read_that_moves_is_retried_and_then_an_error():
    """A row added between the first COUNT and the last page, on both attempts,
    is a read that cannot be trusted to be complete."""
    rows = [{"c_personid": 1, "c_kin_id": 2, "c_kin_code": 75}]
    client = FakeClient({"KIN_DATA": rows},
                        grow_after_count=("KIN_DATA", {"c_personid": 1, "c_kin_id": 9, "c_kin_code": 75}))
    # first attempt: count 1, then the table grows; retry sees 2 consistently
    got = McpReader(client).person_rows("KIN_DATA", [1])
    assert len(got) == 2

    class Always(FakeClient):
        def post(self, path, *, json_body, mutating):
            sql = json_body["params"]["arguments"]["sql"]
            if sql.startswith("SELECT COUNT"):
                self.rows["KIN_DATA"].append({"c_personid": 1, "c_kin_id": len(self.calls) + 100,
                                              "c_kin_code": 75})
            return super().post(path, json_body=json_body, mutating=mutating)

    with pytest.raises(McpError, match="did not hold still"):
        McpReader(Always({"KIN_DATA": list(rows)})).person_rows("KIN_DATA", [1])


def test_only_integer_ids_reach_the_sql():
    reader = McpReader(FakeClient({}))
    with pytest.raises(TypeError):
        reader.person_rows("KIN_DATA", ["1) OR (1=1"])
    with pytest.raises(TypeError):
        reader.person_rows("KIN_DATA", [True])


def test_tool_errors_are_raised_not_read_as_empty():
    class Err:
        def post(self, *a, **k):
            return {"jsonrpc": "2.0", "id": 1,
                    "result": {"isError": True, "content": [{"type": "text", "text": "boom"}]}}

    with pytest.raises(McpError, match="boom"):
        McpReader(Err()).person_rows("KIN_DATA", [1])


def test_overlay_replaces_the_snapshot_rows_of_those_people_only():
    db = sqlite3.connect(":memory:")
    from cbdb_agent.mcp_read import PERSON_TABLES
    for table, (cols, order) in PERSON_TABLES.items():
        names = sorted(set(cols) | set(order) | {"c_notes"})
        db.execute(f"create table {table} ({', '.join(names)})")
    db.execute("insert into KIN_DATA (c_personid, c_kin_id, c_kin_code) values (1, 2, 75)")  # stale
    db.execute("insert into KIN_DATA (c_personid, c_kin_id, c_kin_code) values (5, 6, 75)")  # other
    live = {"KIN_DATA": [{"c_personid": 1, "c_kin_id": 7, "c_kin_code": 75, "c_autogen_notes": None}]}
    overlay_live_rows(db, McpReader(FakeClient(live)), [1])
    assert sorted(db.execute("select c_personid, c_kin_id from KIN_DATA")) == [(1, 7), (5, 6)]


def test_soft_deleted_persons_are_left_out_like_the_weekly_export_does():
    """The planner reads 'absent' for a retired id and 'not in the database' for a
    retired keeper; the live rows must keep that view (ExportMysqlToSqlite)."""
    client = FakeClient({})
    reader = McpReader(client)
    reader.person_rows("BIOG_MAIN", [1])
    reader.person_rows("KIN_DATA", [1])
    reader.person_rows("MERGED_PERSON_DATA", [1])
    main, kin, mpd = (next(s for s in client.calls if f"FROM {t} " in s and "ORDER BY" in s)
                      for t in ("BIOG_MAIN", "KIN_DATA", "MERGED_PERSON_DATA"))
    assert "c_name_chn <> '<待删除>'" in main
    assert "COALESCE(c_personid IN (SELECT c_personid FROM BIOG_MAIN WHERE c_name_chn = '<待删除>'), 0)" in kin
    assert "COALESCE(c_kin_id IN" in kin
    assert "待删除" not in mpd  # a merge record naming a retired id is what the planner needs
