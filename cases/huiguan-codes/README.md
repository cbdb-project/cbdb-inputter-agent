# 會館 codes: five institution types and six roles

The project agreed new codes for recording native-place lodges, guild halls, shops,
chambers of commerce and charitable cemeteries, and the roles people held in them.
The values were finalized in a project review sheet dated 2026-12-22 (not in this
repo). Neither `SOCIAL_INSTITUTION_TYPES` nor `BIOG_INST_CODES` could be created
through the token API that morning. Upstream opened both the same day in PR #1411
(`f0ccc772`, `640e1567`) at the user's request, and this repo modelled them as
`social-institution-types` and `biog-inst-codes` (`docs/04` §23; AGENTS.md rule 12).

| code | `SOCIAL_INSTITUTION_TYPES.c_inst_type_hz` | `c_inst_type_py` |
|---|---|---|
| 7 | 會館（同鄉會館） | Native-place lodge (huiguan) |
| 8 | 公所、行會 | Guild hall, trade guild (gongsuo) |
| 9 | 商號、字號 | Shop, firm (shanghao) |
| 10 | 商會 | Chamber of commerce (shanghui) |
| 11 | 義園、義地 | Charitable cemetery (yiyuan) |

| code | `BIOG_INST_CODES.c_bi_role_chn` | `c_bi_role_desc` |
|---|---|---|
| 26 | 會首/值年/總理會首/幫辦會首/糾首 | head of the association; annual rotating director |
| 27 | 首事/董事 | managing member; supervisor of affairs |
| 28 | 公直 | steward, overseer (gongzhi) |
| 29 | 經理人/司事/掌館人 | manager, caretaker, keeper |
| 30 | 掌櫃/經理 | shop manager |
| 31 | 夥計 | shop employee |

Roles 28–30 also carry a short English `c_notes` (28: the 公直 variants; 29 and 30
point to each other by institution kind).

## Decisions made by the user (2026-12-22)

* **Separators follow each table's existing rows**: `、` between terms in
  `c_inst_type_hz` (as in 佛寺、院、庵、等), `/` in `c_bi_role_chn` (as in
  配祀于/配饗于/祔祀于).
* **No trailing "of"/"at"** on the new role descriptions, as the review sheet had them.
* **Role 26**: the variant titles were moved from `c_notes` into `c_bi_role_chn`, and
  its `c_notes` left empty. Role 28's note was left in place.

## Batches

| Batch id | Proposals | Outcome |
|---|---|---|
| `2026-12-22-huiguan-codes` | 11 (5 `social-institution-types`, 6 `biog-inst-codes`, all create, codes given by the client) | **in production, verified**: every row read back through `/api/v2/get` and equal to the staging file (operations 413723–413733) |

## Checked before creating

A live `/api/v2/get` on production returned 200 for codes 6 and 25 (the current
maxima, so the endpoint was deployed) and 404 for each of 7–11 and 26–31. The server
itself refuses a taken code or a duplicate name on create, so the client ran no
separate name check.

The person editor caches its role list in the browser: a page already open needs a
reload before roles 26–31 appear in it.
