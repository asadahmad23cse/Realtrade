"""
Lookahead-bias audit helpers.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import pandas as pd


FEATURE_MIN_LAGS = {
    "SMA_20": 20,
    "SMA_50": 50,
    "EMA_20": 20,
    "RSI": 14,
    "MACD": 26,
    "BB_Upper": 20,
    "ATR_14": 14,
    "Stoch_K": 14,
    "CCI": 20,
    "ROC_60d": 60,
    "Ichimoku_Kijun": 26,
    "Ichimoku_SpanB": 52,
    "OBV_Slope": 5,
    "CMF": 20,
    "Volume_Osc": 20,
    "ATR_Percentile": 90,
    "Rolling_Beta": 60,
}


@dataclass
class LookaheadAuditResult:
    passed: bool
    issues: list[str]


class LookaheadBiasAuditor:
    def audit(
        self,
        raw_df: pd.DataFrame,
        feature_df: pd.DataFrame,
        compute_features: Callable[[pd.DataFrame], pd.DataFrame] | None = None,
    ) -> LookaheadAuditResult:
        """
        Pass compute_features to also run the real leak test: recompute features
        without the latest bars and require every past value to be unchanged.
        """
        issues: list[str] = []
        if raw_df.empty or feature_df.empty:
            return LookaheadAuditResult(passed=False, issues=["empty_input"])

        for feature, min_lag in FEATURE_MIN_LAGS.items():
            if feature not in feature_df.columns:
                continue
            first_valid = feature_df[feature].first_valid_index()
            if first_valid is None:
                issues.append(f"{feature}: never becomes valid")
                continue
            raw_position = raw_df.index.get_indexer([first_valid])[0]
            if raw_position < max(min_lag - 1, 0):
                issues.append(
                    f"{feature}: first valid row {raw_position} violates minimum lag {min_lag}"
                )

        if "Ichimoku_Chikou" in feature_df.columns:
            # Chikou should lag current close, not lead it.
            overlap = feature_df[["Ichimoku_Chikou", "Close"]].dropna().tail(5)
            if not overlap.empty and (overlap["Ichimoku_Chikou"] == overlap["Close"]).all():
                issues.append("Ichimoku_Chikou appears contemporaneous; verify lagging logic")

        if compute_features is not None:
            issues.extend(self._future_dependence(raw_df, feature_df, compute_features))

        return LookaheadAuditResult(passed=not issues, issues=issues)

    @staticmethod
    def _future_dependence(
        raw_df: pd.DataFrame,
        feature_df: pd.DataFrame,
        compute_features: Callable[[pd.DataFrame], pd.DataFrame],
        holdout_bars: int = 20,
        compare_bars: int = 60,
    ) -> list[str]:
        past = compute_features(raw_df.iloc[:-holdout_bars])
        shared = past.index.intersection(feature_df.index)[-compare_bars:]
        if shared.empty:
            return ["future_dependence: not enough history to test"]
        issues = []
        for col in past.select_dtypes("number").columns.intersection(feature_df.columns):
            before = past.loc[shared, col].to_numpy(dtype=float)
            after = feature_df.loc[shared, col].to_numpy(dtype=float)
            if not np.allclose(before, after, rtol=1e-6, atol=1e-9, equal_nan=True):
                issues.append(f"{col}: past values change when future bars are added")
        return issues
