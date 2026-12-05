"""Doc du lieu cho Phase D. TRAIN/validation co nhan di qua `LazyHorizonData` cua luot da chay; hai phep doc them chi lay cot khong-nhan. Khong doc split test."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import pandas as pd
import pyarrow.parquet as pq

from reg_v4.data import LazyHorizonData
from reg_v4.locks import is_outcome_column
from training.v3_contract import stable_sort

PEER_POOL_COLUMNS = ["split", "hotel_id", "checkin_date", "vn_observation_date", "city", "current_price"]


class DiagData:
    def __init__(self, samples_path: Path | str, horizon: int, cfg: Mapping[str, Any]):
        self.path = Path(samples_path)
        self.h = int(horizon)
        self.lazy = LazyHorizonData(self.path, self.h, cfg)
        self.non_outcome = [c for c in pq.ParquetFile(self.path).schema_arrow.names if not is_outcome_column(c)]
        self.extra_reads: list[dict[str, Any]] = []
        self._train: pd.DataFrame | None = None

    def train(self) -> pd.DataFrame:
        if self._train is None:
            self._train = stable_sort(self.lazy.train())
        return self._train

    def validation(self) -> pd.DataFrame:
        return stable_sort(self.lazy.validation())

    def _read(self, purpose: str, columns: list[str], splits: list[str]) -> pd.DataFrame:
        if any(is_outcome_column(c) for c in columns) or "test" in splits:
            raise RuntimeError(f"phep doc {purpose!r} khong duoc lay cot nhan hay split test")
        self.extra_reads.append({"purpose": purpose, "columns": tuple(columns), "splits": tuple(splits)})
        frame = pd.read_parquet(self.path, columns=columns, filters=[("split", "in", splits)])
        if not frame["split"].isin(splits).all():
            raise RuntimeError(f"phep doc {purpose!r}: filter split khong ap dung")
        return frame

    def validation_all_rows(self) -> tuple[pd.DataFrame, int]:
        """Moi hang split=validation (moi khach san, khong loc theo nhan), chi cot khong-nhan. Tra (frame, so hang bi bo vi current_price khong duong)."""
        frame = self._read("validation_all_rows", list(self.non_outcome), ["validation"])
        keep = frame["current_price"] > 0
        out = stable_sort(frame[keep])
        out["hotel_seen_in_train"] = out["hotel_id"].isin(set(self.train()["hotel_id"]))
        return out, int((~keep).sum())

    def peer_pool(self) -> pd.DataFrame:
        """Cot quan sat cua hang train va validation (khong nhan) cho proxy nhom so sanh."""
        frame = self._read("peer_pool", list(PEER_POOL_COLUMNS), ["train", "validation"])
        return frame[frame["current_price"] > 0].reset_index(drop=True)

    def reads(self) -> list[dict[str, Any]]:
        lazy = [{"purpose": r["purpose"], "splits": (r["split"],), "labels": any(c.startswith("y_") for c in r["columns"])} for r in self.lazy.reads]
        extra = [{"purpose": r["purpose"], "splits": r["splits"], "labels": False} for r in self.extra_reads]
        return lazy + extra
