# Strict boolean coercion for EDA warehouse columns
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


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
