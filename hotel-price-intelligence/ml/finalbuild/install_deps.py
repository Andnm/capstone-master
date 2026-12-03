"""Install the frozen model dependencies into the notebook's own virtual environment."""

import argparse
import json
import os
import subprocess
import sys
import venv
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--venv-dir", required=True, type=Path)
    args = parser.parse_args()

    bundle = Path(__file__).resolve().parent
    lineage = json.loads((bundle / "pkg" / "lineage.json").read_text(encoding="utf-8"))
    pins = lineage["env_policy"]["pinned"]
    env_dir = args.venv_dir.resolve()
    python = env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        venv.EnvBuilder(with_pip=False).create(env_dir)

    pip = [sys.executable, "-I", "-m", "pip", "--python", str(python), "--disable-pip-version-check"]
    torch_pin = pins.get("torch")
    if torch_pin:
        index = "https://download.pytorch.org/whl/" + torch_pin.split("+", 1)[1]
        print(f"Đang kiểm tra torch {torch_pin} trong môi trường riêng…", flush=True)
        subprocess.run([*pip, "install", "-q", f"torch=={torch_pin}", "--index-url", index], check=True)

    print("Đang cài thư viện đã ghim trong môi trường riêng…", flush=True)
    subprocess.run([*pip, "install", "-q", "-r", str(bundle / "requirements.txt")], check=True)
    subprocess.run([*pip, "check"], check=True)
    print(f"Môi trường sẵn sàng: {python}", flush=True)


if __name__ == "__main__":
    main()
