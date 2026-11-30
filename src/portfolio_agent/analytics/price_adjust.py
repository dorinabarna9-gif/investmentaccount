"""Repair provider price histories that aren't adjusted for splits.

Yahoo sometimes leaves part of a history unadjusted (seen on a Xetra ETF: a 60× price jump
left in place for a 1:60 split that Revolut booked a week later). Left as is, that shows as a −98%
crash in returns and risk. We use the split ratios from *your statement* to find a matching
one-day jump near the split date and rescale everything before it. Any other one-day move bigger
than ±60% is reported, never silently "fixed".
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd


@dataclass(frozen=True)
class SplitEvent:
    on: date
    ratio: float  # new shares per old share (60 for a 1:60 split, 0.2 for a 1-for-5 reverse)


def repair_unadjusted_splits(bars: pd.DataFrame, splits: list[SplitEvent], window_days: int = 15,
                             tolerance: float = 0.15, suspicious_move: float = 0.6) -> tuple[pd.DataFrame, list[str]]:
    notes: list[str] = []
    out = bars.copy()
    for s in splits:
        if abs(s.ratio - 1) < 1e-9:
            continue
        close = out["close"]
        jump = close / close.shift(1)  # ≈ 1/ratio on the unadjusted split day
        lo, hi = pd.Timestamp(s.on - timedelta(days=window_days)), pd.Timestamp(s.on + timedelta(days=window_days))
        cands = jump[(jump.index >= lo) & (jump.index <= hi)]
        cands = cands[((cands * s.ratio) - 1).abs() <= tolerance]
        if cands.empty:
            continue  # history already adjusted (the normal case)
        day = min(cands.index, key=lambda d: abs((d - pd.Timestamp(s.on)).days))
        before = out.index < day
        for col in ("open", "high", "low", "close"):
            if col in out:
                out.loc[before, col] = out.loc[before, col] / s.ratio
        if "volume" in out:
            out.loc[before, "volume"] = out.loc[before, "volume"] * s.ratio
        notes.append(f"provider history was not split-adjusted; rescaled bars before {day:%Y-%m-%d} "
                     f"by the 1:{s.ratio:g} split from your statement ({s.on:%Y-%m-%d})")

    rets = out["close"].pct_change().dropna()
    for d, r in rets[rets.abs() > suspicious_move].items():
        notes.append(f"unexplained {r:+.0%} one-day move on {d:%Y-%m-%d}: possible unadjusted corporate "
                     "action, so returns and risk for this holding may be distorted")
    return out, notes
