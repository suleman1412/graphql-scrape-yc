"""Scrape YC open-source company tech stacks from GitHub GraphQL API."""

import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

from db import DB_PATH, init_db, upsert_companies, upsert_languages, upsert_rust_repos

GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"
COMPANIES_FILE = Path(__file__).parent / "companies.txt"

ENHANCED_REPOS_QUERY = """
query($login: String!, $cursor: String) {
  organization(login: $login) {
    login
    repositories(
      first: 100
      after: $cursor
      orderBy: {field: STARGAZERS, direction: DESC}
      privacy: PUBLIC
    ) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        name
        isArchived
        isFork
        stargazerCount
        primaryLanguage { name }
        languages(first: 50, orderBy: {field: SIZE, direction: DESC}) {
          totalSize
          edges {
            size
            node {
              name
            }
          }
        }
        issuesGFI: issues(first: 0, labels: ["good first issue"], states: [OPEN]) { totalCount }
        issuesHW: issues(first: 0, labels: ["help wanted"], states: [OPEN]) { totalCount }
        issuesBounty: issues(first: 0, labels: ["bounty"], states: [OPEN]) { totalCount }
        issuesRewarded: issues(first: 0, labels: ["rewarded"], states: [OPEN]) { totalCount }
      }
    }
  }
}
"""

MAX_RETRIES = 3
RETRY_BASE_DELAY = 2


def load_companies():
    companies = []
    org_mappings = {}
    with open(COMPANIES_FILE) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            if ':' in line:
                name, org = line.split(':', 1)
                companies.append(name)
                org_mappings[name] = org
            else:
                companies.append(line)
    return companies, org_mappings


def get_token(token_arg=None):
    token = token_arg or os.environ.get("GITHUB_TOKEN")
    if not token:
        env_path = Path(__file__).parent / ".env"
        if env_path.exists():
            with open(env_path) as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("GITHUB_TOKEN="):
                        token = line.split("=", 1)[1].strip()
                        break
    if not token:
        print("Error: GITHUB_TOKEN not found. Set env var or pass --token", file=sys.stderr)
        sys.exit(1)
    return token


def execute_query(query, variables, token, session):
    headers = {
        "Authorization": f"bearer {token}",
        "Content-Type": "application/json",
    }
    payload = {"query": query, "variables": variables}

    for attempt in range(MAX_RETRIES + 1):
        resp = session.post(GITHUB_GRAPHQL_URL, json=payload, headers=headers, timeout=30)

        if resp.status_code == 200:
            data = resp.json()
            if "errors" in data:
                error_msgs = [e.get("message", "unknown") for e in data["errors"]]
                return {"error": "; ".join(error_msgs)}
            return data

        if resp.status_code in (429, 502, 503, 504) and attempt < MAX_RETRIES:
            delay = RETRY_BASE_DELAY * (2 ** attempt)
            print(f"    Rate limited/server error {resp.status_code}, retrying in {delay}s...", file=sys.stderr)
            time.sleep(delay)
            continue

        return {"error": f"HTTP {resp.status_code}: {resp.text[:200]}"}

    return {"error": "Max retries exceeded"}


def fetch_org_data(org_login, token, session):
    all_languages = {}
    rust_repos = []
    cursor = None
    repos_scraped = 0
    org_found = False

    while True:
        variables = {"login": org_login}
        if cursor:
            variables["cursor"] = cursor

        result = execute_query(ENHANCED_REPOS_QUERY, variables, token, session)

        if "error" in result:
            return {"org_found": False, "error": result["error"]}

        org_data = result.get("data", {}).get("organization")
        if org_data is None:
            return {"org_found": False, "error": f"Org '{org_login}' not found on GitHub"}

        org_found = True
        repos = org_data.get("repositories", {})
        page_info = repos.get("pageInfo", {})
        nodes = repos.get("nodes", [])

        for repo in nodes:
            if repo.get("isArchived", False) or repo.get("isFork", False):
                continue

            lang_edges = repo.get("languages", {}).get("edges", [])
            repo_total_bytes = 0
            repo_rust_bytes = 0
            has_rust = False

            for edge in lang_edges:
                lang_name = edge.get("node", {}).get("name")
                lang_size = edge.get("size", 0)
                if lang_name and lang_size > 0:
                    all_languages[lang_name] = all_languages.get(lang_name, 0) + lang_size
                    repo_total_bytes += lang_size
                    if lang_name == "Rust":
                        repo_rust_bytes = lang_size
                        has_rust = True

            if has_rust:
                repo_rust_pct = round((repo_rust_bytes / repo_total_bytes) * 100, 1) if repo_total_bytes > 0 else 0.0
                primary_lang = None
                pl = repo.get("primaryLanguage")
                if pl:
                    primary_lang = pl.get("name")

                rust_repos.append({
                    "name": repo.get("name", ""),
                    "stars": repo.get("stargazerCount", 0),
                    "is_fork": repo.get("isFork", False),
                    "is_archived": repo.get("isArchived", False),
                    "rust_bytes": repo_rust_bytes,
                    "rust_pct": repo_rust_pct,
                    "primary_language": primary_lang,
                    "total_repo_bytes": repo_total_bytes,
                    "good_first_issues": repo.get("issuesGFI", {}).get("totalCount", 0),
                    "help_wanted": repo.get("issuesHW", {}).get("totalCount", 0),
                    "bounty": repo.get("issuesBounty", {}).get("totalCount", 0),
                    "rewarded": repo.get("issuesRewarded", {}).get("totalCount", 0),
                })

            repos_scraped += 1

        if page_info.get("hasNextPage"):
            cursor = page_info.get("endCursor")
        else:
            break

    top_languages = []
    total_bytes = 0
    if all_languages:
        sorted_langs = sorted(all_languages.items(), key=lambda x: x[1], reverse=True)
        all_languages = dict(sorted_langs)
        top_languages = [name for name, _ in sorted_langs[:10]]
        total_bytes = sum(all_languages.values())

    return {
        "org_found": True,
        "repos_scraped": repos_scraped,
        "languages": all_languages,
        "top_languages": top_languages,
        "total_bytes": total_bytes,
        "rust_repos": rust_repos,
    }


def compute_rust_info(language_data):
    total = language_data.get("total_bytes", 0)
    if total == 0:
        return {"rust_in_top_3": False, "rust_rank": None, "rust_bytes": 0, "rust_pct": 0.0}

    langs = language_data.get("languages", {})
    rust_bytes = langs.get("Rust", 0)
    rust_rank = None

    sorted_langs = sorted(langs.items(), key=lambda x: x[1], reverse=True)
    for i, (name, _) in enumerate(sorted_langs, 1):
        if name == "Rust":
            rust_rank = i
            break

    rust_pct = round((rust_bytes / total) * 100, 1) if total > 0 else 0.0

    return {
        "rust_in_top_3": rust_rank is not None and rust_rank <= 3,
        "rust_rank": rust_rank,
        "rust_bytes": rust_bytes,
        "rust_pct": rust_pct,
    }


def build_company_report(company_name, org_mappings, token, session):
    github_org = org_mappings.get(company_name, company_name)

    print(f"  Scanning {company_name} (github: {github_org})...", end=" ", file=sys.stderr)
    data = fetch_org_data(github_org, token, session)

    if not data.get("org_found"):
        print(f"NOT FOUND", file=sys.stderr)
        return {
            "company": company_name,
            "github_org": github_org,
            "org_found": False,
            "error": data.get("error", "Unknown error"),
        }

    rust_info = compute_rust_info(data)
    repo_count = data.get("repos_scraped", 0)
    top_3 = data.get("top_languages", [])[:3]
    rust_tag = " [RUST ★]" if rust_info["rust_in_top_3"] else ""
    rust_repo_count = len(data.get("rust_repos", []))
    gfi_total = sum(r["good_first_issues"] for r in data.get("rust_repos", []))
    hw_total = sum(r["help_wanted"] for r in data.get("rust_repos", []))
    bounty_total = sum(r["bounty"] for r in data.get("rust_repos", []))
    print(
        f"{repo_count} repos | top: {', '.join(top_3)}{rust_tag}"
        + (f" | {rust_repo_count} Rust repos (gfi={gfi_total} hw={hw_total} b={bounty_total})" if rust_repo_count else ""),
        file=sys.stderr,
    )

    return {
        "company": company_name,
        "github_org": github_org,
        "org_found": True,
        "repos_scraped": repo_count,
        "languages": data.get("languages", {}),
        "top_languages": data.get("top_languages", []),
        "total_bytes": data.get("total_bytes", 0),
        "rust_repos": data.get("rust_repos", []),
        **rust_info,
    }


def main():
    parser = argparse.ArgumentParser(description="Scrape YC OS company tech stacks from GitHub")
    parser.add_argument("--limit", type=int, default=None, help="Number of companies to scan (default: all)")
    parser.add_argument("--all", action="store_true", help="Scan all companies")
    parser.add_argument("--token", default=None, help="GitHub PAT (or set GITHUB_TOKEN env var)")
    parser.add_argument("--resume", action="store_true", help="Resume from previous run (skip already-scanned orgs)")
    parser.add_argument("--no-issues", action="store_true", help="Skip issue label counting (faster)")
    parser.add_argument("--workers", type=int, default=5, help="Number of parallel workers (default: 5)")
    parser.add_argument("--db-path", type=Path, default=None, help="Path to SQLite DB file")
    args = parser.parse_args()

    token = get_token(args.token)
    db_path = args.db_path or DB_PATH

    init_db(db_path)

    companies, org_mappings = load_companies()
    limit = len(companies) if args.all else (args.limit or len(companies))
    companies = companies[:limit]

    already_scanned = set()
    if args.resume and db_path.exists():
        import sqlite3
        conn = sqlite3.connect(str(db_path))
        cursor = conn.execute("SELECT company FROM companies WHERE org_found = 1")
        already_scanned = {row[0] for row in cursor.fetchall()}
        conn.close()
        print(f"Resuming: {len(already_scanned)} orgs already in DB", file=sys.stderr)

    todo = [c for c in companies if c not in already_scanned]
    if not todo:
        print("All companies already scanned. Nothing to do.", file=sys.stderr)
        return

    results = []
    results_lock = threading.Lock()
    counter = {"done": 0, "total": len(todo)}

    def worker(company):
        session = requests.Session()
        report = build_company_report(company, org_mappings, token, session)
        session.close()
        with results_lock:
            results.append(report)
            counter["done"] += 1
            done = counter["done"]
            if done % 10 == 0:
                upsert_companies(db_path, results)
                upsert_languages(db_path, results)
                upsert_rust_repos(db_path, results)
                print(f"    [autosaved {done}/{counter['total']} companies to DB]", file=sys.stderr)
        return report

    num_workers = min(args.workers, len(todo))
    print(f"\nScanning {len(todo)} companies with {num_workers} workers...\n", file=sys.stderr)

    with ThreadPoolExecutor(max_workers=num_workers) as executor:
        futures = {executor.submit(worker, company): company for company in todo}
        for future in as_completed(futures):
            company = futures[future]
            try:
                future.result()
            except Exception as exc:
                print(f"  ERROR processing {company}: {exc}", file=sys.stderr)

    if results:
        upsert_companies(db_path, results)
        upsert_languages(db_path, results)
        upsert_rust_repos(db_path, results)
        print(f"\nSaved {len(results)} companies to {db_path}", file=sys.stderr)

    rust_companies = [r for r in results if r.get("rust_in_top_3")]
    if rust_companies:
        print(f"\n{'='*60}", file=sys.stderr)
        print(f"RUST-COMPANY COMPANIES (Rust in top 3 languages):", file=sys.stderr)
        print(f"{'='*60}", file=sys.stderr)
        for rc in rust_companies:
            rust_repos = rc.get("rust_repos", [])
            gfi = sum(r["good_first_issues"] for r in rust_repos)
            hw = sum(r["help_wanted"] for r in rust_repos)
            print(
                f"  {rc['company']:25s} | rank #{rc['rust_rank']} | "
                f"{rc['rust_pct']:5.1f}% | {len(rust_repos)} Rust repos "
                f"(gfi={gfi} hw={hw}) | {', '.join(rc.get('top_languages', [])[:3])}",
                file=sys.stderr,
            )
        print(f"{'='*60}\n", file=sys.stderr)


if __name__ == "__main__":
    main()