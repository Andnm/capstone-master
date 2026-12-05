# RateScope — dashboard-frontend

Hai ứng dụng Next.js (App Router, Next 16.2.12, React 19) cho **Hotel Room Rate Monitoring and Short-Term Forecasting in Vietnam**.
Mỗi ứng dụng có thư mục `src/`, build, tiến trình và trang chủ `/` riêng. Cả hai gọi dịch vụ dashboard (`backend/dashboard_main.py`, cổng 8100) qua `/api/dashboard/*` trên origin của ứng dụng.

Mọi số liệu là **bản chụp hồi cứu**: không phải giá hiện tại, không phải khuyến nghị đặt phòng/định giá, không phải trang đặt phòng. Có hai snapshot:
`v1` (dữ liệu tới 04/10/2026, **mô hình thử nghiệm dev**) và `v2` (dữ liệu tới 30/11/2026, **chỉ giữ nguyên giá quan sát gần nhất**, không có mô hình học máy).
Mức diễn đạt và giới hạn do `lib/labels.ts` + backend `labels.py` quy định (chính sách nhãn trong thread
`discuss/model-serving-dashboard-20261023/artifacts/design/v3/LABEL_POLICY.md`).

## Chạy

```powershell
# 1) dịch vụ dữ liệu (loopback 127.0.0.1:8100; không đụng API cào ở cổng 8000)
cd D:\MSE\CAPSTONE\hotel-price-intelligence\backend
C:\Users\ADMIN\anaconda3\python.exe -B dashboard_main.py            # snapshot ở ..\data\serving\v1 (CURRENT.json)

# 2) cài dependencies một lần tại thư mục workspace
cd D:\MSE\CAPSTONE\hotel-price-intelligence\dashboard-frontend
npm ci

# 3) mở hai terminal để chạy đồng thời
npm run dev:hotelier                                              # http://localhost:3100/
npm run dev:customer                                              # http://localhost:3101/
```

`npm run build` build lần lượt cả hai ứng dụng. Build chỉ cần mã và dependencies vì trình duyệt nạp dữ liệu sau khi mở trang. `npm run dev` và `npm start` là lệnh tắt cho hotelier. Kiểm mã và nhãn bằng `npm run lint`, `npm run test:ui` và `npm run check:labels`.

### Snapshot v2 (dữ liệu tới 30/11/2026, chỉ persistence)

Giá ở mốc 1 và 3 ngày bằng giá quan sát gần nhất; không nạp bundle, không hiển thị hướng giá, cảnh báo thị trường hay mô hình phân loại. Service mặc định vẫn đọc `v1`.

Dịch vụ dữ liệu đọc v2 (PowerShell):

```powershell
cd D:\MSE\CAPSTONE\hotel-price-intelligence\backend
$env:DASHBOARD_SERVING_ROOT = "D:\MSE\CAPSTONE\hotel-price-intelligence\data\serving\v2"; C:\Users\ADMIN\anaconda3\python.exe -B dashboard_main.py
```

Dựng lại snapshot (xuất metadata khách sạn chỉ đọc, rồi build; không ghi đè snapshot đã có):

```powershell
C:\Users\ADMIN\anaconda3\python.exe -B scripts\export_hotel_metadata.py --out ..\data\serving\v2\inputs\hotels_meta_YYYYMMDD.json
```

```powershell
C:\Users\ADMIN\anaconda3\python.exe -B scripts\build_serving_snapshot.py --baseline-only --dataset-dir D:\MSE\CAPSTONE\outputs\datasets\ds_20261201_off2 --hotels-meta ..\data\serving\v2\inputs\hotels_meta_YYYYMMDD.json
```

## Deploy theo subdomain

Chạy lệnh từ thư mục `dashboard-frontend` và deploy mỗi ứng dụng thành một tiến trình riêng. Hai tiến trình có thể dùng chung bản checkout trên VPS hoặc dùng bản checkout riêng với cùng workspace lockfile.

| Ứng dụng | Build | Start production | Reverse proxy ví dụ |
|---|---|---|---|
| Hotelier | `npm run build:hotelier` | `npm run start:hotelier` | `hotelier.example.com` → `127.0.0.1:3100` |
| Customer | `npm run build:customer` | `npm run start:customer` | `customer.example.com` → `127.0.0.1:3101` |

Trỏ từng hostname vào tiến trình tương ứng và giữ nguyên đường dẫn, kể cả `/api/dashboard/*` và `/_next/*`. Mỗi ứng dụng có trang `/model` trên chính subdomain đó. Bật TLS ở reverse proxy.

`DASHBOARD_API_ORIGIN` được đọc phía server khi build, mặc định `http://127.0.0.1:8100`. Cấu hình hiện tại yêu cầu dịch vụ FastAPI dashboard ở loopback trên máy chạy frontend và cấm cổng 8000. Trình duyệt gọi API qua origin của từng frontend nên cấu hình này chạy với cả hai subdomain mà không cần thêm origin vào CORS của FastAPI.

## Cấu trúc

- `types.ts`: hợp đồng API (đồng bộ pydantic backend; test `backend/tests/test_dashboard_contract_ts.py` so khóa hai chiều). % là **điểm phần trăm**; `null` = thiếu dữ liệu thật.
- `lib/api.ts`: **điểm truy cập dữ liệu duy nhất** (fetch thật + `ApiError`, timeout, hủy request). Không fallback giả khi lỗi.
- `lib/use-api.ts`: hook nạp dữ liệu có hủy/bỏ phản hồi cũ khi đổi lựa chọn.
- `lib/labels.ts`: mọi chuỗi hiển thị do frontend định nghĩa; `lib/format.ts`: định dạng (ngày VN theo cắt chuỗi, không lệch múi giờ).
- `hotelier/src/`: trang chủ, bảng nhóm so sánh và biểu đồ check-in dành cho chủ khách sạn.
- `customer/src/`: trang chủ, bộ chọn ngày và lịch sử dự báo dành cho khách đặt phòng.
- `dashboard-next-config.ts`: cấu hình dùng chung cho rewrites. Hai ứng dụng đều có `health`, `config`, `hotels`, `model-info`. Hotelier thêm `hotelier`, customer thêm `forecast`.
- `components/`, `styles/`: giao diện dùng chung, gồm layout, banner dữ liệu và trang Về mô hình.
- `lib/holidays.ts` + `lib/holidays-data.ts`: nhãn lễ/sự kiện của ngày nhận phòng (toàn quốc hoặc đúng thành phố), chỉ là ngữ cảnh. Tệp dữ liệu sinh từ `../data/vn_holidays.csv` bằng `npm run gen:holidays`; sửa CSV thì sinh lại (`node scripts/gen-holidays.mjs --check` báo lệch).
- `scripts/check-ui-labels.mjs`: quét chuỗi/JSX text theo danh sách cụm cấm (trùng backend) + negative control + dấu vết UI cũ.

## Phạm vi được hỗ trợ / chưa hỗ trợ

- Có: dự báo cấp khách sạn cho mốc 1 và 3 ngày (theo từng cặp khách sạn–ngày check-in, chỉ khi `lead ≥ mốc`), lịch sử giá của chính chuỗi, nhóm so sánh (cùng thành phố, điểm đánh giá lệch ≤ 0,5, tối đa 15, cần ≥ 5; trung vị),
  tín hiệu luật (lệch vị thế ≥ 15%; thay đổi nhóm > ±2%), trang "Về mô hình".
- Chưa: mốc 7/14 ngày (chưa có mô hình), cào/featurize ngày mới, dữ liệu hết phòng, đăng nhập ("khách sạn của bạn" chỉ là bộ chọn demo), mô hình phân loại (chờ `xgboost`; UI ghi rõ chưa khả dụng).

## Lưu ý Next.js

Phiên bản này có thay đổi phá vỡ so với kiến thức cũ (`AGENTS.md`): đọc `node_modules/next/dist/docs/` trước khi viết mã mới. Đã dùng: fetching data, error handling,
backend-for-frontend, rewrites, route segment config, `error.tsx` (`unstable_retry`).
