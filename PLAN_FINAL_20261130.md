# PLAN FINAL — từ 30/11/2026 (sau khi đóng thu thập) — ĐÃ CHỐT SỔ

> Phạm vi: mọi việc còn lại **sau bước chốt dữ liệu** (bước đó đang làm, không nằm trong plan này).
> Điểm xuất phát: 3 nguồn đang dump vào `hotel-price-intelligence/data/full_data/{local_crawl,vps_crawl,aux_crawl}`.
> Hạn thesis: giữa tháng 12/2026. Số liệu kích thước/thời lượng là **số đo thật** (ghi "ước lượng" khi suy từ lần trước).
> Quy ước: chỉ commit/push khi bạn yêu cầu, không trailer; không append vào warehouse cũ; mọi lần xoá theo inventory đường dẫn chính xác (mục G).
> **Không còn câu hỏi mở** — 7 quyết định đã khóa ở mục "Quyết định đã chốt".

## 0. Nguyên tắc xuyên suốt

1. **Tái dùng trước, viết mới sau.** Chỉ viết code mới khi code cũ không đáp ứng (bảng "Tái dùng gì").
2. **Train lại TOÀN BỘ từ đầu** trên dataset official, cho **cả 4 horizon h1/h3/h7/h14**: hồi quy, weighted loss, classification, deep learning.
   Không fine-tune từ bản dev, không có phần "tùy thời gian"; phần nào chưa từng làm (h7/h14, GridSearch, SHAP, mô phỏng) thì bổ sung.
3. **Dọn song song, không để cuối** (mục G): thứ nào hết vai trò thì xoá, để folder/tài liệu không phình thêm.
4. Test dev (`nf1/nf3`) đã lộ ⇒ mọi kết luận xác nhận chỉ dựa trên holdout mới (cửa sổ test 10/11–30/11, khóa trước khi mở nhãn; không chọn gì bằng test; chấm test một lần).
5. Thesis theo CLAUDE.md §4.11 + chỉ đạo 04/11: không kể chuyện merge/warehouse, không nhắc lỗi parser, không nhắc AI, không đại từ xưng hô.
6. **Colab = một notebook tự đủ** (chi tiết `hotel-price-intelligence/ml/COLAB.md`): mã nằm ngay trong notebook, cài đúng bản ghim, Drive chỉ để đọc dataset/ghi kết quả.
   **Không zip mã, không upload mã lên Drive, không để Colab đọc mã từ Drive.** Áp dụng cho mọi lần train/EDA chạy trên Colab về sau.

## Quyết định đã chốt (30/11/2026)

| # | Nội dung | Chốt |
|---|---|---|
| 1 | Cách chia train/validation/test | **(a)** một cặp ngày cắt chung cho cả 4 horizon (builder official). Dự kiến: train 18/08–21/09 · purge 22/09–05/10 · validation 06/10–26/10 · purge 27/10–09/11 · test 10/11–30/11 (giả định ngày mẫu đầu 18/08, xác nhận ở B3; nếu H=14 không qua cổng, builder tự lùi H nhỏ hơn) |
| 2 | Chính sách N1 | **(A+)** giữ loại 5 hotel (`n1-policy-1.2.0`) + một lần kiểm cuối bằng `n1_rollout_monitor.py` trên 3 nguồn; chỉ thêm hotel khi có bằng chứng (policy 1.3.0) |
| 3 | Môi trường | **Cài đúng bản ghim trên Colab**, mỗi họ một bộ ghim (không thống nhất, không re-pin, không cần replay). Python không ghim được ⇒ "chỉ ghi nhận" |
| 4 | GridSearch | **Thêm** (yêu cầu của thầy cho các model truyền thống để tìm hyperparameter tốt nhất) |
| 5 | h7/h14 | **Mở rộng cho tất cả họ** (hồi quy, weighted, classification, DL); chưa từng làm gì thì bổ sung |
| 6 | Xoá | G0 và nhóm N1 **đã thực hiện**; G1–G3 theo mốc (đã duyệt, không hỏi lại) |
| 7 | Sao lưu | **Không sao lưu.** Mọi lần xoá là xoá thật; `CLAUDE.md`, `documents/thesis/`, `ml/*/models` chỉ nằm trên máy này |

## Đã làm hôm nay (30/11)

- [x] **G0**: xoá 18.670 tệp / 9.028 thư mục = **1.778,6 MB** (`ml/regression/results/layout-migration-20261019/test-scratch` 1.704 MB, 143 thư mục `__pycache__/.pytest_cache`,
      `tmp/`, `.tmp/`, `.codex-tmp/`, 14 thư mục `outputs/repair-*`, 8 dataset rehearsal/FAIL `ds_20261006_{dev7,dev14,rh2,rh4,rh6,rh8,rh11,rh12h1}`). `ml/` từ 1.925 MB còn **220 MB**.
      Có 1 junction (`.codex-tmp/…/node_modules` → runtime Codex dùng chung): chỉ gỡ liên kết, đích còn nguyên 200/200 mục. Giữ `.codex/` (luật Codex), `outputs/datasets/{dev1b,dev3b,nf1,nf3,_reports}`.
- [x] **Nhóm N1** (theo "xoá luôn"): xoá 3.255 tệp / 1.461 thư mục = **1.133,7 MB** (`outputs/{fullscan-20260924, mini-crawl-discriminator-20260924, parser-n1-fix-20261013, aux-n1-patch-20261014, s2-patch-20261006, gpt-evidence-n1fix-20261013-1740}`)
      + drop 3 DB N1 (`hotel_price_intel_fullscan_20260924`, `…minicrawl_20260924`, `…minicrawl_20260924_adult1`).
      **Cố ý giữ** `outputs/s2-rollout-package-20261006/` (5 tệp, ~7 KB): chứa `monitor_preregistration.md` — ngưỡng đăng ký trước mà bước kiểm A+ cần. Xoá sau khi B2 xong.
- [x] Viết `ml/COLAB.md` (quy ước + bản ghim + 3 cell đầu); sửa `ml/README.md` (bỏ câu "classification chưa train", thêm `deep_learning/` và liên kết COLAB.md).
- [x] Kiểm wheel (PyPI / index PyTorch): mọi bản ghim đều có wheel Linux x86_64 cho Python 3.12 và 3.13.

## 1. Tổng quan

| Phase | Nội dung | Phụ thuộc | Ước lượng |
|---|---|---|---|
| A | Rebuild warehouse final (batch mới) + Wave A | dump xong | 0,5–1 ngày (build ≈45 phút ở 3,15 triệu obs → ước lượng 1,5–2 giờ ở ~6,9 triệu) |
| B | Dataset official h1/h3/h7/h14 + EDA Wave B | A | 1 ngày |
| C0 | Chuẩn bị code: notebook builder, GridSearch, cấu hình h7/h14, môi trường (**trừ C0.2**: làm song song A–B, không cần dữ liệu mới) | — | 1–2 ngày |
| C | Train lại tất cả trên Colab | B + C0 | 2–3 ngày |
| D | Đánh giá: SHAP, ablation, breakdown, simulation | C | 1–2 ngày |
| E | Serving + dashboard trên snapshot mới | C/D | 1 ngày |
| F | Thesis (chạy song song từ B) | B→D | tới giữa T12 |
| G | Dọn dẹp rải rác | — | — |

Mốc đề xuất: A xong 01–02/12 · B xong 03/12 · C0 xong 03/12 (song song A–B) · C xong 07–08/12 · D xong 10/12 · E xong 11/12 · F nộp ≈ 14–15/12.
**Rủi ro lịch:** C0 mới (notebook builder, GridSearch) cộng C chạy 4 họ × 4 horizon rất sát hạn. Nếu trượt, giữ thứ tự ưu tiên A → B → C1 → D → F; C3 (classification) và C4 (DL) chạy song song trên Colab vì độc lập nhau.

---

## Phase A — Rebuild warehouse final

Mục tiêu: một warehouse versioned mới chứa toàn bộ dữ liệu tới 30/11, thay `warehouse_20261004_3src` làm "current".

- [ ] **A0. Chuẩn bị tài nguyên**
  - [x] Ổ D còn ≈73 GB trống (cần ~10–11 GB cho warehouse mới) ⇒ **không cần drop `dsdev_*` sớm**; vẫn drop ở G1.
  - [ ] Tăng InnoDB tạm bằng `apply_innodb_temp.py` (sửa `TARGET_POOL`≈12 GiB, redo 4–8 GiB; mức 8 GiB của lần 05/10 **không đủ**); kiểm RAM trống; sau build hạ về cấu hình vận hành.
  - [ ] Nhờ bạn commit các thay đổi code thuộc `GUARDED_PATHS` (nếu có) trước khi build để provenance trỏ commit thật.
- [ ] **A1. Dựng 4 manifest đầu vào** (thư mục mới `outputs/warehouse-rebuild-20261130/`, copy script từ thư mục 20261004, **không sửa bản cũ**)
  - [ ] source manifest (3 nguồn, checksum dump) — `make_input_manifests.py`
  - [ ] cohort history — `backend/scripts/build_cohort_history.py`; **kiểm workbook có đổi gì sau 16/09** (hotel `not_listed`; 2 hotel dead-link giữ nguyên)
  - [ ] ownership manifest — `backend/scripts/build_ownership_manifest.py`; chú ý các run backup local nhập vào DB VPS (run 85, 95, 97, 99, 100, 101; `crawl_context` ghi local_backup): mỗi `(crawl_date, checkin_date)` đúng một owner
  - [ ] cutoff (ngày crawl VN 30/11 cho từng nguồn)
  - [ ] audit `crawl_runs.scraper_version` theo từng nguồn trong dump (aux chưa biết đã chạy 2.3.1 chưa; máy chính: 2.3.0 = 58 run tới 13/10, 2.3.1 = 48 run từ 14/10)
- [ ] **A2. Preflight** (`preflight.py`): không còn run/item `queued|running`, schema fingerprint, adapter staging cho dump aux (thiếu cột `dead_link_confirmation`).
- [ ] **A3. Build** chạy tách khỏi harness (`run_build_detached.ps1` + `build_watchdog.py`); 1 lượt rehearsal đầy đủ rồi lượt official (hai lượt phải trùng semantic checksum 11 bảng).
- [ ] **A4. Validate + đối soát**: `validate_warehouse.py` (43 check), `compare_checksums.py`, `gate_inputs.py`, **`compare_wave_a.py`: lịch sử ≤04/10 giữ nguyên bit-for-bit so với bản cũ**.
- [ ] **A5. Review GPT** (PASS FINAL REBUILD) rồi `promote_warehouse.py` (pointer `outputs/warehouse/warehouse_current.json`).
- [ ] **A6. Wave A** (`eda/run_wave_a.py` → `promote_current.py`) trên warehouse mới.
- [ ] **A7. Dọn:** hạ InnoDB; drop DB rehearsal; ghi manifest hash/batch/commit vào `outputs/warehouse-rebuild-20261130/` (mục 8 của runbook).

## Phase B — Dataset official + EDA

- [ ] **B1. Khóa protocol (Claude + GPT cùng chốt, bạn duyệt) — TRƯỚC khi mở nhãn.** Cách chia đã chốt là (a); còn lại: exposure ledger (cái gì đã lộ: test dev h1 ≈ 27/09–03/10, h3 ≈ 28/09–01/10; cái gì chưa),
      quy tắc claim (mức yếu nhất mà bằng chứng đỡ được; CLAUDE.md §9), comparator, ngưỡng cổng. Thread `discuss/final-retrain-20261130/`; dùng lại văn bản protocol cũ
      (`WL_PROTOCOL_v4`, `DL_PROTOCOL_v1`, classification `EVAL_PROTOCOL`) và chỉ sửa dataset/horizon/môi trường.
      *Lưu ý:* h14 chỉ chấm được 7 ngày test (10–16/11 vì nhãn cần giá 14 ngày sau) ⇒ khoảng tin cậy rộng, ghi vào mục giới hạn.
- [ ] **B2. N1 (A+)**: chạy `n1_rollout_monitor.py` trên 3 nguồn (ngưỡng đăng ký trước ở `outputs/s2-rollout-package-20261006/monitor_preregistration.md`); có bằng chứng ⇒ policy 1.3.0, không ⇒ giữ 1.2.0. Xong thì xoá `s2-rollout-package-20261006` (G).
- [ ] **B3. Build dataset `purpose=official`** (h1/h3/h7/h14) bằng `ml/shared/scripts/{clone_warehouse_for_dev,init_dataset_build,build_dataset}.py` (builder đã đổi code identity ⇒ **luôn `dataset_version` mới**, không sửa manifest cũ).
      Rehearsal trên clone trước, official sau; qua đủ cổng đủ-ngày / `primary_eligible` / `n1_policy`.
- [ ] **B4. Wave B** (`eda/run_wave_b.py`) + validation + data dictionary; đo lại các mô tả đã dùng trong báo cáo (tỉ lệ giá không đổi theo horizon/lead time/thành phố, đuôi nặng, khách sạn ngừng xuất hiện) — script cũ ở `discuss/progress-report-latex-20261104/artifacts/measurements/m13_*, m14_*`.
- [ ] **B5. Đưa dataset lên Drive** (`MyDrive/CAPSTONE/Datasets/<dataset_version>/`, Parquet + manifest) — thứ duy nhất Colab cần từ Drive.

## Phase C — Train lại tất cả (cả 4 horizon)

### C0. Chuẩn bị (làm song song A–B, trừ C0.2)
- [ ] **C0.1 Môi trường = cài đúng bản ghim trên Colab** (`ml/COLAB.md`): hồi quy + weighted: sklearn 1.6.1 / xgboost 3.4.1 / numpy 2.1.3 / pandas 2.2.3; classification: sklearn 1.7.2 / xgboost 3.4.1 / numpy 2.1.3 / pandas 2.3.3;
      DL: torch 2.7.1+cu118 / numpy 2.1.3 / pandas 2.3.3 / pyarrow 21.0.0. Mỗi notebook cài + kiểm fail-closed, không thống nhất bộ ghim giữa các họ.
      **Việc code:** `deep_learning` đang so cả bản vá Python (`python: 3.13.9` → `env_drift` ở `dl_training/runtime.py`) mà Colab không ghim được Python ⇒ đổi sang "chỉ ghi nhận" (cần GPT review),
      nếu không mọi lượt DL đều bị `exploratory_env_drift`. Weighted loss **chạy trên Colab với ghim hồi quy** (lần dev chạy local lệch ghim ⇒ drift).
- [ ] **C0.2 Hồi quy h7/h14 + chốt tham số control (cần B3 xong, chỉ dùng TRAIN).** `train_v3.yaml` từ chối h7/h14 vì RF-L2 chưa có tham số đã chốt (`validate_horizon_support`).
      Chốt `params_by_horizon` cho **cả 4 horizon** (không chép tham số cũ) bằng **Randomized → GridSearch** của đường tuning v2 (`training/runner.py` + `tuning.py` + `configs/train_v2.yaml`),
      gồm RF-L2 và alpha của Ridge; khóa vào `train_v3.yaml` rồi mới chạy v3. Kiểm `cv.n_splits` 7/14 (hiện 2/2), `min_rows`, khối ablation theo horizon.
- [ ] **C0.3 Mở rộng h7/h14 cho weighted_v1, classification v1, deep learning v1** (kiểm cấu hình/whitelist hiện giới hạn h1/h3 ở đâu; chỉ đổi config, không viết lại).
- [ ] **C0.4 Notebook Colab tự đủ cho mỗi họ.** Viết `build_colab_notebook.py` cho từng họ, sinh **một** notebook từ chính mã trong repo: cell 1–3 (cài ghim, kiểm, mount Drive) + các cell `%%writefile` nhúng mã + `CODE_MANIFEST`
      sinh trong cùng notebook (để `validate_code_manifest`/provenance vẫn pass) + cell chạy. Thay cho `package_for_colab.py` (zip) và các thư mục `colab/` cũ. Review theo cổng cũ (PASS CODE → PASS COLAB → PASS RESULTS).
- [ ] **C0.5 GridSearch** (yêu cầu của thầy): thêm bước tinh chỉnh sau RandomizedSearch cho các model truyền thống — với mỗi họ lấy giá trị thắng của từng siêu tham số đã tune và các giá trị kề cạnh trong không gian đã khai báo,
      chạy `GridSearchCV` trên lưới đó với **cùng** CV có purge và scorer A/B đã khóa; ghi toàn bộ ứng viên + người thắng vào report, luật tie giữ nguyên (persistence-first). Áp dụng cho HGB-L1, XGB abs-error, XGB pseudo-Huber (C1) và RF/Ridge (C0.2).
      Cần: thiết kế lưới + trần số fit, test, khóa trong protocol B1, GPT review.
- [ ] **C0.6 Ghi mỗi lượt**: `warehouse_database`, `batch_id`, `dataset_version`, git commit, config hash, seed, môi trường.

### C1. Hồi quy train-v3 (h1, h3, h7, h14)
- [ ] baseline: persistence, Ridge, RF-L2, HGB-L2, XGB-L2 (control) + 3 họ tune: HGB-L1, XGB abs-error, XGB pseudo-Huber (RandomizedSearch 12 mẫu/họ → **GridSearch tinh chỉnh (C0.5)**, CV có purge)
- [ ] ablation khối ratio-1.0 theo từng horizon, null nhãn hoán vị (10 lần), routing theo `inference_mode`, bootstrap CI theo cụm khách sạn, TEST chấm một lần
- [ ] xuất: report/horizon, predictions parquet, bundle `.joblib` (serving cần — xem E)

### C2. Weighted loss (`ml/regression/weighted_v1`) — h1, h3, h7, h14
- [ ] champion HGB-L1 **cố định theo từng horizon lấy từ C1** (không chọn lại bằng test), α ∈ {1,2,4,8}, sự kiện |Δ|>2%; chạy trên Colab với ghim hồi quy (hết `exploratory_env_drift`)
- [ ] lỗi `set_low_priority` ở r3 chưa sửa — sửa gọn (không cần launcher `weighted_runtime_v1` khi chạy Colab)
- [ ] lượt tái lập độc lập (GPT) như lần trước; nếu có winner ⇒ chấm validation rồi holdout theo `RERUN_RUNBOOK.md` (C3 = xác nhận trên holdout hợp lệ)

### C3. Classification (`ml/classification/v1`) — h1, h3, h7, h14
- [ ] 22 ứng viên (LR/HGB/XGB × weight `none|balanced`), CV mở rộng cửa sổ có purge, champion theo validation, khóa, test một lần
- [ ] so với luôn-stable, momentum, **hướng suy ra từ hồi quy tốt nhất** (cổng +0,02 macro-F1 và CI cụm > 0); macro-F1 3 lớp, không dùng accuracy
- [ ] bổ sung chưa từng thử (đưa vào protocol B1 nếu muốn): trọng số lớp nhẹ hơn `balanced`, dịch ngưỡng quyết định, hiệu chỉnh xác suất

### C4. Deep learning (`ml/deep_learning/v1`) — h1, h3, h7, h14
- [ ] MLP tĩnh / MLP phẳng / LSTM / Transformer, 16 ứng viên × 3 seed, L1 trên log-ratio, control `mlp_l2` + `a1_drop_history_derived`; Colab GPU (lần trước T4 ≈1,5 giờ/276 fit cho 2 horizon ⇒ ước lượng ≈3 giờ cho 4 horizon)
- [ ] epoch <30 chưa thử ở dev (16/16 cặp e30<e60): đưa vào lưới nếu đăng ký trước ở protocol

### C5. Tổng hợp
- [ ] bảng so sánh duy nhất cho 4 họ × 4 horizon (lift VND so với persistence, CI, Acc@20% chỉ phụ); chọn model phục vụ theo quy tắc khóa trước
- [ ] cập nhật câu chữ được phép/không được phép (CLAUDE.md §3, §9) theo kết quả mới

## Phase D — Đánh giá

- [ ] breakdown theo thành phố, lead-time bucket, `inference_mode`, strata (exact-unchanged / stable ±2% / changed / extreme), mức tập trung gain (top-1/top-5 hotel)
- [ ] **SHAP** top-10 cho model hồi quy được chọn (chưa từng chạy): chạy ở notebook Colab riêng sau khi chọn model; chọn bản `shap` tương thích numpy 2.1.3/sklearn 1.6.1, thử trên runtime thật rồi ghim vào `ml/COLAB.md`
- [ ] **Ablation nhóm feature** (lịch / lead-time / lag-rolling / thuộc tính phòng-rate) ở mức dataset official
- [ ] **Mô phỏng hotelier** (pricing opportunity) và **mô phỏng consumer** (booking timing: mean/median saving, downside/regret) trên holdout — §9 đã đặc tả nhưng chưa có code
- [ ] đo hiệu năng hệ thống §9 (API p95, data freshness, thời gian retrain) cho phần demo

## Phase E — Serving + dashboard

- [ ] cập nhật registry mô hình đã ghim hash trong `backend/app/ml_serving` trỏ bundle mới; builder OFFLINE dựng **snapshot v2** từ `build_serving_snapshot.py`
- [ ] thêm horizon h7/h14 vào API `app/dashboard` + `dashboard-frontend/lib/types.ts` (guard cấu trúc sinh từ `types.ts`); nhãn "hồi cứu/không phải live" giữ nguyên
- [ ] bundle XGBoost huấn luyện trên Linux vẫn phải qua `xgb_compat` (chỉ nạp khối `Model`); chứng minh độ đúng bằng full replay
- [ ] chạy `backend/tests` (serving inference-only) + test Node của dashboard; kiểm UI thật trong browser
- [ ] xoá snapshot `data/serving/v1` khi v2 PASS (G2)

## Phase F — Thesis

- [ ] bám `documents/thesis/plan/` (plan r3 đã khóa; tiếng Anh, LaTeX, IEEE); mở cổng W0 để viết các chương không phụ thuộc số liệu **ngay trong khi chạy phase C**
- [ ] chương dữ liệu điền từ official dataset (B4); chương kết quả điền sau C5/D; mục giới hạn nêu đúng: test dev đã lộ, holdout mới, quy mô mẫu (h14 chỉ 7 ngày test), tập trung theo hotel
- [ ] cách mô tả 5 hotel bị loại (N1) trong chương dữ liệu: hỏi lại bạn khi viết (thesis không nhắc lỗi parser)

---

## Phase G — Dọn dẹp (rải rác, theo mốc; đã duyệt)

**Cách xoá:** inventory đường dẫn chính xác (script chạy khô trước), không đi vào junction/symlink (gỡ liên kết riêng, kiểm đích còn nguyên), xoá từng tệp rồi từng thư mục rỗng, xác minh sau cùng.
Không sao lưu ⇒ xoá là xoá thật; số liệu quan trọng đã nằm ở CLAUDE.md §3 và được rút gọn ở G3.

### G0 — ✅ XONG 30/11 (xem "Đã làm hôm nay")

### G1 — trong Phase A–B
| Mục | Kích thước | Khi nào |
|---|---|---|
| DB `warehouse_dsdev_20261004_3src`, `warehouse_dsdev_20261009_3src_nf` | 8,38 + 5,31 GB | sau A5 PASS (ổ đủ chỗ nên không cần sớm); chỉ là clone phục vụ dataset dev |
| DB `warehouse_20261004_3src` | 4,93 GB | **giữ** tới khi thesis chốt (đối chiếu/rollback), rồi drop (G3) |
| `outputs/warehouse-rebuild-20261004/{snapshots,gate_inputs,wave_a_comparison}` | 0,5 MB | sau A5 PASS; **giữ `scripts/` + `RUNBOOK_COMMANDS.md`** (đã copy sang thư mục 20261130) |
| `hotel-price-intelligence/data/{20261004,backups,archive}` | 2,19 GB + 1,35 GB + 0,11 GB | sau A5, khi dump mới đã verify |
| `outputs/s2-rollout-package-20261006` | ~7 KB | sau B2 (xong kiểm A+) |

### G2 — sau khi C5/D/E đóng và số liệu thesis đã đông cứng
| Mục | Kích thước | Ghi chú |
|---|---|---|
| `outputs/datasets/ds_20261006_{dev1b,dev3b}`, `ds_20261010_{nf1,nf3}` (+ `_reports`) | trong 98 MB | thay bằng dataset official (không còn phải giữ cho replay — đã chọn cài đúng ghim) |
| `ml/regression/{models,colab}` | 27,8 + 70,2 MB | chạy dev G1–G3 + gói Colab cũ |
| `ml/classification/{models,colab,results}` v1/d1 | 14,4 + 17,1 + 4,2 MB | thay bằng lượt official |
| `ml/deep_learning/{models,colab,results}` v1/d2 | 66,7 + 15 + 1,9 MB | thay bằng lượt official |
| `ml/regression/models/weighted_v1/wl_dev_20261110` | trong mục trên | thay bằng lượt official |
| `eda/outputs` (Wave A/B của warehouse cũ) | 125,4 MB | sau Wave A mới (A6) |
| `data/serving/v1` | 60,9 MB | sau snapshot v2 PASS |
| `outputs/gpt-evidence-model-*` (69 thư mục) + `gpt-evidence-{53,serving,report-phase4}` | ≈538 MB | bằng chứng review cho kết luận dev; **trước khi xoá** rút các bảng cần cho thesis vào 1 file tóm tắt |
| `outputs/gpt-evidence-classification-20261019` | 679,6 MB | như trên |
| `outputs/model-diagnosis-20261008` | 12 MB | chẩn đoán dev |
| `discuss/` các thread đã đóng (`deep-learning-20261122` 64,5 MB, `model-serving-dashboard-20261023` 24,7 MB, `weighted-loss-regression-20261110` 15,4 MB, và các thread nhỏ) | ≈111 MB | **giữ** `weighted-loss`, `deep-learning`, `classification`, `model-results`, `model-serving-dashboard`, `warehouse-rebuild-3src` tới khi dùng xong protocol/runbook của chúng; `thesis-plan` + `progress-report` giữ tới hết thesis |

### G3 — dọn mã và tài liệu (cuối C0/C5)
- [ ] **Gộp lõi hồi quy:** `training/runner.py` còn được `v3_runner` import (`horizon_frames`, `_dataset_summary`, `sanitize`) ⇒ **không xoá thô**. Tách 3 hàm sang module nhỏ (vd `training/frames.py`), rồi xoá đường chạy v1/v2 không còn dùng:
      `scripts/train_models.py`, `configs/train_v1.yaml`, `notebooks/train_colab*.ipynb`, `run_transaction.py` (nếu chỉ phục vụ v1/v2), phần `run_horizon` v1/v2; `train_v2.yaml` + `tuning.py` giữ đến hết C0.2 rồi gấp vào v3.
- [ ] **Xoá `package_for_colab.py`** của 3 họ (regression 8 KB, classification 31 KB, DL 42 KB) và `build_replay_delivery.py` khi các `build_colab_notebook.py` (C0.4) đã chạy được; dùng chúng làm nguồn tham chiếu khi viết builder.
- [ ] **`audit_tools/`, `replay_tools/`, `ml/dataset_builder.py` (cầu nối import), `ml/LAYOUT_MIGRATION_*`, các tệp nhỏ còn lại của `ml/regression/results/layout-migration-20261019/`**: không còn cần (không đổi ghim ⇒ không replay). Xoá cùng lúc sửa 2 test tham chiếu: `ml/shared/tests/test_ml_layout.py`, `backend/tests/test_ml_serving_inference.py`.
- [ ] **CLAUDE.md** (219 KB / 1.591 dòng, nạp mỗi phiên): rút còn *trạng thái hiện hành + quy tắc*; chuyển lịch sử dài (§0 các mục có ngày, §3 hồ sơ dev, §4.5 N1/anomaly) sang `documents/dev-history/` (mỗi chủ đề một file nhỏ). Bỏ tham chiếu `Project/hotel_scraper_project` (thư mục này **không còn tồn tại**; mục 4.1/11/12). Cập nhật quy ước Colab theo mục 0.6.
- [ ] **ROADMAP.md** (105 KB / 908 dòng): giữ checklist + trạng thái; bỏ nhật ký vòng 1–6 của `vn_holidays`.
- [ ] cân nhắc `DEPLOYMENT.md` (49 KB), `EDA_CURATED_PLAN.md` (35 KB), `WAREHOUSE_EDA_ML_SPEC.md` (74 KB), `docs/backups/*` (2 bản sao spec cũ → xoá), `check_crawl_progress.bat` (hết ý nghĩa sau thu thập).
- [ ] dọn memory/ghi chú phiên (các mục đã đóng) khi cập nhật CLAUDE.md.

### G4 — giữ (không phải rác)
`graphify-out/` (cache công cụ, hook đang dùng), `.codex/` (luật Codex, 3 KB), `materials-reference/` (mẫu thesis/đề cương của bạn), `eda/.venv` (609 MB), `dashboard-frontend/node_modules`, `scraper-frontend/node_modules` (môi trường).

---

## Tái dùng gì (không viết lại)

| Thành phần | Dùng lại thế nào |
|---|---|
| `backend/app/warehouse/*` + `backend/scripts/{build_cohort_history,build_ownership_manifest,init_warehouse_db,build_warehouse,validate_warehouse,promote_warehouse}.py` | nguyên vẹn cho Phase A |
| `outputs/warehouse-rebuild-20261004/scripts/*` (apply_innodb_temp, preflight, make_input_manifests, run_build_detached, build_watchdog, compare_*, gate_inputs) | copy sang `…20261130/`, sửa tham số (batch, TARGET_POOL, đường dẫn) |
| `ml/shared/dataset_builder/*` + `scripts/*` + `policies/n1` | nguyên vẹn; chỉ `dataset_version` mới |
| `eda/run_wave_a.py`, `run_wave_b.py`, `promote_current.py` | nguyên vẹn |
| `ml/regression/training/v3_*` + `configs/train_v3.yaml` | thêm tham số control h1–h14 (C0.2), GridSearch (C0.5), ghim môi trường |
| `ml/regression/training/runner.py` + `tuning.py` + `configs/train_v2.yaml` | dùng ở C0.2 (chốt RF/Ridge) rồi gấp vào v3 |
| `ml/regression/weighted_v1` | nguyên vẹn; champion cố định theo C1, thêm h7/h14, chạy Colab |
| `ml/classification/v1`, `ml/deep_learning/v1` (mã) | nguyên vẹn; thêm h7/h14; DL sửa so sánh Python |
| `package_for_colab.py` ×3 | **thay** bằng `build_colab_notebook.py` (dùng làm tham chiếu), sau đó xoá (G3) |
| `backend/app/ml_serving`, `app/dashboard`, `build_serving_snapshot.py`, `dashboard-frontend` | cập nhật registry/snapshot, thêm horizon |
| `backend/scripts/import_holidays.py` + `data/vn_holidays.csv` (203 dòng) | bảng ngày lễ/sự kiện vẫn dùng cho feature; **nạp lại MySQL** nếu cần (DB đã bị TRUNCATE) |
| script đo mô tả `discuss/progress-report-latex-20261104/artifacts/measurements/m13_*…m16_*` | chạy lại trên dataset official cho thesis |

## Chưa làm và nằm NGOÀI plan này (đã biết)
- Feature competitive set (CLAUDE.md §5.4, "extension sau baseline v1") và weather/tourism (§5.5, loại khỏi v1 vì chưa có publication timestamp); bảng `competitive_sets`/`weather_data`/`tourism_stats` vẫn trống.
- Live-crawl-on-request / dashboard production. Demo giữ nhãn "hồi cứu".
Nếu muốn đưa vào thì thêm thành phase riêng sau C5; mặc định bỏ để giữ hạn giữa tháng 12.

## Không làm
- Không append dữ liệu mới vào warehouse/dataset đã PASS; không sửa manifest của dataset cũ để lách kiểm tra identity.
- Không tune/chọn bằng holdout; không viết "không overfit/không leakage" từ test đã lộ; không "tương đương/vô ích" khi chỉ là "không đo được khác biệt".
- Không zip mã/upload mã lên Drive cho Colab (mục 0.6).
- Không commit/push, không thêm trailer, trừ khi bạn yêu cầu.
