"""
Executes all 12 production SQL queries in `sql/marketplace_retention_audit.sql`
against `data/olist_marketplace.sqlite`, exports real CSVs to `outputs/`,
writes `outputs/sql_audit_results.json`, and renders 4 publication-grade
diagnostic charts in `outputs/charts/`.
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Dict, List, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker as mtick
import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "data" / "olist_marketplace.sqlite"
SQL_PATH = PROJECT_ROOT / "sql" / "marketplace_retention_audit.sql"
OUTPUTS_DIR = PROJECT_ROOT / "outputs"
CHARTS_DIR = OUTPUTS_DIR / "charts"


def parse_sql_file(sql_text: str) -> List[Tuple[str, str, str]]:
    """Returns list of (query_id, title, sql_statement)."""
    pattern = re.compile(
        r"--\s*@query_id:\s*([a-zA-Z0-9_]+)\s*\n--\s*@title:\s*(.+?)\n(.*?)(?=(?:\n--\s*@query_id:)|\Z)",
        re.DOTALL,
    )
    queries: List[Tuple[str, str, str]] = []
    for match in pattern.finditer(sql_text):
        qid = match.group(1).strip()
        title = match.group(2).strip()
        stmt = match.group(3).strip()
        queries.append((qid, title, stmt))
    if len(queries) != 12:
        raise ValueError(f"Expected 12 SQL queries, parsed {len(queries)}")
    return queries


def apply_chart_theme() -> None:
    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": ["Segoe UI", "Arial", "DejaVu Sans"],
            "axes.edgecolor": "#CBD5E1",
            "axes.linewidth": 0.9,
            "axes.titlesize": 12.5,
            "axes.titleweight": "bold",
            "axes.labelsize": 10.5,
            "xtick.labelsize": 9.5,
            "ytick.labelsize": 9.5,
            "figure.facecolor": "#FFFFFF",
            "axes.facecolor": "#FFFFFF",
            "grid.color": "#E2E8F0",
            "grid.linestyle": "--",
            "grid.linewidth": 0.7,
            "text.parse_math": False,
        }
    )


def plot_funnel_gmv_leakage(q02: pd.DataFrame, q03: pd.DataFrame) -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.5, 6.4), gridspec_kw={"width_ratios": [1.35, 1.0]})
    fig.patch.set_facecolor("#FFFFFF")

    core = q02[q02["stage_num"] <= 7].copy()
    short_labels = [
        "1. Orders Placed",
        "2. Payment Approved",
        "3. Carrier Dispatched",
        "4. Delivered",
        "5. Buyer Reviewed",
        "6. Any Repeat (2+ Orders)",
        "7. True Return (>24h Later)",
    ]
    buyers = core["unique_buyers"].values
    pcts = core["pct_of_all_buyers"].values
    gmv_m = core["stage_gmv_brl"].values / 1e6

    colors = ["#1E3A8A", "#1D4ED8", "#2563EB", "#0284C7", "#0D9488", "#D97706", "#DC2626"]
    y_pos = np.arange(len(short_labels))

    bars = ax1.barh(y_pos, buyers, color=colors, height=0.62, edgecolor="none")
    ax1.invert_yaxis()
    ax1.set_yticks(y_pos)
    ax1.set_yticklabels(short_labels, fontweight="600", color="#0F172A")
    ax1.set_xlabel("Distinct Customers (customer_unique_id)", fontweight="600", color="#334155")
    ax1.set_title("A. Macro Buyer & GMV Funnel (96,096 Unique Buyers)", loc="left", color="#0F172A", pad=12)
    ax1.xaxis.set_major_formatter(mtick.StrMethodFormatter("{x:,.0f}"))
    ax1.grid(axis="x", alpha=0.8)
    ax1.set_xlim(0, buyers.max() * 1.36)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    for bar, b_cnt, pct, gmv in zip(bars, buyers, pcts, gmv_m):
        ax1.text(
            bar.get_width() + 1100,
            bar.get_y() + bar.get_height() / 2,
            f"{b_cnt:,.0f} ({pct:.2f}%)  |  R${gmv:.2f}M",
            va="center",
            ha="left",
            fontsize=9.2,
            fontweight="600",
            color="#0F172A",
        )

    # Leakage callout box on panel A
    leak = q02[q02["stage_num"] >= 8].set_index("stage_num")
    unavail_orders = int(leak.loc[8, "order_count"])
    unavail_gmv = leak.loc[8, "stage_gmv_brl"] / 1e3
    cancel_orders = int(leak.loc[9, "order_count"])
    cancel_gmv = leak.loc[9, "stage_gmv_brl"] / 1e3
    inflight_orders = int(leak.loc[10, "order_count"])
    inflight_gmv = leak.loc[10, "stage_gmv_brl"] / 1e3

    ax1.text(
        0.98,
        0.04,
        (
            "Pre-Delivery GMV Leakage:\n"
            f"• Stockout ('unavailable'): {unavail_orders:,} orders (R${unavail_gmv:,.0f}K)\n"
            f"• Canceled orders: {cancel_orders:,} orders (R${cancel_gmv:,.0f}K)\n"
            f"• Uncompleted in-flight: {inflight_orders:,} orders (R${inflight_gmv:,.0f}K)"
        ),
        transform=ax1.transAxes,
        ha="right",
        va="bottom",
        fontsize=8.8,
        color="#7F1D1D",
        bbox=dict(boxstyle="round,pad=0.5", facecolor="#FEF2F2", edgecolor="#FCA5A5", lw=1.0),
    )

    # Panel B: Q03 Seller Dispatch SLA vs Carrier Transit Attribution
    fault_labels = [
        "Clean Fulfillment\n(Seller & Carrier On-Time)",
        "Carrier Absorbed\nSeller Late Handoff",
        "Pure Carrier /\nLast-Mile Delay",
        "Compounded Breach\n(Seller + Carrier Late)",
    ]
    x_pos = np.arange(len(q03))
    one_star = q03["one_star_rate_pct"].values
    shares = q03["share_of_delivered_pct"].values
    orders_n = q03["delivered_orders"].values

    bar_colors = ["#10B981", "#F59E0B", "#EF4444", "#991B1B"]
    b2 = ax2.bar(x_pos, one_star, color=bar_colors, width=0.56)
    ax2.set_xticks(x_pos)
    ax2.set_xticklabels(fault_labels, fontsize=8.8, fontweight="600", color="#0F172A")
    ax2.set_ylabel("1-Star Review Rate (%)", fontweight="600", color="#334155")
    ax2.set_title("B. 1-Star Detractor Spike by Fulfillment Fault", loc="left", color="#0F172A", pad=12)
    ax2.set_ylim(0, max(one_star) * 1.25)
    ax2.grid(axis="y", alpha=0.8)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    for bar, rate, sh, cnt in zip(b2, one_star, shares, orders_n):
        ax2.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + 1.0,
            f"{rate:.1f}% 1-Star\n({cnt:,} | {sh:.1f}%)",
            ha="center",
            va="bottom",
            fontsize=8.7,
            fontweight="600",
            color="#0F172A",
        )

    fig.suptitle(
        "Olist Marketplace Retention Audit: The 97% Single-Order Cliff & SLA Leakage",
        fontsize=14.5,
        fontweight="bold",
        color="#0F172A",
        y=0.99,
    )
    plt.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(CHARTS_DIR / "funnel_gmv_leakage.png", dpi=220)
    plt.close(fig)


def plot_eta_breach_and_passive_churn(q04: pd.DataFrame, q06: pd.DataFrame) -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.5, 6.3), gridspec_kw={"width_ratios": [1.15, 1.15]})

    buckets = [
        "Early\n(>3d early)",
        "On-Time\n(0 to 3d early)",
        "Late\n(1-3 days)",
        "Late\n(4-7 days)",
        "Late >7d\n(Severe Breach)",
    ]
    x = np.arange(len(q04))
    one_star = q04["one_star_review_rate_pct"].values
    rep_rate = q04["repeat_rate_any_pct"].values
    buyer_cnts = q04["first_time_buyers"].values

    bars = ax1.bar(x, one_star, width=0.52, color=["#0EA5E9", "#38BDF8", "#F59E0B", "#EA580C", "#DC2626"], label="1-Star Review Rate (%)")
    ax1.set_xticks(x)
    ax1.set_xticklabels(buckets, fontweight="600", color="#0F172A")
    ax1.set_ylabel("1-Star Detractor Rate (%)", fontweight="600", color="#B91C1C")
    ax1.set_ylim(0, max(one_star) * 1.24)
    ax1.grid(axis="y", alpha=0.75)
    ax1.spines["top"].set_visible(False)

    for bar, rate, cnt in zip(bars, one_star, buyer_cnts):
        ax1.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + 1.1,
            f"{rate:.1f}%\n(n={cnt:,})",
            ha="center",
            va="bottom",
            fontsize=8.5,
            fontweight="600",
            color="#7F1D1D",
        )

    ax1_t = ax1.twinx()
    ax1_t.plot(x, rep_rate, color="#0F172A", marker="o", linewidth=2.4, markersize=7.5, label="Repeat Purchase Rate (%)")
    ax1_t.set_ylabel("Subsequent Repeat Buyer Rate (%)", fontweight="600", color="#0F172A")
    ax1_t.set_ylim(0, max(rep_rate) * 1.65)
    ax1_t.spines["top"].set_visible(False)

    for xi, rr in zip(x, rep_rate):
        ax1_t.annotate(
            f"{rr:.2f}%",
            (xi, rr),
            textcoords="offset points",
            xytext=(0, 9),
            ha="center",
            fontsize=8.8,
            fontweight="bold",
            color="#0F172A",
            bbox=dict(boxstyle="round,pad=0.18", facecolor="#F8FAFC", edgecolor="#CBD5E1"),
        )

    ax1.set_title("A. ETA Breach Triggers 1-Star Explosion & Repeat Drop", loc="left", color="#0F172A", pad=12)

    # Panel B: Q06 Satisfied-but-Silent Passive Churn Paradox
    q06_sorted = q06.copy()
    quad_labels = [
        "5-Star + On-Time",
        "4-Star + On-Time",
        "1-3 Star + On-Time",
        "4-5 Star + Late",
        "1-3 Star + Late (SLA Burn)",
        "Unreviewed Delivered",
    ]
    y = np.arange(len(q06_sorted))
    churn_share = q06_sorted["share_of_total_marketplace_churn_pct"].values
    churn_rate = q06_sorted["one_and_done_churn_rate_pct"].values
    seg_buyers = q06_sorted["first_order_buyers"].values

    q_colors = ["#0284C7", "#0EA5E9", "#64748B", "#F59E0B", "#DC2626", "#94A3B8"]
    b_right = ax2.barh(y, churn_share, color=q_colors, height=0.58)
    ax2.invert_yaxis()
    ax2.set_yticks(y)
    ax2.set_yticklabels(quad_labels, fontweight="600", color="#0F172A")
    ax2.set_xlabel("Share of Total Marketplace Single-Order Churn (%)", fontweight="600", color="#334155")
    ax2.set_title("B. The 'Satisfied-but-Silent' Passive Churn Paradox", loc="left", color="#0F172A", pad=12)
    ax2.set_xlim(0, max(churn_share) * 1.48)
    ax2.grid(axis="x", alpha=0.75)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    for bar, sh, cr, nb in zip(b_right, churn_share, churn_rate, seg_buyers):
        ax2.text(
            bar.get_width() + 0.8,
            bar.get_y() + bar.get_height() / 2,
            f"{sh:.1f}% of all churn  |  {cr:.2f}% one-and-done (n={nb:,})",
            va="center",
            ha="left",
            fontsize=8.7,
            fontweight="600",
            color="#0F172A",
        )

    happy_row = q06_sorted.iloc[0]
    ax2.text(
        0.99,
        0.46,
        (
            f"Core PM Insight:\n"
            f"{happy_row['one_and_done_churn_rate_pct']:.2f}% of 5-Star On-Time buyers ({int(happy_row['one_and_done_buyers']):,})\n"
            f"still never place a 2nd order — accounting for {happy_row['share_of_total_marketplace_churn_pct']:.1f}%\n"
            f"of all churn. Logistics fixes alone cannot solve passive churn."
        ),
        transform=ax2.transAxes,
        ha="right",
        va="center",
        fontsize=8.4,
        color="#0C4A6E",
        bbox=dict(boxstyle="round,pad=0.48", facecolor="#F0F9FF", edgecolor="#7DD3FC", lw=1.0),
    )

    fig.suptitle(
        "Root-Cause Diagnosis: Active Detractor Churn (ETA Breach) vs. Passive Habit Churn",
        fontsize=14.2,
        fontweight="bold",
        color="#0F172A",
        y=0.99,
    )
    plt.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(CHARTS_DIR / "eta_breach_vs_rating_and_repeat.png", dpi=220)
    plt.close(fig)


def plot_cohort_retention_heatmap(q07: pd.DataFrame, q08: pd.DataFrame) -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(16.0, 7.2), gridspec_kw={"width_ratios": [1.45, 1.0]})

    cols = [
        "m0_same_month_repeat_pct",
        "m1_retention_pct",
        "m2_retention_pct",
        "m3_retention_pct",
        "m4_retention_pct",
        "m5_retention_pct",
        "m6_retention_pct",
    ]
    col_labels = ["M+0\n(Same Mo)", "M+1", "M+2", "M+3", "M+4", "M+5", "M+6"]
    mat = q07[cols].to_numpy(dtype=float)

    masked_mat = np.ma.masked_invalid(mat)
    cmap = plt.cm.YlGnBu.copy()
    cmap.set_bad(color="#F1F5F9")

    im = ax1.imshow(masked_mat, aspect="auto", cmap=cmap, vmin=0.0, vmax=max(1.2, np.nanmax(mat)))
    ax1.set_xticks(np.arange(len(col_labels)))
    ax1.set_xticklabels(col_labels, fontweight="600", color="#0F172A")
    y_labels = [f"{r['cohort_ym']}  (n={int(r['cohort_size_m0']):,})" for _, r in q07.iterrows()]
    ax1.set_yticks(np.arange(len(y_labels)))
    ax1.set_yticklabels(y_labels, fontsize=8.7, fontweight="600", color="#0F172A")
    ax1.set_title("A. Monthly First-Purchase Cohort Retention (% Active Buyers, M+0..M+6)", loc="left", color="#0F172A", pad=12)

    vmax_val = max(1.2, np.nanmax(mat))
    for i in range(mat.shape[0]):
        for j in range(mat.shape[1]):
            val = mat[i, j]
            if np.isnan(val):
                ax1.text(j, i, "—", ha="center", va="center", fontsize=8.0, color="#94A3B8")
            else:
                txt_color = "#FFFFFF" if val > 0.62 * vmax_val else "#0F172A"
                ax1.text(j, i, f"{val:.2f}%", ha="center", va="center", fontsize=8.1, fontweight="600", color=txt_color)

    cbar = fig.colorbar(im, ax=ax1, fraction=0.032, pad=0.02)
    cbar.set_label("Monthly Cohort Repeat Active %", fontsize=9.0, color="#334155")

    # Panel B: Q08 Inter-purchase Latency & Same-Category Loyalty
    short_win = [
        "<24h\n(Split Cart)",
        "Days 1-7",
        "Days 8-21",
        "Days 22-45\n(Target Window)",
        "Days 46-90",
        "Days 91-180",
        "Days >180",
    ]
    w_x = np.arange(len(q08))
    orders_2nd = q08["second_orders"].values
    same_cat = q08["same_category_repeat_pct"].values

    w_colors = ["#94A3B8", "#38BDF8", "#0284C7", "#2563EB", "#1D4ED8", "#4F46E5", "#6366F1"]
    b_lat = ax2.bar(w_x, orders_2nd, color=w_colors, width=0.56)
    ax2.set_xticks(w_x)
    ax2.set_xticklabels(short_win, fontsize=8.4, fontweight="600", color="#0F172A")
    ax2.set_ylabel("2nd Delivered Orders (Count)", fontweight="600", color="#1E3A8A")
    ax2.set_ylim(0, max(orders_2nd) * 1.28)
    ax2.grid(axis="y", alpha=0.75)
    ax2.spines["top"].set_visible(False)

    for bar, cnt in zip(b_lat, orders_2nd):
        ax2.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + 14,
            f"{cnt:,}",
            ha="center",
            va="bottom",
            fontsize=8.6,
            fontweight="bold",
            color="#0F172A",
        )

    ax2_t = ax2.twinx()
    ax2_t.plot(w_x, same_cat, color="#D97706", marker="s", linewidth=2.2, markersize=6.5)
    ax2_t.set_ylabel("Same-Category Repeat Loyalty (%)", fontweight="600", color="#B45309")
    ax2_t.set_ylim(0, 100)
    ax2_t.spines["top"].set_visible(False)

    for xi, sc in zip(w_x, same_cat):
        ax2_t.annotate(
            f"{sc:.0f}%",
            (xi, sc),
            textcoords="offset points",
            xytext=(0, 8),
            ha="center",
            fontsize=8.2,
            fontweight="bold",
            color="#92400E",
        )

    ax2.set_title("B. Repeat Order Timing & Same-Category Persistence", loc="left", color="#0F172A", pad=12)

    fig.suptitle(
        "Cohort Retention Flatline (<0.55%/Mo) & Inter-Purchase Timing Justification for Day 21-30 Trigger",
        fontsize=13.8,
        fontweight="bold",
        color="#0F172A",
        y=0.99,
    )
    plt.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(CHARTS_DIR / "cohort_retention_heatmap.png", dpi=220)
    plt.close(fig)


def plot_category_repeat_unit_economics(q09: pd.DataFrame, q05: pd.DataFrame) -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(16.0, 6.8), gridspec_kw={"width_ratios": [1.35, 1.0]})

    # Scatter of categories (>=1000 buyers for readability, showing all >=500 as points)
    df = q09.copy()
    x_rep = df["repeat_rate_any_pct"].values
    y_net = df["net_margin_after_r15_blanket_coupon_brl"].values
    sizes = np.clip(df["first_order_buyers"].values / 16.0, 45, 520)

    point_colors = [
        "#059669" if (r >= 3.0 and m >= 0) else ("#D97706" if r >= 3.0 else "#DC2626")
        for r, m in zip(x_rep, y_net)
    ]

    ax1.axhline(0, color="#0F172A", linestyle="--", linewidth=1.2, alpha=0.8)
    ax1.axvline(3.0, color="#2563EB", linestyle=":", linewidth=1.2, alpha=0.85)
    ax1.scatter(x_rep, y_net, s=sizes, c=point_colors, alpha=0.82, edgecolors="#0F172A", linewidth=0.8)

    # Label top volume & illustrative categories without clutter
    top_to_label = df.sort_values("first_order_buyers", ascending=False).head(13)["first_order_category"].tolist()
    extra_extremes = df.sort_values("repeat_rate_any_pct", ascending=False).head(3)["first_order_category"].tolist()
    label_set = set(top_to_label + extra_extremes)

    # Custom non-overlapping offsets for key categories
    custom_offsets = {
        "bed_bath_table": (-26, -15),
        "furniture_decor": (7, 6),
        "sports_leisure": (8, 5),
        "computers_accessories": (8, 4),
        "garden_tools": (-68, -4),
        "health_beauty": (-68, 7),
        "perfumery": (8, -8),
        "electronics": (7, -3),
    }

    for _, row in df.iterrows():
        cat = row["first_order_category"]
        if cat in label_set or cat == "electronics":
            offset = custom_offsets.get(cat, (5, 4))
            ax1.annotate(
                cat.replace("_", " "),
                (row["repeat_rate_any_pct"], row["net_margin_after_r15_blanket_coupon_brl"]),
                textcoords="offset points",
                xytext=offset,
                fontsize=8.0,
                fontweight="600",
                color="#0F172A",
            )

    ax1.set_xlabel("Category Repeat-Buyer Rate (%)", fontweight="600", color="#334155")
    ax1.set_ylabel("Net Take-Rate Margin After Blanket R$15 Coupon (BRL)", fontweight="600", color="#334155")
    ax1.set_title("A. Why Blanket R$15 Coupons Bleed Margin (14% Take Rate vs R$15 Voucher)", loc="left", color="#0F172A", pad=12)
    ax1.grid(True, alpha=0.7)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    neg_cats = int((df["net_margin_after_r15_blanket_coupon_brl"] < 0).sum())
    tot_cats = len(df)
    ax1.text(
        0.03,
        0.96,
        (
            f"{neg_cats} of {tot_cats} major categories have\n"
            "NEGATIVE single-order net margin\n"
            "under an unbundled R$15 voucher.\n"
            "-> Enforce Min-Basket >= R$120!"
        ),
        transform=ax1.transAxes,
        ha="left",
        va="top",
        fontsize=8.7,
        fontweight="600",
        color="#7F1D1D",
        bbox=dict(boxstyle="round,pad=0.45", facecolor="#FEF2F2", edgecolor="#FCA5A5"),
    )

    # Panel B: Q05 Freight-to-Item-Price Ratio Shock
    f_labels = [
        "<=10%\nFreight",
        "10-20%\nFreight",
        "20-35%\nFreight",
        "35-50%\nShock",
        ">50%\nExtreme",
    ]
    fx = np.arange(len(q05))
    f_buyers = q05["share_of_buyers_pct"].values
    f_basket = q05["avg_item_basket_brl"].values
    f_rep = q05["true_return_gt24h_rate_pct"].values

    b_f = ax2.bar(fx, f_buyers, color=["#0284C7", "#0EA5E9", "#38BDF8", "#F59E0B", "#EF4444"], width=0.54)
    ax2.set_xticks(fx)
    ax2.set_xticklabels(f_labels, fontweight="600", color="#0F172A")
    ax2.set_ylabel("Share of All First-Time Buyers (%)", fontweight="600", color="#334155")
    ax2.set_ylim(0, max(f_buyers) * 1.32)
    ax2.grid(axis="y", alpha=0.75)
    ax2.spines["top"].set_visible(False)

    for bar, sh, bsk in zip(b_f, f_buyers, f_basket):
        ax2.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + 0.8,
            f"{sh:.1f}%\n(Avg R${bsk:.0f})",
            ha="center",
            va="bottom",
            fontsize=8.4,
            fontweight="600",
            color="#0F172A",
        )

    ax2_t = ax2.twinx()
    ax2_t.plot(fx, f_rep, color="#0F172A", marker="o", linewidth=2.3, markersize=7)
    ax2_t.set_ylabel("True Return (>24h) Repeat Rate (%)", fontweight="600", color="#0F172A")
    ax2_t.set_ylim(0, max(f_rep) * 1.6)
    ax2_t.spines["top"].set_visible(False)

    for xi, rr in zip(fx, f_rep):
        ax2_t.annotate(
            f"{rr:.2f}%",
            (xi, rr),
            textcoords="offset points",
            xytext=(0, 8),
            ha="center",
            fontsize=8.5,
            fontweight="bold",
            color="#0F172A",
        )

    ax2.set_title("B. Low-Ticket Freight Burden (>35% Shipping Ratio on <R$50 Items)", loc="left", color="#0F172A", pad=12)

    fig.suptitle(
        "Unit-Economics Proof: Category Propensity Gating & Min-Basket Freight Bundling",
        fontsize=14.2,
        fontweight="bold",
        color="#0F172A",
        y=0.99,
    )
    plt.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(CHARTS_DIR / "category_repeat_unit_economics.png", dpi=220)
    plt.close(fig)


def main() -> int:
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    CHARTS_DIR.mkdir(parents=True, exist_ok=True)

    charts_only = "--charts-only" in sys.argv
    results_dfs: Dict[str, pd.DataFrame] = {}

    if charts_only and (OUTPUTS_DIR / "sql_audit_results.json").exists():
        for csv_path in OUTPUTS_DIR.glob("q*.csv"):
            results_dfs[csv_path.stem] = pd.read_csv(csv_path)
    else:
        sql_text = SQL_PATH.read_text(encoding="utf-8")
        queries = parse_sql_file(sql_text)

        conn = sqlite3.connect(DB_PATH)
        audit_payload: Dict[str, object] = {"queries": {}}

        print(f"Executing {len(queries)} SQL audit queries on {DB_PATH.name}...")
        for qid, title, stmt in queries:
            t0 = time.perf_counter()
            df = pd.read_sql_query(stmt, conn)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

            csv_out = OUTPUTS_DIR / f"{qid}.csv"
            df.to_csv(csv_out, index=False)
            results_dfs[qid] = df
            audit_payload["queries"][qid] = {
                "title": title,
                "elapsed_ms": elapsed_ms,
                "row_count": int(len(df)),
                "columns": list(df.columns),
                "sql": stmt,
                "rows": json.loads(df.to_json(orient="records")),
            }
            print(f"  [OK] {qid:<46} -> {len(df):>3} rows ({elapsed_ms:>6.1f} ms)")

        conn.close()

        json_out = OUTPUTS_DIR / "sql_audit_results.json"
        json_out.write_text(json.dumps(audit_payload, indent=2), encoding="utf-8")
        print(f"Saved consolidated JSON results -> {json_out}")

    apply_chart_theme()
    plot_funnel_gmv_leakage(
        results_dfs["q02_macro_order_to_repeat_funnel"],
        results_dfs["q03_seller_dispatch_sla_bottlenecks"],
    )
    plot_eta_breach_and_passive_churn(
        results_dfs["q04_eta_breach_vs_rating_and_repeat"],
        results_dfs["q06_satisfied_but_silent_passive_churn"],
    )
    plot_cohort_retention_heatmap(
        results_dfs["q07_monthly_cohort_retention_matrix"],
        results_dfs["q08_interpurchase_timing_and_habit_curve"],
    )
    plot_category_repeat_unit_economics(
        results_dfs["q09_category_repeat_propensity_unit_economics"],
        results_dfs["q05_freight_ratio_shock_on_repeat"],
    )
    print("Generated all 4 publication-grade charts in outputs/charts/.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
