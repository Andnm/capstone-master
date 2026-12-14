# Unit tests for the paired model-versus-persistence breakdown summaries
import pandas as pd
import pytest

from paired_breakdown import paired_breakdown


def _rows():
    return pd.DataFrame(
        {
            "id": [1, 2, 3, 4],
            "hotel_id": ["a", "a", "b", "c"],
            "vn_observation_date": ["2026-11-10", "2026-11-11", "2026-11-11", "2026-11-12"],
            "city": ["Hanoi", "Hanoi", None, "Da Lat"],
            "lead_time_bucket": ["3-7", "3-7", "3-7", "14-30"],
            "inference_mode": ["cold_start", "cold_start", "history_enriched", "history_enriched"],
            "current_price": [100, 100, 100, 100],
            "pred_price": [100, 101, 110, 95],
            "y_true": [100, 102, 104, 250],
        }
    )


def test_paired_breakdown_keeps_denominators_and_reports_gain_cancellations():
    summary = paired_breakdown(_rows(), row_key=("id",))
    overall = summary["overall"]
    assert overall["n_rows"] == 4 and overall["n_hotels"] == 3 and overall["n_days"] == 3
    assert overall["mae_gap_vnd"] == -1.5
    assert all(sum(g["n_rows"] for g in groups) == 4 for groups in summary["by_field"].values())
    assert any(g["group"] is None for g in summary["by_field"]["city"])
    strata = summary["by_price_stratum"]
    assert strata["exact_unchanged"]["relative_lift_vnd"] is None
    assert strata["stable_within_2pct"]["n_rows"] == 2
    assert strata["changed_nonspike"]["n_rows"] == strata["extreme"]["n_rows"] == 1
    assert summary["concentration"]["net_gain_vnd"] == -6
    assert summary["concentration"]["top_hotel"] == "a"
    assert summary["concentration"]["shares_by_top_n"][1] == {
        "net_gain_share": None,
        "positive_gain_share": 1.0,
    }


def test_paired_breakdown_requires_unique_keys_and_valid_prices():
    data = _rows()
    with pytest.raises(ValueError, match="unique"):
        paired_breakdown(pd.concat([data, data]), row_key=("id",))
    data["pred_price"] = data["pred_price"].astype(float)
    data.loc[0, "pred_price"] = float("inf")
    with pytest.raises(ValueError, match="finite"):
        paired_breakdown(data, row_key=("id",))
