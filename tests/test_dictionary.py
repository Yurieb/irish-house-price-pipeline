"""Tests for the RAG data dictionary. Embeddings and the database are faked, so these run in CI."""

from pathlib import Path

import pandas as pd
from sqlalchemy.exc import ProgrammingError

import ask
from build_dictionary import MARTS_YML, dictionary_entries

YML = """
version: 2
models:
  - name: mart_example
    description: >
      Prices for each county
      and year.
    columns:
      - name: county
        description: One of the 26 counties.
      - name: sales_count
        description: Number of homes sold.
"""

MATCH = {"table_name": "mart_affordability", "column_name": "price_to_earnings_age_25_29",
         "description": "Median price divided by median earnings of a 25 to 29 year old.", "similarity": 0.31}


def test_one_entry_per_table_and_column():
    entries = dictionary_entries(YML)

    assert [(e["table_name"], e["column_name"]) for e in entries] == [
        ("mart_example", None), ("mart_example", "county"), ("mart_example", "sales_count")]
    # the folded yaml text is tidied into one line
    assert entries[0]["description"] == "Prices for each county and year."
    # names go into the embedded text so a search for the column name finds it too
    assert entries[2]["text"] == "Column sales_count in table mart_example: Number of homes sold."


def test_every_mart_table_and_column_is_documented():
    entries = dictionary_entries(Path(MARTS_YML).read_text(encoding="utf-8"))

    assert {e["table_name"] for e in entries} == ask.MART_TABLES
    assert all(e["description"] for e in entries), "every table and column needs a description"


def test_search_tool_lists_the_matches(monkeypatch):
    monkeypatch.setattr(ask, "search_dictionary", lambda query: [MATCH])

    output, step, rows = ask.tool_search_dictionary("how affordable for young people")

    assert output == ("- analytics.mart_affordability.price_to_earnings_age_25_29: "
                      "Median price divided by median earnings of a 25 to 29 year old.")
    assert step.worked
    assert rows is None


def test_search_tool_copes_when_the_dictionary_is_missing(monkeypatch):
    def missing_table(query):
        raise ProgrammingError("select ...", {}, Exception('relation "docs.data_dictionary" does not exist'))

    monkeypatch.setattr(ask, "search_dictionary", missing_table)

    output, step, _ = ask.tool_search_dictionary("anything")

    assert "isn't available" in output
    assert not step.worked


def test_the_agent_can_search_then_query(monkeypatch):
    script = [
        {"role": "assistant", "content": [{"toolUse": {"toolUseId": "a", "name": "search_data_dictionary",
                                                       "input": {"query": "affordable for young people"}}}]},
        {"role": "assistant", "content": [{"toolUse": {"toolUseId": "b", "name": "run_sql", "input": {
            "query": "select county from analytics.mart_affordability order by price_to_earnings_age_25_29"}}}]},
        {"role": "assistant", "content": [{"text": "Longford."}]},
    ]
    seen = []

    def fake_model(system, messages):
        last = messages[-1]["content"][0]
        if "toolResult" in last:
            seen.append(last["toolResult"]["content"][0]["text"])
        return script.pop(0)

    monkeypatch.setattr(ask, "call_model", fake_model)
    monkeypatch.setattr(ask, "search_dictionary", lambda query: [MATCH])
    monkeypatch.setattr(ask, "run_query", lambda query: pd.DataFrame({"county": ["Longford"]}))
    monkeypatch.setattr(ask, "table_columns", lambda: {})

    result = ask.ask("Which county is most affordable for young people?")

    assert result.ok
    assert [step.tool for step in result.steps] == ["search_data_dictionary", "run_sql"]
    # the definition it found was sent back to the model before it wrote the query
    assert "price_to_earnings_age_25_29" in seen[0]
