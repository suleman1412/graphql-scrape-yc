"""SQLite schema and Polars ETL helpers for YC open-source company data."""

import argparse
import json
import sqlite3
from pathlib import Path

import polars as pl

DB_PATH = Path(__file__).parent / "yc_os.db"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS companies (
    company         TEXT PRIMARY KEY,
    github_org      TEXT NOT NULL,
    org_found       INTEGER NOT NULL DEFAULT 0,
    repos_scraped   INTEGER NOT NULL DEFAULT 0,
    total_bytes     INTEGER NOT NULL DEFAULT 0,
    rust_rank       INTEGER,
    rust_bytes      INTEGER NOT NULL DEFAULT 0,
    rust_pct        REAL NOT NULL DEFAULT 0.0,
    rust_in_top_3   INTEGER NOT NULL DEFAULT 0,
    top_1_lang      TEXT,
    top_2_lang      TEXT,
    top_3_lang      TEXT,
    error           TEXT,
    scraped_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS company_languages (
    company         TEXT NOT NULL,
    language_name   TEXT NOT NULL,
    language_bytes   INTEGER NOT NULL,
    language_rank    INTEGER NOT NULL,
    PRIMARY KEY (company, language_name),
    FOREIGN KEY (company) REFERENCES companies(company) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS rust_repos (
    company             TEXT NOT NULL,
    github_org          TEXT NOT NULL,
    repo_name           TEXT NOT NULL,
    stars               INTEGER NOT NULL DEFAULT 0,
    is_fork             INTEGER NOT NULL DEFAULT 0,
    is_archived         INTEGER NOT NULL DEFAULT 0,
    rust_bytes          INTEGER NOT NULL DEFAULT 0,
    rust_pct            REAL NOT NULL DEFAULT 0.0,
    primary_language    TEXT,
    total_repo_bytes    INTEGER NOT NULL DEFAULT 0,
    good_first_issues   INTEGER NOT NULL DEFAULT 0,
    help_wanted         INTEGER NOT NULL DEFAULT 0,
    bounty              INTEGER NOT NULL DEFAULT 0,
    rewarded            INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (company, repo_name),
    FOREIGN KEY (company) REFERENCES companies(company) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_companies_rust ON companies(rust_in_top_3, rust_pct);
CREATE INDEX IF NOT EXISTS idx_languages_company ON company_languages(company);
CREATE INDEX IF NOT EXISTS idx_rust_repos_company ON rust_repos(company);
"""


def init_db(db_path: Path | None = None):
    db_path = db_path or DB_PATH
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    conn.close()


def _get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    db_path = db_path or DB_PATH
    return sqlite3.connect(str(db_path))


def upsert_companies(db_path: Path | None, reports: list[dict]):
    db_path = db_path or DB_PATH
    conn = _get_connection(db_path)
    rows = []
    for r in reports:
        top_langs = r.get("top_languages", [])
        top_1 = top_langs[0] if len(top_langs) > 0 else None
        top_2 = top_langs[1] if len(top_langs) > 1 else None
        top_3 = top_langs[2] if len(top_langs) > 2 else None
        rows.append((
            r["company"],
            r["github_org"],
            1 if r.get("org_found") else 0,
            r.get("repos_scraped", 0),
            r.get("total_bytes", 0),
            r.get("rust_rank"),
            r.get("rust_bytes", 0),
            r.get("rust_pct", 0.0),
            1 if r.get("rust_in_top_3") else 0,
            top_1,
            top_2,
            top_3,
            r.get("error"),
        ))

    conn.executemany("""
        INSERT OR REPLACE INTO companies
            (company, github_org, org_found, repos_scraped, total_bytes,
             rust_rank, rust_bytes, rust_pct, rust_in_top_3,
             top_1_lang, top_2_lang, top_3_lang, error)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, rows)
    conn.commit()
    conn.close()


def upsert_languages(db_path: Path | None, reports: list[dict]):
    db_path = db_path or DB_PATH
    conn = _get_connection(db_path)
    rows = []
    for r in reports:
        if not r.get("org_found"):
            continue
        languages = r.get("languages", {})
        for rank, (lang_name, lang_bytes) in enumerate(languages.items(), 1):
            rows.append((
                r["company"],
                lang_name,
                lang_bytes,
                rank,
            ))

    conn.executemany("""
        INSERT OR REPLACE INTO company_languages
            (company, language_name, language_bytes, language_rank)
        VALUES (?, ?, ?, ?)
    """, rows)
    conn.commit()
    conn.close()


def upsert_rust_repos(db_path: Path | None, reports: list[dict]):
    db_path = db_path or DB_PATH
    conn = _get_connection(db_path)
    rows = []
    for r in reports:
        if not r.get("org_found"):
            continue
        for repo in r.get("rust_repos", []):
            rows.append((
                r["company"],
                r["github_org"],
                repo["name"],
                repo.get("stars", 0),
                1 if repo.get("is_fork") else 0,
                1 if repo.get("is_archived") else 0,
                repo.get("rust_bytes", 0),
                repo.get("rust_pct", 0.0),
                repo.get("primary_language"),
                repo.get("total_repo_bytes", 0),
                repo.get("good_first_issues", 0),
                repo.get("help_wanted", 0),
                repo.get("bounty", 0),
                repo.get("rewarded", 0),
            ))

    if rows:
        conn.executemany("""
            INSERT OR REPLACE INTO rust_repos
                (company, github_org, repo_name, stars, is_fork, is_archived,
                 rust_bytes, rust_pct, primary_language, total_repo_bytes,
                 good_first_issues, help_wanted, bounty, rewarded)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, rows)
    conn.commit()
    conn.close()


def load_companies_df(db_path: Path | None = None) -> pl.DataFrame:
    db_path = db_path or DB_PATH
    conn = _get_connection(db_path)
    df = pl.read_database("SELECT * FROM companies ORDER BY rust_pct DESC", connection=conn)
    conn.close()
    return df


def load_rust_companies_df(db_path: Path | None = None) -> pl.DataFrame:
    db_path = db_path or DB_PATH
    conn = _get_connection(db_path)
    df = pl.read_database(
        "SELECT * FROM companies WHERE rust_in_top_3 = 1 ORDER BY rust_pct DESC",
        connection=conn,
    )
    conn.close()
    return df


def load_languages_df(db_path: Path | None = None) -> pl.DataFrame:
    db_path = db_path or DB_PATH
    conn = _get_connection(db_path)
    df = pl.read_database("SELECT * FROM company_languages ORDER BY company, language_rank", connection=conn)
    conn.close()
    return df


def load_rust_repos_df(db_path: Path | None = None) -> pl.DataFrame:
    db_path = db_path or DB_PATH
    conn = _get_connection(db_path)
    df = pl.read_database(
        "SELECT * FROM rust_repos ORDER BY stars DESC",
        connection=conn,
    )
    conn.close()
    return df


def load_contributable_issues_df(db_path: Path | None = None) -> pl.DataFrame:
    db_path = db_path or DB_PATH
    conn = _get_connection(db_path)
    df = pl.read_database(
        """SELECT r.*, c.rust_in_top_3, c.rust_pct as company_rust_pct
           FROM rust_repos r
           JOIN companies c ON r.company = c.company
           WHERE (r.good_first_issues + r.help_wanted + r.bounty + r.rewarded) > 0
           ORDER BY r.stars DESC""",
        connection=conn,
    )
    conn.close()
    return df


def import_json(db_path: Path | None, json_path: Path):
    db_path = db_path or DB_PATH
    init_db(db_path)
    with open(json_path) as f:
        reports = json.load(f)
    upsert_companies(db_path, reports)
    upsert_languages(db_path, reports)
    rust_reports = [r for r in reports if r.get("rust_repos")]
    upsert_rust_repos(db_path, rust_reports)


def cli_query(db_path: Path | None, sql: str):
    db_path = db_path or DB_PATH
    conn = _get_connection(db_path)
    try:
        df = pl.read_database(sql, connection=conn)
        print(df)
    except Exception as e:
        print(f"Error: {e}")
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="YC OS database utilities")
    parser.add_argument("--import-json", type=Path, help="Import existing techstacks.json into DB")
    parser.add_argument("--query", type=str, help="Run a SQL query against the DB")
    parser.add_argument("--db-path", type=Path, default=None, help="Path to SQLite DB")
    args = parser.parse_args()

    db_path = args.db_path or DB_PATH

    if args.import_json:
        import_json(db_path, args.import_json)
        print(f"Imported {args.import_json} into {db_path}")
    elif args.query:
        cli_query(db_path, args.query)
    else:
        init_db(db_path)
        print(f"Initialized DB at {db_path}")