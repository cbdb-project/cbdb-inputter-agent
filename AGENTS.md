# AGENTS.md — cbdb-inputter-agent

This repo is an authorized API client that submits biographical records into
`cbdb-online-main-server` (the CBDB online data-entry system) on behalf of an
authenticated CBDB user, in place of manually clicking through the web UI. Any agent
(Claude Code or otherwise) working in this repo must follow the rules below.

Background reading, in order: `docs/00-target-system-brief.md` (facts about the target
system — auth, API, audit logging), `docs/07-api-md-digest.md` (**the target system's
own `API.md`, digested — read this before any endpoint/field question**),
`docs/01-implementation-plan.md` (this repo's
architecture and milestones), `docs/03-extraction-review-workflow.md` (source-text →
staging-file → human-review pipeline), `docs/04-field-whitelists.md` (per-resource
allowed fields), `docs/05-testing-strategy.md` (mocking/fixture conventions),
`cases/README.md` (the index of every job this repo has been used for, and what
landed), `docs/08-review-interface-design.md` (the offline review page and the
`review.json` → `decisions.json` → `apply-review` round trip),
`docs/11-salt-administration-design.md` (the Ming/Qing salt import, and the worked
example of **place names and hierarchy edges going in through the API** — read before
touching `ADDR_CODES`/`ADDR_BELONGS_DATA`. Its §4 records the gap as it stood before
2026-09-11, when neither table had a create; that gap is closed, and the header says
which of its sections that supersedes),
`docs/12-social-institution-aggregate.md` (the `social-institution` aggregate, modelled
create and update, for institutions and their aliases — read before touching
`SOCIAL_INSTITUTION_*` or sending `alt_names`, which deletes every alias it does not
list and has no read endpoint).

## The target system's API contract — where it lives, and keeping it in sync

The authoritative API specification is **the target system's own `API.md`**, not
anything in this repo:

- Canonical: <https://github.com/cbdb-project/cbdb-online-main-server/blob/develop/API.md>
- Locally: `${CBDB_ONLINE_MAIN_SERVER_REPO_DIR}/API.md` (path comes from `.env` —
  see `.env.sample`; exposed as `Config.online_main_server_repo_dir`). That checkout
  is **read-only to us** — never modify the target repo.
- Digested for this repo, with a sync stamp and a re-sync procedure:
  **`docs/07-api-md-digest.md`** (last synced against `origin/develop` `df1495a7`,
  2026-10-07).

`API.md` **is under active, continuing revision** (§1.3's write-throttling contract and
the failed-auth rate cap were both added in the days before that sync). So:

- Before answering any "can the API do X / what fields does Y take" question from
  memory, check the digest's sync stamp; if the work is consequential (a production
  write, a new resource, a field you haven't used before), `git fetch origin develop`
  in that checkout and diff `API.md` against the stamped SHA first.
- When you do re-sync: update `docs/07-api-md-digest.md`'s stamp *and* the affected
  section, propagate anything that changes a hard rule into this file, propagate
  field/endpoint facts into `docs/00-target-system-brief.md` /
  `docs/04-field-whitelists.md`, and log the sync in `docs/02-review-log.md`.
- `docs/07-api-md-digest.md` is a *summary*. Where it and upstream `API.md` disagree,
  upstream wins and the digest is the thing that's wrong — fix it.
- For **reference data** (what a code means, what an address is inside), prefer the
  weekly SQLite snapshot over the API — see the next section, including the hard
  limit on what a snapshot may decide.

## The weekly CBDB SQLite snapshot — what it's for, and what it must never decide

CBDB publishes a full SQLite build of the database every week at
<https://huggingface.co/datasets/cbdb/cbdb-sqlite>, under
`history/cbdb_<YYYYMM>/cbdb_<YYYYMMDD>.zip` — the newest file in the current month's
folder (~140 MB compressed, ~590 MB on disk). **Not the top-level `latest.zip`**:
since 2026-12 that one has a trimmed BIOG_MAIN (~15k fewer persons, the other tables
left whole — so it can say "no such person" for one who exists; user, 2026-12-18).
`latest.json`'s `full_release` names the full build of the week with its own sha256.
`src/cbdb_agent/snapshot.py` downloads that one on demand, verifies it against both
checksums, refuses any build marked `biog_main_trimmed` (on download and on disk),
and opens it **read-only**.

- Location: `data/cbdb-sqlite/` inside this repo, gitignored. Override with
  `CBDB_SQLITE_DIR`; disable the download with `CBDB_SQLITE_AUTODOWNLOAD=false`.
  It lives in the repo rather than a user-cache directory so it is visible and can be
  removed by deleting the folder — but if your checkout is inside a synced folder
  (OneDrive/Dropbox), point `CBDB_SQLITE_DIR` outside it.
- What it buys: reference data and the joins the API cannot do in one call. An
  address's full parent chain through `ADDR_BELONGS_DATA`, an office's
  `OFFICE_TYPE_TREE` ancestry through `OFFICE_CODE_TYPE_REL`, book titles, reign
  periods — one local query instead of one rate-limited HTTP request per level. This
  is what puts a human-readable name next to every code in the review page.

**It is a weekly snapshot of a database that is written to continuously — including
by this agent. So it answers "what does this code mean", never "what is currently
true of this record".** Concretely, it must **never** be used for:

- `max(c_personid)` or any `c_personid` allocation (`person_id.py` stays on the live
  `GET /api/v2/persons`, per rule 6);
- a "does this row already exist" check before a create — a row added since the build
  is invisible in it, so the check can answer "not there" for something that is,
  which is exactly how you create the duplicate you were checking for;
- the current-value diff behind `preview.md` / `review.json` (that stays on
  `GET /api/v2/get`);
- anything else that gates a write.

For those, the live API is the only acceptable source, and its being slower is the
price of being right. `snapshot.snapshot_is_stale()` exists so a caller can tell the
user how old the build is instead of quietly trusting it.

## Hard rules

1. **Only call `/api/v2/create`, `/api/v2/mutate`, `/api/v2/delete`, `/api/v2/get`
   (with `"mode": "direct"` for the first three), plus the read-only, public
   `/api/v2/persons` and `/api/v2/operations` list endpoints (used e.g. to discover
   `max(c_personid)` before assigning a new one — see brief §3, rule 6 below).** Never
   call the legacy `/basicinformation/*` web routes,
   the deprecated `v1` GET-based CRUD in `routes/api.php`, or `Api\OperationsController`
   directly. The target system's own `docs/AUDIT_LOG_PROPOSAL.md` documents that some
   legacy controller-centric paths (e.g. `BasicInformationController::
   Duplicate_Collateral_Info()`) are not fully wired into `audit_log`; the `v1`
   GET-based routes and `Api\OperationsController` aren't named there one way or the
   other, so treat their audit-completeness as unconfirmed, not confirmed-safe. Either
   way, the `/api/v2/*` endpoints are the ones *confirmed* to write `audit_log` +
   `operations` inside one DB transaction — staying on them is what makes every write
   from this agent traceable back to the token's user. See brief §3–4.

   **Read-only lookup endpoints are additionally allowed, for coding source material
   into codes — reads only, never as part of a write payload without human review.**
   `API.md` §14.1/§14.4 documents a set of public, unauthenticated lookup endpoints
   that are how a book title, place name, office name or kinship term gets turned into
   the numeric code a `changes` payload needs. Allowed:
   `GET /api/v2/texts` and `GET /api/v2/texts/{id}` (`c_textid` → title),
   `GET /api/select/{table}` (whole small code table),
   `GET /api/select/search/{table}` (keyword search),
   `GET /api/code/addr`, and `GET /api/name`.
   Two more are allowed **only** as the no-snapshot fallback for office-type
   hierarchy: `GET /api/OFFICE_TYPE_TREE` and `GET /api/OFFICE_CODE_TYPE_REL`.
   `API.md` §14 names these as "still present, not documented here" — they ignore
   their parameters and dump the whole table (2.7k and 44k rows). Treat them as
   liable to vanish: `code_lookup.py` fetches each once and treats a failure as
   "no type tree for this office", never as an error. When the SQLite snapshot is
   available these are not called at all, which is the better path anyway.
   Also allowed, and necessary for a different job — **reading a person's current
   state before proposing changes to them**: `GET /cbdbapi/person?id=<N>&mode=json`
   (`API.md` §14.7). `/api/v2/get` can only fetch one row by its full composite PK, so
   it cannot answer "what does this person already have?" — which is exactly what you
   must know before writing (to avoid duplicating an existing row, and per rule 5's
   preference for human judgement over a blind retry). This endpoint returns the whole
   person in one read: `BasicInfo` plus `PersonSources`, `PersonSourcesAs`,
   `PersonAliases`, `PersonAddresses`, `PersonEntryInfo`, `PersonPostings`,
   `PersonSocialStatus`, `PersonKinshipInfo`, `PersonSocialAssociation`, `PersonTexts`
   (empty collections are stripped, so a missing key means "none", not "unknown").
   **`mode=json` is mandatory** — any other value, including omitting it or misspelling
   it, returns an **HTML page**, not JSON. Prefer it over
   `/app/basicinformation/{id}/summary` and `/app/basicinformation/{id}/tabs/{tabKey}`
   (§14.9), which are page-backing endpoints with no stability guarantee at all.
   Also allowed (user, 2026-12-18: "設計了就是為了用的") — **raw rows, live:**
   `POST /api/mcp` (`API.md` §14.6), JSON-RPC, through `src/cbdb_agent/mcp_read.py`
   only. Its tools are all read-only; this client calls `query_read_only_sql`
   (SELECT against the server's table allowlist, which covers every person table and
   MERGED_PERSON_DATA, SOCIAL_INSTITUTION_ALTNAME_DATA, TEXT_INSTANCE_DATA). It needs a
   token with the `mcp:read` ability (the standing token has it) and has its own
   120/min budget, which our 60/min limiter stays under. It is the one live source of
   *raw* rows — `/cbdbapi/person` is a display format and `/api/v2/get` needs the full
   key first — so it is what lets a plan be made from production as it is now instead
   of from the weekly build (`merge-duplicates` reads every sheet person through it
   on each pass; `--snapshot-only` restores the old behaviour). `mcp_read.py` builds
   SQL from its own table/column names and integer ids only, and a read is complete
   or an error (key-ordered pages, COUNT before and after). It does not replace the
   pre-write checks: the merge runner's drift check and read-back still run on
   `/cbdbapi/person` immediately around each write.
   Three conditions, all of them binding:
   (a) they must still go through `http_client.py` (rule 2 — they're rate-limited and
   audit-logged like everything else);
   (b) `/api/select/*`, `/api/code/addr` and `/api/name` are **site-UI endpoints whose
   response shape upstream explicitly does not guarantee** (some return a bare array,
   some a Laravel paginator, `search/pinyin` returns plain text) — parse defensively,
   and never let a submission depend on one silently;
   (c) **a code that came out of a lookup is a *suggestion*, not an answer** — it goes
   into a staging proposal with its `source_quote`/`confidence` and gets human review
   before it is ever submitted. Anything else in `/api/*` that isn't named here or in
   the paragraph above stays off-limits, in particular the old crowdsourcing channel
   `/api/operations/*` (no whitelist, no PK validation, **no `audit_log`**) and
   `POST /api/v1/user/login` (**retired as of 2026-08 — it now always returns
   `410 Gone` and no longer verifies a password at all**. Before that it was worse than
   useless: a live, unthrottled password check that always 404'd afterwards and, because
   it runs on the *session* guard, would leave a logged-in session cookie behind first if
   the credentials happened to validate).
2. **Never bypass `http_client.py` for outbound requests.** All HTTP calls to the
   target system — reads included — must go through the shared client so local audit
   logging (`audit_log.py`) and rate limiting apply uniformly. Do not write a "quick"
   inline `requests.post(...)` anywhere else in the codebase.

   **The client connects DIRECTLY and must keep doing so — never through a proxy.**
   `http_client._direct_session()` sets `trust_env = False`, so `HTTP_PROXY`,
   `HTTPS_PROXY` and (on Windows) the WinINET registry settings that
   `urllib.request.getproxies()` falls back to are all ignored. Clearing the
   environment variables is **not** enough on Windows, which is why this is in code
   rather than left to whoever runs the command.

   This is measured. A controlled comparison, 120 identical requests at 1/s to the
   same endpoint back to back: **through the local proxy 37/120, first failure at
   request 38; direct 120/120, no failures.** Direct authenticated reads are
   likewise 60/60. So a proxy in the path is demonstrably worse and there is no
   reason to keep one.

   **It is not the whole story, and do not let this rule tell you it is.** Four
   production runs of the same batch were cut short mid-flight on 2026-09-18/19 —
   at proposals 12, 69, 16 and 4 — and the fourth was verifiably direct
   (`trust_env=False`, DNS resolving to the real public address, no TUN adapter)
   and still failed, with `WinError 10061` after four writes. Reads are reliable
   on the direct path; sustained *writes* are not, in any configuration tried.
   Whatever that is sits in the write path or between this machine and the host,
   and it is **not** application-level throttling — that answers `429` (rules 9
   and 10), and no run has ever seen one. Unresolved as of 2026-09-19.

   It matters here more than it would elsewhere because of rule 11: a network error
   on a *mutating* request is not retried and stops the whole batch, so every drop
   costs an indeterminate row that a human must reconcile against
   `GET /api/v2/operations` before anything can resume. A proxy that drops one
   connection in forty turns a 118-row batch into four runs. If you are on a machine
   with a proxy configured, that is fine — just never route this client through it,
   and never "fix" a dropped batch by adding a retry to the write path.
3. **Never commit `.env` or any real token/credential.** `.env` is gitignored; only
   `.env.sample` (placeholders only) is committed. If you ever see a real-looking
   token in a diff, stop and flag it instead of committing.
4. **Respect the dry-run and production gates.** `CBDB_DRY_RUN=true` is the default and
   must remain the default in `.env.sample`. **`CBDB_CONFIRM_PROD` must equal the exact
   current value of `CBDB_API_BASE_URL`** before any mutating call is sent while
   `CBDB_DRY_RUN=false` — for every target host, not just a hardcoded production
   hostname string. This is deliberately URL-pinned rather than a plain boolean: if
   `CBDB_API_BASE_URL` is later changed (e.g. from a local dev server to production),
   `CBDB_CONFIRM_PROD` no longer matches and the gate re-locks automatically, so
   switching targets always forces a fresh, explicit confirmation of the *new* host —
   a one-time boolean flip would stay "confirmed" across a later silent URL change,
   which is the actual accident this gate exists to prevent. Do not add a way to skip
   this with a single flag or make the match fuzzy/case-insensitive on the URL.
5. **Never auto-retry a `409`/`422` conflict with modified data.** These indicate a
   real data conflict (duplicate PK, mirror-relationship issue) that needs human
   judgment — log it, surface it, move to the next record in a batch.
6. **`c_personid` is client-assigned, not server-generated.** Always validate a
   candidate ID (nonzero, not already taken, within `max(existing)+10000`) via
   `person_id.py` before sending a create — see brief §3. **Exception:** two
   sub-resources have their own, *server*-assigned surrogate ID in their composite
   PK — `possessions` (`c_possession_record_id`) and `postings`
   (`c_posting_id`; the server also answers to the alias `offices` here, but never use
   it — see rule 12(b)). Never try to allocate or predict these client-side; read them
   back from the server's create response. See `docs/04-field-whitelists.md`.
7. **Person before sub-resources.** Never submit a sub-resource
   (`altnames`/`addresses`/`kinship`/etc.) referencing a `person_id` that hasn't been
   created yet in this run or confirmed to already exist via `GET /api/v2/get`.
8. **Local audit log is append-only.** Never delete or rewrite a `logs/*.jsonl` file.
   It exists specifically so a human can reconstruct what this agent attempted, even if
   the target server's own log has a gap or the request never arrived.
9. **`CBDB_MAX_REQUESTS_PER_MINUTE=60` is a ceiling, not a tuning knob.** `API.md` §1.3
   caps *writes* at **1 request/second, serialized, across the whole client** — not per
   endpoint, per resource, per thread, or per machine. 60/min is exactly that limit, and
   `RateLimiter.slot()` is what makes it serialized: it holds a lock across the whole
   request and measures the interval from the previous *response*, not from the previous
   send — "wait for the previous response", not "fire on a metronome". One honest limit
   remains: the limiter is per-`HttpClient` **instance**, so two concurrent
   `python -m cbdb_agent` processes would each hold their own 1 req/s budget — don't run
   them concurrently. And nothing will 429 you for exceeding the *write rate*
   specifically (no application-layer throttle there), so this contract is enforced by
   us or not at all. That is not "these endpoints never 429" — the failed-auth gate in
   rule 10 covers all endpoints, and a proxy/WAF can 429 anytime, so keep handling 429
   with backoff. Never raise this number to speed up reads; add a separate read limiter
   instead.
10. **Never retry a 401, and treat one as a whole-batch stop.** As of `API.md` §1.3
    (upstream `fd747aba`, 2026-08-18), failed *Bearer-authenticated* attempts are counted
    **per source IP at 60/minute** and blocked before authentication even runs, turning a
    stale token into a `429` with a longer backoff. The counter is per-IP, not
    per-account: retrying a dead token behind an institutional NAT blocks other people's
    clients too. So a 401/403 is a property of the *credentials*, never of the record —
    `batch_runner.py` aborts the batch on either (`_ABORTING_ERRORS`) rather than
    isolating it per proposal, and public lookups use `get(..., public=True)` so they
    send no token to spend. Stop and get a new token.
11. **`ok: true` does not mean the field was written.** On `basicinformation`
    create *and* update, `postings` create, `possessions` create, and `sources`
    create/update, the server **silently drops** unknown or blacklisted fields and still
    returns `200 ok:true` (`API.md` §4.6). A typo'd column name on those paths is not an
    error, it's a missing value. `models.py`'s client-side whitelist is what protects
    these paths — it is enforced before every `create`/`update` in `mutation_api.py`, so
    never work around it. **Note the client does not yet verify writes for you**:
    `batch_runner.run_batch()` records a `200` as `status="success"` without inspecting
    `result.row`. It does, however, **stop the whole batch on an indeterminate
    write** — a timeout or a 5xx on a mutating request, where the row may or may not
    exist. Neither is retried (the retry would be the second write), and continuing
    past one would mean later rows referencing something whose id was never learned,
    with a re-run duplicating whatever did land. One uncertain row, named in
    `results.json`, is the recoverable outcome; reconcile it against
    `GET /api/v2/operations` before re-sending anything. For the same reason a
    write never follows an HTTP redirect: `requests` would re-send the body
    transparently. After a real (non-dry-run) write that matters, read the row back
    yourself via `/api/v2/get` and compare — don't infer it from the exit code.
    **One exception, of capability rather than judgement — and it is narrower than
    "these resources cannot be read".** `/api/v2/get`'s resource table
    (`API.md` §566–581) covers the 13 person resources plus `nianhao` and, since
    upstream `a9fb97a5`, `entry-code-type-rel`, and since `f0ccc772`
    `social-institution-types` and `biog-inst-codes` (whose read-back is therefore an
    ordinary `/api/v2/get`); anything else
    is `501 目前尚未支援此取得模式`, which is the documented answer there, not a
    failure. So read back through the **public lookups** instead, which several of
    these do have: `GET /api/select/search/addr` or `/api/code/addr` for `ADDR_CODES`,
    `GET /api/select/search/entry` for `ENTRY_CODES`,
    `GET /api/select/search/office` for `office` (`docs/07` §2.3 — this is why
    `fetch_current_values()` reports "couldn't fetch" for an aggregate proposal).
    `ADDR_BELONGS_DATA`, `ADMIN_CAT_CODES`, `char_variant_map` and `OFFICE_TYPE_TREE`
    have no read surface at all: for those the create response is the only sighting,
    so take `result.pk` **and** `result.row` (§13.2) at the time, and afterwards
    `GET /api/v2/operations` is the only record.

    **Once it is reconciled, resume with `python -m cbdb_agent resume`, never by
    hand.** It reads the submitted `proposal.yaml` and its `results.json`, drops
    what landed, rewrites every reference to a landed row into the id the server
    gave it, and refuses until a `reconciliation.json` says — with evidence — what
    became of each indeterminate proposal. Editing the old file instead loses which
    ids the first attempt assigned, and those ids are exactly what the remaining
    rows reference.
12. **Code-table and entity-aggregate writes are a different, higher risk class than
    person data — never create, change or remove one on your own initiative.** This covers
    every code table that can be written — `text-codes` (new `TEXT_CODES` rows),
    `char-variant-map`, and, since 2026-09-11, **`addr-codes`, `addr-belongs-data`,
    `admin-cat-codes` and `office-type-tree`**, and since 2026-11-19
    **`entry-codes`**, and since 2026-11-20 **`entry-code-type-rel`**, and since 2026-12-22
    **`social-institution-types`** and **`biog-inst-codes`** — plus the `office`,
    `social-institution` and `text-entity` entity aggregates, and `merged-person`. What
    they share is
    **blast radius**: they are global reference data, referenced by potentially tens of
    thousands of person rows and visible to every other user, so a mistake is not
    confined to one record. Reversibility differs and it is worth knowing which you are
    touching: the **code tables have no delete path at all** (`403`/`501`, `API.md`
    §13.3), and a `TEXT_CODES` row is only partly correctable afterwards — just
    `c_title`, never `c_title_chn`. The **entity aggregates *do* support `delete`**
    (§13.4), guarded by `409` reference checks, so a mistake there is recoverable if
    nothing has referenced it yet. Either way: a missing book title or office code is
    something you **report to the user as a finding**, with the evidence; you create it
    only if they say to. **This is the part of rule 12 that matters, and it is a
    judgement rule, not a field**: if a batch needs a book title CBDB does not have,
    you say so and show the evidence. You do not add the row to get the batch moving.
    **The same applies to changing or removing one**, and for `office` more so than
    for a create: its `update` is a full-row overwrite, so an omitted field is
    written as `NULL` over whatever was there. Correcting a global row on your own
    judgement is the same act as inventing one, with a live row's worth of extra
    reach.
    Mechanics and traps: `docs/07-api-md-digest.md` §2.2–2.4.
    **What marks such a resource.** `ResourceSpec.is_global_reference_data`. It is a
    label, not a gate: the preview and the review page use it to say "this row is not
    one person's record — visible to every CBDB user, referenced by any number of
    them", which is the fact a reviewer cannot read off a resource string, and which
    decides how carefully the row is worth reading.
    **There is no `approved_by` field, and there was one until 2026-09-14.** It asked
    the person holding the token to countersign a row they were about to write with
    that same token, and the server stamps `user_id` on every `operations` row
    regardless — so it recorded nothing the operations log did not already have, in a
    place only this client could read. Do not reintroduce it; if you find a mention in
    an older document, it is stale.
    Eleven such resources are modelled today:
    **`text-codes`** (create only; `update` is not modelled since the server only allows
    `c_title`, and `delete` is disabled server-side), the three place-name tables opened
    (committed upstream 2026-09-10, pulled and modelled here 2026-09-11) —
    **`addr-codes`**, **`addr-belongs-data`** and **`admin-cat-codes`**
    (create + update, no delete; see the six-table note below) — and **`office`**
    (create + update, no delete — see `docs/04-field-whitelists.md` §15 (and §16–18
    for the three place-name tables) and
    `docs/10-office-aggregate-design.md`). Two things about `office` that do not apply to
    the code tables: its `update` is a **full-row overwrite**, so an omitted field is
    written as `NULL` (the client refuses a partial payload — `full_overwrite_update`),
    and **the server has no duplicate-name guard on create**, so
    `preflight.assert_office_create_is_not_a_duplicate()` runs a *live* check before any
    office create and must never be replaced by a snapshot lookup.
    The sixth, modelled 2026-10-07, is **`social-institution`** — **create and
    update**, no delete, to write institution aliases (`alt_names`, opened upstream that day; see
    `docs/12-social-institution-aggregate.md` and `docs/04-field-whitelists.md` §19).
    Its update is a full-row overwrite like `office`'s, **except `alt_names`**: absent
    = the aliases are untouched; present = the alias table is reconciled to exactly
    that list, deleting the rest — and the aliases have **no read endpoint**. So the
    payload is built from a live read (`social_institution_aggregate.read_institution`,
    aliases from snapshot + operations log), and `MutationApi.update()` re-checks
    immediately before sending that the list deletes no existing alias, and afterwards
    that the server's `alt_names_removed` equals the declared removals — any other
    count (e.g. an alias added by someone else in between, which upstream cannot
    refuse) stops the batch as an indeterminate outcome. Removing an alias must be declared in the client-only `alt_names_removed`, and
    both checks match it exactly. Its create takes only the six keys the server reads
    (the rest is ignored server-side, so it follows as an update) and runs a live
    same-name-same-address check first. Never send `alt_names` from memory or a
    hand-typed list.
    The seventh, modelled 2026-11-18, is **`text-entity`** — **update only** — the
    one path to most of a book's `TEXT_CODES` row (the bare `text_codes` update takes
    `c_title` alone; see `docs/04-field-whitelists.md` §20). A full-row overwrite like
    the others, and **its edition rows are the opposite of `alt_names`**: upstream
    reads an absent `instances` key as `[]`, and `[]` deletes every
    `TEXT_INSTANCE_DATA` row the book has. So `instances` is required on every update,
    the edition rows have no read endpoint (they come from snapshot + operations log,
    `text_entity_aggregate.read_instances`), and this client only lets them be carried
    across **unchanged**: `MutationApi.update()` checks that live immediately before
    sending, and afterwards requires `instances_added`/`_removed`/`_updated` all to be
    0, stopping the batch otherwise.
    The eighth, modelled 2026-11-19 (opened upstream in `407a4e02` that day), is
    **`entry-codes`** (`ENTRY_CODES`) — create and update, no delete, both name
    columns required on create (they are NOT NULL and cannot be cleared through the
    API afterwards). Its aliases are `entry-codes`/`entry_codes`/`entrycodes`;
    `entry`/`entries`/`entry_data` are the **person** sub-resource `ENTRY_DATA`.
    A live exact-name check (`preflight.assert_entry_create_is_not_a_duplicate`,
    via `/api/select/search/entry`) runs before every create. See
    `docs/04-field-whitelists.md` §21.
    The ninth, modelled 2026-11-20 (opened upstream in `a9fb97a5`/`23bd0434`), is
    **`entry-code-type-rel`** (`ENTRY_CODE_TYPE_REL`, a code's entry type) —
    **create only** here. It is a pure link table: the two-column key
    (`c_entry_code`, `c_entry_type`) is the whole row, so `changes` is always
    empty and there is no update. `c_entry_type` is **text with a significant
    leading zero** (`"08"`, never `8`): `ResourceSpec.text_key_fields` refuses
    anything but the exact string, in staging and again before sending — an
    unquoted `08` in YAML is the integer 8. The server checks both columns exist
    and answers 409 for an existing link, so there is no client-side duplicate
    check. It is readable through `/api/v2/get` (200 or 404), which is the
    read-back. Upstream also opens **`delete`** on it — the only code table that
    has one, since nothing references it — and that is **not modelled** yet. See
    `docs/04-field-whitelists.md` §22.
    The tenth and eleventh, modelled 2026-12-22 (opened upstream in PR #1411,
    `f0ccc772`/`640e1567`), are **`social-institution-types`**
    (`SOCIAL_INSTITUTION_TYPES`) and **`biog-inst-codes`** (`BIOG_INST_CODES`) —
    create and update, no delete. Here the **code is client-supplied and
    required** (the project numbers these in advance; a taken code is 409), and
    the **server itself refuses a duplicate name on create** (409 `duplicate_of`),
    so there is no client preflight; both are readable through `/api/v2/get`.
    Not `social-institution` (aggregate) nor `social_institution(s)` (the person
    sub-resource). See `docs/04-field-whitelists.md` §23.
    `merged-person` is modelled too (2026-12-17, `person_merge.py`), which makes
    twelve in all.
    The rest (`char-variant-map`, `office-type-tree`) are still
    unmodelled, so a staging file naming one
    is rejected as an unknown alias — a safe outcome, but by absence rather than by
    design — **and by absence only here**: upstream accepts writes for both
    (`char_variant_map` create and update, `office-type-tree` create and update), and `social-institution` delete and
    `text-entity` create/delete, which are not modelled either. So if a task needs one of them, modelling it is the work;
    routing around `models.py` is not.
    **The creatable set grew and is now six tables** (upstream commits dated
    2026-09-10; pulled here 2026-09-11).
    `config/code_table_writes.php` in the target system is the registry
    `CodeTableCreateHandler` reads; anything not in it 501s. It holds `TEXT_CODES`,
    `char_variant_map`, and — new — **`ADDR_CODES`, `ADDR_BELONGS_DATA`,
    `ADMIN_CAT_CODES` and `OFFICE_TYPE_TREE`**, each with a matching `update`
    registered in `config/code_table_mutations.php` over the same column set.
    A seventh, **`TEXT_INSTANCE_DATA`** (`text-instance-data`, create and update),
    was opened upstream in `927c0460` (2026-11-05) and is **not modelled** here;
    don't mix it with `text-entity` for the same book — the aggregate's next update
    deletes any edition row it was not sent (API.md 13.2).
    An eighth, **`ENTRY_CODES`** (`entry-codes`, `407a4e02`, 2026-11-19), **is
    modelled** (see above); upstream API.md §13.3 now counts ten creatable
    tables. The properties below, written for the original six, hold for it too,
    except that it *is* readable through `/api/select/search/entry`, which is
    what its live duplicate check uses. `ENTRY_CODE_TYPE_REL` (API.md §13.2a)
    is registered there too but is the exception to most of them: no update,
    `delete` open, and readable through `/api/v2/get`.
    "Matching" means the whitelists agree, not that the write is a full-row
    overwrite: a code-table `update` is **per-field** (omit a column and it keeps its
    value; an empty `changes` is a 422). Full-row overwrite is the *aggregate*
    behaviour, below. And the symmetry is a fact about these four: `TEXT_CODES`
    update remains `c_title` only. `docs/11-salt-administration-design.md` §4 records what the gap used to
    be and why half that dataset had to ship as a SQL script; that half now goes
    through the API like anything else.

    Five properties of these six that shape how you use them, none of which the
    person-resource habits cover:
    - **`delete` is disabled on all of them** (`API.md` §13.3): `403` on
      `mode=direct`, `501` on `mode=proposal` — the second means "no such handler",
      not "not allowed for you". `ADDR_CODES` and
      `ADMIN_CAT_CODES` have a full-row update so a wrong value is correctable;
      **`ADDR_BELONGS_DATA`'s update whitelist is only `c_source`/`c_pages`/`c_notes`,
      so a wrong parent or a wrong year in its four-column key is permanent.**
    - **`create` is `direct` only** — `mode: proposal` gets a 501. Code tables can be
      *changed* by proposal but not *added to*.
    - **No `/api/v2/get`.** `API.md` §13.2 words this as "no `/api/v2/read`
      definition", but the endpoint is `/api/v2/get` and for these six it answers
      `501`; among the code tables only `nianhao`, the link table
      `entry-code-type-rel`, and (since `f0ccc772`) `social-institution-types` and
      `biog-inst-codes` have one. `ADDR_CODES` is still
      readable through the public lookups (`/api/select/search/addr`,
      `/api/code/addr`) — which is what makes its duplicate check an ordinary live
      query. The other five have no read surface at all, so take `result.pk` **and**
      `result.row` at create time; afterwards `GET /api/v2/operations` is the only
      record.
    - **The server does not dedupe, and the name columns have no unique key.** Sending
      the same `ADMIN_CAT_CODES` name twice makes two rows, and every address that
      then picks one splits across two synonyms. Check before creating — and check
      **twice**, because the two moments are different: once where the batch is
      generated (`src/cbdb_agent/places_and_offices/live_state.py` shows the composition that answers
      this for a table with no read endpoint, without letting the snapshot decide on
      its own), and again immediately before the request
      (`preflight.assert_addr_create_is_not_a_duplicate`, called from
      `mutation_api`). The review sits between the two and is meant to take time;
      anything anyone else enters in that window would otherwise land as a permanent
      duplicate. `ADMIN_CAT_CODES` gets only the first check — it has no read
      endpoint to ask at submit time — which is one more reason to keep the number
      of category rows in a batch to the two that are genuinely needed.
    - **`ADDRESSES` is a derived cache**, rebuilt only by
      `php artisan cbdb:regenerate-addresses-table`. Places created through the API
      stay invisible to posting autofill and dynasty homonym disambiguation until
      someone runs it.
    If you model one, set `is_global_reference_data=True` on it, and keep the
    distinction the existing wording makes: code tables have no delete path at all,
    the entity aggregates do while nothing references the row (`API.md` §13.4). See
    `models.py`'s comment on the flag.
    **One more trap: near-identical strings mean entirely different resources.**
    `office` is the entity aggregate (global reference data) while `offices` resolves
    to the **postings sub-resource** (one person's appointment record — and postings
    wins the server-side dispatch); likewise `social-institution` (hyphen, entity) vs
    `social_institution` (underscore, the person sub-resource `BIOG_INST_DATA`); and
    `text-entity` (the document aggregate) vs `text`/`texts` (the person's
    `BIOG_TEXT_DATA` sub-resource) vs `text-codes` (the bare code-table create). Read
    the separator, and prefer the unambiguous spelling. Two client-side consequences:
    registering `offices` as an alias of the `office` spec would route every routine
    postings write through the aggregate's whitelist and label it global reference
    data; and `http_client` refuses `offices`/`office-load` on the wire outright,
    because which table they hit is registry order it cannot see.

## Where code goes — tools vs cases

Two kinds of thing live in this repo and they must not be mixed. The test is one
question: **would the next job need this unchanged?**

Five directories, and every file belongs to exactly one of them. Three hold code and
prose a human writes; `data/` holds only what a program generated.

| Directory | Holds | Named after |
|---|---|---|
| `src/cbdb_agent/` | **the abstract program**: the only Python the project installs and imports. Every line operates on a *kind* of CBDB data — a resource, a code table, an endpoint — and knows nothing about any particular contribution. | the API surface it operates on (`mutation_api`, `staging`, `preflight`, `places_and_offices`) |
| `review/` | **the pages a human opens**, and nothing else: two shared HTML review surfaces plus one thin `review/<case-id>/index.html` per case saying which to open. No Python, no data. | what it is for (`batch.html`, `dataset.html`) |
| `cases/<case-id>/` | **one job's content**: the facts of this contribution, plus code that will never be reused. | the subject (`salt-administration`, `yuan-18-persons`) |
| `docs/` | the reasoning and the accumulated experience. `docs/02-review-log.md` is append-only. | the topic |
| `data/staging/<batch-id>/`, `data/processed/<batch-id>/`, `data/build/<case-id>/` | generated and submitted artifacts. **Gitignored** — they hold unpublished source material and the content of real writes. | the batch or case id |

Rules that follow, all of them binding:

1. **Never name anything under `src/` or `review/` after a job** — except a
   `review/<case-id>/` entry point, which is a pointer and holds no logic.
   `tools/salt-admin/` existed until 2026-09-18 and was wrong three times over: named
   after one job, holding that job's facts, and sitting in a directory whose name
   (`tools/`) said nothing `src/` did not already say. The next place-name import
   would have had to live inside it or copy it. **Do not add a top-level directory
   for code**; the three that hold code and prose are `src/`, `review/` and
   `cases/`, and they are enough.
2. **Never put a job's facts in `src/`.** Dynasty windows, a source's own spellings,
   which rows a human has ruled on, translation and romanization conventions, the
   reader for one spreadsheet's column layout, the prose on a review page — all of it
   is content and belongs in `cases/<case-id>/case.py`. If a module in `src/` tests
   for a string that only this job uses, that string is content that leaked.
3. **A case is loaded at the edge and passed inward.** No module in `src/` may
   name a case in an `import` statement — `cases/` is not a package and is not
   installed. (`load_case` does register the module it executes, under a
   `cbdb_case_<name>` key; "never imported" is about the import *graph*, not about
   `sys.modules`.) Exactly one function loads one:
   `places_and_offices.build_dataset.load_case` reads `cases/<name>/case.py` by path,
   checks it exposes every name the tool will touch, checks its `CASE_NAME` matches
   its directory, and fails by naming what is missing. Everything below that entry
   point receives the case as an argument (`pipeline.build(case, ...)`), so the tool
   runs against any case and can be tested against a synthetic one.
4. **Most cases have no code at all.** Four of the five cases so far are a
   hand-written `proposal.yaml` run through the CLI. A `case.py` is for when a job
   genuinely needs to generate its batch; do not invent one to have somewhere to put
   things.
5. **Every case gets a `cases/<case-id>/README.md`**, whether or not it has code:
   what the job was, which batch ids it produced, what actually landed, and which
   `docs/` section carries the reasoning. The batches are gitignored, so without this
   a fresh clone shows no trace that the work happened. **This repo is public**, so:
   facts only, no verbatim source text, no reproduced `c_notes` content, and no
   unpublished personal data — a historical figure's name and `c_personid` are
   already public in CBDB and are fine, an unpublished reader's genealogy is not.
   A claim that cannot be checked against a batch file, `docs/02` or git history gets
   logged in `docs/02` first or left out. `cases/README.md` is the index and its
   table must stay in step, and so must `review/<case-id>/index.html`.
6. **Case ids are the subject, batch ids carry the date.** A case spans batches
   (`salt-administration` produced `2026-09-10-salt-administration` and
   `2026-09-18-salt-addresses`), so dating the case directory would date it wrong.
   Name a batch `<date>-<case-id>[-<what changed>]` so the mapping reads without
   opening the case README. The same id names the case's directory, its
   `review/<case-id>/`, its `data/build/<case-id>/`, and its `CASE_NAME`.
7. **A case-only dependency goes in `requirements-dev.txt`, never `pyproject.toml`.**
   `openpyxl` is there because one case reads a spreadsheet; submitting data has
   never needed it. `pyproject.toml` carries only what the abstract program needs to
   run.
8. **Tests of the tool live in `tests/` and may use a real case — say which.**
   `tests/test_places_and_offices*.py` load `cases/salt-administration/case.py` at
   module scope, which binds the tool's suite to one job's content. Accepted for now
   because it is also the only end-to-end coverage there is, but it means deleting a
   case breaks the tool's tests. When a second case arrives, give the tool a
   synthetic one to test against instead.

## Review workflow for changes in this repo

Per the project's process (see `docs/01-implementation-plan.md` §11): after finishing
a milestone, get a read-the-diff review agent to sign off with no serious issues, then
run `codex exec --dangerously-bypass-approvals-and-sandbox` (via `Write-Output "..." |`
to avoid stdin blocking, with `$env:HTTPS_PROXY`/`$env:HTTP_PROXY` set for proxy access)
as an independent second review, and resolve its findings too, before starting the next
milestone. Log both passes in `docs/02-review-log.md`.

**Mutation testing runs with `PYTHONDONTWRITEBYTECODE=1`, and clears every
`__pycache__` first.** Python invalidates a `.pyc` on the source's (mtime, size),
and restoring a backup puts back an older mtime — so a same-length edit
(`"proposal.yaml"` → `"never-matches"`, both 13 characters) leaves the interpreter
running bytecode compiled from the mutated file. That happened on 2026-09-19 and
made one run's results a mix of old and new code. A same-length edit is exactly
what a careful mutation looks like, so this is not an edge case.

## Git workflow

This repo is public (`github.com/cbdb-project/cbdb-inputter-agent`) with `main`
branch-protected: linear history is required, force-pushes and branch deletion on
`main` are blocked, and merge commits are disabled at the PR level (only squash or
rebase merge). Practical rules that follow from this:

- **Never push directly to `main`.** Branch, open a PR, merge via the GitHub UI
  (squash or rebase — either is fine, just not "create a merge commit").
- **Never `git merge` a feature branch into `main` locally and push the result** —
  that produces a merge commit, which GitHub will reject anyway (linear history is
  enforced), but don't rely on the rejection; branch + PR is the actual workflow.
- If your branch falls behind `main`, `git rebase origin/main` it before opening/
  updating the PR, rather than merging `main` into your branch.
- Delete-branch-on-merge is enabled — a merged PR's branch is cleaned up
  automatically; don't recreate it under the same name for unrelated work later.

## Local dev / testing

Point `CBDB_API_BASE_URL` at a local `cbdb-online-main-server` instance instead of
production whenever testing new code paths. The user's standing local instance is
running at `http://localhost:8000` (confirmed by the user 2026-07-08; this also
matches Laravel's generic `php artisan serve` default, brief §7) with a dedicated,
permanent test account (`cbdb-inputter-agent@local.test`, `canWriteDirectly()`-capable
— never delete it); `.env` is already pointed at it. Still always check `.env`'s
current `CBDB_API_BASE_URL` rather than hardcoding a port anywhere in code — it can
change. Never use a production token for anything other than deliberate,
user-confirmed production writes.

**The local instance is a full mirror of production data**, not a synthetic/empty
test DB — real historical `c_personid`s (e.g. 陳俊卿 10884, 陳文龍 15213) exist there
with their real rows. So when you need to look up or verify a real CBDB record for
a data-correction task: **try the local instance first** (it's already configured,
no token juggling needed) before assuming you need a separate production token or
asking the user for one. Two concrete gotchas that wasted a round-trip once already:
- If the local server seems unreachable, re-check with a plain `requests.get()` /
  `netstat` before concluding it's down and reaching for production — a transient
  connection hiccup looks identical to "not running."
- `MutationApi.get()` (unlike `create()`/`update()`/`delete()`) does **not**
  auto-merge `person_id` into `target_pk` — for a multi-field-PK resource (e.g.
  `kinship`'s PK is `c_personid`+`c_kin_id`+`c_kin_code`), you must include
  `c_personid` in `target_pk` yourself or the server 422s "缺少必要的複合主鍵參數"
  (this is different from the *staging-file* schema's `target_pk`, which
  deliberately excludes `c_personid` — see `staging.py`'s module docstring; that
  exclusion only applies to `Proposal.target_pk`, not to a direct `MutationApi.get()`
  call).

## Reverse-pair mirror sync (`kinship`, `associations` — check before every write)

**Discovered the hard way (2026-07-17):** updating `c_notes`/`c_source`/`c_pages`
(and, for `associations`, `c_assoc_first_year`/`c_assoc_last_year` too) on one
direction of a mirrored-pair resource **automatically overwrites the same fields
on the reverse-direction row**, server-side, in the same transaction. Confirmed in
`KinshipMutationHandler::afterDirectUpdate()` and
`AssociationMutationHandler::afterDirectUpdate()` (both call
`BiogMainRepository::sync*MirrorOnUpdate()` with the just-written row's new
content-field values; both declare a `CONTENT_CONFLICT_FIELDS` constant naming
exactly these fields). For `kinship` specifically: `c_kin_code=243` (10884→15213)
and `c_kin_code=62` (15213→10884) are **not two independently-editable rows** —
they're two views of one relationship, and the server keeps their content fields
in lockstep. Submitting two proposals in the same batch that intentionally write
*different* `c_notes` text to the forward and reverse row (as an earlier version
of this repo's own worked example in `docs/06-staging-preview-design.md` did) will
silently corrupt data: whichever proposal's mutate call runs *last* wins, and its
mirror-sync clobbers whatever the *other* proposal had just written — the server
returns `200 ok:true` for both, so nothing in the response signals the corruption.
The server does have a conflict-detection guard (`conflictBaselines()` /
`MirrorConflictException`, 409) for when the mirror row has genuinely diverged
from what it "should" be — but two same-batch writes racing each other on the
same pair don't trip it, because each write's own baseline is computed *after*
the other write's mirror-sync already ran.

**Before writing to `c_notes`/`c_source`/`c_pages` (or the assoc year fields) on a
`kinship` or `associations` row, always `GET` *both* directions of the pair
first**, then:
- **Same content, or one side blank** → safe to proceed with a single-direction
  `update`; the mirror sync will propagate it to the other side automatically.
  Don't also submit a second proposal for the reverse direction with the same
  intent — it's redundant at best (the server will 422 `no_effective_changes` if
  the mirror-sync already made it a no-op) and duplicated-write risk at worst.
- **Different content on the two sides** → stop and get a human decision on how
  to merge them (concatenate, pick one, rewrite) — never let whichever proposal
  happens to submit last silently overwrite the other's genuinely-different
  content.
- If the field already has content and the task is to *append* rather than
  replace: preserve the existing text **byte-for-byte** in the new value (verify
  with an exact prefix match before submitting — the existing text may contain
  characters that look like plain spaces but aren't, e.g. U+00A0 non-breaking
  space instead of U+0020; a naive "same-looking" retype can silently normalize
  these and count as an unintended edit to content you were only supposed to
  leave alone).

**The sync copies the whole row, not the fields you changed.** Read on
`origin/develop` (2026-10-06): `afterDirectUpdate` builds the mirror from the forward
row *after* the update (`$dataMirror = $newArray`), rewrites only the people, the
relationship codes and (for associations) the kin ids, and `update()`s the reverse
row with all of it. An update of `c_occasion_code` alone therefore also overwrites
the reverse row's `c_source`, `c_pages`, `c_notes`, `c_addr_id`… — and the server's
409 guard checks only the content fields that changed, so it is no backstop for the
rest. The paragraphs above name the fields where this was first noticed; the rule
applies to every column.

**That read is `python -m cbdb_agent check-mirrors --staging <file>`** (`mirror_check.py`),
not a hand-built `/api/v2/get`, and it is run again **immediately before `submit`** —
a verdict is only as old as its read. It checks every `kinship`/`associations`
update, finds the reverse row by the server's own locator (associations: other person,
this person as `c_assoc_id`, the OLD title and first year, the pair codes; kinship:
`c_kin_id` = this person and the union of reverse codes), reads it raw, and compares
every column the server writes, text byte for byte: blank, in step with the forward
row, or already the value the server will write is safe; anything else is divergent.
An update that makes the server *create* a missing reverse row (an association update
sending a pair code; a pair-only kinship update) is reported as `backfill`, never safe. It records the answer in the proposal's `mirror`
conflict, flags a second proposal in the same batch writing the same row or its
reverse, and never overrides a reviewer's resolution. **Do not look the reverse row
up with the forward row's `c_kin_id`/`c_assoc_kin_id`:** the server writes the
forward person's id into both on every association mirror row, so the forward row's
0s miss it, and a 404 there is not damage (docs/02, 2026-10-06 — reported as damaged
once, wrongly).

**A `kinship` update whose `changes` contains *only* `c_kinship_pair` is not a
narrow edit — it can create a row under the other person.** `API.md` §9.8 says
flatly that `kinship.update` (unlike `associations.update`) never back-fills a
missing mirror row. That is true only of an *ordinary* update: §12.2's table and
§12.4 both carve out the "pair-only" repair path — `changes` holding
`c_kinship_pair` and **no** `KIN_DATA` column — which **does** back-fill. Reading
§9.8 alone and concluding "kinship never back-fills" is how you'd unknowingly
insert a brand-new `KIN_DATA` row under someone you weren't editing. Treat any
pair-only kinship write as a two-person change: `GET` both directions first, same
as for the content fields above. Two related traps from the same chapter: if the
forward code has no authoritative reverse in the code table, the mirror row is
still created with the reverse code as sentinel `0` (未詳) and **no divergence
detection at all**; and `meta.force` on a multi-candidate drift converges only the
*first* candidate, leaving the rest. See `docs/07-api-md-digest.md` §3.

**Also:** a live *write* against production (`CBDB_DRY_RUN=false`), even from a
correctly-argued ad-hoc verification script using `http_client.py`/`mutation_api.py`
directly rather than a raw HTTP call, may be blocked by Claude Code's own
permission classifier — it doesn't know the script is using the sanctioned
client under the hood. When that happens, don't try to work around it: build a
proper `data/staging/<batch_id>/proposal.yaml` and submit it through
`python -m cbdb_agent submit --staging <path>` instead. This isn't just a
workaround for the block — it's the actually-correct path per this repo's own
design (staged, previewed, reviewed, audited), and an ad-hoc script was cutting
a corner that shouldn't have been cut for a real production write in the first
place.
