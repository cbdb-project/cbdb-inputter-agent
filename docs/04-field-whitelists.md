# Per-Resource Field Whitelists

Status: implemented (`src/cbdb_agent/models.py`, Milestone 3 — see
`docs/02-review-log.md`; all 13 resources cross-checked field-by-field against
the target repo during review). Read directly from
`cbdb-online-main-server`'s `app/Services/Mutations/*Handler.php` and
`app/Support/CompositePrimaryKey.php` on 2026-07-08 (see brief's caveat: this is a
snapshot, re-verify against the live repo before trusting it for anything
security-critical). This is the source of truth `models.py` (Milestone 3) should
encode — one dataclass/whitelist per resource, matching this document exactly.

⚠️ **Re-verified 2026-09-04 against upstream `b2df35f5`, and three of these lists were
wrong** — which supersedes the "all 13 resources cross-checked field-by-field against the
target repo" claim in the paragraph above. That cross-check happened and was faithful; it
just could not catch this, because **the handler source it checked against was itself
wrong**. `basicinformation`, `altnames` and `texts` between them named **11 fields that
are not columns in the database at all**, and `basicinformation` was missing six that
are. Those names sat in upstream's own whitelists — which is where this document was
transcribed from — until `8a3c9f04` (2026-08, the `altnames`/`texts` six) and `b1f4bf44`
(2026-09-04, the `basicinformation` five) removed them.

While upstream shared the phantom, sending one was **not** a silent drop: a field inside
the server's whitelist that is not a column survives every filter and fails at the
`INSERT`, so the caller got a **`500` that echoed the SQL plus the host and database
name**. After upstream's cleanup the same field is silently dropped on
`basicinformation` (`200 ok:true`, value missing) and rejected with
`422 disallowed_fields` on `altnames`/`texts`. Each affected section carries a ⚠️ note;
the full account is in `docs/07-api-md-digest.md` §3.1. Lesson worth keeping: check a
field name against a real **column list** (e.g. `pragma table_info` on the weekly SQLite
snapshot), not only against the handler that claims to accept it.

General mechanics shared by every "person subresource" handler (everything except
`basicinformation`, `possessions`, `postings`/`offices`, and `sources`, which have
their own quirks noted below):
- Create/update reject any `changes` key not in that handler's `allowedFields()` →
  server-side `422 disallowed_fields`. Our client-side whitelist in `models.py` should
  mirror this exactly so we fail fast with a clearer message (per
  `01-implementation-plan.md` §6).
- Delete only needs `target.pk` matching the resource's key columns — no body
  whitelist.
- `target.pk` is validated against `CompositePrimaryKey::SCHEMAS[TABLE]` (exact
  required key set).

## Quick-reference table

| Resource | Accepted `resource` aliases | PK fields (count) | Extra create-only fields vs. update | PK server-assigned? |
|---|---|---|---|---|
| basicinformation | `basicinformation`, `biogmain`, `biog_main` | `c_personid` (1) | `c_name*` fields immutable on update (see §1) | No — client-supplied `c_personid` |
| altnames | `altnames`, `altname`, `altname_data` | 3 | `c_personid` | No |
| addresses | `addresses`, `address`, `biog_addr_data` | 4 | `c_personid` | No |
| entries | `entries`, `entry`, `entry_data` | 10 | `c_personid` | No |
| statuses | `statuses`, `status`, `status_data` | 3 | `c_personid` | No |
| events | `events`, `event`, `events_data` | 3 | `c_personid` | No (`c_addr_id` via side table) |
| associations | `associations`, `association`, `assoc_data` | 9 | `c_personid` | No |
| kinship | `kinship`, `kin`, `kin_data` | 3 | `c_personid` | No |
| possessions | `possessions`, `possession`, `possession_data` | 1 | none (same list) | **Yes** — `c_possession_record_id` |
| texts | `texts`, `text`, `biog_text_data`, `text_data` | 3 | `c_personid` | No |
| postings / offices | `postings`, `posting`, `posted_to_office_data` (⚠️ server also accepts `offices`, but our client deliberately doesn't — see §11) | 2 | none (same list, incl. `c_office_id`) | **Yes** — `c_posting_id` |
| social_institutions | create/delete: + `socialinst`; **update: missing `socialinst`, see §12** | 4 | `c_personid` | No |
| sources | create/update: `sources` only; **delete also accepts `source`, `biog_source_data`** | 3 (`c_pages` optional) | none (identical create/update list) | No, but `c_textid`/`c_pages` re-keyable |
| office ⚠️ | **`office` only** — never `offices` (postings wins server-side, and the alias would route a routine posting through this whitelist); see §15 | 1 | none (identical create/update list) | **Yes** on create — `c_office_id`; known value on update |

**⚠️ Bug/gap in the target system to design around (§12):** the `social_institutions`
update handler's alias list is `['social_institutions', 'social_institution',
'biog_inst_data']` — it does **not** accept `socialinst`, unlike its create/delete
counterparts. `mutation_api.py`'s `update_social_institution()` wrapper must send
`resource: "social_institutions"` (or `"biog_inst_data"`), never `"socialinst"`, or
the update call will 404/mismatch. Worth flagging upstream to the CBDB team, but our
client should route around it either way.

**⚠️ Two resources have a server-assigned PK component**, unlike the general rule
that IDs are client-assigned (`AGENTS.md` rule 6 is specifically about `c_personid`,
which is still always client-assigned for `basicinformation` — this is a *different*
ID on a *different* table):
- `possessions`: `c_possession_record_id` is server-assigned (max+1) — never send it
  in `target.pk` on create.
- `postings`/`offices`: `c_posting_id` is server-assigned (max+1) — client supplies
  only `c_office_id` in `changes`; `target.pk` is only fully known after the server
  responds.

`person_id.py` / `mutation_api.py` must special-case these two: don't run the
generic "allocate then validate ID" logic from brief §3 for them, and read the
server's response to learn the assigned ID before referencing that row again in the
same batch.

## 1. basicinformation (`BIOG_MAIN`)

- PK: `c_personid`.
- **Create** whitelist (`BiogMainCreateHandler.php` `ALLOWED_FIELDS`): `c_personid`,
  `c_name_chn`, `c_name`, `c_name_proper`, `c_name_rm`, `c_surname_chn`,
  `c_mingzi_chn`, `c_surname`, `c_mingzi`, `c_surname_proper`, `c_mingzi_proper`,
  `c_surname_rm`, `c_mingzi_rm`, `c_female`, `c_index_year`, `c_index_year_type_code`,
  `c_index_year_source_id`, `c_index_addr_id`, `c_index_addr_type_code`, `c_dy`,
  `c_by_intercalary`, `c_birthyear`, `c_by_nh_code`, `c_by_nh_year`, `c_by_range`,
  `c_by_month`, `c_by_day`, `c_by_day_gz`, `c_dy_intercalary`, `c_deathyear`,
  `c_dy_nh_code`, `c_dy_nh_year`, `c_dy_range`, `c_dy_month`, `c_dy_day`,
  `c_dy_day_gz`, `c_death_age`,
  `c_death_age_range`, `c_fl_earliest_year`, `c_fl_ey_nh_code`, `c_fl_ey_nh_year`,
  `c_fl_ey_notes`, `c_fl_latest_year`, `c_fl_ly_nh_code`, `c_fl_ly_nh_year`,
  `c_fl_ly_notes`, `c_ethnicity_code`, `c_household_status_code`, `c_tribe`,
  `c_choronym_code`, `c_notes` (51 fields). Blocked always:
  `c_created_by`/`c_created_date`/`c_modified_by`/`c_modified_date`.
  - ⚠️ **Corrected 2026-09-04.** This list previously named `c_by_yymm`,
    `c_by_yymm_day`, `c_dy_yymm`, `c_dy_yymm_day` and `c_self_bio`. **None of those is
    a `BIOG_MAIN` column** — the real month/day columns are `c_by_month`, `c_by_day`,
    `c_dy_month`, `c_dy_day`, and `c_self_bio` was dropped from `BIOG_MAIN` in
    migration `2026_03_13` (a column of that name survives only on
    `BIOG_SOURCE_DATA`, see §13). They were wrong in *upstream's own* whitelist too
    until `b1f4bf44` removed them, and this list was transcribed from the version that
    still had them. Sending one produced a **`500` echoing the SQL, host and database
    name**, not a `422` — the field passed validation, passed the filter, and failed at
    the `INSERT`. The six real
    birth/death columns above (`c_birthyear`, `c_deathyear`, `c_by_month`, `c_by_day`,
    `c_dy_month`, `c_dy_day`) were missing as a direct consequence — the phantom names
    had taken the month/day slots — so recording a birth or death date used to need a
    create followed by an update. See `docs/07-api-md-digest.md` §3.1.
- **Update** whitelist: **the same set minus the five create-only fields**
  (`c_personid`, `c_name_chn`, `c_name`, `c_name_proper`, `c_name_rm`), which become
  **immutable on update** (blocked, not just excluded) — you cannot rename a person via
  `/api/v2/mutate`; all other `BIOG_MAIN` columns are otherwise mutable. Upstream now
  enforces this symmetry mechanically
  (`tests/Feature/MutationCreateUpdateParityTest.php`): anything `mutate` accepts,
  `create` accepts too, so a field on only one side of our two lists is a
  transcription bug rather than a real asymmetry.
- **Delete** is a **soft delete**: sets `c_name_chn = "<待删除>"` and issues an
  `UPDATE`, not a real `DELETE` — the row persists. Writes an `Operation::TYPE_DELETE`
  and an `audit_log` `UPDATE` entry (not `DELETE`).
- `mode: "proposal"` returns `501` for create and delete (person-level create/delete
  is direct-only); update *does* support proposal mode.
- `c_personid` create validation: nonzero, not already taken, and
  `personId - max(existing c_personid) <= 10000`.
- `c_ethnicity_code` → `ETHNICITY_TRIBE_CODES`; `c_choronym_code` → `CHORONYM_CODES`;
  `c_dy` → `DYNASTIES`.

## 2. altnames (`ALTNAME_DATA`)

- PK: `c_personid`, `c_alt_name_chn`, `c_alt_name_type_code` (3-key; a legacy 4-key
  form including `c_sequence` is auto-stripped).
- **Create**: `c_personid`, `c_alt_name_chn`, `c_alt_name_type_code`, `c_alt_name`,
  `c_source`, `c_pages`, `c_notes`, `c_sequence` (8 fields).
- **Update**: identical minus `c_personid` (7 fields).
  - ⚠️ **Corrected 2026-09-04.** Both lists previously also named
    `c_alt_name_pinyin`, `c_alt_name_pinyin2`, `c_alt_name_pinyin3` and
    `c_alt_name_role`. `ALTNAME_DATA` has 12 columns and **none of them is any of
    those four**; they were in upstream's own whitelist by mistake until `8a3c9f04`.
    While the name sat in *both* whitelists, sending one reached the `INSERT` and
    produced a **`500`** echoing the SQL (see the header note); now that upstream has
    removed it, the altname handler's `array_diff` catches it and returns
    `422 disallowed_fields`. Either way it is loud — this is not a silent-drop path.
    See `docs/07-api-md-digest.md` §3.1.
- `c_alt_name_type_code`/`c_source` sentinel-normalized (`-999`/null/`''` → `'0'`).
- Update checks the new `(c_personid, c_alt_name_chn, c_alt_name_type_code)` tuple for
  collision → `409`.

## 3. addresses (`BIOG_ADDR_DATA`)

- PK: `c_personid`, `c_addr_id`, `c_addr_type`, `c_sequence`.
- **Create**: `c_personid`, `c_addr_id`, `c_addr_type`, `c_sequence`, `c_firstyear`,
  `c_lastyear`, `c_notes`, `c_source`, `c_pages`, `c_natal`, `c_fy_nh_code`,
  `c_fy_nh_year`, `c_fy_range`, `c_fy_intercalary`, `c_fy_month`, `c_fy_day`,
  `c_fy_day_gz`, `c_ly_nh_code`, `c_ly_nh_year`, `c_ly_range`, `c_ly_intercalary`,
  `c_ly_month`, `c_ly_day`, `c_ly_day_gz`.
- **Update**: identical minus `c_personid`.
- `c_addr_id`/`c_source` normalized (null/`''`/`-999` → `'0'`).
- Update checks the new `(c_addr_id, c_addr_type, c_sequence)` tuple for collision →
  `409`.

## 4. entries (`ENTRY_DATA`)

- PK (10-key!): `c_personid`, `c_entry_code`, `c_sequence`, `c_kin_code`,
  `c_assoc_code`, `c_kin_id`, `c_year`, `c_assoc_id`, `c_inst_code`,
  `c_inst_name_code`.
- **Create**: all 10 PK fields + `c_entry_addr_id`, `c_source`, `c_pages`, `c_notes`,
  `c_entry_nh_id` (renamed from legacy `c_nianhao_id`), `c_entry_nh_year`,
  `c_entry_range`, `c_exam_rank`, `c_attempt_count`, `c_exam_field`,
  `c_parental_status_code`, `c_age`, `c_posting_notes`.
- **Update**: identical minus `c_personid` (the other 9 PK fields remain mutable in
  the update body since re-keying is allowed here).
- `c_entry_code`/`c_entry_addr_id`/`c_kin_code`/`c_assoc_code`/`c_inst_code`/`c_source`
  sentinel-normalized. `c_entry_nh_id` → `NIAN_HAO`.

## 5. statuses (`STATUS_DATA`)

- PK: `c_personid`, `c_sequence`, `c_status_code`.
- **Create**: `c_personid`, `c_sequence`, `c_status_code`, `c_source`, `c_pages`,
  `c_notes`, `c_supplement`, `c_firstyear`, `c_fy_nh_code`, `c_fy_nh_year`,
  `c_fy_range`, `c_lastyear`, `c_ly_nh_code`, `c_ly_nh_year`, `c_ly_range`.
- **Update**: identical minus `c_personid`.
- `c_status_code`/`c_source` sentinel-normalized.

## 6. events (`EVENTS_DATA`)

- PK: `c_personid`, `c_sequence`, `c_event_code`.
- **Create**: `c_personid`, `c_event_code`, `c_sequence`, `c_source`, `c_pages`,
  `c_notes`, `c_year`, `c_month`, `c_day`, `c_day_ganzhi`, `c_nh_code`, `c_nh_year`,
  `c_yr_range`, `c_intercalary`, `c_role`, `c_event`. **`c_addr_id` is deliberately
  excluded** from this scalar whitelist.
- **Update**: identical minus `c_personid`; `c_addr_id` excluded here too.
- `c_addr_id` (array of address IDs) and `c_addr_cleared` (flag) are pseudo-fields:
  stripped from `changes` before the whitelist check and written instead to the
  `EVENTS_ADDR` side table via `EventStatusRepository::syncEventAddresses`. An
  "address-only" update (only these two pseudo-fields, no scalar `EVENTS_DATA`
  change) takes a separate direct/proposal code path.

## 7. associations (`ASSOC_DATA`) — mirror-relationship resource

- PK (9-key): `c_personid`, `c_assoc_code`, `c_assoc_id`, `c_kin_code`, `c_kin_id`,
  `c_assoc_kin_code`, `c_assoc_kin_id`, `c_text_title`, `c_assoc_first_year`.
- **Create**: 9 PK fields + `c_assoc_last_year`, `c_assoc_fy_nh_code`,
  `c_assoc_fy_nh_year`, `c_assoc_fy_range`, `c_assoc_fy_intercalary`,
  `c_assoc_fy_month`, `c_assoc_fy_day`, `c_assoc_fy_day_gz`, `c_assoc_ly_nh_code`,
  `c_assoc_ly_nh_year`, `c_assoc_ly_range`, `c_assoc_ly_intercalary`,
  `c_assoc_ly_month`, `c_assoc_ly_day`, `c_assoc_ly_day_gz`, `c_source`, `c_pages`,
  `c_notes`, `c_sequence`, `c_assoc_count`, `c_topic_code`, `c_occasion_code`,
  `c_tertiary_personid`, `c_tertiary_type_notes`, `c_assoc_claimer_id`, `c_addr_id`,
  `c_inst_code`, `c_inst_name_code`. **`c_supplement` is explicitly not allowed**
  (`ASSOC_DATA` has no such column).
- **Update**: identical minus `c_personid`.
- **Pseudo-fields** (accepted in `changes`, stripped before validation, used to
  build/refresh the reciprocal row): `c_assocship_pair`, `c_kinship_pair`,
  `c_assoc_kinship_pair`.
- **Mirror handling**: `c_assoc_code` → `ASSOC_CODES` (reverse via `c_assoc_pair`/
  `c_assoc_pair2`); `c_kin_code`/`c_assoc_kin_code` → `KINSHIP_CODES` (reverse via
  `c_kin_pair1`). Create inserts the reciprocal row in the same transaction. Can
  throw `MirrorConflictException` (`409`, existing reverse row diverges — needs
  `meta.force: true`), `MirrorSuspectedException` (`409`, ambiguous candidates), or
  `MirrorIntegrityException` (`422`, no authoritative reverse code, fail-closed).
  Sending only the `*_pair` pseudo-fields (no other change) triggers a
  mirror-repair-only path. `c_text_title` sentinel `'[n/a]'`,
  `c_assoc_first_year` sentinel `'-9999'` — both required, non-empty PK fields.
- Delete also deletes the mirror row (`BiogMainRepository::syncAssocMirrorOnDelete`).

## 8. kinship (`KIN_DATA`) — mirror-relationship resource

- PK: `c_personid`, `c_kin_id`, `c_kin_code`.
- **Create**: `c_personid`, `c_kin_id`, `c_kin_code`, `c_source`, `c_pages`,
  `c_notes`, `c_autogen_notes`. **`c_supplement` explicitly not allowed** (confirmed
  no such column on `KIN_DATA`).
- **Update**: identical minus `c_personid`.
- **Pseudo-field** `c_kinship_pair`: optional override of the reverse relationship
  code, stripped before whitelist validation. If omitted, resolved authoritatively
  via `KINSHIP_CODES.c_kin_pair1`; if provided, must be a legal reverse candidate for
  the forward `c_kin_code` or `422`.
- Same `Mirror*` exception family as associations (`409`/`422`); same "pair-only"
  update shortcut. Update preserves the existing mirror code when the client omits an
  override and the forward code is unchanged.
- Delete also deletes the mirror row (`BiogMainRepository::syncKinMirrorOnDelete`,
  supports `meta.force` for multi-candidate deletion).

## 9. possessions (`POSSESSION_DATA`) — server-assigned surrogate PK

- PK: `c_possession_record_id` (single field, **server-assigned**, max+1 — never
  send it on create; the class doesn't even use the generic person-subresource base
  classes, since it has no `c_personid` in its PK).
- **Create/update share the same field list** (a legacy phantom-field cleanup removed
  `c_supplement`/`c_measure_value`/`c_firstyear`/`c_lastyear`, which don't exist on
  this table): `c_sequence`, `c_possession_act_code`, `c_possession_desc`,
  `c_possession_desc_chn`, `c_quantity`, `c_measure_code`, `c_possession_yr`,
  `c_possession_nh_code`, `c_possession_nh_yr`, `c_possession_yr_range`, `c_source`,
  `c_pages`, `c_notes`. Plus pseudo-field `c_addr_id` (array) → `POSSESSION_ADDR`
  side table.
- Create requires `person_id != 0` ("unknown person cannot own possessions").
- `c_source`/`c_measure_code`/`c_possession_act_code` normalized to `'0'` even when
  the key is entirely missing (create semantics: unfilled ⇒ sentinel `0`).
- Delete requires only `target.pk.c_possession_record_id`; server validates the row's
  `c_personid` matches the given `person_id`.

## 10. texts (`BIOG_TEXT_DATA`)

- Resource aliases: `texts`, `text`, `biog_text_data`, `text_data` (4 aliases; two of
  them — `text_data` and `biog_text_data` — map to the same table).
- PK: `c_personid`, `c_textid`, `c_role_id`.
- **Create**: `c_personid`, `c_textid`, `c_role_id`, `c_source`, `c_pages`,
  `c_notes` (6 fields).
- **Update**: identical minus `c_personid` (5 fields).
  - ⚠️ **Corrected 2026-09-04.** Both lists previously also named `c_supplement` and
    `c_text_year`. `BIOG_TEXT_DATA` has **neither** column — `c_supplement` is real on
    `STATUS_DATA` (§5) and `c_text_year` is real on `TEXT_CODES` (§14), which is what
    made them look plausible. Same loud failure mode as the `altnames` case: this
    handler pair validates its whitelist, so sending one was a
    `422 disallowed_fields`, **not** a silent drop — `texts` is not on `API.md`
    §4.6's silent-drop list. See `docs/07-api-md-digest.md` §3.1.
- Four real `BIOG_TEXT_DATA` columns are outside the whitelist and **the server does not
  accept them either**: `c_year`, `c_nh_code`, `c_nh_year`, `c_range_code`. Not a gap on
  our side; noted because `c_year` is the real analogue of the removed `c_text_year`.
- `c_textid`/`c_source` normalized (null/`''` → `'0'`).

## 11. postings / offices (`POSTED_TO_OFFICE_DATA`) — server-assigned surrogate PK

- Resource aliases (server-side, per `PostingMutationHandler`/`*CreateHandler`/
  `*DeleteHandler`): `postings`, `posting`, `offices`, `posted_to_office_data`.
  **⚠️ Our client's `models.py` deliberately does NOT include `"offices"`** in its
  own alias sets, despite the server still accepting it as of 2026-07-17. A new,
  unrelated "office entity" resource (`OFFICE_CODES`/`OFFICE_CODE_TYPE_REL`
  reference-data CRUD, added mid-2026 for managing the office code dictionary
  itself, distinct from a *person's appointment record* in `POSTED_TO_OFFICE_DATA`)
  also claims `"offices"` via its own handler's `supports()`. Server-side
  resolution is first-match-wins by registration order in
  `MutationHandlerRegistry`, and today that order still favors the postings
  handlers — but that's an accident of registration order, not a contract. Always
  use `"postings"` (or `"posting"`/`"posted_to_office_data"`) explicitly; never
  `"offices"`.
- PK: `c_office_id` (client-supplied, required, references `OFFICE_CODES`),
  `c_posting_id` (**server-assigned**, max+1).
- **Create/update share the same field list** (unlike most resources, `c_office_id`
  IS included and mutable in the update body — re-keying is allowed): `c_office_id`,
  `c_sequence`, `c_source`, `c_pages`, `c_notes`, `c_firstyear`, `c_fy_nh_code`,
  `c_fy_nh_year`, `c_fy_range`, `c_fy_intercalary`, `c_fy_month`, `c_fy_day`,
  `c_fy_day_gz`, `c_lastyear`, `c_ly_nh_code`, `c_ly_nh_year`, `c_ly_range`,
  `c_ly_intercalary`, `c_ly_month`, `c_ly_day`, `c_ly_day_gz`, `c_appt_code`,
  `c_assume_office_code`, `c_dy`, `c_inst_code`, `c_inst_name_code`,
  `c_office_category_id`. Plus pseudo-field `c_addr` (array) → `POSTED_TO_ADDR_DATA`.
- `c_office_id` required and non-empty on create (`422` if missing).
- Changing `c_office_id` during update triggers address migration; can surface as a
  `409`. `c_appt_code` is `NOT NULL` (null/`''`/`-999` → `0`, references
  `APPOINTMENT_CODES`). `c_source` normalized fully to `'0'`.

## 12. social_institutions (`BIOG_INST_DATA`)

- Resource aliases — **create/delete**: `social_institutions`, `social_institution`,
  `socialinst`, `biog_inst_data`. **Update: `social_institutions`,
  `social_institution`, `biog_inst_data` only — `socialinst` is missing.** See the
  ⚠️ callout above the per-resource sections; `mutation_api.py`'s update wrapper must
  not send `"socialinst"`.
- PK: `c_personid`, `c_inst_code`, `c_inst_name_code`, `c_bi_role_code`.
- **Create**: `c_personid`, `c_inst_code`, `c_inst_name_code`, `c_bi_role_code`,
  `c_source`, `c_pages`, `c_notes`, `c_bi_begin_year`, `c_bi_by_nh_code`,
  `c_bi_by_nh_year`, `c_bi_by_range`, `c_bi_end_year`, `c_bi_ey_nh_code`,
  `c_bi_ey_nh_year`, `c_bi_ey_range`.
- **Update**: identical minus `c_personid`.
- `c_bi_role_code`/`c_source` sentinel-normalized. `c_inst_code`/`c_inst_name_code`
  reference social-institution type/name code tables.
- **Confirmed live (Milestone 7): `GET /api/v2/get`'s alias list is separately
  defined and different again** — `app/Services/Mutations/MutationReadService.php`
  accepts `social_institutions`, `socialinstitution` (no underscore — not the same
  string as the write-side `social_institution`), `social_institution`,
  `biog_inst_data` for reads. It does not accept `socialinst` either. Always pass
  the canonical `social_institutions` key for GET; don't reuse a write-side alias.

## 13. sources (`BIOG_SOURCE_DATA`) — single unified handler, no separate create class

- Resource string: **asymmetric by operation** — `create`/`update` accept `sources`
  only, but `delete` additionally accepts `source` and `biog_source_data`
  (`API.md` §4.5/§9.13; an earlier version of this document said "no aliases" full
  stop, which was true only of the write side). `models.py` deliberately keeps
  `delete_aliases={"sources"}` — a safe subset. Unlike every other resource,
  **create and update share one handler** (`SourceMutationHandler`, which handles
  both operations by delegating to `BiogSourceRepository`).
- PK: `c_personid`, `c_textid`, `c_pages` (`c_pages` is optional/nullable at the PK
  level).
- **Field whitelist is `BiogSourceRepository::MUTABLE_COLUMNS`, not a handler
  constant**: `c_notes`, `c_main_source`, `c_self_bio`. Same list for create and
  update — no divergence, unlike every other resource in this document.
- `c_textid`/`c_pages` are **re-keyable on update**; `c_personid` is explicitly
  immutable on update (`422 changes.c_personid: immutable` if changed).
- `c_textid` must reference an existing row (validated against `TEXT_DATA`/
  `TEXT_CODES`) — `422 c_textid: invalid` otherwise.
- **Confirmed live (Milestone 7):** `GET /api/v2/get`'s `MutationReadService`
  definition for this resource additionally accepts `source` (singular) and
  `biog_source_data` as aliases, beyond the write-side's `sources`-only. Always
  pass the canonical `sources` key for GET.
- Create: `409` if the PK already exists, or if a pending create-proposal exists for
  the same PK. Update: re-keying checked for collision → `409 target.pk: duplicate`.
- Delete: `c_pages` is an optional key field, canonicalized to `''` (not null) to
  match create/update's canonical empty-`c_pages` representation.
- `c_main_source`/`c_self_bio` are boolean flags.

## 14. text_codes (`TEXT_CODES`) — a code table, not person data ⚠️

**Read `AGENTS.md` rule 12 before using this.** This is the only code-table write this
client models, and it exists only because a citation for a book CBDB doesn't yet know
cannot be recorded any other way. It is global reference data: referenced by potentially
tens of thousands of person rows, and **the server has no delete path for it** — `403`
for `mode=direct`, `501` for `mode=proposal` (`API.md` §13.3). A wrong row is permanent.
Afterwards only `c_title` (the romanization) is editable; `c_title_chn` is frozen.

- Resource strings registered for create: **`text-codes`** (what the client actually
  sends) and **`text_codes`**. The server accepts a third, `textcodes`, which
  `models.py` deliberately omits. `text_codes` is registered not because we send it but
  because `MutationApi.create()` falls back to `spec.key` when no `resource_string` is
  given, so a key that is not one of its own aliases makes the generic API unusable for
  the resource — a `tests/test_models.py` invariant now guards that for every resource.
- **`create` only.** `update` is not modelled (the server allows just `c_title`, via the
  different alias `text_codes`); `delete` is disabled server-side.
- PK: `c_textid`, **server-assigned** (`max+1`) when `target.pk` is `{}`. The `target`
  key itself must still be present — a fully omitted `target` is a controller-level 422.
  `API.md` §13.2 also allows supplying an explicit `c_textid` (in `target.pk` *or* in
  `changes`), but **`models.py` deliberately blocks both paths**: `c_textid` is in
  `server_assigned_pk_fields` and is not in `create_fields`, so the only reachable
  behaviour is "let the server pick". Choosing an id by hand risks a `409` on a live
  collision and gains nothing.
- **`c_title_chn` is required by `models.py`, though not by the server.** The server
  accepts `changes: {}` on a create (`API.md` §4.3) and would mint a blank row at
  `max+1` — which then cannot be deleted, and cannot even be given a title afterwards,
  since `update` reaches only `c_title`. `ResourceSpec.required_create_fields` enforces
  it in both `staging.find_issues()` and `mutation_api`.
- **Create** whitelist (`API.md` §13.2): `c_title_chn`, `c_title`, `c_title_trans`,
  `c_text_type_id`, `c_text_year`, `c_text_nh_code`, `c_text_nh_year`,
  `c_text_range_code`, `c_bibl_cat_code`, `c_extant`, `c_text_country`, `c_text_dy`,
  `c_source`, `c_pages`, `c_url_api`, `c_url_api_coda`, `c_url_homepage`, `c_notes`,
  `c_title_alt_chn`.
- `mode` must be `direct`; `proposal` returns **501**.
- `person_id` is still required in the envelope (convention: `0` for a global table).
  Note the asymmetry in `API.md` §13.1 vs §13.2 — code-table *updates* always record
  `c_personid = 0` in `operations` regardless of what you send, but *creates* record what
  you sent.
- `is_global_reference_data = True`: `preview.md` and the review page say so on every
  such row. Not a gate — see `AGENTS.md` rule 12 for what it does and does not mean.
- **Before proposing one, search for the title by pinyin as well as by Chinese
  characters.** Variant characters are the norm in CBDB's titles — 《俟庵集》 is stored as
  《俟菴集》 (菴 U+83F4), and a Chinese-title search for 俟庵 returns zero hits while the
  pinyin `Sian ji` finds it immediately. Searching one way only is how you create a
  duplicate of a book that already exists, which cannot then be deleted.

## 15. office (`OFFICE_CODES` + `OFFICE_CODE_TYPE_REL`) — an entity aggregate ⚠️

Not a code table and not person data: an **entity aggregate** (`API.md` §13.4) spanning
two tables, written only through the aggregate resource. Full design, the eight traps,
and the worked batch: **`docs/10-office-aggregate-design.md`**. What `models.py` encodes:

- **Resource string: `office`, and only `office`.** The server also accepts `offices` and
  `office-load`; both are deliberately unregistered, for two independent reasons.
  Server-side, `offices` is matched by the **postings** handler first
  (`PostingCreateHandler::supports()`), so a payload saying `offices` writes a person's
  appointment record instead of an office code. Client-side, an alias registered here
  claims the resource string for this spec, so registering `offices` would route every
  routine postings write through the office aggregate's whitelist.
  `tests/test_models.py::test_the_office_aggregate_did_not_claim_the_postings_aliases`
  is the regression guard, and `http_client` refuses the ambiguous spellings on the
  wire regardless. See also §11.
- **PK: `c_office_id`** — server-assigned (`max+1`) on create, a known pre-existing value
  on update. Registered in `server_assigned_pk_fields`, so staging requires it to be
  *absent* on create and *present* on update ("never invented").
- **Fields are the aggregate's semantic short names, not column names**:
  `name`, `name_alt`, `translation`, `translation_alt`, `pinyin`, `pinyin_alt`,
  `dynasty_code`, `type_ids`, `source_id`, `pages`, `notes`. The server also accepts the
  `OFFICE_CODES` column names (`c_office_chn`, `c_dy`, `c_source`, …); we register only
  the semantic set so there is one spelling per field. `dynasty_label` is **not**
  registered although the server accepts it: it resolves through `VariantLabelMap` and, on
  a normalized-key collision, keeps the **smallest** `c_dy`. Send `dynasty_code`.
- **Required on create *and* update**: `name`, `type_ids`, `source_id`, `dynasty_code` —
  the aggregate shares one validator (`ResolvesOfficeAggregateInput`) between the two
  operations, unlike every person resource where an update may carry a single field.
  Encoded as both `required_create_fields` and `required_update_fields`.
- **`update` is a FULL-ROW OVERWRITE, not §7's PATCH.** Any *optional* field absent from
  `changes` is written as `NULL` — with one carve-out worth knowing: `pinyin` and
  `pinyin_alt` are **derived from the corresponding Chinese** when omitted
  (`OfficeImportService::officeColumns()` calls `buildPinyin()`), not nulled. The client
  demands all eleven fields regardless, so this never changes what we send; it changes
  what you should expect if you ever read a row written by another client. `full_overwrite_update=True` makes `validate_changes()`
  demand every field in `update_fields` — a value or an explicit `null` — so "I forgot
  `notes`" becomes a validation error instead of silent data loss, and clearing a field
  has to be said out loud where a reviewer sees it.
- **`type_ids` is shape-checked** (`list_fields`): a non-empty list of non-empty strings.
  These are **varchar node ids and leading zeros are significant** (`"06"`, not `6`); a
  bare scalar is the plausible mistake and the server would not reliably reject it.
- **`delete` is not modelled.** Supported server-side and guarded by
  `409 c_office_id: referenced_by_postings`, but nothing here needs to remove an office
  code and a narrower surface is the point.
- **`is_global_reference_data = True`** (rule 12). ⚠️ But do **not** reuse
  `text_codes`' rationale: an office row **is** deletable while unreferenced, so a
  mistake is recoverable — until something references it. The review page's per-table
  wording says exactly that; keep the distinction if you touch it. See
  `docs/10-office-aggregate-design.md` §4.
- **The server has NO duplicate-name guard on create** — `allocateNextId()` then
  `insert()`, no name lookup — so a re-run mints a second permanent row with the same
  name. `preflight.assert_office_create_is_not_a_duplicate()` is the client-side guard,
  run by `batch_runner` before any office create. It must be **live**: `AGENTS.md`'s
  snapshot rule names "does this row already exist" as precisely what the weekly build
  may never decide. It blocks on a same-dynasty exact-name match only — the same office
  name legitimately recurs across dynasties (`知州` exists separately for Tang, Yuan,
  Ming and Qing).
- **`/api/v2/get` cannot read this resource** (`MutationReadService` covers 13 person
  resources plus `nianhao`, and since 2026-11-20 `entry-code-type-rel` — §22), so rule 11's read-back goes through
  `GET /api/select/search/office` and `batch_runner.fetch_current_values()` reports
  "couldn't fetch" for an aggregate proposal — expected, not a bug.

## 16. addr_codes (`ADDR_CODES`) — a code table, not person data ⚠️

Opened for creation by upstream commits dated 2026-09-10, pulled and modelled
here 2026-09-11 (`API.md` §13.2; `config/code_table_writes.php`).
Marked global reference data (`is_global_reference_data=True`). **Every field below is writable on
both `create` and `update`** — upstream's `CodeTableWriteConfigDriftTest` keeps the
two registries in step for the four tables added that day.

| field | notes |
|---|---|
| `c_name` | romanization. No single house convention exists in this table; see `docs/11` §5 |
| `c_name_chn` | **required by this client** (`required_create_fields`) — a place with no Chinese name is unusable and, with no delete path, permanent |
| `c_alt_names` | |
| `c_firstyear` / `c_lastyear` | smallint; an out-of-range value is 422 `out_of_range:<min>..<max>`, not a truncation |
| `c_admin_type` | free varchar (`Xian`, `Fu`, `Xunfu`, `Duzhuanyunyanshisi`, …) |
| `c_admin_cat_code` | **NOT NULL**, FK → `ADMIN_CAT_CODES` `ON DELETE RESTRICT`; rejects `""` as well as null |
| `x_coord` / `y_coord` | |
| `CHGIS_PT_ID` | null unless the row really *is* that CHGIS point |
| `c_notes` | `longtext`, exempt from the 255-char cap |

PK `c_addr_id`, **server-assigned** (`max+1` when the key is given in neither
`target.pk` nor `changes`). Never supply one — `models.py` refuses.

- **No delete** (`403` on `mode=direct`, `501` on `mode=proposal`). Every column is
  updatable, so a wrong *value* is correctable; a wrong *row* is not removable.
- **No dedupe and no unique key on `c_name_chn`** — sending the same place twice makes
  two rows. Unlike `ADMIN_CAT_CODES`, this one has a sanctioned live read
  (`GET /api/select/search/addr`), so check before creating; `src/cbdb_agent/places_and_offices/
  live_state.find_existing_addresses()` is the worked example.
- **`ADDRESSES` is a derived cache** rebuilt only by
  `php artisan cbdb:regenerate-addresses-table`. Rows created here are invisible to
  posting autofill and dynasty homonym disambiguation until someone runs it.
- **`/api/v2/get` cannot read this resource** (`501`), so rule 11's read-back is the
  create response's `result.row`, or `GET /api/select/search/addr` afterwards.

## 17. addr_belongs_data (`ADDR_BELONGS_DATA`) — the least reversible write here ⚠️

The hierarchy edge: which place this place belonged to, and when.

| field | notes |
|---|---|
| `c_source` | `TEXT_CODES.c_textid`; `0` is the "unknown" sentinel |
| `c_pages` | |
| `c_notes` | |

PK `(c_addr_id, c_belongs_to, c_firstyear, c_lastyear)` — **all four required, none
assigned**. A composite key has no "next id", so upstream will not allocate any part
of it; `server_assigned_pk_fields` is empty, and `staging.find_issues()` therefore
requires the complete key, with values, on create.

**This is the one table in the client where a mistake cannot be repaired at all.**
There is no delete, and the update whitelist is the three columns above — the key is
write-once. A wrong parent or a wrong year is permanent. Two specific traps:

- **Out-of-range key values are refused**: 422
  `target.pk.<column>: ["out_of_range:<min>..<max>"]`. `c_firstyear`/`c_lastyear` are
  smallint, and the guard is there because without it, outside strict sql_mode,
  `40000` would store as `32767` while the response echoed `40000` — the row would
  land on a key you did not specify, on the one table whose key can never be fixed.
- **A parent that does not exist yet is `422 changes: ["foreign_key_violation"]`.**
  Create the parent place first. When the parent is created in the same batch, carry
  its id as `{"ref": "<proposal id>"}` and let `batch_runner` substitute the real
  `result.pk` (`staging.substitute_pk_refs`).

## 18. admin_cat_codes (`ADMIN_CAT_CODES`) — the FK target `addr_codes` needs ⚠️

| field | notes |
|---|---|
| `c_admin_cat_py` | **required by this client** |
| `c_admin_cat_hz` | **required by this client** |
| `c_admin_cat_trans` | |
| `c_notes` | `longtext`, exempt from the 255-char cap |

PK `c_admin_cat_code`, server-assigned. Both name columns are required on create
because a category with neither is unusable, undeletable, and the FK target of every
`ADDR_CODES` row that picks it.

- **No read endpoint of any kind** — no `/api/select/*`, and `/api/v2/get` is `501`.
  This is the table that forced `src/cbdb_agent/places_and_offices/live_state.py`: the only way to ask
  "does this already exist?" is to compose the weekly snapshot's state at its build
  date with every `GET /api/v2/operations` row for the table since.
- **No unique key on the names, and duplicates already exist** (`Dao` is both 道 and
  島; also `Diqu`, `Jun`, `Shi`). Two rows with one name split every `ADDR_CODES`
  reference between them, permanently.
- **No audit columns.** `c_created_by`/`c_created_date` do not exist on this table, so
  nothing is stamped; the operator and time are still recorded in `operations` and
  `audit_log`.
- Rows are ordered alphabetically by `c_admin_cat_py` in the live table, but the
  server allocates `max+1`, so a new row appends. That is a display convention, not a
  constraint.

## 19. social_institution_aggregate (`SOCIAL_INSTITUTION_CODES` + `_NAME_CODES` + `_ADDR` + `_ALTNAME_DATA`) — an entity aggregate ⚠️

The way to write an institution's aliases (`alt_names`, opened upstream 2026-10-07).
Design, traps and the live read: **`docs/12-social-institution-aggregate.md`**. What
`models.py` encodes:

- **Resource string `social-institution` (hyphen), create and update.** The underscore
  spellings `social_institution`/`social_institutions` and `socialinst` are §12's
  person sub-resource `BIOG_INST_DATA`; the server's other aggregate spellings are
  unregistered. Delete is not modelled. **Create** takes only `name`, `type_code`,
  `dynasty_code`, `addr_id`, `source_id` (all required) and `alt_names` — the server
  ignores any other key on create, so fill the rest with an update; a live
  same-name-same-address check runs first.
- **PK `c_inst_code`**, in `server_assigned_pk_fields` (present on update, never
  invented). `person_id: 0`.
- **Fields** (semantic names; the server also takes column names, unregistered here):
  `name`, `type_code`, `dynasty_code`, `source_id`, `pages`, `notes`, `begin_year`,
  `by_nianhao_code`, `by_nianhao_year`, `by_year_range`, `floruit_dy`,
  `first_known_year`, `end_year`, `ey_nianhao_code`, `ey_nianhao_year`,
  `ey_year_range`, `end_dy`, `last_known_year`, `addresses`, `alt_names`.
  `type_label`/`dynasty_label` are not registered (send codes); `addr_id` is the
  *create* field upstream, and update takes `addresses` instead.
- **Required on update:** `name`, `type_code`, `dynasty_code`, `source_id`,
  `addresses` (≥ 1 row).
- **Full-row overwrite** (`full_overwrite_update`), with **`alt_names` exempt**
  (`overwrite_exempt_fields`): absent = the aliases are untouched; present (even `[]`)
  = reconciled to exactly that list. `alt_names: null` is refused (upstream 422s it).
- **Row lists** (`RowListShape`): every row carries every key, scalars only.
  - `addresses`: `addr_id`, `addr_type_code` (both required), `begin_year`,
    `end_year`, `xcoord`, `ycoord`, `source_id`, `pages`, `notes`; ints are ints,
    coordinates numbers; unique on `(addr_id, addr_type_code, xcoord, ycoord)` — the
    server's reconcile key.
  - `alt_names`: `type_code`, `name` (required), `pinyin`, `source_id`, `pages`,
    `notes`; unique on `(type_code, name)`. The server additionally folds character
    variants when matching; this client cannot, so a variant pair surfaces as the
    server's `422 alt_names.N: duplicate`.
- **No `/api/v2/get`.** `social_institution_aggregate.read_institution()` composes the
  current row from `/api/select/search/socialinstcode`, `socialinst` and
  `socialinstaddr`; `read_alt_names()` composes the aliases from snapshot + operations
  log. `fetch_current_values()` uses both, so the preview diffs this resource.
- **`alt_names_removed`** (client-only, never sent): the aliases an update deletes,
  `[{type_code, name}]`, required alongside `alt_names` for any deletion.
- **Submit-time guard:** `MutationApi.update()` refuses an `alt_names` list that would
  delete an existing alias (`assert_alt_names_update_deletes_nothing`), and after
  the write requires `result.alt_names_removed` to equal the declared removals,
  stopping the batch otherwise
  (`assert_alt_names_write_deleted_nothing` — the window between the two it cannot
  close; docs/12 §5).
- **`floruit_dy: null` is refused** (`null_falls_back_to`): the server stores
  `dynasty_code` there instead, so a current NULL cannot be carried across unchanged.
- **The name must resolve back to the institution's own name code** (checked in
  `read_institution`): the server picks the smallest code carrying that name, so a
  lower duplicate would turn a resend into a rename.
- **`is_global_reference_data = True`** (rule 12). Like `office`, an institution is
  deletable upstream while unreferenced; an alias row, once deleted, is recoverable
  only by re-sending it.

## 20. text_entity_aggregate (`TEXT_CODES` + `TEXT_INSTANCE_DATA`) — an entity aggregate ⚠️

The way to change a book's row beyond `c_title` (the bare §14 `text_codes` update takes
nothing else). Modelled 2026-11-18 for the 江蘇藝文志 correction, case
`jiangsu-yiwenzhi`. Verified against upstream `origin/develop` `4aa269c9`:
`TextAggregateDefinition`, `ResolvesTextAggregateInput`, `TextImportService::update()`.
What `models.py` encodes:

- **Resource string `text-entity`, update only.** `text`/`texts` are §10's person
  sub-resource `BIOG_TEXT_DATA` and `text-codes` is §14's bare table; the server's
  other spellings (`text-entities`, `book`, `books`) are unregistered. Create and
  delete are not modelled.
- **PK `c_textid`**, in `server_assigned_pk_fields` (present on update, never
  invented). `person_id: 0`.
- **Fields** (semantic names; the server also takes the column names, unregistered
  here): `title` (← `c_title_chn`, **required**), `title_pinyin` (`c_title`),
  `title_trans`, `title_alt_chn`, `type_id` (`c_text_type_id`, a **string** code —
  "02", the leading zero matters), `year`, `nh_code`, `nh_year`, `range_code`,
  `bibl_cat_code`, `extant`, `country`, `dynasty_code` (`c_text_dy`), `source_id`
  (`c_source`, nullable — the root of the citation tree), `pages`, `url_api`,
  `url_api_coda`, `url_homepage`, `notes`, `instances`.
- **Full-row overwrite** (`full_overwrite_update`) with **no exempt field**:
  `textColumns()` writes all 19 TEXT_CODES columns from the request. A value that is
  empty or whitespace is written as NULL.
- **`instances` is required, and it is not "leave alone"**: upstream reads an absent
  key as `[]`, and the edition rows are reconciled to exactly the list — so leaving it
  out deletes every edition. Rows (`RowListShape`): `edition_id`, `instance_id`
  (required, unique together), `title_chn`, `title_pinyin`, `publisher`, `pub_loc`,
  `pub_year`, `pub_dy`, `pub_nh_code`, `pub_nh_year`, `source_id`, `pages`, `extant`,
  `notes`. A matched row has those columns rewritten; its other columns (`c_print`,
  `c_part_of_instance`, …) are left alone.
- **This client only carries the edition rows across unchanged.**
  `MutationApi.update()` runs `assert_instances_unchanged` immediately before the
  request (key for key and value for value, compared as the server compares) and
  `assert_instances_write_changed_nothing` after it: `instances_added`,
  `instances_removed` and `instances_updated` must all be 0, else
  `InstancesChangedError` (indeterminate) stops the batch.
- **Reads.** The row: `GET /api/v2/texts/{id}` returns every TEXT_CODES column
  (`text_entity_aggregate.read_text()` checks all 19 are present). The edition rows:
  **no API read** — `read_instances()` composes them from snapshot + every
  `TEXT_INSTANCE_DATA` operation since (refusing what it cannot replay exactly, and
  any operation dated on the build day). `fetch_current_values()` uses both, so the
  preview diffs this resource.
- **Server-side normalization of `title`:** all whitespace removed, `（）` → `()`,
  `:`/`：` → `: `, then character variants replaced (`result.variant_replacements` /
  `notices`). A given `title_pinyin` is only lower-cased, whitespace-folded and v→ü;
  a null one is derived from the title. `notes`, `pages`, `title_trans` and
  `title_alt_chn` go through the variant replacement too.
- **`source_id` must not point at the book itself or a descendant** (422
  `source_cycle`).
- **`is_global_reference_data = True`** (rule 12). The aggregate is deletable
  upstream while unreferenced; a TEXT_CODES row with person citations is not.

## 21. entry_codes (`ENTRY_CODES`) — a code table, not person data ⚠️

Opened upstream in `407a4e02` (2026-11-19; `API.md` §13.1/§13.2, upstream
`docs/ENTRY_CODES_V2_WRITE_PLAN.md`). Aliases `entry-codes`/`entry_codes`/`entrycodes`
— **not** `entry`/`entries`/`entry_data`, which are the person sub-resource
`ENTRY_DATA` (§ above).

| field | notes |
|---|---|
| `c_entry_desc` | English description (not pinyin — no v→ü). **Required by this client** |
| `c_entry_desc_chn` | Chinese name. **Required by this client** |

PK `c_entry_code` (smallint), server-assigned as `max(0, current max)+1` unless sent
in `target_pk`; a full table answers 422 `auto_assign_exhausted`. CBDB groups entry
codes in ranges by category, so a code meant for a particular range must be sent
explicitly. This client leaves it server-assigned.

- **Create and update, symmetric whitelists; delete 403.** The table is the FK target
  of `ENTRY_DATA.c_entry_code` and `ENTRY_CODE_TYPE_REL.c_entry_code`.
- **Both columns are `NOT NULL DEFAULT ''` and cannot be cleared through the API:**
  `null` is a 422, and a JSON `""` becomes `null` in middleware first. Omitting one on
  create stores `''`, which is why both are required here.
- **No unique key on the name.** Live duplicate check before every create:
  `preflight.assert_entry_create_is_not_a_duplicate` reads every page of
  `/api/select/search/entry?q=` (a Laravel paginator, 20 a page, rows carry
  `c_entry_code`/`c_entry_desc`/`c_entry_desc_chn`) and refuses on an exact
  `c_entry_desc_chn` match.
- **No `/api/v2/get`**; read back through `/api/select/search/entry` or the create
  response's `result.pk`/`result.row`.
- **No audit columns**; operator and time are in `operations`/`audit_log`.
- **Same-batch reference:** an `entries` (`ENTRY_DATA`) row may cite a code created
  earlier in the batch as `c_entry_code: {"ref": "<proposal id>"}` (`PK_REF_TARGETS`).
- A new code's link to its entry type is `entry_code_type_rel`, §22.

## 22. entry_code_type_rel (`ENTRY_CODE_TYPE_REL`) — a link table, not person data ⚠️

Opened upstream in `a9fb97a5` (2026-11-19) and `23bd0434` (2026-11-20; `API.md`
§13.2a, upstream `docs/ENTRY_CODE_TYPE_REL_V2_WRITE_PLAN.md`); deployed to production
by 2026-11-20 (a live `/api/v2/get` for 101/`"08"` returned the row). Aliases
`entry-code-type-rel`/`entry_code_type_rel`/`entrycodetyperel`.

| key column | notes |
|---|---|
| `c_entry_code` | smallint; must exist in `ENTRY_CODES` (else 422 `not_found:ENTRY_CODES`). May be `{"ref": ...}` to an `entry-codes` create earlier in the batch |
| `c_entry_type` | **text**, exactly as in `ENTRY_TYPES` (`"08"`); must exist (else 422 `not_found:ENTRY_TYPES`). An integer `8` becomes `"8"` server-side: 422 on create, 404 on delete. **This client requires a string with no surrounding spaces** (`text_key_fields`) |

- **No writable fields.** The key is the whole row: `changes` stays `{}` (anything
  else is 422 `disallowed_fields` upstream, refused here first).
- **Create only, as modelled.** No update upstream (501; re-linking is delete +
  create). `delete` *is* open upstream — the only code table with one, because no
  foreign key references this table — but is not modelled here until a wrong link
  needs taking back.
- **Duplicates:** an existing link is 409 `target.pk: ["conflict"]`. No client-side
  check; per rule 5 a 409 is never retried.
- **Read back with `/api/v2/get`** (resource `entry-code-type-rel`, both key columns,
  any `person_id`): 200 with `result.row`, or 404.
- `operations` records the `person_id` sent (send `0`) and
  `resource_id` `c_entry_code=…&c_entry_type=…`.
- A new or removed link changes no person's `c_index_year` until upstream next runs
  `php artisan cbdb:rebuild-index-year`.

## 23. social_institution_types / biog_inst_codes (`SOCIAL_INSTITUTION_TYPES`, `BIOG_INST_CODES`) — code tables, not person data ⚠️

Opened upstream in PR #1411 (`f0ccc772` + `640e1567`, 2026-12-22; `API.md` §13.1,
§13.2, "讀取單列" note 5), modelled here the same day for `cases/huiguan-codes`.
Create and update, symmetric whitelists; delete 403 (both are FK targets:
`SOCIAL_INSTITUTION_CODES.c_inst_type_code`, `BIOG_INST_DATA.c_bi_role_code`).

| resource (aliases) | key | create = update fields | required on create (here) |
|---|---|---|---|
| `social-institution-types` (`social_institution_types`, `socialinstitutiontypes`) | `c_inst_type_code` smallint | `c_inst_type_py`, `c_inst_type_hz` | both |
| `biog-inst-codes` (`biog_inst_codes`, `bioginstcodes`) | `c_bi_role_code` smallint | `c_bi_role_desc`, `c_bi_role_chn`, `c_notes` | desc and chn |

- **The code is client-supplied and required here.** Upstream assigns max+1 when none
  is given, but these codes are numbered by the project before entry; a taken code is
  409 `target.pk: ["conflict"]`, never a renumbered row.
- **The server checks names on create** (and only on create): `c_inst_type_hz`,
  `c_inst_type_py`, `c_bi_role_chn` equal to an existing row's after variant-character
  normalisation, comparing the whole value (`山長/院長` ≠ `院長/山長`) → 409
  `changes.<col>: ["duplicate_of:<key>=<code>"]`. So there is no client preflight for
  these two. An update to a duplicate name is not refused upstream.
- `c_inst_type_py` and `c_bi_role_desc` hold English (with pinyin in brackets) and are
  stored as sent (no v→ü). The separators inside a name (`、` in `c_inst_type_hz`, `/`
  in `c_bi_role_chn` — each table's existing convention) are never touched by variant
  replacement.
- All five non-key columns are `varchar(255) NULL`.
- **Read back with `/api/v2/get`**, `person_id` `0`: 200 with `result.row`, or 404.
- Not the person sub-resource `social_institutions` (`BIOG_INST_DATA`) and not the
  `social-institution` entity aggregate (§19) — read the separator.
- A new type is usable at once server-side (including later in the same
  `batch_mutate`); a new role appears in an already-open person editor only after the
  page is reloaded.

## Source citations

- `app/Support/CompositePrimaryKey.php` (`SCHEMAS` const) — authoritative PK schema
  per table.
- `app/Services/Mutations/MutationHandlerRegistry.php` — full handler roster.
- Each resource's `allowedFields()` in its `*CreateHandler.php`/`*MutationHandler.php`
  (or, for `sources`, `BiogSourceRepository::MUTABLE_COLUMNS`) is the authoritative
  create/update whitelist. Delete handlers never define their own whitelist — PK
  match is sufficient.
