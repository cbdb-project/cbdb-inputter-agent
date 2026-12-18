---
name: cbdb-person-merge
description: 消歧 / 合併 CBDB 重複人物。用戶給出消歧表（duplicates sheet：RA、date、reason、notes、(保留)person1、person2…）要求核實並合併、或說「這兩個是同一個人，合併一下」「處理消歧表」「merge duplicate persons」時使用。涵蓋判斷是否同一人的標準、合併規則（保留哪條、互補資訊、未詳/少地址記錄的刪除、社會關係 c_text_title 規則）、經 cbdb-inputter-agent 的 API 實際執行合併的工具與三階段流程，以及輸出「已處理/有疑問」兩張表的做法。
---

# CBDB 人物消歧與合併

工作目錄：本倉庫根目錄（先讀 AGENTS.md）。
工具：`python -m cbdb_agent merge-duplicates`（`src/cbdb_agent/person_merge.py` 規劃，
`person_merge_run.py` 執行）。第一次實際使用：2026-12-17，《地方志人物志》消歧表，
case `cases/difangzhi-duplicates/`。

## 一、規則來源

1. **用戶的規則（2026-12-17，最優先）**
   - 通常合併到 person1（表頭就寫「(保留)person1」）——即使 person1 不是最小 id，也按表保留 person1（用戶確認）。
   - **同一個 id 出現在表中多行**（用戶 2026-12-17）：這些行（及經共同 id 連起來的所有行）併為一組，默認合併到其中**最小的 id**，不論哪行的 person1 是誰；各行 reason 去重後以「；」連接寫入 MERGED_PERSON_DATA。報告裡每一行都照該組結果歸類。`merge-duplicates` 的 `_overlap_clusters` 實作此規則。
   - 名字不同（如字/號作名：元好問/元遺山）會被自動列為疑問；用戶確認是同一人後，用 `--confirm-same-person r38,...` 記入 `data/build/<case>/confirmed-same-person.json`（之後每次運行都讀它），只撤銷「姓名不同」這一條疑問，其他檢查照舊。
   - 哪條記錄更翔實就保留哪條；兩條互補就把資訊合到保留的記錄上。
   - **不要在備注裡留資訊**（不寫「合併自 xxx」之類）。被合併者原有的 BIOG_MAIN 備注是史料內容，原樣接在 person1 備注後面（與中心合併程式相同，但不加它的 `[merged …]` 標記）。
   - 一條未詳、一條有具體類別（如別名類型）→ 刪未詳那條；兩條官職只差一個地址 → 刪沒地址那條。
   - 社會關係合併時用主鍵比對；**其他都相同、一條有 `c_text_title`、一條沒有（`[n/a]`）→ 刪沒有的那條**。
2. **CBDB 錄入培訓（消歧表一節）**，要點：
   - 判斷要靠人，理由要寫出處和頁碼；強證據＝字/別名（兩字以上）相同、字＋籍貫相同、字號＋籍貫相同；弱證據＝常見名＋只有「知縣」「進士」等共同身份、單字別名；年代差太大（如 index year 差百年）排除；**拿不準就不合併**。
   - 保留小 id、把大 id 獨有資訊補上去；BIOG_MAIN 只能手補（生卒年、戶籍、部族要補；享年通常不補）。
   - 地址：同地一條未詳一條籍貫 → 刪未詳；一大一小（省/府 vs 縣）→ 刪大留小。
   - 別名：「字 X」與「未詳 X」→ 刪未詳。著述：角色未詳與撰著者重複 → 刪未詳。
   - 官職：「學政」與「陝西學政」→ 刪籠統的，但先看備注（原文常錄在備注裡）。入仕：「順治四年進士」與「進士」→ 刪後者。
   - 親屬：「長子是A」與「兒子是A」→ 刪「兒子」。
   - 社會關係問題最大：作品標題 NA 與具體書名並存 → 刪 NA 那條。
3. **中心合併程式**（upstream `app/Http/Controllers/MergePreviewController.php::buildSqlPreview`）：把 25 個指向 BIOG_MAIN 的外鍵全部改指 survivor、BIOG_MAIN 以 survivor 非空值為準補空、寫 MERGED_PERSON_DATA（c_notes＝合併理由）、刪除被合併者；**姓名不同就拒絕合併**。快照裡既有的合併記錄就是它以 `load` 寫入的。

## 二、經 API 合併的做法（沒有 merge 端點）

一組 = keeper（person1）＋被合併者。對每個被合併者的每一行：

| 比較結果（keeper 行 r1 vs 被合併行 r2） | 動作 |
|---|---|
| r1 已涵蓋 r2（相同，或 r2 的欄位 r1 都有） | 只刪 r2 |
| r2 比 r1 更具體（多了地址/年份/具體類別/書名，或地址更小） | 在 keeper 上建 r2∪r1，刪 r1，刪 r2；主鍵相同時改用 update |
| 互補（各有對方沒有的） | 同上，建合併後的一行 |
| 無對應 | 在 keeper 上建 r2 的副本，刪 r2 |

比較細節（`person_merge.compare`）：`c_source/c_pages/c_notes` 是出處，不參與比較，只在 keeper 缺時補；
`0/-1/-9999/''/[n/a]/0000000/未詳` 視為缺值（所以「未詳類別」自動被具體類別吸收、`[n/a]` 書名被具體書名吸收）；
地址欄用 ADDR_BELONGS_DATA 判斷包含關係（小地址更具體）；官職把 POSTED_TO_ADDR 的地址集合當一欄；
親屬碼按 `c_kinrel` 判斷具體度（S1/S2/Sn ⊂ S、B+/B- ⊂ B、W1 ⊂ W）。

關係表（kinship/associations）**只建、刪，不更新**（更新會把整行同步到對方的鏡像行）。刪除會連帶刪對方鏡像；
建立會自動建鏡像。組內人物互指的關係只刪不建。別人指向被合併者、而被合併者沒有反向行的「孤兒」關係：
在對方名下建一條改指 keeper 的副本再刪原行（keeper 已有與該人的關係則只刪）。

BIOG_MAIN：只補 keeper 的空欄（生、卒、floruit、index year/addr、民族、戶籍、部族、郡望、朝代）；備注原樣接續。
被合併者最後 `basicinformation delete`（軟刪除：改名 `<待删除>`）＋ `merged-person create`（c_notes＝消歧表的 reason）。
`merged-person` 在 2026-12-17 才建模（models.py，global reference data）。

## 三、自動判為「有疑問」的情形（不寫）

姓名不同（繁簡/異體除外，用 opencc t2s＋少量異體表）、朝代相距 >30 年、生卒年相差 >10 年、性別不同、
指數年相差 >80 年、同一入仕途徑年份相差 >6 年、被合併者不在庫中、已有 MERGED_PERSON_DATA、
同一 id 出現在消歧表多行、其他人的 ASSOC_DATA.c_kin_id/c_assoc_kin_id 或 ENTRY_DATA 指向被合併者、
有 API 無法複製的非空欄位（BIOG_TEXT_DATA 年份、ENTRY_DATA.c_entry_dy、c_litgenre_code）、
被合併行的親屬碼比 keeper 更具體（需替換鏡像，順序無法保證）、關係行主鍵相同需補全、
執行前線上讀取與快照不一致（drift）、任一階段部分失敗、事後核驗不符。
相差在容差內的生卒年、相鄰朝代（隋/唐、明/清、南北朝/北周…）只記 note，保留 person1 的值。

## 四、執行流程（可隨時停、隨時續，可分批）

```
# 1. 只規劃（人物資料經 MCP 線上讀取 prod 原始行，代碼表用週快照；數分鐘）。報表兩個 sheet：已處理／有疑問（--plan-only 也會按 state.json 出報表）
python -m cbdb_agent merge-duplicates --sheet <xlsx> --case <case-id> --batch-date YYYY-MM-DD --plan-only --report <out.xlsx>
# 2. 解鎖寫入：.env 設 CBDB_DRY_RUN=false、CBDB_CONFIRM_PROD=<CBDB_API_BASE_URL 原值>
#    （.env 優先於環境變數，只能改 .env；本命令在 dry-run 下拒絕執行，因為 dry-run 會把狀態推進卻什麼都沒寫）
# 3. 試點：--only r4,r5,... --chunk 5；核對後全量：--chunk 20（分批：--limit N 只跑 N 組）
python -m cbdb_agent merge-duplicates --sheet <xlsx> --case <case-id> --batch-date YYYY-MM-DD --chunk 20 --report <out.xlsx>
# 4. 跑完把 .env 改回 CBDB_DRY_RUN=true、CBDB_CONFIRM_PROD=
```

**停下**：建立空檔 `data/build/<case>/STOP`，在下一個 chunk/階段邊界乾淨停下；或直接 Ctrl+C / 關機 / 斷電也可以。
實測（2026-12-17）：STOP 在階段邊界停下（如 A 做完、B 未開始），重跑後這些組以 in-flight 身份從下一階段續做；改了程式碼後也用 STOP→重跑 讓新程式生效。背景執行要用工具的 run_in_background，不要用 shell 的 `&`。
**續跑**：刪掉 STOP，**原命令再跑一次**（`--batch-date` 用原值，case 相同）。關機重啟後也一樣，記得 .env 仍須是解鎖狀態。

續跑機制（`person_merge_run.run`）：
- `data/build/<case>/state.json` 記每組狀態（checked → A_done → B_done → C_done → verified；*_submitting/*_halted/*_partial；doubt；verify_failed），每步原子寫入。
- 一組開始時就把它的計畫存進 state；續跑一律用存下的計畫，**不會用新快照重新規劃已開始的組**。
- 啟動時先處理上次中斷的組：逐項對帳線上狀態（create → `/api/v2/get` 有列；delete → 404 或 `<待删除>`；update → 欄位已是目標值；官職 create → keeper 該官職的筆數增量；merged-person 無讀取端點 → 重送，409 視為已存在），**只重送未落地的那幾項**。`*_partial`（明確 4xx）只對帳、不重送，留給人。
- 不確定的寫入（timeout/5xx）或 401/403/429 → HaltRun 停下；排除原因（網路/token）後原命令重跑即可，halted 的組先對帳再續。
- 只接受本次 submit 寫出的 results.json（mtime 檢查），避免讀到舊批次結果。

每個 chunk：線上 drift 檢查（各類記錄的鍵計數＋計畫要 update 的欄位的線上值）→ A → B（只對 A 全成功的組）→ C（只對 B 全成功的組）→ 線上核驗。

## 五、審查後補上的規則（2026-12-17 review）

- **組間相連**：A 組的人與 B 組被合併者有親屬/社會關係時，兩組不能用同一份資料規劃。每個相連群只跑第一組，其餘標「延後」。**自 2026-12-18 起預設線上規劃**（`mcp_read.py`，`POST /api/mcp`）：每輪跑完重新線上讀取再規劃，延後組在下一輪就跑（`--max-passes`，預設 5），不必等新快照。`--snapshot-only` 才回到舊行為（等新週快照）。已 verified 的組不再算作相連對象。被 drift 檢查擋下（未寫入）的組在線上模式下會重新規劃。
- 出處欄（c_source/c_pages/c_notes）以 person1 為準，被合併行只補空；兩邊備注不同 → 保留 person1 的並記 note。
- 被合併行與 person1 某行「相同/被涵蓋」時，若它有 person1 那行缺的出處 → 補到 person1 那行（關係表除外）。
- 建立時主鍵撞到 person1 既有行：含 c_sequence 的改用下一個序號；否則列為疑問。
- 孤兒關係按「行」判斷（對方那行的代碼是否為被合併者某行的互逆碼），不是按人。
- 被合併者若是先前合併的保留者（MERGED_PERSON_DATA.c_personid）→ 疑問。

- **被合併的 personid 已不存在**（用戶 2026-12-17）：直接寫 MERGED_PERSON_DATA（person1 ← 該 id），沒有其他問題就算已處理。寫前線上確認仍是 404；若它已有合併記錄指向別人 → 疑問；已指向 person1 → 不寫，算已處理。
- 別名（altnames）不做「補出處」更新：伺服器對經括號正規化後與他名重複的別名拒絕任何更新（409「請先手動整理」），會讓整組卡在半合併。只記 note。
- 若舊計劃裡仍有這類 update（停在 A_partial），從 state.json 的計劃中刪掉它再重跑，對帳後即可續做。

## 六、注意

- 原始行來自 MCP 線上讀取（`--snapshot-only` 時來自快照）；寫不寫仍由執行前的線上檢查決定。
- 週快照要用 HF `history/cbdb_<YYYYMM>/` 當月最新的完整版；外面的 `latest.zip` 自 2026-12 起 BIOG_MAIN 被截短，`snapshot.py` 會拒用。
- MERGED_PERSON_DATA.c_notes 放消歧表的 reason（中心程式的慣例；不是人物備注）。
- 1000 組量級 ≈ 1.2 萬次寫入，1 req/s，需數小時。
- 疑問組由人判斷；判斷後可把那些行另存成新消歧表再跑。延後組：線上模式下同一命令會自動多輪處理；仍有剩餘就原命令再跑（已完成的組會被跳過）。

## 實戰教訓（2026-12-17 地方志 1,330 組）

- 網絡超時、斷線、500 會讓整批停下（照規則不重試）。只要重跑同一條命令，就會逐項在線對帳，只補發沒落地的。一次長跑大約斷 3–4 次，屬正常。
- 親屬關係「複製到 person1」和「把對方指向 p2 的孤兒行改指 person1」是同一條關係。後送的那個會得到 409（create）或 404（delete），對帳會算作已完成，再重啟一次就能收尾。
- kinship create 得到 409「對面對應記錄已有不同內容」，表示 person1 其實已有這條關係，只是單向。按「保留更翔實的」：留著已有的，從計劃（state.json）刪掉這個 create，並在 notes 說明。
- 伺服器寫入時會把異體字統一（淸畬 → 清畬），核對要先 `normalize_name`。
- 別名更新得到 409「括號格式正規化後重複」：不補出處，從計劃刪掉這個 update。
- 改 state.json 之前先備份。`verify_failed` 不會自動重試：確認原因後，把狀態改回 `C_done`，重跑時就會重新核對。
- 跑完要把 .env 鎖回（CBDB_DRY_RUN=true、CBDB_CONFIRM_PROD 清空），再用 `--plan-only --report <輸出路徑>` 出最終報告。
- deferred 組：線上模式下下一輪自動處理（2026-12-18 起）；`--snapshot-only` 時才需等新快照。
- 規劃快照（2026-12-12）之後，別人已合併的組會顯示「已有 MERGED_PERSON_DATA 記錄」：核對 MPD 指向 person1 即屬已處理。
