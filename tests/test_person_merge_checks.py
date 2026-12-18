"""The merge planner's fingerprints and reference checks, against the way
/cbdbapi/person actually renders a person (upstream CbdbApiController::sqlPostings
and sqlEntries)."""
from __future__ import annotations

import sqlite3
from collections import Counter

from cbdb_agent.person_merge import (
    Snapshot,
    _incoming_refs,
    fingerprint_from_live,
    fingerprint_from_rows,
    GroupPlan,
)
from cbdb_agent.person_merge_run import op_applied


def _snap() -> Snapshot:
    db = sqlite3.connect(":memory:")
    db.executescript("""
        create table KINSHIP_CODES (c_kincode int, c_kinrel text, c_kin_pair1 int, c_kin_pair2 int);
        create table TEXT_ROLE_CODES (c_role_id int, c_role_desc_chn text);
        create table ASSOC_CODES (c_assoc_code int, c_assoc_pair int, c_assoc_pair2 int);
        create table OFFICE_CODES (c_office_id int);
        create table KIN_DATA (c_personid int, c_kin_id int, c_kin_code int);
        create table ASSOC_DATA (c_personid int, c_assoc_id int, c_assoc_code int, c_kin_id int,
                                 c_assoc_kin_id int, c_tertiary_personid int, c_assoc_claimer_id int,
                                 c_text_title text, c_assoc_first_year int);
        create table ENTRY_DATA (c_personid int, c_kin_id int, c_assoc_id int);
        insert into ASSOC_CODES values (49, 50, null), (50, 49, null), (7, 7, null), (8, null, null);
        insert into OFFICE_CODES values (70569), (70166);
    """)
    return Snapshot(db)


def _rows(**kw) -> dict:
    base = {k: [] for k in ("altnames", "addresses", "entries", "postings", "statuses",
                            "kinship", "associations", "texts", "sources")}
    base.update(kw)
    return base


def _live(entries=(), postings=()) -> dict:
    return {"Package": {"PersonAuthority": {"PersonInfo": {"Person": {
        "BasicInfo": {"ChName": "x"},
        "PersonEntryInfo": {"Entry": list(entries)},
        "PersonPostings": {"Posting": list(postings)},
    }}}}}


def test_a_posting_with_two_addresses_is_one_row_as_the_display_shows_it():
    snap = _snap()
    rows = _rows(postings=[{"c_office_id": 70569, "addrs": {4401, 4569}},
                           {"c_office_id": 70166, "addrs": set()}])
    fp = fingerprint_from_rows(snap, {}, rows)
    assert fp["postings"] == Counter({("70569",): 1, ("70166",): 1})
    live = fingerprint_from_live(_live(postings=[{"OfficeId": "70569", "AddrId": "4401"},
                                                  {"OfficeId": "70166", "AddrId": ""}]))
    assert live["postings"] == fp["postings"]


def test_a_posting_whose_office_is_not_in_office_codes_is_not_expected_on_the_display():
    fp = fingerprint_from_rows(_snap(), {}, _rows(postings=[{"c_office_id": 99999, "addrs": set()}]))
    assert fp["postings"] == Counter()


def test_an_entry_shown_once_per_type_of_its_code_counts_once():
    e = {"EntryCodeId": "173", "RuShiYear": "0", "Source": "s", "Pages": "1", "Notes": "庠生"}
    fp = fingerprint_from_live(_live(entries=[
        dict(e, EntryTypeId="040103"), dict(e, EntryTypeId="0501"),
        {"EntryCodeId": "36", "RuShiYear": "1439", "EntryTypeId": "040101"},
    ]))
    assert fp["entries"] == Counter({("173", ""): 1, ("36", "1439"): 1})


def test_two_real_entries_of_a_two_type_code_still_count_two():
    e = {"EntryCodeId": "173", "RuShiYear": "0"}
    shown = [dict(e, EntryTypeId=t) for t in ("040103", "0501") for _ in range(2)]
    assert fingerprint_from_live(_live(entries=shown))["entries"] == Counter({("173", ""): 2})


OWN = {"c_personid": 485916, "c_assoc_id": 12087, "c_assoc_code": 49,
       "c_text_title": "[n/a]", "c_assoc_first_year": -9999}


def _assoc_doubts(snap, own):
    plan = GroupPlan(keeper=66754, merged=[485916], reason="")
    _incoming_refs(snap, plan, 485916, {66754, 485916}, _rows(associations=own),
                   {"kinship": [], "associations": []})
    return [d for d in plan.doubts if "ASSOC_DATA" in d]


def test_a_second_independent_row_with_the_same_code_is_still_a_reference():
    snap = _snap()
    snap.db.execute("insert into ASSOC_DATA values (12087, 485916, 50, 485916, 485916, null, null, '[n/a]', -9999)")
    snap.db.execute("insert into ASSOC_DATA values (12087, 485916, 50, 485916, 485916, null, null, '某書', 1400)")
    assert _assoc_doubts(snap, [OWN])


def test_a_row_differing_in_text_title_is_not_taken_for_the_mirror():
    snap = _snap()
    snap.db.execute("insert into ASSOC_DATA values (12087, 485916, 50, 485916, 485916, null, null, '某書', -9999)")
    assert _assoc_doubts(snap, [OWN])


def test_no_reverse_code_in_the_code_table_means_no_mirror_is_assumed():
    snap = _snap()
    snap.db.execute("insert into ASSOC_DATA values (12087, 485916, 8, 485916, 485916, null, null, '[n/a]', -9999)")
    assert _assoc_doubts(snap, [dict(OWN, c_assoc_code=8)])


def test_entry_rows_that_are_not_whole_copies_never_match_a_plan():
    e = {"EntryCodeId": "173", "RuShiYear": "0"}
    shown = [dict(e, EntryTypeId="040103"), dict(e, EntryTypeId="0501"), dict(e, EntryTypeId="0501")]
    fp = fingerprint_from_live(_live(entries=shown))["entries"]
    assert ("173", "") not in fp and fp[("?", "173", "")] == 3


def test_the_mirror_of_the_merged_persons_own_association_is_not_a_reference_left_behind():
    snap = _snap()
    # 485916 -> 12087 code 49; the server's mirror under 12087 carries 485916 in both kin columns
    snap.db.execute("insert into ASSOC_DATA values (12087, 485916, 50, 485916, 485916, null, null, '[n/a]', -9999)")
    plan = GroupPlan(keeper=66754, merged=[485916], reason="")
    own = [OWN]
    _incoming_refs(snap, plan, 485916, {66754, 485916}, _rows(associations=own),
                   {"kinship": [], "associations": []})
    assert not [d for d in plan.doubts if "ASSOC_DATA" in d]


def test_a_kin_column_naming_the_merged_person_on_someone_elses_row_is_still_a_doubt():
    snap = _snap()
    snap.db.execute("insert into ASSOC_DATA values (12087, 30000, 7, 485916, 0, null, null, null, null)")
    plan = GroupPlan(keeper=66754, merged=[485916], reason="")
    _incoming_refs(snap, plan, 485916, {66754, 485916}, _rows(), {"kinship": [], "associations": []})
    assert any("ASSOC_DATA.c_kin_id" in d for d in plan.doubts)


def test_a_posting_create_with_two_addresses_needs_one_new_display_row():
    class Op:
        resource, operation, person_id = "postings", "create", 1
        target_pk = {"c_office_id": 70569}
        changes = {"c_addr": [4401, 4569]}
    budget = {"70569": 1}
    assert op_applied(None, None, GroupPlan(keeper=1, merged=[], reason=""), Op(), budget)
    assert budget == {"70569": 0}
