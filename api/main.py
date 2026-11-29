"""REST API for the house price data, the affordability calculator and the Ask the data agent.

Run it locally, then open http://127.0.0.1:8000/docs to try every endpoint in the browser:
    uvicorn api.main:app --reload

Everything reads from the analytics marts as the read-only database user, the same one the
agent uses, so the API can't change any data.
"""

import json
import sys
from datetime import date
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

# the mortgage rules live in app/ and the agent in src/
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from affordability import limiting_factor, max_mortgage, max_price
from ask import MAX_QUESTION_LENGTH, ask, reader_engine
from rate_limit import RateLimiter

QUESTIONS_PER_CLIENT_PER_HOUR = 10
QUESTIONS_PER_DAY = 200  # shared by every client, so the AI bill has a ceiling

app = FastAPI(
    title="Irish house prices API",
    description="Median house prices by county, a Central Bank affordability calculator, "
                "and an AI agent that answers questions about the data.",
    version="1.0.0",
)


# what each endpoint returns. FastAPI uses these to check the output and write the /docs page

class CountyPrice(BaseModel):
    county: str
    median_price: float
    sales_count: int


class LatestPrices(BaseModel):
    period_start: date
    period_end: date
    counties: list[CountyPrice]


class YearPrice(BaseModel):
    year: int
    median_price: float
    change_pct: float | None = Field(description="Change on the previous year, in %. Empty for the first year.")


class CountyHistory(BaseModel):
    county: str
    years: list[YearPrice]


class Affordability(BaseModel):
    max_mortgage: float
    max_price: float
    limited_by: Literal["income", "deposit"]
    counties_within_budget: list[CountyPrice]


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_LENGTH,
                          examples=["Which county is the most affordable for young people in 2025?"])


class AskStep(BaseModel):
    tool: str
    detail: str
    outcome: str
    worked: bool


class AskResponse(BaseModel):
    ok: bool = Field(description="False when the question couldn't be answered. The answer then says why.")
    answer: str
    sql: str | None
    rows: list[dict]
    steps: list[AskStep]


# the database

def fetch(query: str, **params) -> list[dict]:
    """Run a query as the read-only user and return the rows as dicts. Values are passed as parameters,
    never pasted into the SQL, so a county name like "Cork'; drop table" is just a county that doesn't exist."""
    with reader_engine().connect() as connection:
        return [dict(row) for row in connection.execute(text(query), params).mappings()]


def latest_prices() -> list[dict]:
    return fetch("""
        select county, median_price, sales_count, period_start, period_end
        from analytics.mart_latest_price
        order by median_price
    """)


# rate limiting for /ask: one limiter per client address, plus one for everybody
client_limits: dict[str, RateLimiter] = {}
daily_limit = RateLimiter(QUESTIONS_PER_DAY, 24 * 3600)


def check_ask_limits(client: str) -> None:
    limiter = client_limits.setdefault(client, RateLimiter(QUESTIONS_PER_CLIENT_PER_HOUR, 3600))
    if limiter.remaining() == 0:
        raise HTTPException(429, f"Limit of {QUESTIONS_PER_CLIENT_PER_HOUR} questions an hour reached. "
                                 "Please try again later.")
    if not daily_limit.allow():
        raise HTTPException(429, "The daily question limit has been reached. Please try again tomorrow.")
    limiter.allow()


# the endpoints

@app.get("/health")
def health() -> dict:
    """Is the API up. Doesn't touch the database, so it stays fast."""
    return {"status": "ok"}


@app.get("/counties", response_model=LatestPrices)
def counties():
    """Median sale price and number of sales in every county over the most recent 12 months, cheapest first."""
    rows = latest_prices()
    return {"period_start": rows[0]["period_start"], "period_end": rows[0]["period_end"], "counties": rows}


@app.get("/counties/{county}/prices", response_model=CountyHistory)
def county_prices(county: str):
    """One county's median price for every year since 2010, with the change on the year before."""
    rows = fetch("""
        select county, year, median_price, change_pct
        from analytics.mart_price_change
        where lower(county) = lower(:county)
        order by year
    """, county=county.strip())
    if not rows:
        raise HTTPException(404, f"No county called {county!r}. Use a name like 'Cork' or 'Dublin'.")
    return {"county": rows[0]["county"], "years": rows}


@app.get("/affordability", response_model=Affordability)
def affordability(
    income: float = Query(ge=0, description="Gross yearly income in euro. Add both incomes for a couple."),
    deposit: float = Query(ge=0, description="Deposit in euro."),
    first_time_buyer: bool = True,
):
    """The most a buyer can borrow and pay under the Central Bank mortgage rules,
    and which counties' median price is within that."""
    budget = max_price(income, deposit, first_time_buyer)
    return {
        "max_mortgage": max_mortgage(income, first_time_buyer),
        "max_price": budget,
        "limited_by": limiting_factor(income, deposit, first_time_buyer),
        "counties_within_budget": [row for row in latest_prices() if row["median_price"] <= budget],
    }


@app.post("/ask", response_model=AskResponse)
def ask_the_data(body: AskRequest, request: Request):
    """Ask a question in plain English. An AI agent looks up the answer with checked, read-only queries.

    Limited to 10 questions an hour per client and 200 a day overall (HTTP 429 after that)."""
    check_ask_limits(request.client.host if request.client else "unknown")
    result = ask(body.question)
    # through pandas' json writer so numpy numbers and dates come out as plain json
    rows = json.loads(result.data.to_json(orient="records", date_format="iso")) if result.data is not None else []
    return {"ok": result.ok, "answer": result.answer, "sql": result.sql, "rows": rows,
            "steps": [vars(step) for step in result.steps]}
