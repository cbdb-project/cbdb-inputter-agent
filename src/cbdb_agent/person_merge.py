"""Plan the merge of duplicate CBDB persons through the `/api/v2/*` endpoints.

A *group* is one row of a 消歧表 (duplicates sheet): a keeper (person1) and one or
more persons to merge into it. The server has no merge operation reachable through
the API, so a merge here is the sequence the centre's own merge script performs
(`MergePreviewController::buildSqlPreview` upstream), expressed as ordinary writes:

* every row the merged person has is either *redundant* (the keeper already says the
  same thing, or more) and is only deleted, or carries something the keeper lacks
  and is copied onto the keeper first (`create`), then deleted;
* a keeper row that a copied row makes redundant ("学政" next to "陕西学政", a 未詳
  alias type next to 字, an association without `c_text_title` next to the same one
  with it) is deleted, so the merge does not leave the duplicate the training calls
  out;
* BIOG_MAIN is merged by filling the keeper's blank fields only - a field both have
  with different values is a doubt, never an overwrite;
* the merged person is soft-deleted (`basicinformation` delete renames it
  `<待删除>`, API.md 4.5) and a MERGED_PERSON_DATA row (keeper <- merged) records the
  merge, with the sheet's reason as its `c_notes`, as the centre's script does.

What this module does NOT do, deliberately: it writes nothing into any person's
`c_notes` (no "[merged ...]" tag - the user's rule), and it never decides a merge on
its own. Every check that can fail (names differ, dynasties differ, conflicting
birth/death years, references it cannot re-point, ...) turns the group into a
*doubt* with the reason, and a doubt is reported, not written.

Planning reads the weekly SQLite snapshot, because only it has the raw rows (the
live `/cbdbapi/person` is a display format). AGENTS.md forbids letting the snapshot
decide what is currently true, so a plan carries a `fingerprint` of what it assumed
each person has, built from the same rows, and `fingerprint_from_live()` builds the
same structure from a live `/cbdbapi/person` read. A group is only written if the two
agree immediately before submission - the live read is what decides, the snapshot
only supplies the bytes to copy.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable

AUDIT = {"c_created_by", "c_created_date", "c_modified_by", "c_modified_date"}
PROVENANCE = {"c_source", "c_pages", "c_notes", "c_secondary_source_notes"}
SENTINEL_STRINGS = {"", "[n/a]", "0000000", "[未詳]", "未詳", "[Missing Data]"}
SENTINEL_INTS = {0, -1, -9999}

# resource key -> (table, columns never compared, columns that hold an address id)
TABLES: dict[str, tuple[str, set[str], set[str]]] = {
    "altnames": ("ALTNAME_DATA", {"c_sequence", "c_alt_name"}, set()),
    "addresses": ("BIOG_ADDR_DATA", {"c_sequence", "c_delete"}, {"c_addr_id"}),
    "entries": ("ENTRY_DATA", {"c_sequence", "c_entry_dy", "c_posting_notes"}, {"c_entry_addr_id"}),
    "statuses": ("STATUS_DATA", {"c_sequence"}, set()),
    "texts": ("BIOG_TEXT_DATA", {"c_year", "c_nh_code", "c_nh_year", "c_range_code"}, set()),
    "sources": ("BIOG_SOURCE_DATA", set(), set()),
    "kinship": ("KIN_DATA", set(), set()),
    "associations": ("ASSOC_DATA", {"c_litgenre_code", "c_assoc_count", "c_sequence"}, {"c_addr_id"}),
    "postings": ("POSTED_TO_OFFICE_DATA", {"c_posting_id", "c_office_id_backup", "c_sequence"}, {"addrs"}),
    "events": ("EVENTS_DATA", {"c_sequence"}, set()),
    "social_institutions": ("BIOG_INST_DATA", set(), set()),
}
# Columns a create cannot carry (no whitelist slot). A non-empty value there would be
# lost by a copy, so it makes the group a doubt instead.
UNCOPYABLE = {
    "texts": {"c_year", "c_nh_code", "c_nh_year", "c_range_code"},
    "entries": {"c_entry_dy"},
    "associations": {"c_litgenre_code"},
    "events": {"c_addr_id"},
}
# Relations: kinship and associations have server-maintained mirror rows under the
# other person, so they are never updated here (an update syncs the whole row onto
# the mirror) - only created and deleted.
RELATIONS = {"kinship": "c_kin_id", "associations": "c_assoc_id"}

BIRTH = ("c_birthyear", "c_by_nh_code", "c_by_nh_year", "c_by_range", "c_by_intercalary",
         "c_by_month", "c_by_day", "c_by_day_gz")
DEATH = ("c_deathyear", "c_dy_nh_code", "c_dy_nh_year", "c_dy_range", "c_dy_intercalary",
         "c_dy_month", "c_dy_day", "c_dy_day_gz", "c_death_age", "c_death_age_range")
FL_EARLY = ("c_fl_earliest_year", "c_fl_ey_nh_code", "c_fl_ey_nh_year", "c_fl_ey_notes")
FL_LATE = ("c_fl_latest_year", "c_fl_ly_nh_code", "c_fl_ly_nh_year", "c_fl_ly_notes")
INDEX_YEAR = ("c_index_year", "c_index_year_type_code", "c_index_year_source_id")
INDEX_ADDR = ("c_index_addr_id", "c_index_addr_type_code")
SINGLE = ("c_ethnicity_code", "c_household_status_code", "c_tribe", "c_choronym_code")
# Different birth/death years within this many years are read as two sources'
# estimates of the same man, and the keeper's value is kept; beyond it, a doubt.
YEAR_TOLERANCE = 10
# Two dynasties whose periods are this many years apart or more cannot be the same
# man's (adjacent ones - 隋/唐, 明/清, 南北朝 vs 北周 - are classification, not identity).
DYNASTY_GAP = 30
# Variant forms opencc's t2s does not fold, seen in the 2026-12 消歧表.
_VARIANTS = str.maketrans({"眞": "真", "愼": "慎", "冑": "胄", "栁": "柳", "葢": "盖", "蓋": "盖", "敱": "敳", "淸": "清", "靑": "青", "說": "说", "爲": "为", "敎": "教", "吿": "告"})


def normalize_name(name: str) -> str:
    s = name.strip().translate(_VARIANTS)
    try:
        import opencc  # optional: without it names must match exactly (stricter)
    except ImportError:
        return s
    global _T2S
    if _T2S is None:
        _T2S = opencc.OpenCC("t2s")
    return _T2S.convert(s).translate(_VARIANTS)


_T2S = None


def missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() in SENTINEL_STRINGS
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value in SENTINEL_INTS
    if isinstance(value, frozenset):
        return not value
    return False


@dataclass
class Op:
    phase: str            # "A" writes onto the keeper, "B" deletes, "C" retires the merged person
    resource: str
    operation: str
    person_id: int
    target_pk: dict[str, Any] | None
    changes: dict[str, Any]
    why: str
    # For an update: the values the plan assumed the target row holds in the fields
    # it writes. Checked live before the group is sent (the snapshot may be stale).
    expect: dict[str, Any] = field(default_factory=dict)


@dataclass
class GroupPlan:
    keeper: int
    merged: list[int]
    reason: str
    ops: list[Op] = field(default_factory=list)
    doubts: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # non-blocking observations
    # Not a doubt: the group is linked to another group by a relation and must wait
    # until that one has landed and a newer snapshot shows it.
    deferred: str | None = None
    # Merged ids that do not exist in BIOG_MAIN (already gone): nothing to move, only
    # the MERGED_PERSON_DATA row is written - the user's instruction of 2026-12-17.
    # Confirmed absent live before writing (drift check), never from the snapshot alone.
    absent: list[int] = field(default_factory=list)
    fingerprints: dict[int, dict] = field(default_factory=dict)
    _deleted_pairs: set = field(default_factory=set)
    # What the keeper should show live once the merge has landed, for the categories
    # that are not relations (whose mirrors make an exact expectation impractical).
    expected_keeper: dict | None = None


class Snapshot:
    def __init__(self, conn: sqlite3.Connection):
        self.db = conn
        self.db.row_factory = sqlite3.Row
        self._parents: dict[int, set[int]] | None = None
        self._dyn: dict | None = None
        self._kinrel = {r[0]: (r[1] or "") for r in conn.execute(
            "select c_kincode, c_kinrel from KINSHIP_CODES")}
        self._role = {r[0]: (r[1] or "") for r in conn.execute(
            "select c_role_id, c_role_desc_chn from TEXT_ROLE_CODES")}
        self._kin_rev = {r[0]: {x for x in r[1:] if x} for r in conn.execute(
            "select c_kincode, c_kin_pair1, c_kin_pair2 from KINSHIP_CODES")}
        self._assoc_rev = {r[0]: {x for x in r[1:] if x} for r in conn.execute(
            "select c_assoc_code, c_assoc_pair, c_assoc_pair2 from ASSOC_CODES")}

    def office_exists(self, office_id) -> bool:
        """In OFFICE_CODES (the snapshot's: an office created since reads as absent,
        which can only make a fingerprint differ, never hide a difference)."""
        if not hasattr(self, "_offices"):
            self._offices = {r[0] for r in self.db.execute("select c_office_id from OFFICE_CODES")}
        return office_id in self._offices

    def rows(self, table: str, where: str, args: tuple) -> list[dict]:
        return [dict(r) for r in self.db.execute(f"select * from {table} where {where}", args)]

    def dynasty_gap(self, a: int, b: int) -> int:
        if self._dyn is None:
            self._dyn = {r[0]: (r[1], r[2], r[3]) for r in self.db.execute(
                "select c_dy, c_start, c_end, c_dynasty_chn from DYNASTIES")}
        ra, rb = self._dyn.get(a), self._dyn.get(b)
        if not ra or not rb or None in ra[:2] or None in rb[:2]:
            return 10 ** 6
        return max(0, max(ra[0], rb[0]) - min(ra[1], rb[1]))

    def dynasty_name(self, d: int) -> str:
        self.dynasty_gap(d, d)
        return f"{d}({self._dyn.get(d, (0, 0, '?'))[2]})"

    def person(self, pid: int) -> dict | None:
        r = self.db.execute("select * from BIOG_MAIN where c_personid=?", (pid,)).fetchone()
        return dict(r) if r else None

    def ancestors(self, addr: int) -> set[int]:
        if self._parents is None:
            self._parents = {}
            for a, b in self.db.execute("select c_addr_id, c_belongs_to from ADDR_BELONGS_DATA"):
                self._parents.setdefault(a, set()).add(b)
        seen: set[int] = set()
        stack = [addr]
        while stack:
            for p in self._parents.get(stack.pop(), ()):
                if p not in seen and p != addr:
                    seen.add(p)
                    stack.append(p)
        return seen

    def person_rows(self, pid: int) -> dict[str, list[dict]]:
        out = {}
        for res, (table, _ign, _addr) in TABLES.items():
            rows = self.rows(table, "c_personid=?", (pid,))
            if res == "postings":
                addrs: dict[int, set] = {}
                for r in self.rows("POSTED_TO_ADDR_DATA", "c_personid=?", (pid,)):
                    if not missing(r["c_addr_id"]):
                        addrs.setdefault(r["c_posting_id"], set()).add(r["c_addr_id"])
                for r in rows:
                    r["addrs"] = frozenset(addrs.get(r["c_posting_id"], ()))
            out[res] = rows
        return out


# ---------------------------------------------------------------------------------
# Row comparison

def _field_rel(snap: Snapshot, col: str, a: Any, b: Any, addr_cols: set[str]) -> str:
    """'eq', 'a' (a says more), 'b' (b says more) or 'x' (they disagree)."""
    ma, mb = missing(a), missing(b)
    if ma and mb:
        return "eq"
    if ma:
        return "b"
    if mb:
        return "a"
    if a == b:
        return "eq"
    if col in addr_cols:
        if col == "addrs":
            if a < b:
                return "b"
            if b < a:
                return "a"
            if len(a) == 1 and len(b) == 1:
                return _field_rel(snap, "c_addr_id", next(iter(a)), next(iter(b)), {"c_addr_id"})
            return "x"
        if a in snap.ancestors(b):
            return "b"  # b is inside a: b is the more specific place
        if b in snap.ancestors(a):
            return "a"
    if isinstance(a, str) and isinstance(b, str) and a.strip() == b.strip():
        return "eq"
    return "x"


def compare(snap: Snapshot, res: str, r1: dict, r2: dict) -> str:
    """Relation of keeper row r1 to merged row r2: 'same', 'r1' (r1 covers r2),
    'r2' (r2 covers r1), 'both' (compatible, each adds something), 'diff'."""
    _table, ignore, addr_cols = TABLES[res]
    cols = (set(r1) | set(r2)) - ignore - AUDIT - PROVENANCE - {"c_personid"}
    if res == "sources":
        cols = {"c_textid", "c_pages", "c_main_source", "c_self_bio"}
    kin_rel = None
    if res == "kinship" and r1.get("c_kin_code") != r2.get("c_kin_code"):
        # Same kin person, codes differ only in how specific they are (子 S vs 次子
        # S2, 兄弟 B vs 兄 B+, 妻 W vs 第一任妻 W1): the specific one says everything
        # the general one does - the training's "長子是A / 兒子是A, delete 兒子".
        k1 = snap._kinrel.get(r1.get("c_kin_code"), "")
        k2 = snap._kinrel.get(r2.get("c_kin_code"), "")
        if _more_specific(k1, k2):
            kin_rel = "r1"
        if _more_specific(k2, k1):
            kin_rel = "kin_r2"
        if kin_rel is None:
            return "diff"
        cols = cols - {"c_kin_code"}
    more1 = more2 = False
    for c in cols:
        rel = _field_rel(snap, c, r1.get(c), r2.get(c), addr_cols)
        if rel == "x":
            return "diff"
        more1 |= rel == "a"
        more2 |= rel == "b"
    if kin_rel == "r1":
        return "r1" if not more2 else "diff"
    if kin_rel == "kin_r2":
        return "kin_r2"
    if not more1 and not more2:
        return "same"
    if more1 and not more2:
        return "r1"
    if more2 and not more1:
        return "r2"
    return "both"


def _more_specific(a: str, b: str) -> bool:
    """Kin relation code `a` is a narrowing of `b` (S1/S2/Sn of S, B+ of B, W1 of W)."""
    import re
    return bool(a and b and a != b and re.fullmatch(re.escape(b) + r"(?:[0-9]+|n|[+-][0-9]*)", a))


def _union(r1: dict, r2: dict) -> dict:
    """r2 (the fuller merged row) with every field it lacks filled from r1 (the
    keeper's row) - except provenance (c_source/c_pages/c_notes...), where the
    keeper's own non-empty value always wins and r2's only fills a blank."""
    out = dict(r2)
    for k, v in r1.items():
        if missing(v):
            continue
        if k in PROVENANCE or missing(out.get(k)):
            out[k] = v
    return out


# ---------------------------------------------------------------------------------
# Payload building

def _pk(res: str, row: dict) -> dict:
    from .models import get_resource_spec
    spec = get_resource_spec(res)
    return {k: row.get(k) for k in spec.pk_fields if k != "c_personid"}


def _create_payload(res: str, row: dict) -> tuple[dict | None, dict]:
    """(target_pk, changes) for creating `row` on its c_personid."""
    from .models import get_resource_spec
    spec = get_resource_spec(res)
    allowed = spec.create_fields
    changes = {}
    for k, v in row.items():
        if k in AUDIT or k == "c_personid" or k in spec.server_assigned_pk_fields:
            continue
        if k == "addrs":
            if v:
                changes["c_addr"] = sorted(v)
            continue
        if k in allowed and v is not None:
            changes[k] = v
    if res == "postings":
        return {"c_office_id": row["c_office_id"]}, {k: v for k, v in changes.items() if k != "c_office_id"}
    pk = {k: changes.pop(k) for k in list(changes) if k in spec.pk_fields}
    for k in spec.pk_fields:
        if k != "c_personid" and k not in pk and k not in spec.server_assigned_pk_fields:
            pk[k] = row.get(k)
    return pk or None, changes


def _delete_pk(res: str, row: dict) -> dict:
    from .models import get_resource_spec
    spec = get_resource_spec(res)
    return {k: row.get(k) for k in spec.pk_fields if k != "c_personid"}


def _describe(res: str, row: dict) -> str:
    keys = {
        "altnames": ("c_alt_name_chn", "c_alt_name_type_code"),
        "addresses": ("c_addr_id", "c_addr_type"),
        "entries": ("c_entry_code", "c_year"),
        "statuses": ("c_status_code",),
        "texts": ("c_textid", "c_role_id"),
        "sources": ("c_textid", "c_pages"),
        "kinship": ("c_kin_id", "c_kin_code"),
        "associations": ("c_assoc_id", "c_assoc_code", "c_text_title"),
        "postings": ("c_office_id", "c_posting_id", "addrs", "c_firstyear"),
        "events": ("c_event_code",),
        "social_institutions": ("c_inst_code", "c_bi_role_code"),
    }[res]
    return f"{res}(" + ", ".join(f"{k}={sorted(row.get(k)) if isinstance(row.get(k), frozenset) else row.get(k)}" for k in keys) + ")"


# ---------------------------------------------------------------------------------
# Fingerprints: what each person has, in a form both the snapshot and the live
# display endpoint can produce. Multisets of display keys per category.

def _s(v: Any) -> str:
    if v is None:
        return ""
    return str(v).strip()


def _yr(v: Any) -> str:
    return "" if missing(v) else _s(v)


def fingerprint_from_rows(snap: Snapshot, person: dict, rows: dict[str, list[dict]]) -> dict:
    fp: dict[str, Any] = {
        "name": _s(person.get("c_name_chn")),
        "birth": _yr(person.get("c_birthyear")),
        "death": _yr(person.get("c_deathyear")),
        "dy": _yr(person.get("c_dy")),
    }
    fp["aliases"] = Counter((_s(r["c_alt_name_type_code"]), _s(r["c_alt_name_chn"])) for r in rows["altnames"])
    fp["addresses"] = Counter((_s(r["c_addr_type"]), _s(r["c_addr_id"])) for r in rows["addresses"])
    fp["entries"] = Counter((_s(r["c_entry_code"]), _yr(r["c_year"])) for r in rows["entries"])
    posts = Counter()
    for r in rows["postings"]:
        # As /cbdbapi/person shows them (CbdbApiController::sqlPostings): one row per
        # POSTED_TO_OFFICE_DATA row however many addresses it has (the address is a
        # LIMIT 1 subquery), and none for an office missing from OFFICE_CODES (an
        # INNER JOIN). Keyed by office only: that one address is arbitrary.
        if snap.office_exists(r["c_office_id"]):
            posts[(_s(r["c_office_id"]),)] += 1
    fp["postings"] = posts
    fp["statuses"] = Counter((_s(r["c_status_code"]),) for r in rows["statuses"])
    fp["kinship"] = Counter((_s(r["c_kin_id"]), _s(r["c_kin_code"])) for r in rows["kinship"])
    fp["associations"] = Counter((_s(r["c_assoc_id"]), _s(r["c_assoc_code"])) for r in rows["associations"])
    fp["texts"] = Counter((_s(r["c_textid"]), snap._role.get(r["c_role_id"], _s(r["c_role_id"]))) for r in rows["texts"])
    fp["sources"] = Counter((_s(r["c_textid"]),) for r in rows["sources"])
    return fp


def _items(node: Any, key: str) -> list[dict]:
    if not node:
        return []
    v = node.get(key) if isinstance(node, dict) else None
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def fingerprint_from_live(body: dict) -> dict:
    p = body["Package"]["PersonAuthority"]["PersonInfo"]["Person"]
    b = p["BasicInfo"]
    fp: dict[str, Any] = {
        "name": _s(b.get("ChName")),
        "birth": _yr(_int_or(b.get("YearBirth"))),
        "death": _yr(_int_or(b.get("YearDeath"))),
        "dy": _yr(_int_or(b.get("DynastyId"))),
    }
    fp["aliases"] = Counter((_s(r.get("AliasTypeId")), _s(r.get("AliasName"))) for r in _items(p.get("PersonAliases"), "Alias"))
    fp["addresses"] = Counter((_s(r.get("AddrTypeId")), _s(r.get("AddrId"))) for r in _items(p.get("PersonAddresses"), "Address"))
    # sqlEntries LEFT JOINs ENTRY_CODE_TYPE_REL, so every entry row is shown once per
    # entry type its code has: divide by that multiplicity, which is the number of
    # distinct types the rows of that code carry.
    entries = _items(p.get("PersonEntryInfo"), "Entry")
    types: dict[str, set] = {}
    for r in entries:
        types.setdefault(_s(r.get("EntryCodeId")), set()).add(_s(r.get("EntryTypeId")))
    shown = Counter((_s(r.get("EntryCodeId")), _yr(_int_or(r.get("RuShiYear")))) for r in entries)
    entries_fp: Counter = Counter()
    for k, n in shown.items():
        mult = max(1, len(types[k[0]]))
        if n % mult:
            # not a whole number of copies: the display is not what this reading of
            # it assumes, so make it differ from any plan rather than round it to one
            entries_fp[("?",) + k] += n
        else:
            entries_fp[k] += n // mult
    fp["entries"] = entries_fp
    fp["postings"] = Counter((_s(r.get("OfficeId")),) for r in _items(p.get("PersonPostings"), "Posting"))
    fp["statuses"] = Counter((_s(r.get("StatusId")),) for r in _items(p.get("PersonSocialStatus"), "SocialStatus"))
    fp["kinship"] = Counter((_s(r.get("KinPersonId")), _s(r.get("KinCode"))) for r in _items(p.get("PersonKinshipInfo"), "Kinship"))
    fp["associations"] = Counter((_s(r.get("AssocPersonId")), _s(r.get("AssocCode"))) for r in _items(p.get("PersonSocialAssociation"), "Association"))
    fp["texts"] = Counter((_s(r.get("TextId")), _s(r.get("Role"))) for r in _items(p.get("PersonTexts"), "Text"))
    fp["sources"] = Counter((_s(r.get("SourceId")),) for r in _items(p.get("PersonSources"), "Source"))
    return fp


def _int_or(v: Any) -> Any:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return v


def fingerprint_diff(expected: dict, live: dict) -> list[str]:
    out = []
    for k in expected:
        a, b = expected[k], live.get(k)
        if isinstance(a, Counter):
            b = b or Counter()
            if a != b:
                out.append(f"{k}: snapshot-only {dict(a - b)} live-only {dict(b - a)}")
        elif a != b:
            out.append(f"{k}: snapshot {a!r} live {b!r}")
    return out


# ---------------------------------------------------------------------------------
# The planner

def plan_group(snap: Snapshot, keeper: int, merged: list[int], reason: str) -> GroupPlan:
    plan = GroupPlan(keeper=keeper, merged=list(merged), reason=reason)
    group = {keeper, *merged}
    kp = snap.person(keeper)
    if kp is None:
        plan.doubts.append(f"person1 {keeper} 不在庫中")
        return plan
    krows = snap.person_rows(keeper)
    plan.fingerprints[keeper] = fingerprint_from_rows(snap, kp, krows)

    # live state of the keeper as the plan sees it: res -> list of (row, origin)
    # origin: "keeper" (exists on the keeper) or "new" (a create this plan makes)
    # slot = [row, origin, op]: origin "keeper" (exists on the keeper) or "new" (a
    # create this plan makes, `op` being that create, so a fuller copy found later
    # can rewrite it in place)
    current: dict[str, list[list]] = {res: [[r, "keeper", None] for r in rows] for res, rows in krows.items()}
    main_updates: dict[str, Any] = {}
    kmain = dict(kp)

    for pid in merged:
        mp = snap.person(pid)
        if mp is None:
            prior = snap.db.execute(
                "select c_personid from MERGED_PERSON_DATA where c_merged_from_personid=?", (pid,)).fetchall()
            others = sorted({r[0] for r in prior} - {keeper})
            if others:
                plan.doubts.append(f"{pid} 不在庫中，且已記錄為併入 {others}（不是 person1）")
            elif prior:
                plan.notes.append(f"{pid} 不在庫中，已有併入 {keeper} 的合併記錄")
            else:
                plan.absent.append(pid)
                plan.notes.append(f"{pid} 已不存在或已軟刪除：直接記入合併記錄（MERGED_PERSON_DATA）")
            continue
        mrows = snap.person_rows(pid)
        plan.fingerprints[pid] = fingerprint_from_rows(snap, mp, mrows)
        _check_same_person(snap, plan, kmain, krows, mp, mrows)
        _merge_main(snap, plan, kmain, mp, main_updates)
        n = snap.db.execute(
            "select count(*) from MERGED_PERSON_DATA where c_merged_from_personid=?", (pid,)).fetchone()[0]
        if n:
            plan.doubts.append(f"{pid} 已有 MERGED_PERSON_DATA 記錄（曾被合併過）")
        n = snap.db.execute(
            "select count(*) from MERGED_PERSON_DATA where c_personid=?", (pid,)).fetchone()[0]
        if n:
            plan.doubts.append(f"{pid} 是先前 {n} 次合併的保留者，退役它會讓那些合併記錄指向 <待删除>")
        _incoming_refs(snap, plan, pid, group, mrows, current)

        for res in ("events", "social_institutions"):
            # only rows the merge would move: the keeper's own are never touched
            if mrows[res]:
                plan.doubts.append(f"{res} 記錄無法經線上讀取核對（drift 檢查看不到），需人工處理")
        for res, rows in mrows.items():
            for r2 in rows:
                _merge_row(snap, plan, res, r2, pid, current, group)

    final = {res: [slot[0] for slot in slots] for res, slots in current.items()}
    fp = fingerprint_from_rows(snap, kmain, final)
    plan.expected_keeper = {k: fp[k] for k in
                            ("aliases", "addresses", "entries", "postings", "statuses", "texts", "sources")}
    if main_updates:
        plan.ops.insert(0, Op("A", "basicinformation", "update", keeper, None, main_updates,
                              "fill keeper's blank BIOG_MAIN fields",
                              expect={k: kp.get(k) for k in main_updates}))
    for pid in merged:
        if snap.person(pid) is None:
            if pid in plan.absent:
                plan.ops.append(Op("C", "merged-person", "create", keeper,
                                   {"c_merged_from_personid": pid},
                                   {"c_notes": reason} if reason else {},
                                   f"record absent {pid} as merged into {keeper}"))
            continue
        plan.ops.append(Op("C", "basicinformation", "delete", pid, None, {}, f"retire {pid}"))
        plan.ops.append(Op("C", "merged-person", "create", keeper,
                           {"c_merged_from_personid": pid},
                           {"c_notes": reason} if reason else {},
                           f"record {pid} merged into {keeper}"))
    return plan


def _merge_row(snap, plan: GroupPlan, res: str, r2: dict, pid: int, current, group) -> None:
    keeper = plan.keeper
    lost = {c: r2[c] for c in UNCOPYABLE.get(res, ()) if not missing(r2.get(c))}

    other = RELATIONS.get(res)
    # The merged person's own row always goes, whatever happens to its content -
    # except the reverse half of a relation between two merged persons of this
    # group, which deleting the first half already removed (the server deletes the
    # mirror row), so a second delete would 404.
    pair = frozenset((pid, r2.get(other))) if other and r2.get(other) in group else None
    if pair is None or (res, pair) not in plan._deleted_pairs:
        plan.ops.append(Op("B", res, "delete", pid, _delete_pk(res, r2), {}, f"remove {pid}'s {_describe(res, r2)}"))
        if pair is not None and plan.keeper not in pair:
            plan._deleted_pairs.add((res, pair))

    cand = dict(r2)
    cand["c_personid"] = keeper
    if other:
        if r2.get(other) in group:
            return  # a relation between two records of the same person: just drop it
        for col in ("c_kin_id", "c_assoc_kin_id") if res == "associations" else ():
            if cand.get(col) in group:
                plan.doubts.append(f"{_describe(res, r2)} 的 {col} 指向本組人物，需人工處理")
                return

    best = None
    for slot in current[res]:
        rel = compare(snap, res, slot[0], cand)
        if rel in ("same", "r1"):
            # keeper already says this (or more): nothing to copy, except provenance
            # the keeper's row lacks
            _fill_provenance(plan, res, slot, cand, pid)
            return
        if rel == "kin_r2":
            # The merged record has the more specific code. Replacing the keeper's
            # row means deleting one mirror and creating another for the same pair,
            # whose order the phases cannot guarantee - left to a person.
            plan.doubts.append(f"{pid} 的 {_describe(res, r2)} 比 person1 的 {_describe(res, slot[0])} 更具體，需人工替換")
            return
        if rel in ("r2", "both") and best is None:
            best = (slot, rel)

    if lost:
        plan.doubts.append(f"{_describe(res, r2)} 有無法經 API 複製的欄位 {lost}")
        return

    if best is None:
        cand = _free_pk(plan, res, cand, current[res])
        if cand is None:
            return
        pk, ch = _create_payload(res, cand)
        op = Op("A", res, "create", keeper, pk, ch, f"copy {pid}'s {_describe(res, r2)}")
        plan.ops.append(op)
        current[res].append([cand, "new", op])
        return

    slot, rel = best
    old, origin, planned = slot
    merged_row = _union(old, cand)
    if origin == "new":
        # replace the create we already planned with the fuller row
        planned.target_pk, planned.changes = _create_payload(res, merged_row)
        planned.why += f" + {pid}'s fuller copy"
        slot[0] = merged_row
        return
    # origin == keeper: the copy supersedes an existing keeper row
    same_pk = res != "postings" and _pk(res, old) == _pk(res, merged_row)
    if same_pk:
        if res in RELATIONS:
            plan.doubts.append(f"{keeper} 的 {_describe(res, old)} 需以 {pid} 的同主鍵記錄補全（關係表不自動更新）")
            return
        diff = {k: v for k, v in merged_row.items()
                if k not in AUDIT and k != "c_personid" and k != "addrs" and old.get(k) != v
                and k in _update_fields(res)}
        if diff:
            plan.ops.append(Op("A", res, "update", keeper, _pk(res, old), diff,
                               f"complete keeper's {_describe(res, old)} from {pid}",
                               expect={k: old.get(k) for k in diff}))
        slot[0] = merged_row
        return
    merged_row = _free_pk(plan, res, merged_row, [s_ for s_ in current[res] if s_ is not slot], key=res)
    if merged_row is None:
        return
    pk, ch = _create_payload(res, merged_row)
    op = Op("A", res, "create", keeper, pk, ch,
            f"copy {pid}'s {_describe(res, r2)} (supersedes keeper's {_describe(res, old)})")
    plan.ops.append(op)
    plan.ops.append(Op("B", res, "delete", keeper, _delete_pk(res, old), {},
                       f"remove keeper's less specific {_describe(res, old)}"))
    slot[0], slot[1], slot[2] = merged_row, "new", op


def _fill_provenance(plan: GroupPlan, res: str, slot: list, cand: dict, pid: int) -> None:
    old, origin, planned = slot
    if res in RELATIONS:
        return  # never update a relation row (the mirror would be rewritten)
    if res == "altnames":
        # the server refuses ANY update of an alias whose bracket-normalised form
        # duplicates another alias of the person (409, "請先手動整理"), which would
        # leave the whole group half-merged for a citation note
        if any(missing(old.get(k)) and not missing(cand.get(k)) for k in PROVENANCE):
            plan.notes.append(f"{pid} 的 {_describe(res, cand)} 有 person1 該別名缺的出處/備注，未補（別名更新易觸發伺服器的正規化重複檢查）")
        return
    from .models import get_resource_spec
    spec = get_resource_spec(res)
    fill = {k: cand[k] for k in PROVENANCE
            if k in spec.update_fields and k not in spec.pk_fields
            and missing(old.get(k)) and not missing(cand.get(k))}
    differing = [k for k in ("c_notes",) if not missing(old.get(k)) and not missing(cand.get(k))
                 and _s(old.get(k)) != _s(cand.get(k))]
    if differing:
        plan.notes.append(f"{pid} 的 {_describe(res, cand)} 備注與 person1 不同，保留 person1 的")
    if not fill:
        return
    new_row = dict(old)
    new_row.update(fill)
    if origin == "new":
        planned.target_pk, planned.changes = _create_payload(res, new_row)
    elif res == "postings":
        plan.ops.append(Op("A", res, "update", plan.keeper, _pk(res, old), fill,
                           f"fill keeper's {_describe(res, old)} provenance from {pid}",
                           expect={k: old.get(k) for k in fill}))
    else:
        plan.ops.append(Op("A", res, "update", plan.keeper, _pk(res, old), fill,
                           f"fill keeper's {_describe(res, old)} provenance from {pid}",
                           expect={k: old.get(k) for k in fill}))
    slot[0] = new_row


def _free_pk(plan: GroupPlan, res: str, row: dict, slots, key: str | None = None) -> dict | None:
    """`row` with a primary key no other keeper row (existing or planned) has. A
    collision on a key with c_sequence moves to the next free sequence; any other
    collision is left to a person (the create would 409)."""
    from .models import get_resource_spec
    spec = get_resource_spec(res)
    if spec.server_assigned_pk_fields:
        return row
    taken = {tuple(_s(s_[0].get(k)) for k in spec.pk_fields if k != "c_personid") for s_ in slots}
    mine = tuple(_s(row.get(k)) for k in spec.pk_fields if k != "c_personid")
    if mine not in taken:
        return row
    if "c_sequence" in spec.pk_fields:
        row = dict(row)
        row["c_sequence"] = 1 + max([s_[0].get("c_sequence") or 0 for s_ in slots] + [0])
        return row
    plan.doubts.append(f"{_describe(res, row)} 與 person1 的既有記錄主鍵相同但內容不同，需人工處理")
    return None


def _update_fields(res: str) -> frozenset:
    from .models import get_resource_spec
    return get_resource_spec(res).update_fields


def _merge_main(snap, plan: GroupPlan, kmain: dict, mp: dict, updates: dict) -> None:
    pid = mp["c_personid"]
    for block in (BIRTH, DEATH, FL_EARLY, FL_LATE, INDEX_YEAR, INDEX_ADDR):
        head = block[0]
        a, b = kmain.get(head), mp.get(head)
        if missing(b):
            continue
        if missing(a):
            for c in block:
                if not missing(mp.get(c)):
                    updates[c] = mp[c]
                    kmain[c] = mp[c]
        elif a != b and head in ("c_birthyear", "c_deathyear"):
            msg = f"{head} 不同：{plan.keeper}={a}，{pid}={b}"
            if abs(a - b) > YEAR_TOLERANCE:
                plan.doubts.append(msg)
            else:
                plan.notes.append(msg + "（保留 person1 的值）")
    for c in SINGLE + ("c_dy",):
        a, b = kmain.get(c), mp.get(c)
        if missing(b):
            continue
        if missing(a):
            updates[c] = b
            kmain[c] = b
        elif a != b:
            if c == "c_dy" and snap.dynasty_gap(a, b) > DYNASTY_GAP:
                plan.doubts.append(f"朝代相距過遠：{plan.keeper}={snap.dynasty_name(a)}，{pid}={snap.dynasty_name(b)}")
            else:
                plan.notes.append(f"{c} 不同，保留 person1 的值：{a}（{pid}={b}）")
    if (kmain.get("c_female") or 0) != (mp.get("c_female") or 0):
        plan.doubts.append(f"性別不同：{plan.keeper}={kmain.get('c_female')}，{pid}={mp.get('c_female')}")
    # BIOG_MAIN.c_notes: the merged person's own note is information about the same
    # man, so it is kept - appended verbatim, exactly as the centre's merge script
    # does, but WITHOUT the "[merged ...]" tag it adds (nothing about the merge goes
    # into a note). The keeper's text stays byte for byte as it was.
    mn = mp.get("c_notes")
    if not missing(mn):
        kn = kmain.get("c_notes")
        if missing(kn):
            updates["c_notes"] = mn
            kmain["c_notes"] = mn
        elif mn.strip() not in kn:
            updates["c_notes"] = kn + "\n" + mn
            kmain["c_notes"] = updates["c_notes"]


def _check_same_person(snap, plan: GroupPlan, kmain, krows, mp, mrows) -> None:
    pid = mp["c_personid"]
    a, b = _s(kmain.get("c_name_chn")), _s(mp.get("c_name_chn"))
    if a != b:
        if normalize_name(a) == normalize_name(b):
            plan.notes.append(f"姓名僅異體/繁簡不同：{plan.keeper} {a} / {pid} {b}（保留 person1 的寫法）")
        else:
            plan.doubts.append(f"姓名不同：{plan.keeper} {a} / {pid} {b}")
    a, b = kmain.get("c_index_year"), mp.get("c_index_year")
    if not missing(a) and not missing(b) and abs(a - b) > 80:
        plan.doubts.append(f"指數年相差 {abs(a - b)} 年：{plan.keeper}={a}，{pid}={b}")
    # same entry code, both dated, no common year and far apart
    ky: dict[int, set] = {}
    for r in krows["entries"]:
        if not missing(r.get("c_year")):
            ky.setdefault(r["c_entry_code"], set()).add(r["c_year"])
    for r in mrows["entries"]:
        y = r.get("c_year")
        if missing(y) or r["c_entry_code"] not in ky:
            continue
        years = ky[r["c_entry_code"]]
        if y not in years and min(abs(y - x) for x in years) > 6:
            plan.doubts.append(f"同一入仕途徑年份不合：{plan.keeper} {sorted(years)} / {pid} {y}（code {r['c_entry_code']}）")


def _repoint_orphan(plan: GroupPlan, res: str, col: str, row: dict, pid: int, current) -> None:
    """Another person's relation row pointing at `pid` with no reverse row under
    `pid` (so deleting `pid`'s own rows will not remove it). Re-point it at the
    keeper: a copy under the other person (the server then creates the keeper's
    mirror), then delete the original - unless the keeper already has a relation
    of that kind with that person, in which case the original only goes."""
    other = row["c_personid"]
    code_col = "c_kin_code" if res == "kinship" else "c_assoc_code"
    have = any(r[0].get(RELATIONS[res]) == other for r in current[res])
    if not have:
        cand = dict(row)
        cand[col] = plan.keeper
        pk, ch = _create_payload(res, cand)
        plan.ops.append(Op("A", res, "create", other, pk, ch,
                           f"re-point {other}'s {_describe(res, row)} from {pid} to {plan.keeper}"))
    else:
        plan.notes.append(f"{other} 指向 {pid} 的{res}記錄（code {row.get(code_col)}）已由 person1 的既有關係涵蓋，直接刪除")
    plan.ops.append(Op("B", res, "delete", other, _delete_pk(res, row), {},
                       f"remove {other}'s orphan {_describe(res, row)} pointing at {pid}"))


def _incoming_refs(snap: Snapshot, plan: GroupPlan, pid: int, group: set, mrows, current) -> None:
    """References to `pid` from rows that are not its own and are not plain mirrors."""
    own_kin: dict[int, set] = {}
    for r in mrows["kinship"]:
        own_kin.setdefault(r["c_kin_id"], set()).update(snap._kin_rev.get(r["c_kin_code"], set()) or {"*"})
    for r in snap.rows("KIN_DATA", "c_kin_id=?", (pid,)):
        if r["c_personid"] in group:
            continue
        rev = own_kin.get(r["c_personid"], set())
        if not ("*" in rev or r["c_kin_code"] in rev):
            _repoint_orphan(plan, "kinship", "c_kin_id", r, pid, current)
    own_assoc: dict[int, set] = {}
    for r in mrows["associations"]:
        own_assoc.setdefault(r["c_assoc_id"], set()).update(snap._assoc_rev.get(r["c_assoc_code"], set()) or {"*"})
    for r in snap.rows("ASSOC_DATA", "c_assoc_id=?", (pid,)):
        if r["c_personid"] in group:
            continue
        rev = own_assoc.get(r["c_personid"], set())
        if not ("*" in rev or r["c_assoc_code"] in rev):
            _repoint_orphan(plan, "associations", "c_assoc_id", r, pid, current)
    for table, cols in (("ASSOC_DATA", ("c_kin_id", "c_assoc_kin_id", "c_tertiary_personid", "c_assoc_claimer_id")),
                        ("ENTRY_DATA", ("c_kin_id", "c_assoc_id"))):
        mirrors = _own_assoc_mirrors(snap, pid, mrows["associations"]) if table == "ASSOC_DATA" else set()
        for c in cols:
            refs = snap.rows(table, f"{c}=? and c_personid<>?", (pid, pid))
            if c in ("c_kin_id", "c_assoc_kin_id"):
                # The server writes the forward person's id into both kin columns of
                # every association mirror row. A mirror of one of pid's own rows goes
                # when that row is deleted, so it is not a reference left behind.
                refs = [r for r in refs if _assoc_key(r) not in mirrors]
            n = len(refs)
            if n:
                plan.doubts.append(f"{table}.{c} 有 {n} 條其他人的記錄指向 {pid}，無法經 API 改指")


def _assoc_key(r: dict) -> tuple:
    return tuple(r.get(k) for k in ("c_personid", "c_assoc_id", "c_assoc_code", "c_kin_id",
                                    "c_assoc_kin_id", "c_text_title", "c_assoc_first_year"))


def _own_assoc_mirrors(snap: Snapshot, pid: int, own: list[dict]) -> set[tuple]:
    """Keys of the rows that are the server's mirrors of pid's own association rows.

    A mirror of pid -> X (code c) is X's row with c_assoc_id = pid, a code the code
    table names as c's reverse (no guessing when it names none), pid in both kin
    columns (RelationshipMirrorService writes the forward person there), and the same
    text title and first year. Each own row accounts for at most one mirror, so a
    second, independent row of X's to pid still counts as a reference."""
    found: set[tuple] = set()
    for o in own:
        rev = snap._assoc_rev.get(o["c_assoc_code"], set())
        if not rev:
            continue
        for r in snap.rows("ASSOC_DATA", "c_personid=? and c_assoc_id=?", (o["c_assoc_id"], pid)):
            k = _assoc_key(r)
            if (k not in found and r["c_assoc_code"] in rev and r.get("c_kin_id") == pid
                    and r.get("c_assoc_kin_id") == pid
                    and r.get("c_text_title") == o.get("c_text_title")
                    and r.get("c_assoc_first_year") == o.get("c_assoc_first_year")):
                found.add(k)
                break
    return found


def plans_to_ops_by_phase(plans: Iterable[GroupPlan]) -> dict[str, list[tuple[GroupPlan, Op]]]:
    out: dict[str, list] = {"A": [], "B": [], "C": []}
    for p in plans:
        for op in p.ops:
            out[op.phase].append((p, op))
    return out


def link_groups(snap: Snapshot, plans: dict[str, GroupPlan]) -> None:
    """Defer groups tied to another group by a relation that touches a merged id.

    Group G1 copying `keeper1 -> X` where X is retired by G2 (or G2 deleting a row
    whose mirror G1 also deletes) cannot both be planned from one snapshot: whichever
    lands second works from rows the first has changed. So in each linked cluster the
    first runnable group (sheet order) goes now and the rest are deferred, to be
    re-planned from a snapshot taken after it landed."""
    owner: dict[int, tuple[str, bool]] = {}
    for g, p in plans.items():
        owner[p.keeper] = (g, False)
        for m in p.merged:
            owner[m] = (g, True)
    parent = {g: g for g in plans}

    def find(g):
        while parent[g] != g:
            parent[g] = parent[parent[g]]
            g = parent[g]
        return g

    ids = list(owner)
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        q = ",".join("?" * len(part))
        pairs = list(snap.db.execute(
            f"select c_personid, c_kin_id from KIN_DATA where c_personid in ({q}) or c_kin_id in ({q})", part + part))
        for col in ("c_assoc_id", "c_kin_id", "c_assoc_kin_id"):
            pairs += list(snap.db.execute(
                f"select c_personid, {col} from ASSOC_DATA where c_personid in ({q}) or {col} in ({q})", part + part))
        for a, b in pairs:
            if a in owner and b in owner:
                (ga, ma), (gb, mb) = owner[a], owner[b]
                if ga != gb and (ma or mb):
                    parent[find(ga)] = find(gb)
    clusters: dict[str, list[str]] = {}
    for g in plans:
        clusters.setdefault(find(g), []).append(g)
    order = {g: i for i, g in enumerate(plans)}
    for members in clusters.values():
        if len(members) < 2:
            continue
        members.sort(key=order.get)
        runnable = [g for g in members if not plans[g].doubts]
        first = runnable[0] if runnable else None
        for g in members:
            if g != first and not plans[g].doubts:
                plans[g].deferred = (f"與 {', '.join(m for m in members if m != g)} 有親屬/社會關係相連；"
                                     f"待 {first} 合併落地後以新快照重新規劃")
