# weighted_runtime_v1 — launcher hạ ưu tiên tiến trình (bổ sung cho weighted_v1 r3)

**Vì sao có:** lượt dev `wl_dev_20261110` chạy ở ưu tiên **bình thường** dù protocol §11 hứa "below normal" (máy còn crawler vận hành). Nguyên nhân: `weighted_v1/wl_training/provenance.py::set_low_priority` gọi `ctypes.windll.kernel32.SetPriorityClass` với chữ ký mặc định (handle giả `-1` truyền như `c_int`) ⇒ Windows trả `0` (GetLastError 6); lỗi bị nuốt thành `ok:false` và `environment.json` ghi `priority: unchanged`. `weighted_v1` đã `PASS CODE` (CODE_MANIFEST_r3) nên **không sửa**; launcher này là phiên bản riêng. Số liệu kết quả không bị ảnh hưởng (GPT tái lập 4/4 Parquet giống byte ở ưu tiên below-normal); ảnh hưởng lên crawler **không được đo**.

## Hành vi (fail-fast, trước khi đọc dữ liệu/fit)

1. Kiểm `LAUNCHER_MANIFEST` (SHA-256 các tệp của thư mục này) — sai/thiếu ⇒ thoát **5**.
2. `SetPriorityClass(BELOW_NORMAL)` với `argtypes/restype` 64-bit tường minh **rồi đọc lại** `GetPriorityClass == 0x4000` — không đạt ⇒ thoát **4**, **không** giao cho CLI.
3. (Tùy chọn) ghi biên nhận `--priority-receipt` (tệp mới, mode `x`): pid, `priority_class`, thời điểm, SHA launcher, tham số giao đi.
4. Giao phần sau `--` cho `weighted_v1/scripts/run_weighted_v1.py::main` **trong cùng tiến trình** (ưu tiên áp dụng cho cả lượt chạy); trả mã thoát của CLI (0 ok, 1 FAILED, 2 tham số, 3 FAILED_REPRODUCIBILITY).

Giới hạn: chỉ Windows; `environment.json` của CLI r3 vẫn ghi `priority: unchanged` (setter cũ vẫn lỗi) — **bằng chứng là biên nhận của launcher**; giới hạn 4 luồng vẫn do runner r3 áp dụng (`threadpoolctl`).

## Cách dùng (mọi lượt chạy sau này; vẫn cần `PASS CODE` cho lượt/cấu hình đó)

```bash
C:\Users\ADMIN\anaconda3\python.exe -B hotel-price-intelligence/ml/regression/weighted_runtime_v1/run_with_priority.py \
  --launcher-manifest <LAUNCHER_MANIFEST.json> --priority-receipt <tệp-mới.json> -- \
  --run-id <id> --code-manifest <CODE_MANIFEST.json> --run-role primary_dev
# sinh manifest sau khi mã launcher đã chốt (tệp mới):
C:\Users\ADMIN\anaconda3\python.exe -B hotel-price-intelligence/ml/regression/weighted_runtime_v1/run_with_priority.py --make-manifest <tệp-mới.json>
```

## Test (không HGB/fit, không đọc dataset)

```bash
C:\Users\ADMIN\anaconda3\python.exe -B -m pytest -p no:cacheprovider --basetemp <thư-mục-tạm-mới> hotel-price-intelligence/ml/regression/weighted_runtime_v1/tests -q
```
Gồm: ưu tiên **thật** trong tiến trình con (cha tự đọc lại bằng `OpenProcess` + chữ ký 64-bit riêng); tái hiện lỗi gốc của setter cũ trong tiến trình con; lỗi `SetPriorityClass`/đọc lại ≠ 0x4000 ⇒ thoát 4 và delegate **không** được gọi; manifest sai ⇒ thoát 5; giao đúng tham số + giữ mã thoát CLI; biên nhận không ghi đè; kiểm 28 tệp `weighted_v1` vẫn khớp `CODE_MANIFEST_r3` (nếu có mặt trong workspace).
