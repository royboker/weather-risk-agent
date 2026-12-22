"""Differences and ratios, computed in code because Gemini can't calculate. Pure."""

from itertools import combinations


def pairs(items: list[tuple[str, float | None]], kind: str = "ratio") -> list[dict]:
    """For every pair of (name, value): which is higher, the difference (higher minus lower)
    and the ratio (higher / lower). kind='points' gives only the difference, for percentages
    such as a chance. Missing values give no comparison."""
    out = []
    for (a, va), (b, vb) in combinations(items, 2):
        if va is None or vb is None:
            out.append({"a": a, "b": b, "higher": None, "lower": None, "difference": None,
                        "ratio": None, "note": "one side is not available"})
            continue
        if va == vb:
            out.append({"a": a, "b": b, "higher": None, "lower": None, "difference": 0.0,
                        "ratio": 1.0 if va else None, "note": "equal"})
            continue
        (hi, vh), (lo, vl) = ((a, va), (b, vb)) if va > vb else ((b, vb), (a, va))
        ratio = None if kind == "points" or vl == 0 else vh / vl
        note = "lower is 0, so there is no ratio" if vl == 0 and kind != "points" else None
        out.append({"a": a, "b": b, "higher": hi, "lower": lo, "difference": vh - vl,
                    "ratio": ratio, "note": note})
    return out
