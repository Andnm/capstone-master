# weighted_v1 — weighted loss cho hồi quy giá (protocol WL-PROTO-v4)

Thí nghiệm có đối chứng: huấn luyện HGB-L1 (h1 `hgb_l1-08`, h3 `hgb_l1-ratio1`) với trọng số mẫu theo sự kiện "giá đổi >2%" so với bản không trọng số. Mã mới ở thư mục phiên bản riêng; **không sửa** `ml/regression/training/v3_*` (chỉ `import` năm mô-đun đã ghim: `cv`, `encoder`, `schema`, `target`, `v3_contract` và bao đóng của chúng).

- **Phạm vi:** train → OOF → validation trên `ds_20261010_nf1/nf3`. **Nhãn test không bao giờ được đọc** (reader dùng `pyarrow.dataset` + predicate `split ∈ {train, validation}` + projection; test spy/poison). Trần kết luận **C2**; kết quả gắn `dev_exploratory` và `exploratory_env_drift` (môi trường máy này sklearn 1.7.2 ≠ ghim 1.6.1). C3 chỉ với holdout sạch sau rebuild cuối tháng 11 (ngoài phạm vi).
- **Không** dựng dataset, không dữ liệu sau 04/10, không đụng serving/registry.

## Bố cục

```
weighted_v1/
  configs/weighted_v1.yaml        # cấu hình khóa (lưới α, seed, bootstrap, oracle fold/eligible, ngân sách fit)
  wl_training/
    common.py       đường dẫn, lỗi (WLFailed/WLReproducibilityFailed/...), băm
    weights.py      E = strict_changed; w = 1+(α−1)E chuẩn hóa theo trung bình phần fit; canonicalize hằng số → None
    ids.py          ID hàng wlr-row-v1 (SHA-256 của mảng JSON 6 phần); ánh xạ theo ID
    reader.py       đọc có kiểm soát (không nhãn test), lọc dùng được, quần thể primary
    folds.py        fold có purge + tập OOF eligible
    fitting.py      HGB, fit-adapter (canonical | ones tường minh), sổ ngân sách fit
    metrics.py      MAE theo nhóm stable/changed, cờ FCR, flag precision, Acc@20% (kèm persistence)
    selection.py    quy tắc U (giai đoạn 1) + guard (giai đoạn 2)
    bootstrap.py    CI paired pooled theo record (cụm khách sạn; cụm ngày chỉ chẩn đoán)
    decision.py     bảng lớp C0-OOF / C0-VAL / C1 / C2 / FAILED
    pipeline.py     điều phối một horizon (OOF → toàn-train → validation → chẩn đoán)
    provenance.py   manifest đầu vào, CODE_MANIFEST, môi trường, snapshot tiếp xúc
    runner.py       chạy cả thí nghiệm trong một giao dịch (tạm → đổi tên nguyên tử)
  scripts/run_weighted_v1.py      CLI (preflight / chạy)
  scripts/make_code_manifest.py   sinh CODE_MANIFEST.json
  tests/                          177 pytest (xem TEST_MAP.md)
```

## Chạy test (hẹp, không đụng DB/mạng; không `pytest` toàn repo)

```bash
C:\Users\ADMIN\anaconda3\python.exe -B -m pytest -p no:cacheprovider --basetemp <thư-mục-tạm-mới> hotel-price-intelligence/ml/regression/weighted_v1/tests -q
```

## Preflight (đọc train/validation, KHÔNG fit) và chạy thật (chỉ sau `PASS CODE`)

```bash
C:\Users\ADMIN\anaconda3\python.exe -B hotel-price-intelligence/ml/regression/weighted_v1/scripts/run_weighted_v1.py --run-id preflight --preflight-only --code-manifest <CODE_MANIFEST.json>
C:\Users\ADMIN\anaconda3\python.exe -B hotel-price-intelligence/ml/regression/weighted_v1/scripts/run_weighted_v1.py --run-id wl_dev_20261110 --code-manifest <CODE_MANIFEST.json> --run-role primary_dev
# lượt tái lập độc lập (phải khai báo kết quả đã đọc trước đó):
C:\Users\ADMIN\anaconda3\python.exe -B hotel-price-intelligence/ml/regression/weighted_v1/scripts/run_weighted_v1.py --run-id <id> --output-root <scratch> --code-manifest <CODE_MANIFEST.json> --run-role independent_replication --prior-exposure-note "<đã đọc gì>" --prior-exposure-file <results.json đã đọc>
```


Đầu ra: `ml/regression/models/weighted_v1/<run_id>/` (gitignore): `results.json`, `SUMMARY.md`, `fit_ledger.json`, `exposure_snapshot.json`, `environment.json`, `run_manifest.json`, `h{1,3}_oof_predictions.parquet`, `h{1,3}_validation_predictions.parquet`. Thư mục tạm → đổi tên nguyên tử khi hoàn tất; lỗi ⇒ `<run_id>.failed-<ts>/FAILED.json` (không lớp C); từ chối ghi đè run-id. Mã thoát: 0 ok, 1 FAILED, 2 tham số, 3 FAILED_REPRODUCIBILITY.


Ngân sách fit: `31 + I(winner_h1>1) + I(winner_h3>1)`; h1 ≤ 19, h3 ≤ 14. Giới hạn 4 luồng (`threadpoolctl`) và ưu tiên tiến trình dưới bình thường (máy còn chạy crawler vận hành).
