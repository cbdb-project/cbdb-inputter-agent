# 地方志人物志: the duplicates sheet (消歧表)

The user asked for every group of the duplicates sheet of the 地方志人物志 workbook to be
verified as one person and merged in production: 1,344 groups, each a person1 to keep
and one to seven ids to merge into it, with the research assistant's reason. Decisions
the user made on 2026-12-17:

* merge fully through the API (copy, delete, retire the merged id, record the merge), not
  only the manual preparation the training describes;
* keep person1 as listed, also in the 50 groups where it is not the smallest id;
* leave nothing about the merge in any note;
* where a merged id no longer exists, only record the merge (MERGED_PERSON_DATA);
* where an id appears on several rows, fold those rows into one group kept under the
  smallest id (13 such clusters, 27 rows; this overrides keep-person1 for them);
* group r38 (元好問 10074 / 元遺山 118324) is one person despite the different names.

No code of its own: the tool is `python -m cbdb_agent merge-duplicates`
(`src/cbdb_agent/person_merge.py`, `person_merge_run.py`), the reasoning is in `docs/02`
(2026-12-17), and the method is the project skill `.claude/skills/cbdb-person-merge`.

## Batches

`2026-12-17-difangzhi-duplicates-c<NNNN>-{A,B,C}[-resume]`: one batch per phase per chunk
of up to 20 groups (A copies onto person1, B deletes, C retires the merged ids and
records the merge). The per-group outcome is in `data/build/difangzhi-duplicates/state.json`
(gitignored).

## Outcome

Complete for this pass, 2026-12-17. Pilot first: 5 groups, 80 writes, all verified live.

* 1,330 groups after folding the rows that share ids. 982 merged and verified live
  (the merged ids are `<待删除>`, person1 holds the copied rows and no relation to them,
  and each has its MERGED_PERSON_DATA row). The report's 已處理 sheet has 988 rows.
* 166 batches, 12,054 successful writes.
* 14 writes failed and were reconciled before the run continued: 4 network or 5xx
  interruptions (halted, then reconciled op by op against the live server), and 10
  conflicts. The conflicts were: an alias update refused after bracket normalisation
  (dropped); a kinship copy whose mirror the server had already made (409 on create,
  404 on delete); an MPD row added after the snapshot; and a kinship copy whose
  reverse row already existed with a different source (the existing, more detailed
  row was kept).
* Not merged (the report's 有疑問 sheet has 359 rows): names that differ, birth or
  death years apart, gender, a merged id that is itself an earlier merge's keeper, a
  live state that drifted from the snapshot, ids already soft-deleted but still
  holding rows. 95 groups are deferred because a kinship/association row links them
  to a group merged in this run; re-plan them from a snapshot built after
  2026-12-17 by re-running the same command.
