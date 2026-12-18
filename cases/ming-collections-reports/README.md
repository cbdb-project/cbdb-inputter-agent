# 明代文集碑誌整理項目: weekly error reports (報送)

The Ming-collections project (Harvard) sends CBDB lists of problems found while
entering epitaphs: duplicate persons, errors, additions. Each item carries the
CBDB ids, the argument, and the primary sources (collection, juan, 登科錄 year).
Their reference (`Q-<ids>`) is stable across reports.

## Report of 2026-12-17 (171 items: 164 duplicates, 7 errors)

The user asked, on 2026-12-18, for each item to be checked and, where it holds, fixed
directly in production.

Duplicates went through `python -m cbdb_agent merge-duplicates` (no code of its own).
The report's items were converted into a 消歧表 (`data/build/ming-collections-reports/duplicates-sheet.xlsx`, gitignored).
The record kept is the one the report names, which is not always the smaller id. Items
that name further pairs (Q-28349-253942: three generations; Q-130936-308372: the
father too) became extra rows. 167 groups in all. Every group was checked against the
weekly snapshot (shared 字/號, place, years, examination year, relatives). The 39 groups whose
names differ (名 vs 字, variant or miscopied characters) were confirmed with
`--confirm-same-person`, because each report argument is backed by an epitaph or roster.

Batches: `2026-12-18-ming-collections-reports-c0001…c0009-{A,B,C}`, then
`…-errors` (21 rows) and `…-names` (14 rows).

## Outcome

* **131 groups merged and verified live** (pilot of 5 first). One 409/404 pair
  (r137, a kinship row created twice from both directions) was reconciled by re-running.
* **Errors, all in production and read back:** 67549 named 胡濙; 244097 alias 辛達;
  244108 renamed 辛謙 with 字 文遜; 27750 alias 唐文中; 27752 唐炳 retired into 33432 唐文虎
  (false father link to 27751 removed, 北流 kept as 死所 not 籍貫); 34352's father
  changed from 27748 唐元 to 254462 唐清之, with 唐元 recorded as 伯父; 525139 renamed 于仁 (字 彥昭, 1368–1447).
  68332's 進士 year corrected from 1538 to 1508.
* **Post-merge names:** 130033 → 梁泂, 131621 → 舒清, 572012 → 王克恭, 200286 李? → 李㺬,
  plus the merged records' name forms as aliases where the keeper lacked them.
* **Not done; reported back:** retitling TEXT_CODES 17684 (rule 12: global reference data).
  Also not done: the conflict notes on the 唐能 roster relations (Q-27750-254464).
* **Second pass, the same day, planned from live rows** (`POST /api/mcp`, see
  `docs/02` 2026-12-18): three plan-and-run passes, batches `c0009…c0015`. Groups that
  had waited behind another group's merge ran in the next pass, so no snapshot was
  needed. **155 groups merged and verified in all.** Two 409/404 conflicts were the known
  "both directions" kinship pattern and were reconciled by re-running. In r40, one copied
  kinship row was dropped from the plan: the mirror of an orphan re-point had already
  created it, and the copy differed only by a trailing control character (DEL) in
  `c_notes`. 68332's group ran once its year was fixed.
* **Already merged by someone else** (merge record present, merged id retired):
  67724/130718, 129745/276731, 133126/264005, 277145/344980.
* **Stopped by the drift check on every pass:** 129901/353983 (r51) and 67048/248198 (r54).
  Production has not changed; `/cbdbapi/person` does not keep row counts. It shows one
  row for a posting with two address rows (129901's 432876: 4401 and 4569). It shows an
  entry once per entry type of its code (67048's code 173), so that entry appears twice.
  The check compares counts, so it trips every time. It also feeds the posting-create
  reconciliation, so it was left alone, and these two remain.
* **Need a human:** 1401/524201 (an empty record labelled Ming, but it is the Song person),
  66754/485916 (ASSOC_DATA kin ids point at 485916; 銅/鋼 name question),
  130492/134779 (進士 1559 vs 1535), 130680/347193 (347193 kept an earlier merge),
  113188/33395 (social institutions), 179539/33748 (more specific kin code).
