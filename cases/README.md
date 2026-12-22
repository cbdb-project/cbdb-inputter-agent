# cases/ — one directory per job

A **case** is one body of data work: a contribution to enter, a correction to make, a
question to settle. A **batch** is one `proposal.yaml` — one set of proposals meant to
go in together. One case produces one or more batches, and a batch that is never
submitted is still a batch: `yuan-text-codes` below was stopped deliberately, and
that is a result, not an absence of one.

This directory is the index of everything this repo has been used for. Each case has
a `README.md` recording what the job was, which batch ids it produced, what actually
landed, and where the reasoning lives. A case that needed a program of its own also
has a `case.py`.

Why the index is here rather than in `data/`: the batches themselves
(`data/staging/<batch-id>/`, `data/processed/<batch-id>/`) are **gitignored**, because
they hold unpublished source material and the content of real writes. So the batch
directories are local-only, and without this index a fresh clone would show no trace
of any work ever done. What is safe to commit — what the job was, which ids it used,
what the outcome was — belongs here.

See AGENTS.md, "Where code goes", for the rule that separates a case from a tool.

## The cases so far

| Case | Batches | Outcome | Design |
|---|---|---|---|
| [chen-junqing-chen-wenlong-kinship](chen-junqing-chen-wenlong-kinship/) | 3 (2026-07-17) | 2 local, then 1 to production | `docs/02` §*kinship/associations c_notes mirror-sync* |
| [yuan-18-persons](yuan-18-persons/) | 3 (2026-08-18 … 2026-09-30) | **complete** — 16 people created, 35442 and 106999 extended; 2 rows deferred | `docs/02` §*Yuan 18 persons* |
| [yuan-text-codes](yuan-text-codes/) | 1 (2026-08-18) | superseded — the user created the title by hand as 72220 (rule 12) | `docs/02` §*text-codes support* |
| [tang-zhi-mou-zhou-shi](tang-zhi-mou-zhou-shi/) | 1 (2026-09-04) | submitted — production, verified | `docs/10` |
| [salt-administration](salt-administration/) | 6 (2026-09-10 … 2026-09-19) | **complete** — all 118 rows in production | `docs/11` |
| [zhenanzhou-renhuai-suiyang](zhenanzhou-renhuai-suiyang/) | 1 (2026-09-21) | **complete** — all 6 rows in production, verified | `cases/zhenanzhou-renhuai-suiyang/README.md` |
| [wang-anshi-nianpu](wang-anshi-nianpu/) | 7 (2026-10-06 … 2026-10-07) | **complete** — titles 72223/72224, main batch 74/74 in production, verified; 王安石's 報寧 temple is its own institution 4012 (the 945 alias was undone) | `cases/wang-anshi-nianpu/README.md` |
| [jiangsu-yiwenzhi](jiangsu-yiwenzhi/) | 2 (2026-11-18) | **complete** — 66769's title record (via the newly modelled `text-entity`) and 63 citation page numbers in production, verified | `docs/04` §20 |
| [recommendation-entry-codes](recommendation-entry-codes/) | 6 (2026-11-19 … 2026-11-20) | **complete** — entry codes 350–352 linked to their entry types, 《寧志備考》 as TEXT_CODES 72269 with its compiler 560105, and 565838's source and texts carried to 560105, all in production, verified | `docs/04` §21–22 |
| [difangzhi-duplicates](difangzhi-duplicates/) | 166, one per phase per chunk (2026-12-17) | 982 groups merged and verified live; 95 deferred to a newer snapshot; the rest are questions for a human | `docs/02` §*person merge through the API* |
| [ming-collections-reports](ming-collections-reports/) | 11 (2026-12-18) | all 167 duplicate groups closed (163 merged and verified, 4 already merged by others) and all 7 error items fixed in production; feedback workbook returned | `cases/ming-collections-reports/README.md` |
| [huiguan-codes](huiguan-codes/) | 1 (2026-12-22) | **complete** — SOCIAL_INSTITUTION_TYPES 7–11 and BIOG_INST_CODES 26–31 in production, verified by `/api/v2/get` | `docs/04` §23 |
| [qu-reference-texts](qu-reference-texts/) | 1 (2026-12-22) | **complete** — 中國曲學大辭典 72374 and 歷代曲話彙編 72375 in TEXT_CODES, verified | `cases/qu-reference-texts/README.md` |

## Writing a case README

Facts only, and only facts that can be read off the batch files, `docs/02-review-log.md`
or the git history. This repo is public, so:

* **No verbatim source text and no reproduced `c_notes` content.** Summarise what the
  job was; do not quote what was entered. Those live in the gitignored batch
  directories, which is where they belong.
* **No unpublished personal data.** A historical figure's name and `c_personid` are
  already public in CBDB and are fine; an unpublished reader's genealogy is not.
* If a claim cannot be checked against a batch file, `docs/02` or git, either log it
  in `docs/02` first or leave it out.
