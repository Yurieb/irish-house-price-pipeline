"""Build the data dictionary that Ask the data and the MCP server search by meaning (RAG).

Reads the table and column descriptions from dbt/models/marts/_marts.yml, so the dbt docs and
the dictionary never disagree. Turns each one into an embedding with Amazon Titan and stores it
in docs.data_dictionary using pgvector, then lets the read-only user read it.

Runs as the main POSTGRES_USER, because adding the pgvector extension needs more than read access.
Re-run it whenever the descriptions change:

    python src/build_dictionary.py
"""

import os
from pathlib import Path

import yaml
from psycopg2 import sql

from ask import EMBEDDING_SIZE, embed
from db import get_engine

MARTS_YML = Path(__file__).resolve().parents[1] / "dbt" / "models" / "marts" / "_marts.yml"


def dictionary_entries(yml_text: str) -> list[dict]:
    """One entry per table and one per column. The text that gets embedded includes the names,
    so a search for "median price" finds the right column even if its description is short."""
    entries = []
    for model in yaml.safe_load(yml_text)["models"]:
        table = model["name"]
        description = " ".join(model.get("description", "").split())
        entries.append({"table_name": table, "column_name": None, "description": description,
                        "text": f"Table {table}: {description}"})
        for column in model.get("columns", []):
            column_description = " ".join(column.get("description", "").split())
            entries.append({"table_name": table, "column_name": column["name"], "description": column_description,
                            "text": f"Column {column['name']} in table {table}: {column_description}"})
    return entries


def main() -> None:
    entries = dictionary_entries(MARTS_YML.read_text(encoding="utf-8"))
    print(f"Embedding {len(entries)} descriptions...")
    for entry in entries:
        entry["embedding"] = str(embed(entry["text"]))

    reader = sql.Identifier(os.environ.get("ASK_POSTGRES_USER", "ask_reader"))
    with get_engine().begin() as connection, connection.connection.cursor() as cursor:
        cursor.execute("create extension if not exists vector")
        cursor.execute("create schema if not exists docs")
        cursor.execute(f"""
            create table if not exists docs.data_dictionary (
                table_name text not null,
                column_name text,
                description text not null,
                embedding vector({EMBEDDING_SIZE}) not null
            )
        """)
        # rebuilt from scratch each time, so removed columns don't linger
        cursor.execute("truncate docs.data_dictionary")
        cursor.executemany(
            "insert into docs.data_dictionary (table_name, column_name, description, embedding) "
            "values (%(table_name)s, %(column_name)s, %(description)s, %(embedding)s::vector)",
            entries,
        )
        cursor.execute(sql.SQL("grant usage on schema docs to {}").format(reader))
        cursor.execute(sql.SQL("grant select on docs.data_dictionary to {}").format(reader))

    print(f"Data dictionary ready: {len(entries)} entries in docs.data_dictionary.")


if __name__ == "__main__":
    main()
