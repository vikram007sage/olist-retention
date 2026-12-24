"""
Statistical Power, Sample Ratio Mismatch (SRM) & Unit-Economics ROI Model
for Olist's Two-Pronged Marketplace Retention Intervention.

Reads real baseline SQL metrics directly from `outputs/sql_audit_results.json`
and produces:
  - Exact two-proportion z-test sample sizes (alpha=0.05 two-sided, power=0.80)
  - Experiment runtime tables anchored on real 2018 monthly eligible volume
  - Chi-square Sample Ratio Mismatch (SRM) diagnostic check utility + test cases
  - Promo cannibalization & Net Contribution Margin sensitivity matrix proving
    when incremental take-rate > incentive cost (and why blanket coupons lose money)
  - Machine-readable JSON artifact at `outputs/ab_experiment_spec_results.json`
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Dict, List, Tuple

from scipy import stats

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SQL_RESULTS_PATH = PROJECT_ROOT / "outputs" / "sql_audit_results.json"
AB_OUTPUT_PATH = PROJECT_ROOT / "outputs" / "ab_experiment_spec_results.json"


def two_proportion_sample_size(
    p_control: float,
    p_treatment: float,
    alpha: float = 0.05,
    power: float = 0.80,
    allocation_ratio: float = 1.0,
) -> Dict[str, float]:
    """
    Exact two-sided two-proportion z-test sample size formula (Fleiss / Casagrande
    unpooled variance under H1, pooled variance under H0).
    allocation_ratio k = n_treatment / n_control (1.0 for 50/50 split).
    """
    if not (0.0 < p_control < 1.0 and 0.0 < p_treatment < 1.0):
        raise ValueError("Proportions must lie strictly in (0, 1).")
    delta = abs(p_treatment - p_control)
    if delta == 0:
        raise ValueError("MDE delta cannot be zero.")

    z_alpha = stats.norm.ppf(1.0 - alpha / 2.0)
    z_beta = stats.norm.ppf(power)

    k = allocation_ratio
    p_bar = (p_control + k * p_treatment) / (1.0 + k)

    term_null = z_alpha * math.sqrt((1.0 + 1.0 / k) * p_bar * (1.0 - p_bar))
    term_alt = z_beta * math.sqrt(
        p_control * (1.0 - p_control) + (p_treatment * (1.0 - p_treatment)) / k
    )
    n_control = math.ceil(((term_null + term_alt) ** 2) / (delta ** 2))
    n_treatment = math.ceil(k * n_control)

    return {
        "p_control": round(p_control, 5),
        "p_treatment": round(p_treatment, 5),
        "abs_mde_pp": round((p_treatment - p_control) * 100.0, 3),
        "rel_lift_pct": round(((p_treatment - p_control) / p_control) * 100.0, 2),
        "alpha_two_sided": alpha,
        "statistical_power": power,
        "n_per_arm_control": int(n_control),
        "n_per_arm_treatment": int(n_treatment),
        "n_total_required": int(n_control + n_treatment),
    }


def srm_chi_square_check(
    observed_control: int,
    observed_treatment: int,
    expected_split: Tuple[float, float] = (0.5, 0.5),
    p_threshold: float = 0.001,
) -> Dict[str, object]:
    """
    Runs a Pearson Chi-Square goodness-of-fit test for Sample Ratio Mismatch (SRM).
    Industry standard (Kohavi et al.) flags SRM at p < 0.001 to catch broken hash
    bucketing, bot filtering asymmetry, or delayed webhook drops.
    """
    total = observed_control + observed_treatment
    exp_c = total * expected_split[0]
    exp_t = total * expected_split[1]
    chi2_stat, p_val = stats.chisquare(
        f_obs=[observed_control, observed_treatment],
        f_exp=[exp_c, exp_t],
    )
    observed_treat_pct = round(100.0 * observed_treatment / total, 3)
    return {
        "observed_control": observed_control,
        "observed_treatment": observed_treatment,
        "total_exposed": total,
        "observed_treatment_share_pct": observed_treat_pct,
        "expected_treatment_share_pct": round(expected_split[1] * 100.0, 2),
        "chi2_statistic": round(float(chi2_stat), 4),
        "p_value": float(f"{p_val:.6g}"),
        "srm_alert_triggered": bool(p_val < p_threshold),
        "recommended_action": (
            "HALT READOUT: Investigate experiment_exposure_logged pipeline / CRM webhook drop."
            if p_val < p_threshold
            else "PASS: Randomization balance verified; safe for Intent-to-Treat readout."
        ),
    }


def evaluate_prong1_unit_economics(
    exposed_users: int,
    baseline_repeat_rate: float,
    incremental_repeat_lift_abs: float,
    credit_face_value_brl: float,
    min_next_basket_brl: float,
    expected_redeemed_item_gmv_brl: float,
    gross_take_rate: float,
    payment_gateway_cost_rate: float,
    seller_fault_share: float,
    seller_clawback_co_fund_rate: float,
    organic_redemption_takeup: float = 0.85,
) -> Dict[str, float]:
    """
    Prong 1 (Proactive ETA-Slip Wallet Credit) Unit-Economics Model.
    Crucially, wallet credit is ONLY burned on redemption (when a 2nd order of
    >= min_next_basket_brl is placed within 45 days), NOT on issuance. Furthermore,
    seller-caused dispatch breaches (22.35% of late orders in Q03) co-fund 50% of
    redeemed credits via seller SLA penalty clawbacks.
    """
    net_take_rate = gross_take_rate - payment_gateway_cost_rate
    effective_platform_credit_cost = credit_face_value_brl * (
        1.0 - seller_fault_share * seller_clawback_co_fund_rate
    )

    organic_repeaters = exposed_users * baseline_repeat_rate
    incremental_repeaters = exposed_users * incremental_repeat_lift_abs

    # Organic repeaters who meet min basket and redeem the issued wallet credit
    cannibalized_redemptions = organic_repeaters * organic_redemption_takeup
    total_redemptions = cannibalized_redemptions + incremental_repeaters

    incremental_gmv_brl = incremental_repeaters * expected_redeemed_item_gmv_brl
    gross_incremental_take_brl = incremental_gmv_brl * net_take_rate
    total_platform_voucher_cost_brl = total_redemptions * effective_platform_credit_cost
    net_incremental_contribution_brl = gross_incremental_take_brl - total_platform_voucher_cost_brl

    return {
        "incremental_repeat_lift_pp": round(incremental_repeat_lift_abs * 100.0, 2),
        "new_repeat_rate_pct": round((baseline_repeat_rate + incremental_repeat_lift_abs) * 100.0, 2),
        "incremental_repeat_orders": round(incremental_repeaters, 1),
        "cannibalized_organic_orders": round(cannibalized_redemptions, 1),
        "effective_platform_cost_per_redemption_brl": round(effective_platform_credit_cost, 2),
        "incremental_item_gmv_brl": round(incremental_gmv_brl, 2),
        "gross_incremental_net_take_brl": round(gross_incremental_take_brl, 2),
        "total_platform_credit_burn_brl": round(total_platform_voucher_cost_brl, 2),
        "net_contribution_margin_brl": round(net_incremental_contribution_brl, 2),
        "net_contribution_per_exposed_user_brl": round(net_incremental_contribution_brl / exposed_users, 3),
        "roi_multiple": round(gross_incremental_take_brl / max(total_platform_voucher_cost_brl, 1e-6), 2),
    }


def evaluate_prong2_unit_economics(
    exposed_users: int,
    baseline_true_repeat_rate: float,
    baseline_avg_item_price_brl: float,
    incremental_repeat_lift_abs: float,
    buyer_facing_subsidy_brl: float,
    platform_share_of_subsidy: float,
    min_basket_threshold_brl: float,
    expected_bundle_item_gmv_brl: float,
    gross_take_rate: float,
    payment_gateway_cost_rate: float,
    policy_label: str = "",
    is_blanket_unbundled: bool = False,
) -> Dict[str, object]:
    """
    Compares three Growth PM promotional architectures on a 14% gross / 12% net
    take-rate 3P marketplace:
      - Policy A: Naive Blanket Unbundled R$15 Platform Coupon (100% platform-funded)
      - Policy B: Category-Gated Min-Basket R$160, 100% Platform-Funded R$15 Subsidy
      - Policy C (Recommended): Category-Gated Min-Basket R$170, 50/50 Seller Co-Funded
        R$15 Freight Cap (R$7.50 platform + R$7.50 merchant opt-in)
    """
    net_take_rate = gross_take_rate - payment_gateway_cost_rate
    platform_subsidy_cost_per_redemption = buyer_facing_subsidy_brl * platform_share_of_subsidy
    organic_repeaters = exposed_users * baseline_true_repeat_rate
    incremental_repeaters = exposed_users * incremental_repeat_lift_abs

    if is_blanket_unbundled:
        # Blanket coupon: 90% of organic repeaters apply the R$15 code at baseline basket size
        cannibalized_redemptions = organic_repeaters * 0.90
        basket_stretch_take_brl = 0.0
        incremental_gmv_brl = incremental_repeaters * baseline_avg_item_price_brl
    else:
        # Min-basket gate: only ~45% of organic repeaters naturally exceed threshold or stretch up;
        # stretching organic repeaters add +(min_basket - baseline_avg) * 0.55 incremental GMV
        cannibalized_redemptions = organic_repeaters * 0.45
        avg_organic_stretch_brl = max(0.0, (min_basket_threshold_brl - baseline_avg_item_price_brl) * 0.55)
        basket_stretch_take_brl = cannibalized_redemptions * avg_organic_stretch_brl * net_take_rate
        incremental_gmv_brl = incremental_repeaters * expected_bundle_item_gmv_brl

    total_redemptions = cannibalized_redemptions + incremental_repeaters
    gross_incremental_take_brl = (incremental_gmv_brl * net_take_rate) + basket_stretch_take_brl
    total_platform_subsidy_cost_brl = total_redemptions * platform_subsidy_cost_per_redemption
    net_contribution_brl = gross_incremental_take_brl - total_platform_subsidy_cost_brl

    return {
        "policy_mode": policy_label,
        "buyer_facing_credit_brl": round(buyer_facing_subsidy_brl, 2),
        "platform_cost_per_redemption_brl": round(platform_subsidy_cost_per_redemption, 2),
        "incremental_repeat_lift_pp": round(incremental_repeat_lift_abs * 100.0, 2),
        "treatment_repeat_rate_pct": round((baseline_true_repeat_rate + incremental_repeat_lift_abs) * 100.0, 2),
        "incremental_repeat_orders": round(incremental_repeaters, 1),
        "cannibalized_organic_redemptions": round(cannibalized_redemptions, 1),
        "incremental_item_gmv_brl": round(incremental_gmv_brl, 2),
        "gross_incremental_net_take_brl": round(gross_incremental_take_brl, 2),
        "total_platform_voucher_cost_brl": round(total_platform_subsidy_cost_brl, 2),
        "net_contribution_margin_brl": round(net_contribution_brl, 2),
        "net_contribution_per_exposed_user_brl": round(net_contribution_brl / exposed_users, 3),
        "roi_multiple": round(gross_incremental_take_brl / max(total_platform_subsidy_cost_brl, 1e-6), 2),
        "unit_economics_positive": bool(net_contribution_brl > 0),
    }


def main() -> int:
    sql_data = json.loads(SQL_RESULTS_PATH.read_text(encoding="utf-8"))["queries"]

    # Extract exact SQL baselines
    q03_rows = sql_data["q03_seller_dispatch_sla_bottlenecks"]["rows"]
    q04_rows = sql_data["q04_eta_breach_vs_rating_and_repeat"]["rows"]
    q06_rows = sql_data["q06_satisfied_but_silent_passive_churn"]["rows"]
    q11_rows = sql_data["q11_targetable_experiment_cohort_sizing"]["rows"]

    prong1_sql = q11_rows[0]  # Delay >= 2 calendar days in steady-state 2018
    prong2_sql = q11_rows[1]  # On-time + 4/5-star + high-repeat category in 2018

    # Exact seller-fault share among late deliveries from Q03:
    pure_carrier_late = q03_rows[2]["delivered_orders"]      # 5,073
    seller_compounded_late = q03_rows[3]["delivered_orders"] # 1,460
    seller_fault_share = seller_compounded_late / (pure_carrier_late + seller_compounded_late)

    # Exact weighted true >24h repeat rate for late >=2d / late first-time buyers from Q04:
    late_rows = q04_rows[2:]  # Late 1-3d, Late 4-7d, Late >7d
    total_late_first = sum(r["first_time_buyers"] for r in late_rows)
    weighted_late_true_repeat = (
        sum(r["first_time_buyers"] * (r["true_return_gt24h_rate_pct"] / 100.0) for r in late_rows)
        / total_late_first
    )

    # Exact true >24h repeat rate for On-Time 4/5-Star buyers from Q06:
    happy_5s = q06_rows[0]
    sat_4s = q06_rows[1]
    weighted_ontime_45_true_repeat = (
        happy_5s["first_order_buyers"] * (happy_5s["true_return_gt24h_rate_pct"] / 100.0)
        + sat_4s["first_order_buyers"] * (sat_4s["true_return_gt24h_rate_pct"] / 100.0)
    ) / (happy_5s["first_order_buyers"] + sat_4s["first_order_buyers"])

    p1_monthly_vol = float(prong1_sql["avg_monthly_eligible_users"])   # 444.0 / mo
    p1_one_star_base = float(prong1_sql["baseline_one_star_pct"]) / 100.0  # 0.6054
    p1_avg_item_brl = float(prong1_sql["avg_item_price_brl"])          # 147.39 BRL

    p2_monthly_vol = float(prong2_sql["avg_monthly_eligible_users"])   # 4309.1 / mo
    p2_avg_item_brl = float(prong2_sql["avg_item_price_brl"])          # 131.11 BRL

    # 1. Power & Runtime Curves for Prong 1
    prong1_power_one_star: List[Dict[str, object]] = []
    for abs_drop_pp in [8.0, 10.0, 12.0, 15.0]:
        res = two_proportion_sample_size(p1_one_star_base, p1_one_star_base - abs_drop_pp / 100.0)
        res["runtime_months_at_2018_volume"] = round(res["n_total_required"] / p1_monthly_vol, 2)
        res["runtime_weeks_at_2018_volume"] = round((res["n_total_required"] / p1_monthly_vol) * 4.345, 1)
        prong1_power_one_star.append(res)

    prong1_repeat_power_note = two_proportion_sample_size(
        weighted_late_true_repeat, weighted_late_true_repeat + 0.020
    )
    prong1_repeat_power_note["runtime_months_at_2018_volume"] = round(
        prong1_repeat_power_note["n_total_required"] / p1_monthly_vol, 2
    )

    # 2. Power & Runtime Curves for Prong 2 (60-Day Post-Nudge Repeat Conversion)
    prong2_power_table: List[Dict[str, object]] = []
    for lift_pp in [0.75, 0.90, 1.10, 1.35, 1.50]:
        res = two_proportion_sample_size(
            weighted_ontime_45_true_repeat,
            weighted_ontime_45_true_repeat + lift_pp / 100.0,
        )
        res["enrollment_months_at_2018_volume"] = round(res["n_total_required"] / p2_monthly_vol, 2)
        res["enrollment_weeks_at_2018_volume"] = round((res["n_total_required"] / p2_monthly_vol) * 4.345, 1)
        # Include +30d maturation tail after final cohort enrollment
        res["total_wallclock_weeks_incl_30d_window"] = round(
            res["enrollment_weeks_at_2018_volume"] + 4.3, 1
        )
        prong2_power_table.append(res)

    # 3. Sample Ratio Mismatch (SRM) Governance Verification Cases
    srm_examples = {
        "healthy_50_50_rollout": srm_chi_square_check(5112, 5148),
        "broken_whatsapp_webhook_drop_srm": srm_chi_square_check(5180, 4690),
    }

    # 4. Unit-Economics Sensitivity Tables (Annualized Steady-State Volume)
    # Gross marketplace commission = 14.0%, payment gateway variable cost = 2.0% -> Net take = 12.0%
    GROSS_TAKE = 0.14
    GATEWAY_FEE = 0.02

    p1_annual_users = round(p1_monthly_vol * 12)  # 5,328 late >=2d buyers/yr
    # Note on Prong 1 co-funding: seller-fault late dispatches (22.35% in Q03) carry a 100%
    # SLA penalty recovery on the R$15 wallet credit, while carrier-delay exceptions carry a
    # 35% logistics SLA claim recovery -> blended platform net cost = R$7.56 per redeemed credit,
    # unlocked on a R$150+ min recovery basket (expected redeemed item GMV = R$170).
    blended_sla_recovery_share = seller_fault_share * 1.0 + (1.0 - seller_fault_share) * 0.35
    prong1_sensitivity = [
        evaluate_prong1_unit_economics(
            exposed_users=p1_annual_users,
            baseline_repeat_rate=weighted_late_true_repeat,
            incremental_repeat_lift_abs=lift_pp / 100.0,
            credit_face_value_brl=15.0,
            min_next_basket_brl=150.0,
            expected_redeemed_item_gmv_brl=170.0,
            gross_take_rate=GROSS_TAKE,
            payment_gateway_cost_rate=GATEWAY_FEE,
            seller_fault_share=1.0,
            seller_clawback_co_fund_rate=blended_sla_recovery_share,
            organic_redemption_takeup=0.55,
        )
        for lift_pp in [0.80, 1.50, 2.25, 3.00]
    ]

    p2_annual_users = round(p2_monthly_vol * 12)  # 51,709 eligible buyers/yr
    prong2_sensitivity: List[Dict[str, object]] = []
    for lift_pp in [0.60, 0.90, 1.10, 1.50]:
        prong2_sensitivity.append(
            evaluate_prong2_unit_economics(
                exposed_users=p2_annual_users,
                baseline_true_repeat_rate=weighted_ontime_45_true_repeat,
                baseline_avg_item_price_brl=p2_avg_item_brl,
                incremental_repeat_lift_abs=lift_pp / 100.0,
                buyer_facing_subsidy_brl=15.0,
                platform_share_of_subsidy=0.50,  # 50/50 Seller Co-Funded R$15 Freight Cap (R$7.50 Olist / R$7.50 Seller)
                min_basket_threshold_brl=170.0,
                expected_bundle_item_gmv_brl=185.0,
                gross_take_rate=GROSS_TAKE,
                payment_gateway_cost_rate=GATEWAY_FEE,
                policy_label="Policy C (Ships): Category-Gated R$170+ Bundle, 50/50 Seller Co-Funded R$15 Freight Cap",
                is_blanket_unbundled=False,
            )
        )

    # Architecture comparison at target MDE (+1.10 pp lift) proving why both gating AND seller co-funding matter
    architecture_comparison_at_mde = [
        evaluate_prong2_unit_economics(
            exposed_users=p2_annual_users,
            baseline_true_repeat_rate=weighted_ontime_45_true_repeat,
            baseline_avg_item_price_brl=p2_avg_item_brl,
            incremental_repeat_lift_abs=0.0110,
            buyer_facing_subsidy_brl=15.0,
            platform_share_of_subsidy=1.00,
            min_basket_threshold_brl=0.0,
            expected_bundle_item_gmv_brl=p2_avg_item_brl,
            gross_take_rate=GROSS_TAKE,
            payment_gateway_cost_rate=GATEWAY_FEE,
            policy_label="Policy A (Fails): Blanket Unbundled R$15 Platform Coupon",
            is_blanket_unbundled=True,
        ),
        evaluate_prong2_unit_economics(
            exposed_users=p2_annual_users,
            baseline_true_repeat_rate=weighted_ontime_45_true_repeat,
            baseline_avg_item_price_brl=p2_avg_item_brl,
            incremental_repeat_lift_abs=0.0110,
            buyer_facing_subsidy_brl=15.0,
            platform_share_of_subsidy=1.00,
            min_basket_threshold_brl=160.0,
            expected_bundle_item_gmv_brl=180.0,
            gross_take_rate=GROSS_TAKE,
            payment_gateway_cost_rate=GATEWAY_FEE,
            policy_label="Policy B (Fails): Category + R$160 Min-Basket, 100% Platform-Funded R$15",
            is_blanket_unbundled=False,
        ),
        prong2_sensitivity[2],  # Policy C at +1.10 pp
    ]

    payload = {
        "sql_anchored_baselines": {
            "prong1_monthly_eligible_users_2018": p1_monthly_vol,
            "prong1_annualized_eligible_users": p1_annual_users,
            "prong1_baseline_one_star_rate_pct": round(p1_one_star_base * 100.0, 2),
            "prong1_baseline_true_repeat_rate_pct": round(weighted_late_true_repeat * 100.0, 2),
            "prong1_avg_item_price_brl": p1_avg_item_brl,
            "seller_dispatch_fault_share_of_late_orders_pct": round(seller_fault_share * 100.0, 2),
            "prong2_monthly_eligible_users_2018": p2_monthly_vol,
            "prong2_annualized_eligible_users": p2_annual_users,
            "prong2_baseline_true_repeat_rate_pct": round(weighted_ontime_45_true_repeat * 100.0, 2),
            "prong2_avg_item_price_brl": p2_avg_item_brl,
            "gross_marketplace_take_rate_pct": 14.0,
            "payment_processing_fee_pct": 2.0,
            "net_variable_take_rate_pct": 12.0,
        },
        "prong1_eta_slip_rescue_spec": {
            "primary_metric": "1-Star Detractor Review Rate (%) on ETA-breached orders",
            "selected_target_mde": "-10.0 pp absolute (60.54% -> 50.54%)",
            "power_curve_one_star": prong1_power_one_star,
            "underpowered_direct_repeat_warning": prong1_repeat_power_note,
            "annual_unit_economics_sensitivity": prong1_sensitivity,
        },
        "prong2_day21_replenishment_spec": {
            "primary_metric": "60-Day True Return Repeat Conversion Rate (%) post-first-delivery",
            "selected_target_mde": "+1.10 pp absolute (2.19% -> 3.29%, +50.2% relative lift)",
            "power_curve_repeat_conversion": prong2_power_table,
            "annual_unit_economics_sensitivity": prong2_sensitivity,
            "promo_architecture_comparison_at_target_mde": architecture_comparison_at_mde,
        },
        "guardrail_metrics": [
            {
                "metric": "Net Incremental Contribution Margin per Exposed User (BRL)",
                "threshold": ">= +R$0.05 / exposed user",
                "stop_rule": "Auto-halt promo subsidy if net variable take-rate minus redeemed voucher cost turns negative after 4 weeks."
            },
            {
                "metric": "Promo Cannibalization Ratio (Organic Redemptions / Total Redemptions)",
                "threshold": "<= 55% on Prong 2",
                "stop_rule": "Raise minimum basket threshold from R$160 to R$180 if organic share exceeds 55%."
            },
            {
                "metric": "CRM Opt-Out / WhatsApp Block Rate",
                "threshold": "<= 0.80% per send (+0.25 pp max delta vs transactional baseline)",
                "stop_rule": "Cap lifecycle frequency at 1 replenishment nudge + 1 reminder max per order."
            },
            {
                "metric": "Post-Redemption Order Cancellation / Unavailable Rate",
                "threshold": "<= 1.25% (baseline 1.24%)",
                "stop_rule": "Filter out sellers with >3% historical dispatch SLA breach from recommended bundle SKUs."
            }
        ],
        "srm_diagnostics": srm_examples,
    }

    AB_OUTPUT_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print("=== OLIST GROWTH PM A/B EXPERIMENT & UNIT-ECONOMICS SUMMARY ===")
    print(json.dumps(payload["sql_anchored_baselines"], indent=2))
    print("\n--- Prong 1 Power (1-Star Rate Reduction) ---")
    for row in prong1_power_one_star:
        print(
            f"  MDE {row['abs_mde_pp']:>6.1f} pp -> N={row['n_total_required']:>5,} "
            f"({row['n_per_arm_control']:,}/arm) | Runtime: {row['runtime_weeks_at_2018_volume']} wks"
        )
    print(
        f"  [Traffic Reality Check] Powering Prong 1 directly on +2.0pp repeat lift "
        f"requires N={prong1_repeat_power_note['n_total_required']:,} "
        f"({prong1_repeat_power_note['runtime_months_at_2018_volume']} months at 444/mo) -> "
        f"why 1-Star Rate is Primary & 60d Repeat Margin is Co-Primary Financial Guardrail!"
    )
    print("\n--- Prong 2 Power (Day-21 Category-Gated Replenishment Bundle) ---")
    for row in prong2_power_table:
        print(
            f"  MDE +{row['abs_mde_pp']:.2f} pp ({row['rel_lift_pct']:+.1f}%) -> "
            f"N={row['n_total_required']:>6,} ({row['n_per_arm_control']:,}/arm) | "
            f"Enroll: {row['enrollment_weeks_at_2018_volume']} wks "
            f"(Total w/ 30d window: {row['total_wallclock_weeks_incl_30d_window']} wks)"
        )
    print("\n--- Prong 1 Annual Unit Economics Sensitivity (5,328 Late >=2d Buyers/Yr) ---")
    for row in prong1_sensitivity:
        print(
            f"  Lift +{row['incremental_repeat_lift_pp']:.2f} pp -> "
            f"Incr GMV: R${row['incremental_item_gmv_brl']:>9,.2f} | "
            f"Platform Burn: R${row['total_platform_credit_burn_brl']:>7,.2f} | "
            f"Net Contribution: R${row['net_contribution_margin_brl']:>+9,.2f} "
            f"(ROI {row['roi_multiple']:.2f}x)"
        )
    print("\n--- Prong 2 Annual Unit Economics Sensitivity (Policy C: 51,709 Eligible Buyers/Yr) ---")
    for row in prong2_sensitivity:
        print(
            f"  Lift +{row['incremental_repeat_lift_pp']:.2f} pp -> "
            f"Incr GMV: R${row['incremental_item_gmv_brl']:>10,.2f} | "
            f"Platform Burn: R${row['total_platform_voucher_cost_brl']:>9,.2f} | "
            f"Net Contribution: R${row['net_contribution_margin_brl']:>+10,.2f} "
            f"(ROI {row['roi_multiple']:.2f}x)"
        )
    print("\n--- Why Promo Structure Matters at +1.10 pp Lift (3-Tier Architecture Proof) ---")
    for arch in architecture_comparison_at_mde:
        print(
            f"  {arch['policy_mode']:<78} -> "
            f"Net Margin: R${arch['net_contribution_margin_brl']:>+10,.2f} (ROI {arch['roi_multiple']:.2f}x)"
        )
    print("\n--- SRM Chi-Square Check Verification ---")
    for k, v in srm_examples.items():
        print(f"  {k}: chi2={v['chi2_statistic']}, p={v['p_value']} -> {v['recommended_action']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
