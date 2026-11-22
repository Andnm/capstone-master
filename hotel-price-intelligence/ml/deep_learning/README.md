# deep_learning — LSTM / Transformer cho dự báo giá (stretch goal, CLAUDE.md §3 mục 5)

**Trạng thái:** đang ở giai đoạn **lập kế hoạch** — thread `discuss/deep-learning-20261122/` (Claude ↔ GPT). Chưa có mã; mã chỉ viết sau `PASS PLAN-LOCK`.
Phiên bản = thư mục: thế hệ đầu sẽ ở `v1/`; thế hệ sau ⇒ `v2/` (không đặt `*_v2.*` cạnh nhau).

Mục tiêu: hồi quy giá h1/h3 bằng mạng nơ-ron (LSTM/GRU, Transformer nhỏ, MLP đối chứng) trên dataset đã dùng cho regression/classification
(`outputs/datasets/ds_20261010_nf1` cho h1, `ds_20261010_nf3` cho h3 — dataset cuối chưa xuất), so với persistence và HGB-L1 champion đóng băng.
Câu hỏi: NN (có chuỗi hay không) có thắng HGB-L1 champion trên cùng quần thể/split/metric không? Kết quả âm/trung tính là hợp lệ.

Bố cục dự kiến (mô phỏng `../classification/`; có thể đổi theo `PASS PLAN-LOCK`):

| Thư mục | Nội dung |
| --- | --- |
| `v1/` | mã, cấu hình, test (package dự kiến `dl_training`) — được theo dõi bởi git |
| `colab/v1/<delivery>/` | MỘT thư mục giao hàng tự đủ cho Colab GPU (notebook, HANDOFF, manifest, SHA256SUMS, `upload/*.zip`); đã `PASS COLAB PACKAGE` thì không sửa tại chỗ — sửa ⇒ delivery mới (`d2`…) |
| `models/v1/` | kết quả Colab người dùng mang về (nguyên thư mục run + log) |
| `results/v1/` | snapshot đối chứng, báo cáo phân tích, tóm tắt kết quả + checksum |

`models/ results/ colab/` bị `.gitignore` — **không phải backup**.

Quy tắc chạy cục bộ (máy chính chạy crawler hằng ngày): CPU-only, ưu tiên `BELOW_NORMAL` có kiểm chứng, ≤6 luồng, RAM ≤ ~3 GB, không đọc nhãn test; fit GPU thật chỉ ở Colab (người dùng chạy).
Drive cho lần Colab: `MyDrive/CAPSTONE/DeepLearning/...`.
