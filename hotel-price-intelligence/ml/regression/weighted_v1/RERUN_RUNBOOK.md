# RERUN_RUNBOOK — chạy lại weighted_v1 sau rebuild cuối tháng 11 (chưa đóng gói Colab)

Tài liệu này **không** cho phép chạy gì; nó ghi điều kiện và các bước để lượt xác nhận sau rebuild không phải suy luận lại. Mở lại thread/cổng riêng khi người dùng yêu cầu.

## 1. Điều kiện bắt buộc trước khi chạy lại

1. **Dataset official** đã dựng (rebuild tất cả cuối tháng 11); **không** dùng `ds_20261010_nf1/nf3` cho kết luận xác nhận (test đã lộ).
2. **Exposure audit** viết trước khi mở nhãn: ai/cái gì đã nhìn dữ liệu sau 04/10; chốt cửa sổ, split, cutoff, purge nhãn tương lai (cuối cửa sổ h3 phải đủ tương lai hoặc censored — không điền stable=0); tách dev / validation / **final holdout**. **Rebuild tất cả ≠ fit tất cả**: không huấn luyện vào holdout cuối.

## 2. Việc phải cập nhật cho dataset mới (không sửa v4/ mã hiện có)

- Tạo `configs/weighted_v2.yaml` (thư mục phiên bản mới nếu đổi mã): tên dataset, đường dẫn `samples`, **bảng fold/eligible mới làm oracle** (`expected`), số hàng, SHA mới của dataset/contract/dictionary, manifest đầu vào mới (`INPUT_MANIFEST` sinh bằng đúng quy trình m04: băm mọi tệp trong `output_checksums.json`, bao đóng import, nguồn runtime).
- Mô hình nền/siêu tham số: **kế thừa** từ đợt dev đã lộ, không chọn lại bằng holdout; ghi rõ nếu dataset mới đổi horizon whitelist.
- Cầu nối ID tới dự báo đóng băng chỉ có nghĩa trong cùng dataset; với dataset mới replay v3 không áp dụng (không so metric v3 cũ với metric mới).

## 3. Lệnh (khuôn mẫu; thay đường dẫn)

```bash
# 1) kiểm tất cả đầu vào, đọc train/validation (không fit), ghi snapshot tiếp xúc
python -B ml/regression/weighted_v1/scripts/run_weighted_v1.py --config <config> --run-id <id>_preflight --preflight-only --code-manifest <CODE_MANIFEST.json>
# 2) chạy (chỉ sau PASS CODE cho mã/cấu hình này); --run-role bắt buộc (primary_dev | independent_replication + khai báo --prior-exposure-note/-file)
python -B ml/regression/weighted_v1/scripts/run_weighted_v1.py --config <config> --run-id <id> --code-manifest <CODE_MANIFEST.json> --run-role primary_dev
```

## 4. Không được đổi sau khi xem số

Lưới α, quy tắc chọn, guard, CI, lớp kết quả, mô hình nền, seed, thứ tự fit, ngân sách fit. Lỗi kỹ thuật (kể cả `FAILED_REPRODUCIBILITY`) ⇒ sửa nguyên nhân bằng **phiên bản protocol/mã mới khóa trước khi xem kết quả hiệu ứng**, không chọn lần chạy thuận lợi.

## 5. Điều được nói theo lớp

Xem `WL_PROTOCOL_v4.md` §7. C0 là kết quả hợp lệ; lỗi kỹ thuật không phải C0; không viết "không overfit/không leakage"; "không đo được khác biệt" ≠ "tương đương".
