"""
Olist Brazilian E-Commerce Public Dataset Downloader & Normalized SQLite Builder.

Usage:
  1) Download raw CSVs from public mirrors:
     python data/download_olist.py --download-only
  2) Build normalized SQLite warehouse with indexes & schema manifest (offline/sandbox):
     python data/download_olist.py --build-sqlite
  3) Run full pipeline:
     python data/download_olist.py
"""

from __future__ import annotations

import argparse
import io
import json
import sqlite3
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Dict, List, Tuple

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = PROJECT_ROOT / "data" / "raw"
DB_PATH = PROJECT_ROOT / "data" / "olist_marketplace.sqlite"
MANIFEST_PATH = PROJECT_ROOT / "data" / "warehouse_manifest.json"

# Table name -> (csv_filename, expected_first_column, min_bytes)
TABLES: Dict[str, Tuple[str, str, int]] = {
    "orders": ("olist_orders_dataset.csv", "order_id", 5_000_000),
    "customers": ("olist_customers_dataset.csv", "customer_id", 4_000_000),
    "order_items": ("olist_order_items_dataset.csv", "order_id", 5_000_000),
    "order_payments": ("olist_order_payments_dataset.csv", "order_id", 2_000_000),
    "order_reviews": ("olist_order_reviews_dataset.csv", "review_id", 5_000_000),
    "products": ("olist_products_dataset.csv", "product_id", 1_000_000),
    "product_category_name_translation": (
        "product_category_name_translation.csv",
        "product_category_name",
        1_500,
    ),
    "sellers": ("olist_sellers_dataset.csv", "seller_id", 100_000),
}

GITHUB_BASE_MIRRORS: List[str] = [
    "https://raw.githubusercontent.com/olist/work-at-olist-data/master/datasets",
    "https://media.githubusercontent.com/media/olist/work-at-olist-data/master/datasets",
    "https://raw.githubusercontent.com/ankit-kothari/Olist_E-Commerce/main/Dataset",
    "https://raw.githubusercontent.com/puspita-saha/Olist-E-Commerce-Dataset-Analysis/main",
    "https://raw.githubusercontent.com/sowmya-s-nair/Olist-Ecommerce-Analytics/main/data",
]

KAGGLE_PUBLIC_ZIP_URL = (
    "https://www.kaggle.com/api/v1/datasets/download/olistbr/brazilian-ecommerce"
)

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) OlistPortfolioAudit/1.0"


def is_valid_csv(path: Path, expected_col: str, min_bytes: int) -> bool:
    if not path.exists() or path.stat().st_size < min_bytes:
        return False
    with path.open("rb") as f:
        head = f.read(256).decode("utf-8-sig", errors="replace").strip()
    if head.startswith("version https://git-lfs") or head.startswith("<!DOCTYPE"):
        return False
    first_line = head.splitlines()[0] if head else ""
    return expected_col in first_line


def fetch_bytes(url: str, timeout: int = 90) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def download_from_github_mirrors(filename: str, expected_col: str, min_bytes: int, dest: Path) -> bool:
    for base in GITHUB_BASE_MIRRORS:
        url = f"{base}/{filename}"
        try:
            data = fetch_bytes(url, timeout=60)
            if len(data) < min_bytes:
                continue
            head = data[:256].decode("utf-8-sig", errors="replace").strip()
            if head.startswith("version https://git-lfs") or head.startswith("<!DOCTYPE"):
                continue
            if expected_col not in head.splitlines()[0]:
                continue
            dest.write_bytes(data)
            print(f"  [OK] {filename} ({len(data):,} bytes) <- {url}")
            return True
        except Exception as exc:
            print(f"  [MISS] {url} ({exc})")
    return False


def download_missing_from_kaggle_zip(missing: List[Tuple[str, str, int]]) -> None:
    print(f"Attempting public archive fallback for {len(missing)} file(s): {KAGGLE_PUBLIC_ZIP_URL}")
    zip_bytes = fetch_bytes(KAGGLE_PUBLIC_ZIP_URL, timeout=180)
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        archive_names = {Path(name).name: name for name in zf.namelist()}
        for filename, expected_col, min_bytes in missing:
            if filename in archive_names:
                dest = RAW_DIR / filename
                dest.write_bytes(zf.read(archive_names[filename]))
                if is_valid_csv(dest, expected_col, min_bytes):
                    print(f"  [OK-ZIP] {filename} ({dest.stat().st_size:,} bytes)")


def download_all_csvs() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    missing: List[Tuple[str, str, int]] = []

    for table, (filename, expected_col, min_bytes) in TABLES.items():
        dest = RAW_DIR / filename
        if is_valid_csv(dest, expected_col, min_bytes):
            print(f"  [CACHED] {filename} ({dest.stat().st_size:,} bytes)")
            continue
        ok = download_from_github_mirrors(filename, expected_col, min_bytes, dest)
        if not ok:
            missing.append((filename, expected_col, min_bytes))

    if missing:
        download_missing_from_kaggle_zip(missing)

    still_missing = [
        fn for _, (fn, col, mb) in TABLES.items() if not is_valid_csv(RAW_DIR / fn, col, mb)
    ]
    if still_missing:
        raise RuntimeError(f"Failed to download valid CSVs for: {still_missing}")
    print("All 8 Olist relational CSV tables verified on disk.")


def build_sqlite_warehouse() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    if DB_PATH.exists():
        DB_PATH.unlink()

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")

    table_stats: Dict[str, Dict[str, object]] = {}

    for table, (filename, expected_col, min_bytes) in TABLES.items():
        csv_path = RAW_DIR / filename
        if not is_valid_csv(csv_path, expected_col, min_bytes):
            raise FileNotFoundError(f"Valid CSV missing at {csv_path}")

        df = pd.read_csv(csv_path, low_memory=False)
        # Normalize column names cleanly
        df.columns = [c.strip() for c in df.columns]
        df.to_sql(table, conn, if_exists="replace", index=False)

        table_stats[table] = {
            "source_csv": filename,
            "csv_bytes": csv_path.stat().st_size,
            "row_count": int(len(df)),
            "columns": list(df.columns),
        }
        print(f"  [SQLITE] Loaded {table:<35} -> {len(df):>7,} rows ({len(df.columns)} cols)")

    index_statements = [
        "CREATE INDEX idx_orders_order_id ON orders(order_id);",
        "CREATE INDEX idx_orders_customer_id ON orders(customer_id);",
        "CREATE INDEX idx_orders_status_purchase ON orders(order_status, order_purchase_timestamp);",
        "CREATE INDEX idx_customers_customer_id ON customers(customer_id);",
        "CREATE INDEX idx_customers_unique_id ON customers(customer_unique_id);",
        "CREATE INDEX idx_items_order_id ON order_items(order_id);",
        "CREATE INDEX idx_items_product_id ON order_items(product_id);",
        "CREATE INDEX idx_items_seller_id ON order_items(seller_id);",
        "CREATE INDEX idx_payments_order_id ON order_payments(order_id);",
        "CREATE INDEX idx_reviews_order_id ON order_reviews(order_id);",
        "CREATE INDEX idx_reviews_score ON order_reviews(review_score);",
        "CREATE INDEX idx_products_product_id ON products(product_id);",
        "CREATE INDEX idx_products_category ON products(product_category_name);",
        "CREATE INDEX idx_cat_trans_name ON product_category_name_translation(product_category_name);",
        "CREATE INDEX idx_sellers_seller_id ON sellers(seller_id);",
    ]
    for stmt in index_statements:
        conn.execute(stmt)
    conn.execute("ANALYZE;")
    conn.commit()

    # Query exact date boundaries & distinct entity counts for manifest
    cur = conn.cursor()
    date_bounds = cur.execute(
        """
        SELECT
            MIN(order_purchase_timestamp) AS min_purchase_ts,
            MAX(order_purchase_timestamp) AS max_purchase_ts,
            MIN(CASE WHEN order_status = 'delivered' THEN order_purchase_timestamp END) AS min_delivered_purchase_ts,
            MAX(CASE WHEN order_status = 'delivered' THEN order_purchase_timestamp END) AS max_delivered_purchase_ts,
            COUNT(*) AS total_orders,
            COUNT(DISTINCT customer_id) AS distinct_order_customer_ids
        FROM orders;
        """
    ).fetchone()

    unique_buyers = cur.execute(
        "SELECT COUNT(DISTINCT customer_unique_id) FROM customers;"
    ).fetchone()[0]

    manifest = {
        "database_path": str(DB_PATH.relative_to(PROJECT_ROOT)).replace("\\", "/"),
        "database_size_bytes": DB_PATH.stat().st_size,
        "date_range": {
            "min_order_purchase_timestamp": date_bounds[0],
            "max_order_purchase_timestamp": date_bounds[1],
            "min_delivered_purchase_timestamp": date_bounds[2],
            "max_delivered_purchase_timestamp": date_bounds[3],
        },
        "entity_counts": {
            "total_orders": date_bounds[4],
            "distinct_customer_ids": date_bounds[5],
            "distinct_customer_unique_ids": unique_buyers,
        },
        "tables": table_stats,
        "indexes_created": len(index_statements),
    }

    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    conn.close()
    print(f"SQLite warehouse built at {DB_PATH} ({DB_PATH.stat().st_size:,} bytes)")
    print(f"Manifest saved at {MANIFEST_PATH}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Download Olist CSVs and build SQLite DB.")
    parser.add_argument("--download-only", action="store_true", help="Only download raw CSVs.")
    parser.add_argument("--build-sqlite", action="store_true", help="Only build SQLite DB from local CSVs.")
    args = parser.parse_args()

    if args.download_only:
        download_all_csvs()
    elif args.build_sqlite:
        build_sqlite_warehouse()
    else:
        download_all_csvs()
        build_sqlite_warehouse()
    return 0


if __name__ == "__main__":
    sys.exit(main())
