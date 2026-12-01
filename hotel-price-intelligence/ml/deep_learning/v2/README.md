# deep_learning/v2 — DL-PROTO-v2 (chạy chính thức, dataset `ds_20261201_off2`)

Protocol: `discuss/final-retrain-20261130/artifacts/c0/DL_V2_PLAN_LOCK_CANDIDATE_r1.md` (SHA `0229d17f…01f8`, GPT PASS file 50). Mã v1 (`../v1`) giữ nguyên làm lịch sử.

- `dl_v2/` — package. Sao nguyên từ v1 (đã review): `models`, `trainer` (thêm trần 600 s/fit cưỡng chế bằng `time.monotonic`), `features`, `sequences`, `selection`, `claims` (thêm `finalize_after_test_v2`), `metrics`, `artifact`, `selftest`, `ids`.
  Mới: `config` (giá trị KHÓA, 24 ứng viên, 402 fit), `reader` (ngữ cảnh feature-only theo stage), `data` (`prepare_train` → `extend_validation` kiểm digest TRAIN → `prepare_test` sau `test_lock`),
  `pipeline` (CV/chọn/refit/reload/đánh giá), `runner` (chuỗi giai đoạn + khóa + marker journal sau seal), `upstream` (`hgb_pure`/`champion_A` ràng buộc pin, bản giao hồi quy đã ký), `runtime` (ghim torch cu118), `verify_run`.
- `scripts/run_dl_v2.py` (CLI; mã thoát 0/1/2/3/4/5), `scripts/verify_dl_run.py` (chỉ đọc), `scripts/build_colab_notebook.py` (notebook tự đủ; ghim `NOTEBOOK_MANIFEST` của hồi quy d3).
- `configs/dl_v2.yaml`. `tests/` (CPU, dataset tổng hợp; `mutation_check_dl.py` = đột biến thủ công).
- Kết quả tham chiếu hồi quy: `h{h}_upstream_pin.json` trong run; journal bền vững trên Drive; kho đơn vị fit (`--units-root`) cho resume.

Giới hạn: chưa chạy GPU thật; h7 tắt; không có "OOF ghép đôi vs HGB"; `holdout_valid` của lớp C3 được kiểm ở PASS RESULTS (exposure audit), runner chỉ ghi `C3_if_confirmed`.
