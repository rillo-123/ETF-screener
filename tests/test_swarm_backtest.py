from datetime import date
import json

import numpy as np
import pandas as pd
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ETF_screener.dashboard import swarm_routes
from ETF_screener.database import MarketDatabase
from ETF_screener.swarm import HOSE_SETTINGS, FOUNDER, SwarmRules, evolve, load_mutation_settings, MUTATION_SETTINGS
from ETF_screener import swarm_backtest


def test_reproduction_spends_parent_energy_and_admits_mutated_child():
    rules = SwarmRules(**json.loads(HOSE_SETTINGS.read_text()))
    _, traits = load_mutation_settings(MUTATION_SETTINGS)
    days = pd.date_range("2025-01-02", periods=2, freq="B")
    quotes = np.array([[10, 10], [21, 10]], dtype=float)

    def eligible(genome):
        return {days[0]: {0}} if genome == FOUNDER else {days[1]: {1}}

    daily, lineage = evolve(days, quotes, eligible, 1, 42, rules, 1, 1, traits)
    assert daily.founders.tolist() == [1, 0]
    assert daily.births.tolist() == [0, 1]
    assert daily.population.tolist() == [1, 2]
    assert lineage.ticker_index.tolist() == [0, 1]
    assert lineage.genome.nunique() == 2
    assert lineage.final_energy.tolist() == [110 - rules.attached_rent_per_session, 100]


def test_swarm_api_replays_local_sqlite_even_without_any_matches(tmp_path, monkeypatch):
    database = tmp_path / "market-data.sqlite"
    days = pd.date_range("2025-01-01", periods=275, freq="B")
    prices = pd.DataFrame({
        "Date": days, "Open": 100., "High": 101., "Low": 99., "Close": 100., "Volume": 1,
    })
    with MarketDatabase(database) as db:
        db.insert_dataframe(prices, "AAPL")
    catalogue = tmp_path / "nasdaq-stocks-only.json"
    catalogue.write_text('{"tickers":["AAPL"]}')
    monkeypatch.setattr(swarm_backtest, "NASDAQ_STOCK_LIST", catalogue)
    monkeypatch.setattr(swarm_routes, "get_paths", lambda: {"data": {"etf_db": database}})
    app = FastAPI()
    app.include_router(swarm_routes.router)
    client = TestClient(app)
    assert client.post("/api/backtest/swarm", params={"start": "2025-12-01", "end": "2025-01-01"}).status_code == 422

    start = date.fromisoformat("2025-02-01")
    response = client.post("/api/backtest/swarm", params={"start": start, "rent": 0.05})
    assert response.status_code == 200
    result = response.json()
    assert result["founders"] == 200
    assert result["rent"] == 0.05
    assert result["days"][0] == "2025-02-03"
    assert result["coverage"][0]["with_all"] == 1
    assert set(result["outcomes"]) == {"fixed", "mutation"}
    for mode in result["outcomes"].values():
        assert mode["residents"] == 0
        assert mode["genomes"] == []
        assert mode["population"] == [0] * len(result["days"])
