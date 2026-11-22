# deep_learning / v1 — MLP / LSTM / Transformer cho hồi quy giá (h1, h3)

Thế hệ thiết kế đầu, **giai đoạn: mã r3 (đã sửa theo GPT file 08 R1–R6 và file 10 C1–C5), chờ GPT `PASS CODE`** (thread `discuss/deep-learning-20261122/`, protocol `artifacts/plan/DL_PROTOCOL_v1.md` r2 đã `PASS PLAN-LOCK` file 06). Chưa có thử nghiệm thật, chưa có gói Colab.
Phiên bản = thư mục: thế hệ sau ⇒ `../v2/`; không đặt `*_v2.*` cạnh nhau.

```text
v1/
  dl_training/         package (import dl_training); upstream/ = bản copy tối thiểu từ regression/shared (KHÔNG import chúng lúc chạy)
                       common · config · ids · reader · evallock · features · sequences · models · trainer · metrics · selection · claims · baseline · artifact ·
                       pipeline · runner · verify · analysis · runtime · selftest · trial · data · codeid · upstream_sync
  configs/train.yaml   cấu hình hiệu lực (config_sha256 = băm nội dung hiệu lực; MỌI tham số protocol/trial/ngân sách/pin KHÓA trong config.py, test_mode chỉ cho test)
  scripts/             preflight_real_data.py · export_baseline_snapshot.py · local_trial.py · train_dl.py (Colab) · analyze_results.py · run_tests_guarded.py
  tests/               test (synth.py = dataset tổng hợp cùng schema; conftest.py ép CPU-only, ≤4 luồng, inter-op 1, BELOW_NORMAL và ĐỌC LẠI)
  UPSTREAM_MANIFEST.json   nguồn/hash/hàm đã copy (sinh + kiểm bằng dl_training/upstream_sync.py)
```

## Lệnh (từ thư mục `ml/`, Python = `C:\Users\ADMIN\anaconda3\python.exe`)

```powershell
$env:PYTHONIOENCODING='utf-8'; $env:PYTHONDONTWRITEBYTECODE='1'
python -B deep_learning/v1/scripts/run_tests_guarded.py -q                      # TOÀN BỘ test: con BELOW_NORMAL (đọc lại), CPU-only (CUDA_VISIBLE_DEVICES=-1), ≤4 luồng, watchdog cây con (RSS ≤3 GiB, 1800 s)
python -B deep_learning/v1/scripts/preflight_real_data.py --datasets-root D:/MSE/CAPSTONE/outputs/datasets --out <tệp mới>.json   # CHỈ ĐỌC; không fit; không đọc nhãn test
python -B deep_learning/v1/dl_training/upstream_sync.py --packaged               # di động: bản copy == UPSTREAM_MANIFEST.json
python -B deep_learning/v1/dl_training/upstream_sync.py                          # máy chính: bản copy == render lại từ nguồn hiện tại (bắt drift); --write để sinh lại CÓ CHỦ Ý
python -B deep_learning/v1/scripts/export_baseline_snapshot.py --frozen-root <.../regression/models/train_v3_nf> --out-root <dir mới>/baseline_snapshot
python -B deep_learning/v1/scripts/local_trial.py --datasets-root D:/MSE/CAPSTONE/outputs/datasets --out-dir <dir mới> --ledger <tệp .jsonl>   # thử nghiệm tạm CPU (CHỈ sau PASS CODE)
python -B deep_learning/v1/scripts/train_dl.py --help                           # Colab (người dùng chạy); --dry-plan | --verify (+--snapshot-root | --integrity-only) | --selftest-only
python -B deep_learning/v1/scripts/analyze_results.py --run-root <run Colab đã tải về> [--out tóm_tắt.md]   # tính lại headline/CI/gate/claim từ bảng đã lưu, đối chiếu báo cáo; không fit
```

**Không** chạy pytest trực tiếp bằng `python -m pytest` rồi bỏ qua launcher khi crawler đang chạy: dùng `run_tests_guarded.py` (conftest từ chối phiên không ở BELOW_NORMAL/inter-op 1/CPU-only). `ml/pytest.ini` chưa liệt kê `deep_learning/v1/tests` (chờ quyết định cùng GPT).

## Quy tắc

- **Máy chính chạy crawler**: mọi lượt chạy cục bộ CPU-only, BELOW_NORMAL có đọc lại, ≤6 luồng (+ inter-op 1, BLAS env đọc lại), RSS ≤3 GiB, trần thời gian **tuyệt đối tính từ lúc bắt đầu lượt**; **không đọc nhãn test**; GPU cục bộ (RTX 5060, sm_120; torch cu118 không có SASS sm_120) không dùng. `CUDA_VISIBLE_DEVICES=""` **không** ẩn GPU trên Windows — dùng `-1`. `train_dl.py` **từ chối chạy thật/CUDA trên Windows máy chính** (exit 4); chỉ fixture CPU `test_mode` dưới launcher có bảo vệ.
- Đọc dữ liệu chỉ qua `dl_training.reader` (một điểm mở `_open_dataset`, AUDIT): anchor-label (`train`/`validation`), context-feature (không cột nhãn, loại `split=test` ở predicate), test-target (chỉ sau `EVAL_LOCK` đã xác minh).
- **Run-dir và resume**: `RUN_IDENTITY.json` (protocol/config/code/dataset/frozen-pin/baseline fingerprint/môi trường/thiết bị) được đối chiếu **trước khi ghi bất kỳ tệp nào**; khác ⇒ `DLInvalid` (không ghi đè, không tái dùng đơn vị của run khác). `COMPLETE` (ghi sau cùng) có schema chặt (files không rỗng, `semantic_status`, `stage`, `identity`, artifact bắt buộc theo stage gồm `RUN_IDENTITY.json`/receipt test, đường dẫn chứa trong run-dir, băm từng tệp). Xác nhận run dùng `verify.verify_run`: **mức semantic** đọc nội dung report (`status=complete`, `contract_complete`, stage/identity), EVAL_LOCK (khớp identity/baseline/frozen pin), **dependency closure** lock → 6 mô hình × 3 seed → weights/preprocess/unit (và 96–144 unit CV), bảng đánh giá, receipt + TEST_EXPOSURE; `--integrity-only` chỉ kiểm byte và nói rõ không phải semantic. `validation_complete` ≠ `all_complete`; yêu cầu `all` trên run chỉ-validation ⇒ tiếp tục đúng stage (lưu `COMPLETE.prev.*`, dùng lại đơn vị fit, EVAL_LOCK không đổi).
- **Đơn vị fit** (`units/h*/<label>/<fold|full>/seed*`): đúng 3 tệp `pred_price.npy` (float64, đúng `n_score`, hữu hạn, >0), `weights.pt` (float32, hữu hạn, tổng tham số == `n_params`), `preprocess.json` (scaler/keep-mask/tên cột/miền danh mục/lineage) + `unit.json` ghi sau cùng; identity ràng buộc ID fit/score **theo thứ tự**, code, config, môi trường. Trần ngân sách tính cả đơn vị tái dùng (resume không “khỏi” INCOMPLETE).
- **Đối chứng** khóa nguồn: snapshot baseline phải khớp pin frozen của cấu hình (source SHA, ánh xạ cột, horizon); fingerprint manifest+payload nằm trong run identity và EVAL_LOCK, kiểm lại **trước** khi đọc test-target. Suy luận val/test dùng **scaler đã lưu**; reload-parity (weights + preprocess đã lưu) kiểm trước lock và phải **bằng nhau tuyệt đối** (`np.array_equal`; không có dung sai).
- **Commit test bền vững**: số anchor usable/primary kiểm theo PIN *trước* khi đọc nhãn; thứ tự commit bảng → khối → receipt → `test_scored`; chết trước `test_scored` ⇒ chấm lại cho kết quả y hệt; chết sau ⇒ hoàn tất từ artifact (0 đọc raw test, 0 fit); artifact thiếu/sai ⇒ INCOMPLETE, không chấm lại, không sửa lock.
- **Ngân sách (soft cap)** kiểm sau mọi fit mới/tái dùng, sau refit/reload/chấm validation, trước EVAL_LOCK/test, sau test và trước COMPLETE; vượt ⇒ INCOMPLETE (không mở test nếu chưa mở).
- Bảng đánh giá theo ID (`h*_evaluation_{validation,test}.parquet`: từng seed + ensemble + baseline) là nguồn để `analysis.py`/`analyze_results.py` tính lại và đối chiếu báo cáo.
- Mọi kết quả `dev_exploratory` (test `nf1/nf3` đã lộ), trần C2; C3 chỉ với holdout sạch sau rebuild cuối tháng 11. Không viết "không overfit/không leakage".
- Trial cục bộ: **đúng 8 fit thật** (4 họ × h1,h3, 1 epoch, 1 seed); kiểm chức năng (overfit tập tí hon) chạy trên **fixture synthetic riêng** với ledger riêng; hỏng ⇒ không `complete`.
- Thay đổi file runtime (`.py/.yaml/.json` ngoài tests) ⇒ `runtime_code_sha256` đổi ⇒ phải xin review lại; gói Colab đã `PASS COLAB PACKAGE` không sửa tại chỗ (sửa ⇒ delivery mới).
