"""ETL test cases TC-E1..TC-E8 for src/etl/transform_raw_data.py.

Runs the ETL twice on the full raw data plus once on a small broken copy, and checks the output.
Everything is written to a temporary folder that is deleted at the end; data/raw and
data/processed are only read. No database is needed: TC-E2 checks the output only, the
database column types still need the SQL check.

Usage (from any folder):
    python tests/etl/run_etl_tests.py
Takes about 10 minutes and needs about 12 GB of RAM and 7 GB of free disk.
"""
import hashlib
import logging
import re
import shutil
import sys
import tempfile
from pathlib import Path

import pandas as pd

PROJECT = Path(__file__).resolve().parents[2]
RAW = PROJECT / "data" / "raw"
sys.path.insert(0, str(PROJECT / "src" / "etl"))
import transform_raw_data as etl  # noqa: E402

results = []


def record(tc: str, name: str, ok: bool, detail: str) -> None:
    results.append((tc, name, ok, detail))
    print(f"\n>>> {tc} {name}: {'PASS' if ok else 'FAIL'} - {detail}\n", flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def check_output(out: Path) -> None:
    """TC-E1 to TC-E6 on the CSV files of one full run."""
    # TC-E1 leading zeros kept
    art = pd.read_csv(out / "article.csv", dtype=str, usecols=["article_id"])["article_id"]
    con_ids = pd.read_csv(out / "contains.csv", dtype={"article_id": "category"}, usecols=["article_id"])["article_id"]
    bad1 = int((art.str.len() != 10).sum()) + int((con_ids.cat.categories.str.len() != 10).sum())
    record("TC-E1", "Leading zeros kept", bad1 == 0,
           f"{len(art):,} article ids, {bad1} not 10 characters; e.g. {art.iloc[0]}")

    # TC-E2 data types (no database here: check the output fits the schema types)
    schema = (PROJECT / "sql" / "schema" / "01_operational_schema.sql").read_text(encoding="utf-8")
    declared = all(re.search(p, schema) for p in (r"\bt_dat\s+DATE\b", r"\bage\s+SMALLINT\b",
                                                   r"\bfn\s+BOOLEAN\b", r"\bactive\s+BOOLEAN\b"))
    tx = pd.read_csv(out / "transaction.csv", dtype=str)
    cu = pd.read_csv(out / "customer.csv", dtype=str, keep_default_na=False)
    dates_ok = bool(tx["t_dat"].str.fullmatch(r"\d{4}-\d{2}-\d{2}").all()
                    and pd.to_datetime(tx["t_dat"], format="%Y-%m-%d", errors="coerce").notna().all())
    ages_ok = bool(cu["age"].str.fullmatch(r"\d{1,3}|").all())
    flags_ok = bool(cu["fn"].isin(["True", "False", ""]).all() and cu["active"].isin(["True", "False", ""]).all())
    record("TC-E2", "Data types (output only)", declared and dates_ok and ages_ok and flags_ok,
           f"schema declares DATE/SMALLINT/BOOLEAN: {declared}; t_dat all YYYY-MM-DD dates: {dates_ok}; "
           f"age all whole numbers or empty: {ages_ok}; fn/active all True/False/empty: {flags_ok}. "
           "Database column types still need the SQL check.")

    # TC-E3 valid values only
    age = pd.to_numeric(cu["age"], errors="coerce")  # empty -> NaN (NULL), not checked
    con = pd.read_csv(out / "contains.csv", usecols=["transaction_id", "price", "quantity"],
                      dtype={"transaction_id": "category"})
    bad_age = int((~age.dropna().between(0, 120)).sum())
    bad_channel = int((~tx["sales_channel_id"].isin(["1", "2"])).sum())
    bad_price = int((con["price"] < 0).sum())
    record("TC-E3", "Valid values only", bad_age == bad_channel == bad_price == 0,
           f"age outside 0-120: {bad_age}, channel not 1/2: {bad_channel}, negative price: {bad_price}")

    # TC-E4 no orphans
    orphan_cust = int((~tx["customer_id"].isin(cu["customer_id"])).sum())
    orphan_art = int((~con_ids.cat.categories.isin(art)).sum())
    orphan_tx = int((~con["transaction_id"].cat.categories.isin(tx["transaction_id"])).sum())
    record("TC-E4", "No orphans", orphan_cust == orphan_art == orphan_tx == 0,
           f"transactions with unknown customer: {orphan_cust}, contains with unknown article: {orphan_art}, "
           f"contains with unknown transaction: {orphan_tx}")

    # TC-E5 no item lost / TC-E6 revenue preserved
    src_price = pd.read_csv(RAW / "transactions_train.csv", usecols=["price"])["price"]
    total_qty = int(con["quantity"].sum())
    record("TC-E5", "No item lost", total_qty == len(src_price),
           f"sum(quantity) = {total_qty:,}, source rows = {len(src_price):,} (the run log shows how many cleaning dropped)")
    src_rev, out_rev = float(src_price.sum()), float((con["price"] * con["quantity"]).sum())
    record("TC-E6", "Revenue preserved", abs(out_rev - src_rev) < 0.001,
           f"source total {src_rev:,.6f}, output total {out_rev:,.6f}, difference {out_rev - src_rev:.6f}")


def check_repeatable(run1: Path, run2: Path) -> None:
    """TC-E8: two runs on the same input give identical files."""
    same = [n for n in etl.SCHEMA if sha256(run1 / f"{n}.csv") == sha256(run2 / f"{n}.csv")]
    processed = PROJECT / "data" / "processed"
    same_prev = [n for n in etl.SCHEMA if (processed / f"{n}.csv").exists()
                 and sha256(run1 / f"{n}.csv") == sha256(processed / f"{n}.csv")]
    record("TC-E8", "Repeatable run", len(same) == len(etl.SCHEMA),
           f"run 1 vs run 2: {len(same)}/{len(etl.SCHEMA)} files identical (transaction_id included); "
           f"vs the existing output in data/processed: {len(same_prev)}/{len(etl.SCHEMA)} identical")


def check_validation_blocks(tmp: Path) -> None:
    """TC-E7: on a small copy of the data, an unbroken copy passes and a broken one writes nothing."""
    sample, broken, out = tmp / "sample_raw", tmp / "broken_raw", tmp / "out7"
    for d in (sample, broken):
        d.mkdir()
    t = pd.read_csv(RAW / "transactions_train.csv", dtype=str, nrows=50_000)
    a = pd.read_csv(RAW / "articles.csv", dtype=str)
    c = pd.read_csv(RAW / "customers.csv", dtype=str)
    c = c[c["customer_id"].isin(t["customer_id"])]
    for d in (sample, broken):
        t.to_csv(d / "transactions_train.csv", index=False)
        c.to_csv(d / "customers.csv", index=False)
    a.to_csv(sample / "articles.csv", index=False)
    victim = t["article_id"].iloc[0]
    a.loc[a["article_id"] == victim, "index_code"] = ""  # break one rule: missing index_code
    a.to_csv(broken / "articles.csv", index=False)

    real_raw = etl.RAW_DIR
    try:
        etl.RAW_DIR = sample
        etl.run(out, 90)  # control: the unbroken copy must pass
        control_ok = len(list(out.glob("*.csv"))) == len(etl.SCHEMA)
        etl.RAW_DIR = broken
        try:
            etl.run(out, 90)
            stopped, message = False, "run finished without an error"
        except SystemExit as e:
            lines = str(e).splitlines()
            stopped, message = True, lines[0] + " | " + "; ".join(s.strip() for s in lines[1:])
    finally:
        etl.RAW_DIR = real_raw
    left = sorted(p.name for p in out.glob("*.csv"))
    record("TC-E7", "Validation blocks bad output", control_ok and stopped and not left,
           f"control copy passed: {control_ok}; broken copy (article {victim} without index_code) stopped: "
           f"{stopped} ({message}); CSV files left in the output folder: {len(left)}")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    tmp = Path(tempfile.mkdtemp(prefix="etl_tests_"))
    try:
        run1, run2 = tmp / "run1", tmp / "run2"
        etl.run(run1, 90)
        check_output(run1)
        etl.run(run2, 90)
        check_repeatable(run1, run2)
        shutil.rmtree(run1)
        shutil.rmtree(run2)
        check_validation_blocks(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n===== SUMMARY (src/etl/transform_raw_data.py) =====")
    for tc, name, ok, detail in sorted(results):
        print(f"{tc}  {'PASS' if ok else 'FAIL'}  {name}: {detail}")
    failed = sum(not ok for _, _, ok, _ in results)
    print(f"{len(results) - failed}/{len(results)} test cases passed; temporary folder removed: {not tmp.exists()}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
