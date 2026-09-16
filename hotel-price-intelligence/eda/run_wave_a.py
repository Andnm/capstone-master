# Runner that executes the Wave A warehouse EDA notebook with explicit input paths
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

EDA_DIR = Path(__file__).resolve().parent
SRC_DIR = EDA_DIR / "src"
NOTEBOOKS_DIR = EDA_DIR / "notebooks"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import nbformat  # noqa: E402
from nbclient import NotebookClient  # noqa: E402

import artifacts  # noqa: E402
import db  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Chay Notebook Wave A, quan ly artifact lifecycle day du.")
    parser.add_argument("--notebook", default="01_warehouse_full_history_eda.ipynb")
    parser.add_argument("--kernel", default="eda_venv",
                        help="ten kernelspec da dang ky (xem README.md: `ipykernel install --name eda_venv`)")
    parser.add_argument("--timeout", type=int, default=1800, help="giay toi da cho notebook chay")
    args = parser.parse_args()

    source_notebook = NOTEBOOKS_DIR / args.notebook
    if not source_notebook.exists():
        print(f"FAIL: khong tim thay {source_notebook}", file=sys.stderr)
        return 1

    pointer = db.load_pointer()
    analysis_id = artifacts.analysis_id(pointer["batch_id"])
    analysis_dir = artifacts.new_analysis_dir(analysis_id)
    print(f"analysis_dir: {analysis_dir}")

    try:
        os.environ["EDA_SRC_DIR"] = str(SRC_DIR)
        os.environ["EDA_ANALYSIS_DIR"] = str(analysis_dir)

        notebook = nbformat.read(source_notebook, as_version=4)
        client = NotebookClient(
            notebook, timeout=args.timeout, kernel_name=args.kernel,
            resources={"metadata": {"path": str(NOTEBOOKS_DIR)}},
        )
        client.execute()

        executed_path = analysis_dir / "executed_notebooks" / args.notebook
        nbformat.write(notebook, executed_path)

        manifest_path = artifacts.write_artifact_manifest(analysis_dir)
        print(f"artifact_manifest.json: {manifest_path}")
    except Exception as exc:
        artifacts.mark_failed(analysis_dir, error=f"{type(exc).__name__}: {exc}")
        print(f"FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        print(f"Da danh dau {analysis_dir / 'FAILED.json'} - artifact khong trong nhu PASS.", file=sys.stderr)
        raise

    print(f"Wave A hoan tat: {analysis_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
