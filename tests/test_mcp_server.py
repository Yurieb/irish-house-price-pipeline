"""Tests for the MCP server. The client connects in memory, and the database is faked, so these run in CI."""

import anyio
import pandas as pd
import pytest
from mcp import Client

import ask
import mcp_server

COLUMNS = {"mart_median_price": [("county", "text"), ("year", "integer"), ("median_price", "numeric")]}


@pytest.fixture
def queries_run(monkeypatch):
    queries = []

    def fake_run_query(query):
        queries.append(query)
        if "distinct" in query:
            return pd.DataFrame({"year": [2024, 2025]})
        return pd.DataFrame({"county": ["Longford", "Donegal"], "median_price": [200_000.0, 215_000.0]})

    monkeypatch.setattr(ask, "run_query", fake_run_query)
    monkeypatch.setattr(ask, "table_columns", lambda: COLUMNS)
    return queries


def call(tool, arguments=None):
    """Connect to the server like an assistant would and call one tool."""

    async def go():
        async with Client(mcp_server.server) as client:
            result = await client.call_tool(tool, arguments or {})
            return result.is_error, " ".join(block.text for block in result.content if hasattr(block, "text"))

    return anyio.run(go)


def test_offers_five_read_only_tools():
    async def go():
        async with Client(mcp_server.server) as client:
            return (await client.list_tools()).tools

    tools = anyio.run(go)

    assert {tool.name for tool in tools} == {"describe_tables", "run_sql", "search_data_dictionary",
                                             "distinct_values", "affordability"}
    assert all(tool.annotations.read_only_hint for tool in tools)


def test_describe_tables_lists_the_marts(queries_run):
    is_error, text = call("describe_tables")

    assert not is_error
    assert "analytics.mart_median_price" in text
    assert "price_to_earnings_age_25_29" in text  # from the notes


def test_run_sql_returns_rows(queries_run):
    is_error, text = call("run_sql", {"query": "select county, median_price from analytics.mart_latest_price"})

    assert not is_error
    assert "Longford,200000.0" in text
    assert "LIMIT 100" in queries_run[0]  # it went through check_sql


@pytest.mark.parametrize("query", [
    "drop table analytics.mart_latest_price",
    "select * from raw.ppr_sales",
    "select 1 from analytics.mart_latest_price; delete from analytics.mart_latest_price",
])
def test_run_sql_rejects_unsafe_queries_without_running_them(queries_run, query):
    _, text = call("run_sql", {"query": query})

    assert "Rejected by the safety check" in text
    assert queries_run == []


def test_distinct_values(queries_run):
    _, text = call("distinct_values", {"table": "mart_median_price", "column": "year"})

    assert text == "2024, 2025"


def test_distinct_values_only_allows_real_columns(queries_run):
    _, text = call("distinct_values", {"table": "mart_median_price", "column": "password"})

    assert "isn't a column of a mart table" in text
    assert queries_run == []


def test_search_data_dictionary(monkeypatch):
    monkeypatch.setattr(ask, "search_dictionary", lambda query: [
        {"table_name": "mart_affordability", "column_name": "price_to_earnings_age_25_29",
         "description": "Median price divided by median earnings of a 25 to 29 year old.", "similarity": 0.3},
    ])

    _, text = call("search_data_dictionary", {"query": "how affordable for young people"})

    assert "analytics.mart_affordability.price_to_earnings_age_25_29" in text


def test_affordability():
    is_error, text = call("affordability", {"income": 45_000, "deposit": 30_000})

    assert not is_error
    assert '"max_price": 210000.0' in text
    assert '"limited_by": "income"' in text


def test_affordability_rejects_negative_income():
    is_error, text = call("affordability", {"income": -1, "deposit": 30_000})

    assert is_error
    assert "greater than or equal to 0" in text
