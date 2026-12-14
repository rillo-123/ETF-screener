import pandas as pd

from ETF_screener.kronos_valuation import assess_valuation, enrich_score


def test_valuation_screen_handles_leverage_and_cash_flow():
    basic = {
        "marketCap": 100,
        "enterpriseValue": 110,
        "ebitda": 10,
        "totalDebt": 10,
        "freeCashflow": 12,
        "forwardPE": 14,
    }
    assert assess_valuation(basic) == "Potentially undervalued"
    assert assess_valuation({**basic, "marketCap": 220, "freeCashflow": 8}) == "Fairly valued"
    assert assess_valuation({**basic, "enterpriseValue": 250, "marketCap": 400}) == "Potentially overvalued"
    assert assess_valuation({**basic, "totalDebt": 90}) == "Uncertain"
    assert assess_valuation({"industry": "Biotechnology", "totalRevenue": 0}) == "Uncertain"


def test_only_top_raw_scores_get_assessments_after_signal_date():
    frame = pd.DataFrame({
        "rank": range(1, 13),
        "ticker": [f"T{i}" for i in range(12)],
        "signal_date": ["2026-12-04"] * 12,
        "raw_score": list(range(12)),
    })
    calls = []

    def provider(ticker):
        calls.append(ticker)
        if ticker == "T11":
            raise RuntimeError("provider unavailable")
        return {"industry": "Asset Management", "forwardPE": 15}

    result, snapshot = enrich_score(frame, info_provider=provider)
    assert list(result.columns)[3] == "valuation_assessment"
    assert len(calls) == 10
    assert result.loc[11, "valuation_assessment"] == "Unavailable"
    assert result.loc[10, "valuation_assessment"] == "Fairly valued"
    assert result.loc[1, "valuation_assessment"] == ""
    assert len(snapshot["tickers"]) == 10
