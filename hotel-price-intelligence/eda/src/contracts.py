# Boolean coercion and column contract checks for EDA warehouse tables
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

import numpy as np
import pandas as pd

BooleanColumn = tuple[str, bool]

BOOLEAN_SCHEMA: Mapping[str, tuple[BooleanColumn, ...]] = {
    "price_observations": (
        ("is_sold_out", False),
        ("is_anomaly", False),
        ("is_reference_room", False),
        ("breakfast_included", True),
        ("free_cancellation", True),
        ("price_includes_tax", True),
    ),
    "etl_run_map": (
        ("include_reference", False), ("include_eda_raw", False),
        ("include_eda_main", False), ("include_training", False),
    ),
    "etl_item_map": (
        ("include_reference", False), ("include_eda_raw", False),
        ("include_eda_main", False), ("include_training", False),
    ),
    "crawl_runs": (("save_artifacts", False),),
    "vn_holidays": (("is_tet", False),),
}

FORBIDDEN_REFERENCE_COLUMNS = (
    "is_reference_room", "reference_definition_id", "reference_match_status", "reference_match_score",
)

_VALID_TRUE = {1, True, np.True_, "1", "true", "True"}
_VALID_FALSE = {0, False, np.False_, "0", "false", "False"}


@dataclass(frozen=True)
class BooleanContractError(ValueError):
    table: str
    column: str
    bad_values: tuple
    row_count: int

    def __str__(self) -> str:  # noqa: D105
        return (
            f"cot BOOLEAN {self.table}.{self.column} co {self.row_count} dong gia tri ngoai hop dong "
            f"{{0,1,True,False}}: {self.bad_values[:10]}{' ...' if len(self.bad_values) > 10 else ''}. "
            f"Day la du lieu that hoac loi query, KHONG duoc am tham ep kieu."
        )


def coerce_boolean_series(series: "pd.Series", *, nullable: bool, table: str = "?", column: str = "?") -> "pd.Series":
    is_na = series.map(pd.isna)
    if is_na.any() and not nullable:
        bad_rows = series[is_na]
        raise BooleanContractError(table, column, tuple(bad_rows.index.tolist()), int(is_na.sum()))

    non_null = series[~is_na]
    is_true = non_null.isin(_VALID_TRUE)
    is_false = non_null.isin(_VALID_FALSE)
    invalid = non_null[~(is_true | is_false)]
    if len(invalid):
        raise BooleanContractError(table, column, tuple(invalid.unique().tolist()), len(invalid))

    result = pd.Series(pd.NA, index=series.index, dtype="boolean")
    result.loc[is_true.index[is_true]] = True
    result.loc[is_false.index[is_false]] = False
    return result


def coerce_boolean_columns(df: "pd.DataFrame", table: str) -> "pd.DataFrame":
    if table not in BOOLEAN_SCHEMA:
        raise KeyError(f"bang {table!r} chua dang ky trong BOOLEAN_SCHEMA - them vao trUOc khi dung.")
    out = df.copy()
    for column, nullable in BOOLEAN_SCHEMA[table]:
        if column in out.columns:
            out[column] = coerce_boolean_series(out[column], nullable=nullable, table=table, column=column)
    return out


def assert_no_forbidden_reference_columns(df: "pd.DataFrame", *, context: str) -> None:
    present = [c for c in FORBIDDEN_REFERENCE_COLUMNS if c in df.columns]
    if present:
        raise ValueError(
            f"{context}: DataFrame chua cot reference-operational BI CAM {present} - day la cot da bi "
            f"reset luc import warehouse, khong phai source of truth (muc 5 quy tac 12)."
        )


def assert_columns_present(df: "pd.DataFrame", required: tuple[str, ...], *, context: str) -> None:
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(f"{context}: thieu cot bat buoc {missing}. Cot hien co: {list(df.columns)}")


def assert_no_null(df: "pd.DataFrame", columns: tuple[str, ...], *, context: str) -> None:
    for column in columns:
        n = int(df[column].isna().sum())
        if n:
            raise ValueError(f"{context}: cot {column!r} co {n} gia tri NULL nhung duoc khai la NOT NULL.")
