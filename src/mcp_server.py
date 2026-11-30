"""MCP server for the house price data.

MCP (Model Context Protocol) is a standard way to give AI assistants tools. This server offers
the same tools the Ask the data agent uses, so any assistant that supports MCP (Claude Code,
Claude Desktop, IDEs, other agents) can explore and query the data itself.

Every query still goes through check_sql and runs as the read-only database user with a
5 second timeout, so connecting an assistant can't change or slow down the database.
The only tool that calls AWS is search_data_dictionary, which makes one small embedding call.

Runs over stdio, so the assistant starts it as a program. To add it to Claude Code:
    claude mcp add house-prices -- <path to .venv python> <path to this file>
"""

import sys
from pathlib import Path
from typing import Annotated

# the mortgage rules live in app/
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

import ask
from affordability import limiting_factor, max_mortgage, max_price

server = MCPServer(
    name="irish-house-prices",
    version="1.0.0",
    instructions=(
        "Data about Irish house prices and affordability by county, 2010 to 2026. "
        "Call describe_tables first to see the tables, then run_sql to query them. "
        "search_data_dictionary finds tables and columns by meaning. "
        "Use distinct_values to check how values are written before filtering on them."
    ),
)

# tells the assistant these tools only read, so it can call them without asking the user every time
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                            open_world_hint=False)


@server.tool(annotations=READ_ONLY)
def describe_tables() -> str:
    """List the mart tables you can query, their columns and types, and notes on what the columns mean."""
    return f"Tables (write them with the analytics. prefix):\n{ask.table_schemas()}\n\nNotes:\n{ask.TABLE_NOTES}"


@server.tool(annotations=READ_ONLY)
def run_sql(query: str) -> str:
    """Run one PostgreSQL SELECT query on the analytics mart tables and get up to 20 rows back as CSV.

    Only single SELECT queries on the four mart tables are allowed, and results are capped at 100 rows.
    """
    output, _step, _rows = ask.tool_run_sql(query)
    return output


@server.tool(annotations=READ_ONLY)
def search_data_dictionary(query: str) -> str:
    """Search the descriptions of the tables and columns by meaning, e.g. 'how affordable for young people'
    or 'homes sold in a year', and get the closest matches. Useful when you're not sure where something is."""
    output, _step, _rows = ask.tool_search_dictionary(query)
    return output


@server.tool(annotations=READ_ONLY)
def distinct_values(table: str, column: str) -> str:
    """List the different values in one column of a mart table (up to 50), e.g. how a county is written
    or which years exist. table is the name without the analytics. prefix."""
    output, _step, _rows = ask.tool_distinct_values(table, column)
    return output


@server.tool(annotations=READ_ONLY)
def affordability(
    income: Annotated[float, Field(ge=0, description="Gross yearly income in euro")],
    deposit: Annotated[float, Field(ge=0, description="Deposit in euro")],
    first_time_buyer: bool = True,
) -> dict:
    """The most a buyer can borrow and pay under the Central Bank of Ireland mortgage rules
    (4x income for first-time buyers, 3.5x for others, and a deposit of at least 10%)."""
    return {
        "max_mortgage": max_mortgage(income, first_time_buyer),
        "max_price": max_price(income, deposit, first_time_buyer),
        "limited_by": limiting_factor(income, deposit, first_time_buyer),
    }


if __name__ == "__main__":
    server.run()  # stdio
