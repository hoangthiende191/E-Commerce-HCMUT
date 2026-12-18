"""Dashboard MV vs View test cases TC-D1..TC-D7 (based on dashboard_catalog sections).

Compares current star_schema.mv_* against original view definitions from
sql/schema/03_views.sql (cloned temporarily into orig_views_tmp, then dropped).
Does not require mv_sales_detail_2018/2019/2020.

Usage (from any folder):
    python tests/dashboard/run_dashboard_mv_tests.py
"""
import datetime
import decimal
import json
import os
import re
import sys
import uuid
from pathlib import Path

import psycopg2
from dotenv import load_dotenv

PROJECT = Path(__file__).resolve().parents[2]
VIEWS_SQL = PROJECT / "sql" / "schema" / "03_views.sql"
ORIG_SCHEMA = "orig_views_tmp"

load_dotenv(PROJECT / ".env")
load_dotenv(PROJECT / "web" / ".env")

results: list[tuple[str, str, bool, str]] = []


def record(tc: str, name: str, ok: bool, detail: str) -> None:
    results.append((tc, name, ok, detail))
    formatted = detail.replace(" | ", "\n  - ")
    print(f"\n>>> {tc} {name}: {'PASS' if ok else 'FAIL'}\n  - {formatted}\n", flush=True)


def get_conn():
    dsn = os.getenv("DATABASE_URL") or os.getenv("PG_DSN")
    if dsn:
        conn = psycopg2.connect(dsn)
    else:
        conn = psycopg2.connect(
            host=os.getenv("DB_HOST", "127.0.0.1"),
            port=int(os.getenv("DB_PORT", "5432")),
            dbname=os.getenv("DB_NAME", "ecommerce"),
            user=os.getenv("DB_USER", "postgres"),
            password=os.getenv("DB_PASSWORD", "postgres"),
            sslmode=os.getenv("DB_SSLMODE", "prefer"),
        )
    conn.autocommit = True
    return conn


def split_view_definitions(sql_text: str) -> dict[str, str]:
    pattern = re.compile(
        r"CREATE\s+OR\s+REPLACE\s+VIEW\s+star_schema\.(vw_[a-z0-9_]+)\s+AS\s+(.*?);",
        re.IGNORECASE | re.DOTALL,
    )
    return {m.group(1): m.group(2).strip() for m in pattern.finditer(sql_text)}


def norm_val(v):
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (datetime.date, datetime.datetime)):
        return v.isoformat()
    if isinstance(v, uuid.UUID):
        return str(v)
    return v


def cell_accuracy(a, b, rel_tol: float = 1e-6) -> tuple[bool, float]:
    a, b = norm_val(a), norm_val(b)
    if a is None and b is None:
        return True, 100.0
    if a is None or b is None:
        return False, 0.0
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        diff = abs(float(a) - float(b))
        denom = max(abs(float(a)), 1e-9)
        if diff <= rel_tol * denom:
            return True, 100.0
        return False, max(0.0, (1.0 - diff / denom) * 100.0)
    ok = a == b
    return ok, (100.0 if ok else 0.0)


def compare_pair(cur, vw_name: str, mv_name: str, heavy_detail: bool = False) -> dict:
    cur.execute(f'SELECT COUNT(*) FROM "{ORIG_SCHEMA}"."{vw_name}"')
    cnt_v = int(cur.fetchone()[0])
    cur.execute(f'SELECT COUNT(*) FROM star_schema."{mv_name}"')
    cnt_m = int(cur.fetchone()[0])

    cur.execute(
        f"""
        SELECT COUNT(*) FROM (
            (SELECT * FROM "{ORIG_SCHEMA}"."{vw_name}"
             EXCEPT ALL
             SELECT * FROM star_schema."{mv_name}")
            UNION ALL
            (SELECT * FROM star_schema."{mv_name}"
             EXCEPT ALL
             SELECT * FROM "{ORIG_SCHEMA}"."{vw_name}")
        ) AS d
        """
    )
    diff_rows = int(cur.fetchone()[0])

    if cnt_v == cnt_m and diff_rows == 0:
        return {"cnt_v": cnt_v, "cnt_m": cnt_m, "diff_rows": 0, "acc_pct": 100.0, "exact_pct": 100.0}

    if heavy_detail:
        denom = max(cnt_v + cnt_m, 1)
        acc_pct = max(0.0, (1.0 - diff_rows / denom) * 100.0)
        return {"cnt_v": cnt_v, "cnt_m": cnt_m, "diff_rows": diff_rows, "acc_pct": acc_pct, "exact_pct": 0.0}

    cur.execute(f'SELECT * FROM "{ORIG_SCHEMA}"."{vw_name}"')
    rv = cur.fetchall()
    cur.execute(f'SELECT * FROM star_schema."{mv_name}"')
    rm = cur.fetchall()

    sv = sorted([[norm_val(x) for x in r] for r in rv], key=lambda r: json.dumps(r, default=str))
    sm = sorted([[norm_val(x) for x in r] for r in rm], key=lambda r: json.dumps(r, default=str))
    max_r = max(len(sv), len(sm))
    ncols = max(len(sv[0]) if sv else 0, len(sm[0]) if sm else 0, 1)

    exact_cells = 0
    acc_sum = 0.0
    for i in range(max_r):
        ra = sv[i] if i < len(sv) else [None] * ncols
        rb = sm[i] if i < len(sm) else [None] * ncols
        for j in range(ncols):
            ex, sc = cell_accuracy(ra[j], rb[j])
            if ex:
                exact_cells += 1
            acc_sum += sc

    total = max_r * ncols
    return {
        "cnt_v": cnt_v,
        "cnt_m": cnt_m,
        "diff_rows": diff_rows,
        "exact_pct": exact_cells * 100.0 / total,
        "acc_pct": acc_sum / total,
    }


def check_pairs(cur, tc: str, name: str, pairs: list[tuple[str, str]], min_acc: float = 99.9999, heavy_detail: bool = False) -> None:
    metrics = []
    parts = []
    all_ok = True
    for vw, mv in pairs:
        m = compare_pair(cur, vw, mv, heavy_detail=heavy_detail)
        metrics.append(m)
        ok_pair = (m["cnt_v"] == m["cnt_m"]) and (m["diff_rows"] == 0) and (m["acc_pct"] >= min_acc)
        if not ok_pair:
            all_ok = False
        parts.append(f"{mv}: acc={m['acc_pct']:.4f}% (rows {m['cnt_v']}/{m['cnt_m']}, diff={m['diff_rows']})")
    avg_acc = sum(m["acc_pct"] for m in metrics) / max(len(metrics), 1)
    record(tc, name, all_ok, f"avg_acc={avg_acc:.4f}% | " + "; ".join(parts))


def main() -> None:
    view_defs = split_view_definitions(VIEWS_SQL.read_text(encoding="utf-8"))
    required_views = [
        "vw_sales_kpi", "vw_monthly_sales", "vw_sales_by_channel", "vw_daily_customer_trend",
        "vw_product_group_performance", "vw_product_type_performance", "vw_product_performance",
        "vw_customer_spending_by_segment", "vw_customer_spending",
        "vw_customer_product_group_preference", "vw_customer_product_preference",
        "vw_sales_detail",
    ]

    with get_conn() as conn:
        with conn.cursor() as cur:
            # TC-D1: Schema & view definitions ready
            missing = [v for v in required_views if v not in view_defs]
            cur.execute(f'CREATE SCHEMA IF NOT EXISTS "{ORIG_SCHEMA}"')
            try:
                for v in required_views:
                    if v in view_defs:
                        cur.execute(f'CREATE OR REPLACE VIEW "{ORIG_SCHEMA}"."{v}" AS {view_defs[v]}')
                record("TC-D1", "Original views loaded", not missing,
                       f"loaded {len(required_views) - len(missing)}/{len(required_views)} views; missing={missing}")

                # TC-D2: Sales overview (KPI, monthly, channel, daily)
                check_pairs(cur, "TC-D2", "Sales overview parity", [
                    ("vw_sales_kpi", "mv_sales_kpi"),
                    ("vw_monthly_sales", "mv_monthly_sales"),
                    ("vw_sales_by_channel", "mv_sales_by_channel"),
                    ("vw_daily_customer_trend", "mv_daily_customer_trend"),
                ])

                # TC-D3: Product performance (group, type, product)
                check_pairs(cur, "TC-D3", "Product performance parity", [
                    ("vw_product_group_performance", "mv_product_group_performance"),
                    ("vw_product_type_performance", "mv_product_type_performance"),
                    ("vw_product_performance", "mv_product_performance"),
                ])

                # TC-D4: Customer segments (segment + spending)
                check_pairs(cur, "TC-D4", "Customer segments parity", [
                    ("vw_customer_spending_by_segment", "mv_customer_spending_by_segment"),
                    ("vw_customer_spending", "mv_customer_spending"),
                ])

                # TC-D5: Customer preferences (group + product)
                check_pairs(cur, "TC-D5", "Customer preferences parity", [
                    ("vw_customer_product_group_preference", "mv_customer_product_group_preference"),
                    ("vw_customer_product_preference", "mv_customer_product_preference"),
                ])

                # TC-D6: Sales explorer base (vw_sales_detail <-> mv_sales_detail)
                check_pairs(cur, "TC-D6", "Sales explorer base parity", [
                    ("vw_sales_detail", "mv_sales_detail"),
                ], heavy_detail=True)

            finally:
                cur.execute(f'DROP SCHEMA IF EXISTS "{ORIG_SCHEMA}" CASCADE')

    print("\n===== SUMMARY (dashboard MV vs view) =====")
    for tc, name, ok, detail in sorted(results):
        formatted = detail.replace(" | ", "\n  - ")
        print(f"{tc}  {'PASS' if ok else 'FAIL'}  {name}\n  - {formatted}")
    failed = sum(not ok for _, _, ok, _ in results)
    print(f"{len(results) - failed}/{len(results)} test cases passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
