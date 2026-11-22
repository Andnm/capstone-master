# TEST_MAP — oracle T01–T34 (protocol WL-PROTO-v4 §10) → test thật

Số đếm không thay bằng chứng chạy: lệnh và kết quả chạy nằm ở thread (`artifacts/code/PYTEST_RESULT_*.txt`). "Phủ" = có assertion trực tiếp; mọi chỗ chưa phủ đầy đủ ghi **partial/planned**.

| Oracle | Nội dung | Test (trong `tests/`) | Phủ |
|---|---|---|---|
| T01 (plan v3 §8.1) | `sample_weight=None` vs ones | `test_weights_ids.py::test_T24_none_vs_ones_oracle_differs_at_runtime` (mức loss), `test_pipeline.py::test_T23_spy_fit_calls…` (đường fit) | phủ; khác biệt cấp HGB chỉ là phép đo m01 tổng hợp, không phải assertion |
| T02 | toàn stable / toàn event | `test_weights_ids.py::test_T02_T23_constant_vector_canonicalizes_to_none` (α×{toàn stable, toàn event, mixed}) | phủ |
| T03 | trọng số phân số + chuẩn hóa mean-fit | `test_T03_fractional_weights_and_fit_mean_normalization` | phủ |
| T04 | biên ±2% | `test_T04_T22_exact_boundary_and_float_formula_difference` | phủ |
| T05 | đảo thứ tự / mất / trùng ID | `test_T21_*` | phủ |
| T06 | một nhánh lỗi ⇒ cả run fail, không lọc hàng | `test_pipeline.py::test_T28_failed_arm_…`, `test_runner_e2e.py::test_e2e_failed_arm_is_atomic…` | phủ |
| T07 | trọng số không lấy nhãn tập chấm, fold-local | `test_pipeline.py::test_T25_weights_fold_local_and_only_from_fit_rows`, `test_weights_ids.py::test_T25_*` | phủ (phản chứng bằng đột biến: dùng nhãn tập chấm ⇒ test fail) |
| T08 | fallback / tie / nhóm rỗng ⇒ không PASS | `test_selection_bootstrap_decision.py::test_T08_fallback_tie_and_empty_subgroup` | phủ |
| T09 | split/purge | `test_pipeline.py::test_T26_T09_eligible_excludes_hotel_absent_from_fit_part` | phủ (siết ở R5): purge `max(fit)+h ngày < min(chấm)` cho h1/h3 trên dữ liệu tổng hợp, có kiểm độ nhạy với gap=0; `PurgedExpandingWindowSplit` là mã v3 (chỉ dùng, không kiểm lại nội bộ); bảng fold thật kiểm bằng preflight |
| T10 | policy masking + tập eligible chung | `test_pipeline.py::test_T10_policy_masking_and_shared_eligible_set` | phủ |
| T11 | đẳng thức phân tầng | `test_T11_stratified_identity_and_unit_fields` | phủ |
| T12 | định nghĩa FCR / flag precision | `test_T12_flag_and_precision_definitions` | phủ |
| T13 | bảng quyết định C0/C1/C2 | `test_T13_T31_decision_table_with_guards_passed`, `test_T31_other_classes_and_failures_are_not_c0` | phủ |
| T14 | hash / checksum / resume | `test_reader_provenance.py::test_T14_T29_input_manifest…`, `test_T14_code_manifest_…`, `test_T29_transaction_…` | **partial**: không có "resume" theo thiết kế (run lỗi cần run-id mới); hash/checksum/no-overwrite phủ |
| T15 | MAE_g(1)=0 ⇒ tau_g=0; P=0 ⇒ fallback | `test_T15_zero_persistence_mae_and_zero_group_mae_tau` | phủ |
| T16 | epsilon sát biên tau | `test_T16_tolerance_boundary_epsilon` | phủ |
| T17 | chênh đúng một cờ FCR (đếm nguyên) | `test_T17_exactly_one_flag_difference_is_integer_guard` | phủ |
| T18 | cầu nối ID, chuẩn hóa ISO, merge thô 0 khớp | `test_weights_ids.py::test_T18_date_forms_normalize_to_same_iso_and_same_id` | phủ |
| T19 | hai guard stable không trùng | `test_T19_two_stable_guards_do_not_coincide` | phủ |
| T20 | reader không nạp nhãn test | `test_reader_provenance.py::test_T20_*` (spy predicate, poison, whitelist, projection), `test_runner_e2e.py::test_e2e_ok_…` (không sentinel ở mọi đầu ra) | phủ |
| T21 | ID bất biến thứ tự, trùng/thiếu | `test_weights_ids.py::test_T21_*` | phủ |
| T22 | `strict_changed` biên | `test_T04_T22_…` | phủ |
| T23 | canonicalize hằng → None; ones tường minh | `test_weights_ids.py::test_T02_T23_…`, `test_pipeline.py::test_T23_spy_fit_calls_…` (spy lời gọi `fit` thật) | phủ |
| T24 | None ≠ ones ở runtime chạy | `test_T24_none_vs_ones_oracle_differs_at_runtime` | phủ (oracle phụ thuộc phiên bản sklearn: ghi phiên bản vào kết quả) |
| T25 | mean-fit chỉ từ fit-part | `test_T25_*` (hai test) | phủ |
| T26 | bảng eligible 5 fold khớp §3 | `test_pipeline.py::test_T26_T09_…`, `test_selection_bootstrap_decision.py::test_oof_expected_table_internal_consistency` + **preflight dữ liệu thật** (`PREFLIGHT_SNAPSHOT`) | phủ; con số thật kiểm bởi preflight (không phải pytest) |
| T27 | bootstrap tất định, undefined, **pooled** | `test_T27_pooled_not_mean_of_cluster_means_and_deterministic`, `test_T27_undefined_with_fewer_than_two_clusters` | phủ (ngày dùng cùng hàm) |
| T28 | atomicity | `test_T28_…`, `test_e2e_failed_arm_is_atomic…` | phủ |
| T29 | từ chối ghi đè + hash nguồn lệch | `test_T29_transaction_…`, `test_T14_T29_input_manifest…`, `test_e2e_failed_arm_is_atomic…` (run-id lặp) | phủ |
| T30 | cầu nối ID 1–1 tới dự báo đóng băng | `test_pipeline.py::test_T30_replay_bridge_by_id_parity_and_mismatch_modes` + preflight thật (20.414/20.414, 10.528/10.528) | phủ |
| T31 | bảng quyết định đủ nhánh | `test_T13_T31_…`, `test_T31_other_classes_…` | phủ |
| T32 | probe tất định | `test_pipeline.py::test_T32_…`, `test_runner_e2e.py::test_e2e_probe_not_bitwise_equal_…`, `test_real_hgb_smoke_runs_and_probe_is_bitwise_equal` | phủ |
| T33 | công thức ngân sách | `test_pipeline.py::test_T33_*` (18/19 fit, vượt ngân sách), `test_selection_bootstrap_decision.py::test_T33_budget_formula_constants` | phủ; trạng thái 32 kiểm end-to-end hai horizon trên dữ liệu tổng hợp (xem bảng bổ sung R5) |
| T34 | đơn vị FCR | `test_T17_…` (count, phân số 5,76335657887e−5, pp) | phủ |

## Bổ sung sau review CODE của GPT (file 08): R1–R5 → test

| Điểm | Nội dung | Test (trong `tests/`) | Phủ |
|---|---|---|---|
| R1 | config thực thi == bản ghim trong CODE_MANIFEST; bỏ cờ bypass CLI; từ chối **trước** đọc dữ liệu/fit cho cả preflight và run | `test_runner_e2e.py::test_R1_config_binding_…`, `test_R1_changed_config_rejected_before_any_data_read_or_fit` (spy `read_samples` = 0 lần, 0 fit), `test_R1_cli_changed_config_fails_for_preflight_and_run_before_data`, `test_cli_has_no_bypass_flag_and_requires_code_manifest` | phủ |
| R2 | kiểm lại **mọi** ghim ngay trước khi công bố; ghim đổi giữa chừng ⇒ FAILED, không thư mục thành công | `test_R2_pin_changed_during_run_fails_no_success_dir[report1, mod, config, protocol, samples, input_manifest, train_v3]` (đổi SAU fit đầu), `test_R2_consistent_code_and_manifest_swap_mid_run_is_caught_by_pin_comparison`, `test_R2_pinned_run_succeeds_…`, `test_R2_real_run_label_…` | phủ |
| R3 | MAE log-ratio + macro-F1 hướng 3 lớp cố định (zero_division 0); α vs ones ở OOF; chẩn đoán OOF eligible cho mọi tương phản (kể cả C0-OOF); feature list + hash + cột ma trận | `test_r3_r4_r5_units.py::test_R3_*` (oracle tay), `test_runner_e2e.py::test_R3_results_contain_registered_outputs_even_when_winner_is_one` | phủ; hash feature so với report đóng băng kiểm bằng preflight thật (`features_check`), pytest dùng báo cáo giả không có `features` |
| R4 | run-id một thành phần (không `/`, `\`, `:`, tên thiết bị Windows…) ở RunTransaction và CLI **trước** tạo thư mục; horizon không rỗng/lặp/ngoài hỗ trợ; grain thiếu/rỗng bị từ chối trước `astype(str)`; JSON `allow_nan=False`; CI không hữu hạn/lower>upper ⇒ FAILED | `test_r3_r4_r5_units.py::test_R4_*`, `test_runner_e2e.py::test_R4_cli_*` | phủ |
| R5 | oracle purge độc lập `max(fit)+h ngày < min(chấm)` cho h1 và h3, có kiểm độ nhạy (bộ chia gap=0 phải vi phạm); T33 trạng thái 32 end-to-end | `test_r3_r4_r5_units.py::test_R5_*`, `test_pipeline.py::test_T26_T09_…` (đã siết), `test_runner_e2e.py::test_T33_two_horizons_one_winner_is_32_fits_end_to_end`, `test_T33_expected_fit_total_formula` | phủ |

| R1b (GPT 10) | binding theo **nội dung hiệu lực**, không tin SHA tự khai; bản sao sâu bất biến; fingerprint nội dung | `test_runner_e2e.py::test_R1b_effective_mapping_change_rejected_before_any_read_or_fit_even_with_unchanged_declared_sha[11 biến thể: tolerance_rel, bootstrap.n, seed, runtime.threads, params HGB, alphas, cv, budget, replay, event_threshold, routing]` (điều kiện `real_run` đầy đủ, spy đọc = 0, fit = 0; `config_sha256` tự khai KHÔNG đổi), `test_R1b_unchanged_mapping_and_equivalent_forms_are_accepted`, `test_R1b_locked_yaml_in_code_root_must_match_manifest`, `test_R1b_caller_mutating_nested_mapping_mid_run_cannot_affect_execution`, `test_R1b_effective_fingerprint_is_recorded_for_audit` | phủ; ghi chú: `params`/`routing` còn bị chặn sớm hơn bởi đối chiếu report đóng băng — test vẫn yêu cầu riêng `verify_config_binding` tự từ chối |
| 08b | snapshot chỉ khẳng định "ghi trước fit đầu tiên của lượt này"; vai trò + khai báo tiếp xúc trước đó; hai vai trò không cùng tuyên bố "chưa thấy kết quả" | `test_reader_provenance.py::test_exposure_snapshot_fields_and_hash`, `test_08b_run_roles_do_not_share_a_no_prior_results_claim`; `test_runner_e2e.py::test_08b_snapshot_is_written_before_first_fit_and_carries_role_and_prior_exposure` (spy thứ tự: snapshot đã tồn tại ở lần `fit` đầu), `test_08b_real_run_requires_explicit_role`, `test_08b_cli_role_rules` | phủ |

**Chưa phủ / giới hạn (nói thẳng):** (a) pytest chạy hai horizon trên dữ liệu **tổng hợp** (một test end-to-end), không chạy trên dataset thật (chạy thật chỉ sau `PASS CODE`); (b) estimator giả (`weight_aware`) kiểm logic chọn/lớp, **không** là bằng chứng HGB thật có lợi; (c) bộ chia fold, `strict_changed`, `TreeEncoder` là mã v3 chỉ được kiểm gián tiếp; (d) mutation thủ công trên bản sao ở scratch (không nằm trong pytest; nhật ký ở thread `artifacts/code/MUTATION_LOG.md`): 13 lần chạy, 11 bị test bắt; 2 lần không bị bắt là **đột biến tương đương** (trong dữ liệu mô phỏng phần fit luôn là tiền tố của train đã sắp ngày, nên "lấy tiền tố" trùng "lấy hàng fit") và đã được thay bằng đột biến mạnh hơn (lấy nhãn tập chấm) — bị bắt.
