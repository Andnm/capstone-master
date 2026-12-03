# Chạy trên Google Colab

## Quy trình FinalBuild

Mỗi lần sửa mã hoặc cấu hình huấn luyện, cập nhật nguồn trong `hotel-price-intelligence/ml/` trước. Kiểm bản sửa rồi đóng gói lại vào `outputs/FinalBuild/`. Khi ZIP đổi, cập nhật checksum trong notebook đi kèm và phát hành cả cặp để chạy từ `MyDrive/CAPSTONE/FinalBuild/`.

Từ thư mục CAPSTONE, tạo bản để kiểm trước khi phát hành bằng `python hotel-price-intelligence/ml/finalbuild/build.py --out <thư-mục-mới>`. Mã cài thư viện, launcher và khôi phục Regression nằm cùng thư mục với builder. Các notebook FinalBuild cài phiên bản đã ghim vào một môi trường Python riêng trong runtime Colab.

## Quy ước notebook tự chứa ngày 30/11/2026

1. **Bản Colab = một notebook tự đủ.** Mã chạy nằm ngay trong notebook (các cell `%%writefile` + cell chạy), sinh tự động từ chính mã đã test
   trong repo bằng `build_colab_notebook.py` của từng họ (để mã Colab trùng mã local; hash + `CODE_MANIFEST` ghi trong cùng notebook).
   **Không zip mã, không upload mã lên Drive, không để Colab đọc mã từ Drive.**
2. **Drive chỉ dùng cho dữ liệu:** đọc dataset Parquet đầu vào (upload một lần), ghi kết quả ra. Không có "gói code" nào trên Drive.
3. Local (EDA, test, build dataset, serving) dùng mã trong repo như bình thường; quy ước này chỉ áp cho notebook Colab.
4. Mỗi họ mô hình có phiên bản thư viện **ghim riêng**, cài đúng trên runtime mới và **fail-closed** nếu lệch (bảng dưới).

## Phiên bản ghim (nguồn là config trong repo)

| Họ | Ghim | Nguồn |
|---|---|---|
| Hồi quy `train-v3` + `weighted_v1` | `scikit-learn==1.6.1`, `xgboost==3.4.1`, `numpy==2.1.3`, `pandas==2.2.3` (+ `pyarrow>=14`, `pyyaml>=6`, `joblib>=1.3`) | `regression/configs/train_v3.yaml` → `environment.expected_versions` |
| Classification | `scikit-learn==1.7.2`, `xgboost==3.4.1`, `numpy==2.1.3`, `pandas==2.3.3` | `classification/v1/configs/train.yaml` → `environment.expected_versions` |
| Deep learning | `torch==2.7.1+cu118` (index cu118), `numpy==2.1.3`, `pandas==2.3.3`, `pyarrow==21.0.0` | `deep_learning/v1/configs/train.yaml` → `reference_runtime` |

Đã kiểm 30/11/2026: mọi ghim trên đều có wheel Linux x86_64 cho Python 3.12 và 3.13 (PyPI; `xgboost` là wheel `py3-none-manylinux_2_28_x86_64`;
`torch 2.7.1+cu118` có bản cp313 ở `https://download.pytorch.org/whl/cu118`).
**Python không ghim được trên Colab** (chỉ ghi nhận bản vá thực tế). `deep_learning` hiện so cả bản vá Python (`python: 3.13.9`) ⇒ phải đổi sang
"chỉ ghi nhận" trước khi chạy official, nếu không mọi lượt Colab đều bị gắn `exploratory_env_drift` (việc C0.1, cần GPT review).

## Ba cell đầu của mọi notebook

**Cell 1 — cài đúng ghim (một lần trên runtime mới).** Thay `PINS` theo bảng; deep learning thêm `EXTRA = ["--extra-index-url", "https://download.pytorch.org/whl/cu118"]`.
```python
import os, sys, subprocess, importlib.metadata as md
PINS = {"scikit-learn": "1.6.1", "xgboost": "3.4.1", "numpy": "2.1.3", "pandas": "2.2.3"}
EXTRA = []
def have(n):
    try: return md.version(n)
    except md.PackageNotFoundError: return None
need = [f"{n}=={v}" for n, v in PINS.items() if have(n) != v]
if need:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", *need, *EXTRA])
    print("Đã cài:", need, "- session tự khởi động lại, chạy tiếp từ Cell 2 (báo 'session crashed' là bình thường).")
    os.kill(os.getpid(), 9)
print("Phiên bản đã đúng ghim.")
```

**Cell 2 — kiểm fail-closed.**
```python
import importlib.metadata as md, platform
bad = {n: (v, md.version(n)) for n, v in PINS.items() if md.version(n) != v}
assert not bad, f"Lệch phiên bản ghim: {bad}"
print("python", platform.python_version(), "(chỉ ghi nhận)")
```

**Cell 3 — Drive (chỉ dữ liệu).**
```python
from google.colab import drive
drive.mount("/content/drive")
DATASET = "/content/drive/MyDrive/CAPSTONE/Datasets/<dataset_version>"       # Parquet + manifest, upload một lần
OUT     = "/content/drive/MyDrive/CAPSTONE/<Regression|Classification|DeepLearning>/<run_id>"
```

Sau đó là các cell `%%writefile` (mã) và cell chạy do `build_colab_notebook.py` sinh. Cấu trúc thư mục Drive ở trên là đề xuất; đổi nếu bạn đã có cấu trúc khác.
