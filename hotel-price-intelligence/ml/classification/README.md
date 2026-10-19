# Classification


Dùng lại `../shared/dataset_builder` và dataset bất biến, không nhân đôi pipeline feature/label. Artifact sinh ra (gitignore, không phải backup):

| Thư mục | Nội dung |
| --- | --- |
| `v1/` | mã, cấu hình, test (package `cls_training`) |
| `colab/v1/20261019_d1/` | gói giao hàng đã `PASS COLAB PACKAGE` — **không sửa/xóa/rebuild tại chỗ**; sửa gì ⇒ delivery mới |
| `models/v1/` | kết quả Colab đã mang về: `ds_20261010_nf{1,3}/run_20261019T153707Z/` (nguyên thư mục run) + `logs/` |
| `results/v1/` | `baseline_snapshot/` (snapshot regression đã ghim), `preflight/preflight_report.json`, `DEV_RESULTS_SUMMARY.md` (tóm tắt + checksum bằng chứng) |

Đọc kết quả: `results/v1/DEV_RESULTS_SUMMARY.md`. Lần Colab sau dùng Drive `MyDrive/CAPSTONE/Classification/...`.
