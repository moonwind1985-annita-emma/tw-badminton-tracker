---
name: tw-badminton-patrol
description: 自動巡檢全臺國小羽球賽事平台（MY Livescore、LAPGO、盃賽網 Bsaila）、解析官方賽程 PDF 核對義學國小名單，並以三大防呆鐵則審計與更新 tw-badminton-tracker 網站。適用於個人版 Antigravity 執行每週賽事巡檢與更新。
---

# 🏸 全臺國小羽球賽事自動巡檢與更新 Skill (`tw-badminton-patrol`)

當使用者要求「巡檢羽球比賽」、「更新 `tw-badminton-tracker`」、「檢查有沒有新賽事或賽程表」、「解析剛下載的賽程 PDF」或「貼入書籤擷取的 FB / RaceGo 賽事文字」時，請依照本流程執行。

---

## 🛡️ 五大鐵則與合規紅線（ABSOLUTE RULES — 絕不可違反）

1. **鐵則 #1（義學國小名單防呆鎖定）**：
   - **只有取得官方正式比賽「賽程表 / 籤表 / 秩序冊」時，才允許把「義學國小」選手姓名寫入 `yixueEntries`**，並將 `hasSchedule` 設為 `true`。
   - 尚未公布正式賽程表前，強制維持 `hasSchedule: false`、`yixueEntries: []` 且 `yixueStatus` 加註 `🔒`；**絕對不可**根據預估、舊屆名單或非官方 YouTube 影片標題臆測填入人名。
   - 已確認未報名之賽事明確標記 `⚪ 未報`。
2. **鐵則 #2（專屬網址鐵則）**：
   - `url`、`docUrl`、`scheduleUrl` **100% 必須為該場賽事最高度相關之專屬深層頁面**（例如 `https://go.mylivescore.link/?opid=<OpenID>`、`https://lapgo.com.tw/web/<slug>`、官方競賽規程 PDF），**嚴禁填入平台通用首頁**。
3. **鐵則 #3（排除非比賽營隊）**：
   - 訓練營、冬令營、夏令營、育樂營、培訓班、裁判／教練講習等**非正式比賽一律不收錄**。
4. **鐵則 #4（即時截標優先）**：
   - 優先採信報名網即時狀態（如額滿提前截止、關閉報名表單、比賽日期調整），不可只照抄舊簡章原訂日期；若提前額滿，更新 `regEnd` 為實際截止日並設定 `regClosedEarly: true`。
5. **鐵則 #5（合規紅線 — 絕不繞過安全防護）**：
   - **禁止**試圖繞過 Cloudflare（如 RaceGo）、破解 CAPTCHA 或以自動化腳本暴力登入 Facebook 社團。
   - 遇到需登入頁面（FB 社團）或防機器人頁面（RaceGo）時，**必須停下並請使用者在自己的可見 Chrome 瀏覽器開啟頁面**，點擊「🏸 一鍵擷取書籤」複製文字＋連結貼入對話，或由使用者自行下載官方 PDF 交給本工具解析。

---

## ⚙️ 標準自動化執行步驟

### 步驟 1：執行公開平台一鍵巡檢
在專案資料夾（或工具所在目錄）執行：
```bash
python3 badminton_patrol.py patrol --index ./index.html --out patrol_report.md
```
*(若尚未 clone 本機 repo，省略 `--index` 即可直接從 GitHub `main` 讀取最新基準。)*

閱讀輸出的 `patrol_report.md`，重點確認：
1. **已追蹤賽事即時異動**：有無賽期變更、提前額滿、新公告的 PDF 連結（如賽程表、報名結果、不成組名單）。
2. **新發現公開賽事候選**：篩選符合「北區 / 全國」與國小分齡條件之正式盃賽。
3. **LAPGO 義學賽程命中**：若 `searchSession` 查到「義學」場次，直接依官方回傳結果更新 `hasSchedule: true` 與 `yixueEntries`。

### 步驟 2：自動掃描公開官方 PDF（或使用者下載的 RaceGo PDF）
針對報告中出現的新官方賽程 PDF URL，或使用者拖入／下載至本機的 PDF（例如 `~/Downloads/賽程1118.pdf`），執行：
```bash
python3 badminton_patrol.py scan-pdf "<PDF路徑或公開URL>" --keyword 義學
```
- 若為**正式賽程表 / 籤表 / 秩序冊**且掃出義學國小選手，依 `index.html` 既有格式更新 `yixueEntries` 與 `hasSchedule: true`。
- 若 PDF 為掃描圖片檔（文字層為空），直接呼叫多模態讀檔能力逐頁檢視，不猜測模糊人名。

### 步驟 3：處理 FB 社團 / RaceGo 情報（免截圖協作）
- 若 `patrol_report.md` 列出 `MANUAL_BROWSER_QUEUE` 項目，將連結清單提供給使用者，提示使用者在自己的 Chrome 開啟並點一下書籤工具（執行 `python3 badminton_patrol.py bookmarklet` 可取得最新書籤碼）。
- 收到使用者貼上的書籤擷取純文字＋連結後，自動抽取 `title`、`regStart`、`regEnd`、`matchStart`、`matchEnd`、`venue`、`address`、`fee`、`url`、`docUrl` 並整理成差異表請使用者確認（或直接套用至 `index.html`）。

### 步驟 4：修改 `index.html` 後強制執行防呆審計
每次改完 `index.html`（以及同步 `tw_badminton_colab.ipynb` 若適用），**推上 GitHub 前必須執行**：
```bash
python3 badminton_patrol.py validate --index ./index.html
```
必須看到 `🎉 100% 通過三大資料防呆鐵則與日期檢核，零違規！` 才可執行 `git commit` 與 `git push` 更新 GitHub Pages。
