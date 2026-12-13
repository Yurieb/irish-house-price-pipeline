"""Tests for the REST API. The database and the AI agent are swapped for fakes, so these run in CI."""

from datetime import date

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

import api.main as api
from ask import AskResult, Step

LATEST = [
    {"county": "Longford", "median_price": 200_000, "sales_count": 374,
     "period_start": date(2025, 11, 7), "period_end": date(2026, 11, 6)},
    {"county": "Donegal", "median_price": 215_000, "sales_count": 1407,
     "period_start": date(2025, 11, 7), "period_end": date(2026, 11, 6)},
    {"county": "Dublin", "median_price": 520_000, "sales_count": 15000,
     "period_start": date(2025, 11, 7), "period_end": date(2026, 11, 6)},
]
CORK = [
    {"county": "Cork", "year": 2024, "median_price": 350_000, "change_pct": None},
    {"county": "Cork", "year": 2025, "median_price": 370_000, "change_pct": 5.7},
]


@pytest.fixture
def client(monkeypatch):
    queries = []

    def fake_fetch(query, **params):
        queries.append(params)
        if "mart_latest_price" in query:
            return LATEST
        return CORK if params.get("county", "").lower() == "cork" else []

    monkeypatch.setattr(api, "fetch", fake_fetch)
    # fresh limits for every test
    monkeypatch.setattr(api, "client_limits", {})
    monkeypatch.setattr(api, "daily_limit", api.RateLimiter(api.QUESTIONS_PER_DAY, 24 * 3600))
    # /ask is on unless a test switches it off
    monkeypatch.delenv("ENABLE_ASK", raising=False)
    test_client = TestClient(api.app)
    test_client.queries = queries
    return test_client


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


# /health/ready, with a fake database connection

class FakeConnection:
    def __init__(self, error=None):
        self.error = error
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query):
        if self.error:
            raise self.error
        self.queries.append(str(query))


class FakeEngine:
    def __init__(self, connection=None, connect_error=None):
        self.connection = connection
        self.connect_error = connect_error

    def connect(self):
        if self.connect_error:
            raise self.connect_error
        return self.connection


def test_ready_when_the_database_answers(client, monkeypatch):
    connection = FakeConnection()
    monkeypatch.setattr(api, "ready_engine", lambda: FakeEngine(connection))

    response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}
    assert connection.queries == ["select 1"]


@pytest.mark.parametrize("engine", [
    FakeEngine(connect_error=OperationalError("connect", {}, Exception("timeout expired"))),  # can't reach it
    FakeEngine(FakeConnection(error=OperationalError("select 1", {}, Exception("canceling statement")))),  # too slow
])
def test_not_ready_when_the_database_fails(client, monkeypatch, engine):
    monkeypatch.setattr(api, "ready_engine", lambda: engine)

    response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "database": "unreachable"}


def test_not_ready_when_database_settings_are_missing(client, monkeypatch):
    # e.g. a new Azure app with no POSTGRES_* settings yet: a 503, not a crash
    for name in ["ASK_POSTGRES_USER", "ASK_POSTGRES_PASSWORD", "POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_DB"]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("db.load_dotenv", lambda: None)  # don't read a local .env
    api.ready_engine.cache_clear()

    assert client.get("/health/ready").status_code == 503
    api.ready_engine.cache_clear()


def test_ready_check_gives_up_after_3_seconds(monkeypatch):
    calls = []
    monkeypatch.setattr(api, "get_engine", lambda *args, **kwargs: calls.append((args, kwargs)))
    api.ready_engine.cache_clear()

    api.ready_engine()
    api.ready_engine.cache_clear()

    args, kwargs = calls[0]
    assert args == ("ASK_POSTGRES_USER", "ASK_POSTGRES_PASSWORD")  # the same read-only login as the endpoints
    assert kwargs["connect_args"]["connect_timeout"] == 3
    assert kwargs["connect_args"]["options"] == "-c statement_timeout=3000"


def test_health_stays_fast_and_never_touches_the_database(client, monkeypatch):
    def no_database():
        raise AssertionError("/health must not use the database")

    monkeypatch.setattr(api, "ready_engine", no_database)
    monkeypatch.setattr(api, "fetch", no_database)

    assert client.get("/health").json() == {"status": "ok"}


def test_counties(client):
    body = client.get("/counties").json()

    assert body["period_end"] == "2026-11-06"
    assert [c["county"] for c in body["counties"]] == ["Longford", "Donegal", "Dublin"]


def test_county_prices_ignores_case(client):
    response = client.get("/counties/cOrK/prices")

    assert response.status_code == 200
    assert response.json()["county"] == "Cork"
    assert response.json()["years"][1] == {"year": 2025, "median_price": 370_000, "change_pct": 5.7}


def test_unknown_county_is_404(client):
    response = client.get("/counties/Narnia/prices")

    assert response.status_code == 404
    assert "Narnia" in response.json()["detail"]


def test_county_name_is_passed_as_a_parameter_not_pasted_into_sql(client):
    client.get("/counties/Cork'; drop table x; --/prices")

    # the whole string arrives as a value for the database to compare, never as sql
    assert client.queries[-1] == {"county": "Cork'; drop table x; --"}


def test_affordability_limited_by_income(client):
    body = client.get("/affordability", params={"income": 45_000, "deposit": 30_000}).json()

    assert body["max_mortgage"] == 180_000
    assert body["max_price"] == 210_000
    assert body["limited_by"] == "income"
    assert [c["county"] for c in body["counties_within_budget"]] == ["Longford"]


def test_affordability_limited_by_deposit(client):
    body = client.get("/affordability", params={"income": 100_000, "deposit": 25_000}).json()

    assert body["max_price"] == 250_000  # 10% deposit rule
    assert body["limited_by"] == "deposit"
    assert len(body["counties_within_budget"]) == 2


def test_other_buyers_borrow_less(client):
    body = client.get("/affordability",
                      params={"income": 50_000, "deposit": 100_000, "first_time_buyer": False}).json()

    assert body["max_mortgage"] == 175_000


@pytest.mark.parametrize("params", [
    {"income": -1, "deposit": 30_000},
    {"income": "lots", "deposit": 30_000},
    {"deposit": 30_000},  # income missing
])
def test_affordability_rejects_bad_input(client, params):
    assert client.get("/affordability", params=params).status_code == 422


# /ask, with a fake agent

@pytest.fixture
def fake_agent(monkeypatch):
    questions = []

    def fake_ask(question):
        questions.append(question)
        return AskResult(question, "Longford is the cheapest.", sql="select ...",
                         data=pd.DataFrame({"county": ["Longford"], "median_price": [200_000.0]}),
                         steps=[Step("run_sql", "select ...", "1 row", True)])

    monkeypatch.setattr(api, "ask", fake_ask)
    return questions


def test_ask_returns_the_answer_rows_and_steps(client, fake_agent):
    body = client.post("/ask", json={"question": "Which county is cheapest?"}).json()

    assert body["ok"] is True
    assert body["answer"] == "Longford is the cheapest."
    assert body["rows"] == [{"county": "Longford", "median_price": 200_000.0}]
    assert body["steps"][0]["tool"] == "run_sql"


@pytest.mark.parametrize("body", [{"question": ""}, {"question": "x" * 301}, {}])
def test_ask_rejects_empty_or_long_questions_before_calling_the_agent(client, fake_agent, body):
    assert client.post("/ask", json=body).status_code == 422
    assert fake_agent == []


def test_ask_is_rate_limited_per_client(client, fake_agent):
    statuses = [client.post("/ask", json={"question": f"Question {n}?"}).status_code for n in range(11)]

    assert statuses == [200] * 10 + [429]
    assert len(fake_agent) == 10  # the 11th never reached the agent


def test_ask_has_a_daily_limit_for_everyone(client, fake_agent, monkeypatch):
    monkeypatch.setattr(api, "daily_limit", api.RateLimiter(2, 24 * 3600))

    statuses = [client.post("/ask", json={"question": "Hi?"}).status_code for _ in range(3)]

    assert statuses == [200, 200, 429]


# ENABLE_ASK switch

@pytest.mark.parametrize("value", ["false", "FALSE", " False ", "0", "no", "off"])
def test_ask_can_be_switched_off(client, fake_agent, monkeypatch, value):
    monkeypatch.setenv("ENABLE_ASK", value)

    response = client.post("/ask", json={"question": "Which county is cheapest?"})

    assert response.status_code == 503
    assert "switched off" in response.json()["detail"]
    assert fake_agent == []  # Bedrock was never called


@pytest.mark.parametrize("value", ["true", "TRUE", "1", "yes"])
def test_ask_is_on_when_enabled(client, fake_agent, monkeypatch, value):
    monkeypatch.setenv("ENABLE_ASK", value)

    assert client.post("/ask", json={"question": "Which county is cheapest?"}).status_code == 200


def test_ask_is_on_by_default(client, fake_agent):
    # the fixture removes ENABLE_ASK, so this is the default
    assert client.post("/ask", json={"question": "Which county is cheapest?"}).status_code == 200


def test_switched_off_ask_does_not_use_up_the_rate_limit(client, fake_agent, monkeypatch):
    monkeypatch.setenv("ENABLE_ASK", "false")
    for _ in range(12):
        client.post("/ask", json={"question": "Hi?"})
    monkeypatch.setenv("ENABLE_ASK", "true")

    assert client.post("/ask", json={"question": "Hi?"}).status_code == 200


def test_other_endpoints_work_with_ask_switched_off(client, monkeypatch):
    monkeypatch.setenv("ENABLE_ASK", "false")

    assert client.get("/counties").status_code == 200
    assert client.get("/health").status_code == 200
