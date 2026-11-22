# weighted_v1 — weighted loss cho hồi quy giá (protocol WL-PROTO-v4)

Thí nghiệm có đối chứng: huấn luyện HGB-L1 (h1 `hgb_l1-08`, h3 `hgb_l1-ratio1`) với trọng số mẫu theo sự kiện "giá đổi >2%" so với bản không trọng số. Mã mới ở thư mục phiên bản riêng; **không sửa** `ml/regression/training/v3_*` (chỉ `import` năm mô-đun đã ghim: `cv`, `encoder`, `schema`, `target`, `v3_contract` và bao đóng của chúng).

- **Protocol khóa:** `discuss/weighted-loss-regression-20261110/artifacts/plan/WL_PROTOCOL_v4.md` + `INPUT_MANIFEST_v4.json` (GPT `PASS PLAN-LOCK`, file 06). Config `configs/weighted_v1.yaml` ghim SHA của hai tệp này; mọi giá trị "expected" là oracle (lệch ⇒ run `FAILED`).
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

**Snapshot tiếp xúc (GPT 08b):** ghi **trước fit đầu tiên của lượt chạy này** (kiểm bằng test thứ tự thao tác); **không** khẳng định toàn cục "chưa ai xem kết quả". Mang `run_role` (`primary_dev` | `independent_replication` | `preflight` | `synthetic_fixture`) và `prior_exposure` (ghi chú hoặc tệp + SHA-256 đã đọc trước đó; **bắt buộc không rỗng** cho `independent_replication`). Không tham gia mô hình/selector; kết quả đã thấy không được dùng để đổi protocol/config/lưới/guard/mã.

Đầu ra: `ml/regression/models/weighted_v1/<run_id>/` (gitignore): `results.json`, `SUMMARY.md`, `fit_ledger.json`, `exposure_snapshot.json`, `environment.json`, `run_manifest.json`, `h{1,3}_oof_predictions.parquet`, `h{1,3}_validation_predictions.parquet`. Thư mục tạm → đổi tên nguyên tử khi hoàn tất; lỗi ⇒ `<run_id>.failed-<ts>/FAILED.json` (không lớp C); từ chối ghi đè run-id. Mã thoát: 0 ok, 1 FAILED, 2 tham số, 3 FAILED_REPRODUCIBILITY.

**Ràng buộc thực thi (sửa theo GPT file 08):** `--code-manifest` là **bắt buộc** (cả preflight); không còn cờ bỏ manifest trên CLI. **Nội dung config hiệu lực** (Mapping thật sự dùng để chạy) phải **bằng** nội dung YAML đã ghim: runner đọc `code_root/configs/weighted_v1.yaml` (bytes/SHA khớp `CODE_MANIFEST`), parse, rồi so sánh sâu với config đang dùng (bỏ đúng metadata do loader thêm) — **không tin `config_sha256` do Mapping tự khai** (GPT file 10). Bản sao YAML giống byte hoặc Mapping nạp từ nó không đổi được chấp nhận; đổi bất kỳ scalar/lồng nhau/seed/runtime/bootstrap nào ⇒ `FAILED` **trước khi đọc dữ liệu/fit**. Lượt chạy dùng **bản sao sâu bất biến** của config ngay từ đầu (caller sửa dict lồng nhau giữa chừng không ảnh hưởng) và ghi **fingerprint nội dung hiệu lực** (`effective_config_sha256`) vào snapshot/results/pins. Trước khi công bố kết quả, runner **kiểm lại toàn bộ ghim** (protocol, input manifest + từng tệp + runtime, báo cáo đóng băng, mã + CODE_MANIFEST, tệp config) và so với snapshot đầu lượt; bất kỳ thay đổi nào ⇒ `FAILED`, không có thư mục thành công. Chỉ lượt chạy đủ (verify_inputs + code manifest + oracle + runtime ghim + không override estimator) mới mang `scope=real_run`/`claim_level=dev_exploratory`; mọi cách chạy khác (harness test) mang `test_harness_not_results`. Output JSON cấm `NaN/inf`; run-id phải là một thành phần tên hợp lệ; danh sách horizon không rỗng/không lặp/được hỗ trợ.

Ngân sách fit: `31 + I(winner_h1>1) + I(winner_h3>1)`; h1 ≤ 19, h3 ≤ 14. Giới hạn 4 luồng (`threadpoolctl`) và ưu tiên tiến trình dưới bình thường (máy còn chạy crawler vận hành).
