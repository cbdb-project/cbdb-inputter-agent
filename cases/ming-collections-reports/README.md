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
`…-errors` (21 rows), `…-names` (14 rows) and `…-text` (1 row).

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
* **TEXT_CODES 17684** (rule 12), held back at first and done once the user approved it
  on 2026-12-18: the title is now 芝軒集: 五卷 and the alternative title 澹菴集(5卷), with pinyin
  zhi xuan ji (`text-entity` update, batch `2026-12-18-ming-collections-reports-text`;
  the book has no edition rows; read back).
* **Not done:** the conflict notes on the 唐能 roster relations (Q-27750-254464), and a
  北流 posting for 33432 (the source does not name the office).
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
* **The last eight, the same evening, on the user's decisions** (batches
  `…-decisions`, `…-prep`, `c0015`–`c0017`). 130492/134779: 134779's 1535 進士 row was
  deleted first (130492 was born 1520; the roster gives 1559). 66754 was renamed 李銅,
  following the 墓表. 1401/524201 were confirmed as the same man across the dynasty gap.
  130680/347193: the earlier merge record 498764 → 347193 was moved to 130680 first.
  179539's 子 of 20536 was replaced by 長子 (182). r51, r54, r68 and r156 needed tool
  fixes, not decisions (`docs/02`, 2026-12-18 evening). Item 50 also gained a 北流縣丞
  posting for 33432 (source 弘治《徽州府志》 5861, 卷八), read from 「改廣西北流縣」
  after 江安縣丞.
* **Result: all 171 items done.** All 167 groups are closed: 163 merged and verified, 4
  already merged by others. All 7 error items are done. Q-27750-254464, revised with the user
  (batch `…-tang`): no "identity undetermined" wording. Instead, a factual note on 唐吉祥's
  three conflicting roster relations (祖 達甫, 父 能, 母 方氏) saying what the roster and the
  epitaph each state, and that both lines go back to 唐清之 254462 (since item 51 also 唐潤's
  father). The 父 唐中 relation gained the epitaph as its source (梧岡集 6788, 卷八).
  曾祖 and 妻 were left alone, since they do not conflict. The mirror check found all four
  reverse rows blank; they were read back in step.
* **Feedback to the project:** `CBDB報送_2026-12-17_給CBDB_feedback.xlsx`, next to the
  report. It is a copy with two added sheets: 處理完成 (171 items, item 49 partial) and
  未處理 (empty).
