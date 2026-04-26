"""Streamlit dashboard for YC open-source company tech stacks."""

import sqlite3
from pathlib import Path

import polars as pl
import streamlit as st

DB_PATH = Path(__file__).parent / "yc_os.db"

st.set_page_config(
    page_title="YC OS Tech Stacks",
    page_icon="::",
    layout="wide",
)


@st.cache_resource
def get_connection():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


@st.cache_data(ttl=60)
def load_companies() -> pl.DataFrame:
    conn = sqlite3.connect(str(DB_PATH))
    df = pl.read_database("SELECT * FROM companies ORDER BY rust_pct DESC", connection=conn)
    conn.close()
    return df


@st.cache_data(ttl=60)
def load_rust_companies() -> pl.DataFrame:
    conn = sqlite3.connect(str(DB_PATH))
    df = pl.read_database(
        "SELECT * FROM companies WHERE rust_in_top_3 = 1 ORDER BY rust_pct DESC",
        connection=conn,
    )
    conn.close()
    return df


@st.cache_data(ttl=60)
def load_languages() -> pl.DataFrame:
    conn = sqlite3.connect(str(DB_PATH))
    df = pl.read_database(
        "SELECT * FROM company_languages ORDER BY company, language_rank",
        connection=conn,
    )
    conn.close()
    return df


@st.cache_data(ttl=60)
def load_rust_repos() -> pl.DataFrame:
    conn = sqlite3.connect(str(DB_PATH))
    df = pl.read_database("SELECT * FROM rust_repos ORDER BY stars DESC", connection=conn)
    conn.close()
    return df


@st.cache_data(ttl=60)
def load_contributable_issues() -> pl.DataFrame:
    conn = sqlite3.connect(str(DB_PATH))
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


def fmt_bytes(b: int) -> str:
    if b >= 1_000_000_000:
        return f"{b / 1_000_000_000:.1f} GB"
    if b >= 1_000_000:
        return f"{b / 1_000_000:.1f} MB"
    if b >= 1_000:
        return f"{b / 1_000:.1f} KB"
    return f"{b} B"


def view_rust_overview():
    st.header("Rust Companies Overview")
    st.caption("Companies where Rust is a top-3 language by code volume.")

    df = load_rust_companies()
    if df.is_empty():
        st.warning("No Rust companies found. Run `python scrape_stacks.py --all` first.")
        return

    total_rust = df.height
    total_repos = df["repos_scraped"].sum()
    total_issues = 0
    rust_repos_df = load_rust_repos()
    if not rust_repos_df.is_empty():
        total_issues = (
            rust_repos_df.filter(pl.col("company").is_in(df["company"].to_list()))
            .select(
                [
                    pl.col("good_first_issues").sum(),
                    pl.col("help_wanted").sum(),
                    pl.col("bounty").sum(),
                    pl.col("rewarded").sum(),
                ]
            )
        )
        gfi_total = total_issues["good_first_issues"][0]
        hw_total = total_issues["help_wanted"][0]
        bounty_total = total_issues["bounty"][0]
        rewarded_total = total_issues["rewarded"][0]
    else:
        gfi_total = hw_total = bounty_total = rewarded_total = 0

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Rust Companies", total_rust)
    col2.metric("Total Repos Scraped", total_repos)
    col3.metric("Good First Issues (Rust repos)", gfi_total)
    col4.metric("Help Wanted (Rust repos)", hw_total)

    display_df = df.select([
        pl.col("company").alias("Company"),
        pl.col("github_org").alias("GitHub Org"),
        pl.col("rust_rank").alias("Rust Rank"),
        pl.col("rust_pct").alias("Rust %"),
        pl.col("rust_bytes").alias("Rust Bytes"),
        pl.col("repos_scraped").alias("Repos"),
        pl.col("top_1_lang").alias("#1 Lang"),
        pl.col("top_2_lang").alias("#2 Lang"),
        pl.col("top_3_lang").alias("#3 Lang"),
    ])

    styled = display_df.to_pandas()
    styled["Rust Bytes"] = styled["Rust Bytes"].apply(fmt_bytes)
    st.dataframe(styled, use_container_width=True, hide_index=True)

    st.subheader("Rust % by Company")
    chart_df = df.sort("rust_pct", descending=True).head(30)
    st.bar_chart(
        chart_df.select([pl.col("company"), pl.col("rust_pct")]),
        x="company",
        y="rust_pct",
    )


def view_company_detail():
    st.header("Company Detail")

    companies_df = load_companies()
    if companies_df.is_empty():
        st.warning("No data found. Run `python scrape_stacks.py --all` first.")
        return

    company_list = companies_df.sort("company")["company"].to_list()
    selected = st.selectbox("Select a company", company_list)

    row = companies_df.filter(pl.col("company") == selected)
    if row.is_empty():
        st.error("Company not found.")
        return

    r = row.row(0, named=True)

    col1, col2, col3 = st.columns(3)
    col1.metric("GitHub Org", r["github_org"])
    col2.metric("Public Repos", r["repos_scraped"])
    col3.metric("Total Code Size", fmt_bytes(r["total_bytes"]))

    if r["rust_in_top_3"]:
        st.success(f"Rust is #{r['rust_rank']} language ({r['rust_pct']}% of codebase, {fmt_bytes(r['rust_bytes'])})")
    elif r.get("rust_rank"):
        st.info(f"Rust is #{r['rust_rank']} language ({r['rust_pct']}% of codebase)")
    else:
        st.info("No Rust detected in this organization.")

    languages_df = load_languages()
    company_langs = languages_df.filter(pl.col("company") == selected).sort("language_rank")

    if not company_langs.is_empty():
        st.subheader("Language Breakdown")
        top_n = st.slider("Show top N languages", 5, min(20, company_langs.height), 15, key="detail_top_n")
        display_langs = company_langs.head(top_n)

        chart_data = display_langs.select([pl.col("language_name"), pl.col("language_bytes")])
        st.bar_chart(chart_data, x="language_name", y="language_bytes")

        lang_table = display_langs.select([
            pl.col("language_rank").alias("Rank"),
            pl.col("language_name").alias("Language"),
            pl.col("language_bytes").alias("Bytes"),
        ]).with_columns(
            pl.col("Bytes").map_elements(fmt_bytes, return_dtype=pl.String).alias("Size"),
            (pl.col("Bytes") / pl.col("Bytes").sum() * 100).round(1).alias("%"),
        )
        st.dataframe(
            lang_table.select(["Rank", "Language", "Size", "%"]).to_pandas(),
            use_container_width=True,
            hide_index=True,
        )

    rust_df = load_rust_repos()
    company_rust = rust_df.filter(pl.col("company") == selected)

    if not company_rust.is_empty():
        st.subheader(f"Rust Repos ({company_rust.height})")
        repos_display = company_rust.select([
            pl.col("repo_name").alias("Repo"),
            pl.col("stars").alias("Stars"),
            pl.col("rust_pct").alias("Rust %"),
            pl.col("rust_bytes").alias("Rust Bytes"),
            pl.col("primary_language").alias("Primary Lang"),
            pl.col("good_first_issues").alias("Good First Issue"),
            pl.col("help_wanted").alias("Help Wanted"),
            pl.col("bounty").alias("Bounty"),
        ]).sort("Stars", descending=True)

        repos_styled = repos_display.to_pandas()
        repos_styled["Rust Bytes"] = repos_styled["Rust Bytes"].apply(fmt_bytes)
        st.dataframe(repos_styled, use_container_width=True, hide_index=True)


def view_company_comparison():
    st.header("Company Comparison")

    companies_df = load_companies()
    if companies_df.is_empty():
        st.warning("No data found. Run `python scrape_stacks.py --all` first.")
        return

    company_list = companies_df.sort("company")["company"].to_list()
    selected = st.multiselect("Select 2-5 companies to compare", company_list, max_selections=5)

    if len(selected) < 2:
        st.info("Select at least 2 companies to compare.")
        return

    languages_df = load_languages()

    comp_data = []
    for company in selected:
        company_langs = languages_df.filter(pl.col("company") == company).head(10)
        for row in company_langs.iter_rows(named=True):
            comp_data.append({
                "company": company,
                "language": row["language_name"],
                "bytes": row["language_bytes"],
            })

    if not comp_data:
        st.warning("No language data for selected companies.")
        return

    comp_df = pl.DataFrame(comp_data)
    top_langs = (
        comp_df.group_by("language")
        .agg(pl.col("bytes").sum())
        .sort("bytes", descending=True)
        .head(15)["language"]
        .to_list()
    )

    comp_top = comp_df.filter(pl.col("language").is_in(top_langs))

    pivot = comp_top.pivot(on="language", index="company", values="bytes").fill_null(0)
    st.subheader("Language Comparison (bytes)")
    st.dataframe(pivot.to_pandas(), use_container_width=True, hide_index=True)

    st.subheader("Rust Comparison")
    rust_rows = companies_df.filter(
        pl.col("company").is_in(selected)
    ).select([
        pl.col("company"),
        pl.col("rust_in_top_3"),
        pl.col("rust_rank"),
        pl.col("rust_pct"),
        pl.col("rust_bytes"),
        pl.col("repos_scraped"),
    ])

    rust_display = rust_rows.with_columns(
        pl.col("rust_bytes").map_elements(fmt_bytes, return_dtype=pl.String).alias("rust_size"),
    )
    st.dataframe(rust_display.to_pandas(), use_container_width=True, hide_index=True)

    chart_df = comp_top.filter(pl.col("language").is_in(["Rust"] + top_langs[:9]))
    st.bar_chart(
        chart_df.pivot(on="company", index="language", values="bytes").fill_null(0),
    )


def view_contributable_issues():
    st.header("Contributable Rust Issues")
    st.caption("Rust repos with open 'good first issue', 'help wanted', or 'bounty' labels.")

    issues_df = load_contributable_issues()
    if issues_df.is_empty():
        rust_repos = load_rust_repos()
        if rust_repos.is_empty():
            st.warning("No Rust repo data found. Run `python scrape_stacks.py --all` first.")
        else:
            st.info("No Rust repos with contributable issues found yet.")
            st.dataframe(rust_repos.select([
                pl.col("company"),
                pl.col("repo_name"),
                pl.col("stars"),
                pl.col("good_first_issues"),
                pl.col("help_wanted"),
            ]).to_pandas(), use_container_width=True, hide_index=True)
        return

    col1, col2 = st.columns(2)
    min_stars = col1.number_input("Min stars", value=0, min_value=0, step=10)
    min_rust_pct = col2.number_input("Min Rust %", value=0.0, min_value=0.0, max_value=100.0, step=1.0)

    filtered = issues_df.filter(
        (pl.col("stars") >= min_stars)
        & (pl.col("rust_pct") >= min_rust_pct)
    )

    label_filter = st.multiselect(
        "Must have label",
        ["good_first_issues", "help_wanted", "bounty", "rewarded"],
        default=["good_first_issues", "help_wanted"],
    )

    if label_filter:
        conditions = [pl.col(lbl) > 0 for lbl in label_filter]
        combined = conditions[0]
        for c in conditions[1:]:
            combined = combined | c
        filtered = filtered.filter(combined)

    st.metric("Rust repos with contributable issues", filtered.height)

    total_gfi = filtered["good_first_issues"].sum()
    total_hw = filtered["help_wanted"].sum()
    total_bounty = filtered["bounty"].sum()

    col1, col2, col3 = st.columns(3)
    col1.metric("Total Good First Issues", total_gfi)
    col2.metric("Total Help Wanted", total_hw)
    col3.metric("Total Bounty Issues", total_bounty)

    display = filtered.select([
        pl.col("company").alias("Company"),
        pl.col("github_org").alias("GitHub Org"),
        pl.col("repo_name").alias("Repo"),
        pl.col("stars").alias("Stars"),
        pl.col("rust_pct").alias("Rust %"),
        pl.col("good_first_issues").alias("Good First Issue"),
        pl.col("help_wanted").alias("Help Wanted"),
        pl.col("bounty").alias("Bounty"),
        pl.col("rewarded").alias("Rewarded"),
    ]).sort("Stars", descending=True)

    st.dataframe(display.to_pandas(), use_container_width=True, hide_index=True)

    st.subheader("Issues by Company")
    by_company = filtered.group_by("company").agg([
        pl.col("repo_name").count().alias("repos"),
        pl.col("stars").max().alias("max_stars"),
        pl.col("good_first_issues").sum().alias("total_gfi"),
        pl.col("help_wanted").sum().alias("total_hw"),
        pl.col("bounty").sum().alias("total_bounty"),
    ]).sort("total_gfi", descending=True)

    st.dataframe(by_company.to_pandas(), use_container_width=True, hide_index=True)


def main():
    st.sidebar.title("YC OS Tech Stacks")
    st.sidebar.caption("Dashboard for Y Combinator open-source companies")

    page = st.sidebar.radio(
        "Navigate",
        ["Rust Companies", "Company Detail", "Compare Companies", "Contributable Issues"],
        label_visibility="collapsed",
    )

    st.sidebar.divider()

    try:
        companies = load_companies()
        rust = load_rust_companies()
        st.sidebar.metric("Companies in DB", companies.height)
        st.sidebar.metric("Rust Companies", rust.height)
    except Exception:
        st.sidebar.metric("Companies in DB", "-")
        st.sidebar.metric("Rust Companies", "-")

    if st.sidebar.button("Refresh Data"):
        st.cache_data.clear()
        st.rerun()

    if page == "Rust Companies":
        view_rust_overview()
    elif page == "Company Detail":
        view_company_detail()
    elif page == "Compare Companies":
        view_company_comparison()
    elif page == "Contributable Issues":
        view_contributable_issues()


if __name__ == "__main__":
    main()