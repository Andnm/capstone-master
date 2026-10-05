from __future__ import annotations

import shutil
from pathlib import Path

from . import env
from .db import execute
from .manifest import STEPS, reset_manifest_outputs


def dataset_output_dir(dataset_version: str, *, root: Path | None = None) -> Path:
    return (root or env.DATASET_OUTPUT_ROOT) / dataset_version


def _safe_remove_tree(path: Path, *, root: Path) -> None:
    resolved, resolved_root = path.resolve(), root.resolve()
    if resolved_root not in resolved.parents:
        raise ValueError(f"tu choi xoa {resolved}: nam ngoai {resolved_root}")
    if resolved.exists():
        shutil.rmtree(resolved)


def detach_sample_labels(conn, dataset_version: str) -> int:
    return execute(conn,
                   """UPDATE ml_samples
                      SET has_label_h1=FALSE,  label_source_record_id_h1=NULL,
                          has_label_h3=FALSE,  label_source_record_id_h3=NULL,
                          has_label_h7=FALSE,  label_source_record_id_h7=NULL,
                          has_label_h14=FALSE, label_source_record_id_h14=NULL
                      WHERE dataset_version=%s""", (dataset_version,))


def _cleanup_one(conn, dataset_version: str, step: str, *, output_root: Path | None) -> None:
    root = output_root or env.DATASET_OUTPUT_ROOT
    if step in ("validation", "features_labels"):
        _safe_remove_tree(dataset_output_dir(dataset_version, root=root), root=root)
    elif step == "split":
        execute(conn, "UPDATE ml_samples SET split=NULL WHERE dataset_version=%s", (dataset_version,))
    elif step == "samples_labels":
        detach_sample_labels(conn, dataset_version)
        execute(conn, "DELETE FROM ml_samples WHERE dataset_version=%s", (dataset_version,))
    elif step == "item_matches":
        execute(conn, "DELETE FROM ml_item_reference_matches WHERE dataset_version=%s", (dataset_version,))
    elif step == "causal_references":
        execute(conn, "DELETE FROM ml_reference_assignments WHERE dataset_version=%s", (dataset_version,))
    else:
        raise ValueError(f"step khong hop le: {step!r}")


def cleanup_from(conn, dataset_version: str, step: str, *, output_root: Path | None = None) -> None:
    order = [name for name in reversed(STEPS) if STEPS.index(name) >= STEPS.index(step)]
    try:
        for name in order:
            _cleanup_one(conn, dataset_version, name, output_root=output_root)
        reset_manifest_outputs(conn, dataset_version, step)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
