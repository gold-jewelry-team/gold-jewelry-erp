# 珠寶維修管理規格

> 狀態：設計基準，尚未建立資料表、尚未執行 Migration、尚未變更正式資料。
> 依據：主分支 `87820e5153f915dc566c69c537c8240bd9ebde35`（PR #437 合併後）。

## 1. 目標

建立獨立的珠寶維修工單，讓門市可以從收件、記錄商品狀況、送修、維修中、返店待取件到完成交件，查得到完整歷程。每筆維修異動都必須能精確回查原維修明細，不以 UUID 猜測單據。

本功能以手機與 iPad 操作為優先：清楚的狀態、明顯的下一步、主要操作按鈕至少 44px、少量捲動；桌面版維持清楚的清單與明細分欄。

## 2. 已確認的程式架構限制

- 目前沒有維修單／維修明細 Model、資料表、Router 或 Service。
- `InventoryMovement` 已允許 `REPAIR_SEND` 與 `REPAIR_RETURN`；庫存服務將前者視為出庫方向、後者視為入庫方向。
- 目前庫存服務的冪等識別碼只接受調整與調撥，不可直接把 repair movement 傳入現有 idempotency 參數。維修流程必須新增專用防重送與併發保護。
- `StorageLocation` 已有 `REPAIR` 類型，但不能因此推定每家店已有該位置，也不能在送修時自動建立或選用未核對的位置。
- 現有客訂單把顧客姓名、電話及品項保存在訂單快照；目前沒有可直接共用的顧客主檔。
- 新增公司 API 必須同步加入 `company_access` 的路徑白名單、權限資源對照及權限目錄；只加入 Router 並不足以讓 Google 成員安全使用。

## 3. 建議資料結構

### `repair_orders`（維修單主檔）

- `id`：UUID 主鍵。
- `company_id`、`site_id`：公司與據點範圍。
- `repair_no`：據點內唯一維修單號。
- `customer_name`、`customer_phone`：收件當下的顧客資料快照，不假設有顧客主檔。
- `received_at`、`expected_completion_at`：收件及預計完成時間。
- `repair_vendor_name`、`vendor_contact`：送修對象與聯絡資訊快照。
- `note`、`created_at`、`updated_at`：備註與時間。
- 狀態以明細為準，主檔回傳彙總數量，避免多件商品不同進度造成主檔狀態失真。

### `repair_order_lines`（維修明細）

- `id`、`repair_order_id`、`company_id`：主鍵及所屬範圍。
- `ownership_type`：`CUSTOMER`（客戶自有物件）或 `COMPANY`（店內庫存商品）。
- `product_id`：只有 `COMPANY` 明細可填，且必須是同公司商品；`CUSTOMER` 明細必須為空。
- 商品資料快照：品名、商品編號、材質、重量、重量單位及其他辨識描述。商品日後異動不得改寫維修收件時的紀錄。
- 維修內容：外觀／損傷描述、顧客要求、配件清單、維修備註。
- `quoted_fee`、`agreed_fee`：估價及客戶同意金額；第一版只保存維修單資料，不建立收付款流水、不列入銷售營收或每日結帳。
- `source_location_id`、`return_location_id`：店內庫存商品送修前與返店後位置；送修前必須驗證同公司、同據點、啟用狀態及可用庫存。
- `send_movement_id`、`return_movement_id`：分別連結送修及返還流水，使用外鍵與唯一約束確保一項明細不會重複送修／返還。
- `status`、`sent_at`、`returned_at`、`completed_at`、`note`：明細進度與事件時間。

建議明細狀態：`PENDING_SEND`（待送修）、`IN_REPAIR`（維修中）、`READY_FOR_PICKUP`（待取件）、`COMPLETED`（已完成）、`CANCELLED`（取消）。主檔列表同時顯示各狀態件數。

## 4. 庫存與所有權規則

這是本模組最重要的防錯規則：

| 物件類型 | 商品連結 | 送修時 | 維修返店時 | 完成交件 |
|---|---|---|---|---|
| 客戶自有物件 | 不連結店內 Product | 不寫庫存流水 | 不寫庫存流水 | 只更新維修明細狀態 |
| 店內庫存商品 | 必須連結同公司 Product | 以 `REPAIR_SEND` 從原儲位扣出 | 以 `REPAIR_RETURN` 加回指定儲位 | 庫存已回到店內，不再寫第二次庫存流水 |

- 送修只可由 `PENDING_SEND` 進入 `IN_REPAIR`；返還只可由 `IN_REPAIR` 進入 `READY_FOR_PICKUP`；最後才可完成。
- 店內庫存商品送修前必須再次確認來源位置及可用數量；庫存不足時整筆操作失敗，狀態與所有明細均不得部分提交。
- 多明細送修／返還以單一資料庫交易處理；其中一件失敗就整批回滾。
- `REPAIR_SEND`、`REPAIR_RETURN` 的 `reference_type` 固定為 `REPAIR_ORDER_LINE`，`reference_id` 固定為明細 UUID；來源 API 必須查到該明細及所屬主檔才顯示連結。
- 送修與返還 API 使用主檔／明細資料列鎖、已存在流水比對、唯一約束及交易回滾，防止連點、逾時重送或同時操作造成重複入帳。
- 已送修的明細不可直接取消；必須先記錄實際返還，再依規則結案。禁止刪除或覆寫已產生的庫存流水。
- 不回填過往沒有維修單據的舊 `REPAIR_SEND`／`REPAIR_RETURN` 紀錄；PR #437 的「尚無可核對的維修單據」狀態維持有效。

## 5. API 與畫面

建議 API 路徑：

- `GET /companies/{company_id}/repairs`：依據點、狀態、日期、顧客姓名／電話、維修單號查詢。
- `POST /companies/{company_id}/repairs`：建立維修單與明細。
- `GET /companies/{company_id}/repairs/{repair_id}`：查看主檔、明細及事件歷程。
- `PATCH /companies/{company_id}/repairs/{repair_id}`：僅允許尚未送修的可編輯欄位。
- `POST /companies/{company_id}/repairs/{repair_id}/lines/{line_id}/send`：確認送修。
- `POST /companies/{company_id}/repairs/{repair_id}/lines/{line_id}/return`：確認返店及指定返還儲位。
- `POST /companies/{company_id}/repairs/{repair_id}/lines/{line_id}/complete`：完成交件／結案。

畫面新增 `/employee/repairs`，包含：
1. 維修工作台：待送修、維修中、待取件、已完成快速篩選。
2. 新增維修單：顧客聯絡資料、收件時間、預計完成日、送修對象及一筆或多筆維修明細。
3. 維修明細卡：商品與重量、損傷／需求、估價、目前進度、下一步操作。
4. 履歷連結：從庫存異動可以回到明確的維修單與維修明細。

第一版不包含照片／附件上傳，避免未先確認儲存權限與檔案保留政策就引入新的檔案風險。

## 6. 權限與稽核

新增 `repairs.view`、`repairs.create`、`repairs.update`、`repairs.void` 權限，並同步更新：

- Migration 權限目錄及既有角色的安全預設值。
- `company_access.py` 的 `RESOURCE_ROOTS`、資源解析及必要的跨模組權限。
- 員工工作區 `/auth/google/workspace` 的功能入口判斷。
- 新增與修改維修資料需有維修權限；送修／返還還必須有 `inventory.create`。
- 第一版維修列表要求 `ALL` 範圍，避免尚無明確建立者資料範圍策略時，使用 OWN 權限漏掉跨人員交接的工單。

新增資料須記錄建立者、修改者及狀態事件；禁止直接刪除已送修或已完成的明細。

## 7. 測試與上線門檻

必測項目：

- 公司隔離、據點歸屬、商品／儲位同公司同據點驗證。
- CUSTOMER 明細不得寫庫存流水；COMPANY 明細必須有商品及來源儲位。
- 可用庫存不足、非預期狀態、跨據點儲位、停用儲位均拒絕。
- 送修／返還重送不重複產生流水；同時操作只有一筆有效送修／返還。
- 一張單多項明細時，任一項失敗須整筆回滾。
- 來源履歷只接受精確的 `REPAIR_ORDER_LINE` 關聯，不接受猜測的 reference UUID。
- 估價金額不得進入收付款、銷售、銀行對帳或每日結帳。
- 手機版主要操作、錯誤訊息及狀態切換的 runtime tests。

建議 Migration 只新增維修主檔、明細及索引／約束，並新增權限目錄；不回填、不更新既有庫存／財務資料。先完成 PR、CI 與程式碼審查，再另行確認正式資料庫 Migration 的執行時機。任何正式 Migration 或正式庫存／財務資料寫入都不得隨著規格文件自動發生。

## 8. 分階段實作順序

1. **資料與 API 基礎**：Models、Migration、Pydantic schemas、公司／據點隔離、維修單 CRUD、狀態轉換與專用防重送。
2. **庫存正式串接**：店內商品送修／返還的單一交易、Movement source 追溯、庫存不足與併發測試。
3. **員工操作介面**：維修工作台、建立／編輯、狀態操作、手機／iPad 版面及工作區入口。
4. **驗收與正式部署**：CI 全綠、確認 Migration downgrade、在取得正式資料庫變更授權後才執行 Migration，部署後檢查健康狀態及維修追溯。


## 9. PWA（漸進式網頁應用程式）相容要求

維修工作台應與整套 ERP 的 PWA 一致，不另做獨立 App。PWA 導入後，手機／iPad 可安裝到主畫面並以獨立視窗啟動；維修頁必須引用共用 manifest、安裝程式及 iOS 主畫面圖示。

- 維修列表、維修單及商品資料一律由伺服器即時授權讀取，不可放進 Service Worker 快取。
- 離線時只提供通用離線說明頁；不得離線暫存建立維修單、送修、返還、完成交件或其他庫存／財務操作。
- 重新連線後必須重新登入／驗證會員資格與公司權限，再重新讀取資料。
- 維修照片／附件若未來加入，須先確認檔案儲存、存取權限及保留政策；不得使用公開快取。
- PWA 安裝能力不改變 API 權限、公司隔離、庫存交易與稽核規則。

---
本文件定義預計行為，不代表功能已實作或正式資料庫已變更。
