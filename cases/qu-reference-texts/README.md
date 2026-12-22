# Two modern reference works on qu: TEXT_CODES 72374 and 72375

The user asked for `TEXT_CODES` records for two modern reference works on qu (Chinese
song and drama), to be drafted from published catalogue information and from the
conventions of existing rows. Neither title was in CBDB: an exact-title check against
production and the 2026-12-18 snapshot both came back empty (the only near hits were
3347 and 16627, both 《曲話》, unrelated).

| `c_textid` | `c_title_chn` | `c_title` | `c_text_year` |
|---|---|---|---|
| 72374 | 中國曲學大辭典 | Zhongguo quxue da cidian | 1997 |
| 72375 | 歷代曲話彙編 | Lidai quhua huibian | 2009 |

Both: `c_text_type_id` `0201` (現代專著), `c_text_dy` 22, `c_text_country` 1,
`c_extant` 1, and a `c_notes` naming editors, publisher and dates, in the format of
66769. Catalogue sources: NDL, NLB Singapore, Douban and bookseller listings.

## Decisions made by the user (2026-12-22)

The draft was approved as proposed:

* 《歷代曲話彙編》 is **one row for the whole series** (唐宋元編, 明代編, 清代編,
  近代編); a citation names the part and volume in `c_pages`.
* Its `c_text_year` is the year the set was completed (2009); the part dates are in
  `c_notes`.
* `0201` rather than the broader `02`; pinyin written as words.

Left out because the sources disagree: the number of volumes of 清代編, and the
entry count of 《中國曲學大辭典》.

## Batches

| Batch id | Proposals | Outcome |
|---|---|---|
| `2026-12-22-qu-reference-texts` | 2 (`text-codes` / create) | **in production, verified**: 72374 and 72375 (operations 413734–413735), each read back through `/api/v2/texts/{id}` and equal to the staging file |
