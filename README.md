# TW PULSE｜台股市場情緒儀表板

正式上線網址：https://tw-stock-sentiment-c2a4a.web.app

完全免費架構（**Firebase Hosting Spark 方案 + 零相依 Python 3 真實資料腳本 + GitHub Actions 自動排程**）的台灣股市情緒儀表板，採用 **輿情導向 50 / 50 配重**（50% 利多／利空新聞情緒 + 50% 市場硬指標），完整支援電腦與手機瀏覽。

---

## GitHub Actions 雲端自動更新設定（只要 3 步驟）

已於 `.github/workflows/update-sentiment.yml` 設定台灣時間 **週一至週五 08:45、14:15、16:45、21:30** 四個關鍵時段自動抓最新台股資料並重新部署到 Firebase Hosting（亦支援隨時手動觸發）。

### 步驟 1：取得 Firebase Service Account JSON 金鑰
1. 開啟 Firebase 控制台服務帳戶頁面：
   https://console.firebase.google.com/project/pokemon-math-game-c2a4a/settings/serviceaccounts/adminsdk
2. 點擊 **「產生新的私密金鑰（Generate new private key）」**，會下載一個 `.json` 檔案。
3. 用記事本打開該 `.json` 檔案並複製**全部內容**（切勿把該金鑰檔上傳到 GitHub）。

### 步驟 2：將本專案上傳到 GitHub 倉庫
1. 在 GitHub 建立一個新倉庫（Public 或 Private 皆可，例如 `tw-stock-sentiment`）。
2. 將 `stock/` 目錄下的所有檔案（包含 `.github/`、`firebase.json`、`scripts/`、`public/`）推送到該倉庫的 `main` 分支。

### 步驟 3：在 GitHub 填入 Secret 並測試執行
1. 進入該 GitHub 倉庫 ➔ **Settings** ➔ **Secrets and variables** ➔ **Actions** ➔ **New repository secret**。
2. 新增一筆 Secret：
   - **Name**：`FIREBASE_SERVICE_ACCOUNT`
   - **Secret**：貼上步驟 1 複製的完整 JSON 內容
   - *(可選)* 若未來想提高 FinMind API 免費額度，也可額外新增 `FINMIND_TOKEN`。
3. 切到倉庫的 **Actions** 分頁 ➔ 點選左側 **「Auto Update Taiwan Stock Sentiment & Deploy to Firebase」** ➔ 按右上角 **「Run workflow」** 立即實測一次，看到綠勾就代表雲端自動排程完全啟動！

---

## 本機手動操作指令

### 更新最新真實台股資料（免裝任何套件）
```powershell
python scripts/fetch_tw_market.py
```

### 本機預覽儀表板
```powershell
python -m http.server 8080 --directory public
```
開啟 `http://localhost:8080`。
