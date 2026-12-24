-- =============================================================================
-- PROJECT 05: SOLVING THE "97% ONE-AND-DONE BUYER LEAK"
-- Olist Brazilian E-Commerce Marketplace (99,441 Orders | 96,096 Unique Buyers)
-- Production SQLite Audit Suite (Q01 - Q12)
-- =============================================================================
-- Analytical Guardrails Applied Across Queries:
--   1. Grain Protection: `order_items` (112,650 rows), `order_payments` (103,886
--      rows), and `order_reviews` (99,224 rows) are pre-aggregated or deduplicated
--      via ROW_NUMBER() to strict `order_id` grain before joining to `orders`,
--      eliminating Cartesian GMV fan-out.
--   2. Calendar-Day ETA Comparison: `order_estimated_delivery_date` is stored as
--      midnight `YYYY-MM-DD 00:00:00`, while `order_delivered_customer_date`
--      carries time-of-day timestamps. Delay is computed on calendar dates
--      `julianday(DATE(delivered)) - julianday(DATE(estimated))` so same-day
--      deliveries before midnight are accurately classified as On-Time (0 days).
--   3. Right-Censoring & Observation Window Hygiene: Pre-launch 2016 beta fragments
--      (329 orders) and Sept-Oct 2018 export-tail rows (20 undelivered orders) are
--      isolated when measuring steady-state monthly cohorts (2017-01 to 2018-08).
-- =============================================================================

-- @query_id: q01_data_hygiene_and_window_audit
-- @title: Data Hygiene, Timestamp Anomaly & Observation-Window Audit
WITH item_orders AS (
    SELECT
        order_id,
        COUNT(*) AS item_count,
        ROUND(SUM(price), 2) AS items_price_brl,
        ROUND(SUM(freight_value), 2) AS freight_brl
    FROM order_items
    GROUP BY order_id
),
review_counts AS (
    SELECT
        order_id,
        COUNT(*) AS review_rows_per_order
    FROM order_reviews
    GROUP BY order_id
),
audit_checks AS (
    SELECT
        1 AS check_seq,
        'Total Raw Orders in Warehouse' AS hygiene_check,
        COUNT(*) AS affected_orders,
        ROUND(100.0 * COUNT(*) / COUNT(*), 2) AS pct_of_orders,
        'Baseline orders table grain (1:1 with customer_id)' AS analyst_action
    FROM orders

    UNION ALL

    SELECT
        2,
        'Core Commercial Window (2017-01 to 2018-08)',
        SUM(CASE WHEN substr(order_purchase_timestamp, 1, 7) BETWEEN '2017-01' AND '2018-08' THEN 1 ELSE 0 END),
        ROUND(100.0 * SUM(CASE WHEN substr(order_purchase_timestamp, 1, 7) BETWEEN '2017-01' AND '2018-08' THEN 1 ELSE 0 END) / COUNT(*), 2),
        '20 contiguous active months used for time-series & cohort retention'
    FROM orders

    UNION ALL

    SELECT
        3,
        'Out-of-Window Tail Rows (2016 Beta + Sep/Oct 2018 Censoring Tail)',
        SUM(CASE WHEN substr(order_purchase_timestamp, 1, 7) NOT BETWEEN '2017-01' AND '2018-08' THEN 1 ELSE 0 END),
        ROUND(100.0 * SUM(CASE WHEN substr(order_purchase_timestamp, 1, 7) NOT BETWEEN '2017-01' AND '2018-08' THEN 1 ELSE 0 END) / COUNT(*), 2),
        'Excluded from monthly cohort matrix to prevent false 0% retention artifacts'
    FROM orders

    UNION ALL

    SELECT
        4,
        'Orders Missing order_items Rows (Stockout / Canceled Pre-Itemization)',
        SUM(CASE WHEN io.order_id IS NULL THEN 1 ELSE 0 END),
        ROUND(100.0 * SUM(CASE WHEN io.order_id IS NULL THEN 1 ELSE 0 END) / COUNT(*), 2),
        'Recover intended GMV from order_payments table for funnel leakage sizing'
    FROM orders o
    LEFT JOIN item_orders io ON o.order_id = io.order_id

    UNION ALL

    SELECT
        5,
        'Orders with Multiple Review Records (1:N Review Fan-Out Risk)',
        SUM(CASE WHEN rc.review_rows_per_order > 1 THEN 1 ELSE 0 END),
        ROUND(100.0 * SUM(CASE WHEN rc.review_rows_per_order > 1 THEN 1 ELSE 0 END) / COUNT(*), 2),
        'Deduplicate via ROW_NUMBER() OVER (PARTITION BY order_id ORDER BY answer_ts DESC)'
    FROM orders o
    LEFT JOIN review_counts rc ON o.order_id = rc.order_id

    UNION ALL

    SELECT
        6,
        'Delivered Status Missing Customer Delivery Timestamp',
        SUM(CASE WHEN order_status = 'delivered' AND order_delivered_customer_date IS NULL THEN 1 ELSE 0 END),
        ROUND(100.0 * SUM(CASE WHEN order_status = 'delivered' AND order_delivered_customer_date IS NULL THEN 1 ELSE 0 END) / COUNT(*), 4),
        'Exclude 8 incomplete records from ETA delay regressions'
    FROM orders

    UNION ALL

    SELECT
        7,
        'Timestamp Inversion: Carrier Handoff Logged Before Payment Approval',
        SUM(CASE WHEN order_approved_at IS NOT NULL AND order_delivered_carrier_date IS NOT NULL
                  AND julianday(order_delivered_carrier_date) < julianday(order_approved_at) THEN 1 ELSE 0 END),
        ROUND(100.0 * SUM(CASE WHEN order_approved_at IS NOT NULL AND order_delivered_carrier_date IS NOT NULL
                  AND julianday(order_delivered_carrier_date) < julianday(order_approved_at) THEN 1 ELSE 0 END) / COUNT(*), 2),
        'Async gateway batching artifact; anchor SLA on shipping_limit_date vs carrier_date'
    FROM orders

    UNION ALL

    SELECT
        8,
        'Timestamp Inversion: Customer Delivery Logged Before Carrier Handoff',
        SUM(CASE WHEN order_delivered_customer_date IS NOT NULL AND order_delivered_carrier_date IS NOT NULL
                  AND julianday(order_delivered_customer_date) < julianday(order_delivered_carrier_date) THEN 1 ELSE 0 END),
        ROUND(100.0 * SUM(CASE WHEN order_delivered_customer_date IS NOT NULL AND order_delivered_carrier_date IS NOT NULL
                  AND julianday(order_delivered_customer_date) < julianday(order_delivered_carrier_date) THEN 1 ELSE 0 END) / COUNT(*), 4),
        'Flagged carrier scan backfill; Winsorize/filter transit durations < 0'
    FROM orders

    UNION ALL

    SELECT
        9,
        'Naive Midnight-Timestamp False-Late Trap (Delivered Same Calendar Day as Promised)',
        SUM(CASE WHEN order_status = 'delivered'
                  AND order_delivered_customer_date IS NOT NULL
                  AND DATE(order_delivered_customer_date) = DATE(order_estimated_delivery_date)
                  AND julianday(order_delivered_customer_date) > julianday(order_estimated_delivery_date) THEN 1 ELSE 0 END),
        ROUND(100.0 * SUM(CASE WHEN order_status = 'delivered'
                  AND order_delivered_customer_date IS NOT NULL
                  AND DATE(order_delivered_customer_date) = DATE(order_estimated_delivery_date)
                  AND julianday(order_delivered_customer_date) > julianday(order_estimated_delivery_date) THEN 1 ELSE 0 END) / COUNT(*), 2),
        'Compare DATE(delivered) vs DATE(estimated) so same-day deliveries count as On-Time'
    FROM orders
)
SELECT *
FROM audit_checks
ORDER BY check_seq;


-- @query_id: q02_macro_order_to_repeat_funnel
-- @title: End-to-End Marketplace Order Lifecycle, GMV Leakage & Repeat-Buyer Funnel
WITH order_items_agg AS (
    SELECT
        order_id,
        COUNT(*) AS item_qty,
        SUM(price) AS item_gmv_brl,
        SUM(freight_value) AS freight_gmv_brl,
        SUM(price + freight_value) AS total_item_freight_brl
    FROM order_items
    GROUP BY order_id
),
order_payments_agg AS (
    SELECT
        order_id,
        SUM(payment_value) AS payment_gmv_brl
    FROM order_payments
    GROUP BY order_id
),
dedup_reviews AS (
    SELECT
        order_id,
        review_score,
        ROW_NUMBER() OVER (
            PARTITION BY order_id
            ORDER BY review_answer_timestamp DESC, review_creation_date DESC
        ) AS rn
    FROM order_reviews
),
enriched_orders AS (
    SELECT
        o.order_id,
        c.customer_unique_id,
        o.order_status,
        o.order_purchase_timestamp,
        o.order_approved_at,
        o.order_delivered_carrier_date,
        o.order_delivered_customer_date,
        dr.review_score,
        COALESCE(ia.total_item_freight_brl, pa.payment_gmv_brl, 0.0) AS order_gmv_brl,
        LAG(o.order_purchase_timestamp) OVER (
            PARTITION BY c.customer_unique_id
            ORDER BY o.order_purchase_timestamp, o.order_id
        ) AS prev_order_ts,
        ROW_NUMBER() OVER (
            PARTITION BY c.customer_unique_id
            ORDER BY o.order_purchase_timestamp, o.order_id
        ) AS buyer_order_seq
    FROM orders o
    JOIN customers c ON o.customer_id = c.customer_id
    LEFT JOIN order_items_agg ia ON o.order_id = ia.order_id
    LEFT JOIN order_payments_agg pa ON o.order_id = pa.order_id
    LEFT JOIN dedup_reviews dr ON o.order_id = dr.order_id AND dr.rn = 1
),
delivered_buyer_seq AS (
    SELECT
        customer_unique_id,
        order_id,
        order_gmv_brl,
        order_purchase_timestamp,
        ROW_NUMBER() OVER (
            PARTITION BY customer_unique_id
            ORDER BY order_purchase_timestamp, order_id
        ) AS deliv_seq,
        LAG(order_purchase_timestamp) OVER (
            PARTITION BY customer_unique_id
            ORDER BY order_purchase_timestamp, order_id
        ) AS prev_deliv_ts
    FROM enriched_orders
    WHERE order_status = 'delivered'
),
funnel_stages AS (
    SELECT
        1 AS stage_num,
        '1. Orders Placed (All Checkout Intents)' AS funnel_stage,
        COUNT(*) AS order_count,
        COUNT(DISTINCT customer_unique_id) AS unique_buyers,
        ROUND(SUM(order_gmv_brl), 2) AS stage_gmv_brl
    FROM enriched_orders

    UNION ALL

    SELECT
        2,
        '2. Payment Approved (Non-Canceled / Approved Timestamp)',
        COUNT(*),
        COUNT(DISTINCT customer_unique_id),
        ROUND(SUM(order_gmv_brl), 2)
    FROM enriched_orders
    WHERE order_approved_at IS NOT NULL
      AND order_status NOT IN ('canceled', 'created')

    UNION ALL

    SELECT
        3,
        '3. Dispatched to Carrier (Handed Off by Seller)',
        COUNT(*),
        COUNT(DISTINCT customer_unique_id),
        ROUND(SUM(order_gmv_brl), 2)
    FROM enriched_orders
    WHERE order_delivered_carrier_date IS NOT NULL
      AND order_status IN ('shipped', 'delivered')

    UNION ALL

    SELECT
        4,
        '4. Delivered to Customer (Completed Fulfillment)',
        COUNT(*),
        COUNT(DISTINCT customer_unique_id),
        ROUND(SUM(order_gmv_brl), 2)
    FROM enriched_orders
    WHERE order_status = 'delivered'

    UNION ALL

    SELECT
        5,
        '5. Delivered & Reviewed (Post-Delivery Survey Submitted)',
        COUNT(*),
        COUNT(DISTINCT customer_unique_id),
        ROUND(SUM(order_gmv_brl), 2)
    FROM enriched_orders
    WHERE order_status = 'delivered' AND review_score IS NOT NULL

    UNION ALL

    SELECT
        6,
        '6. Repeat Orders / Buyers (2+ Delivered Orders, Any Timing)',
        SUM(CASE WHEN deliv_seq >= 2 THEN 1 ELSE 0 END),
        COUNT(DISTINCT CASE WHEN deliv_seq >= 2 THEN customer_unique_id END),
        ROUND(SUM(CASE WHEN deliv_seq >= 2 THEN order_gmv_brl ELSE 0 END), 2)
    FROM delivered_buyer_seq

    UNION ALL

    SELECT
        7,
        '7. True Return Repeat Buyers (2nd+ Delivered Order >24h After Prior Order)',
        SUM(CASE WHEN deliv_seq >= 2 AND (julianday(order_purchase_timestamp) - julianday(prev_deliv_ts)) >= 1.0 THEN 1 ELSE 0 END),
        COUNT(DISTINCT CASE WHEN deliv_seq >= 2 AND (julianday(order_purchase_timestamp) - julianday(prev_deliv_ts)) >= 1.0 THEN customer_unique_id END),
        ROUND(SUM(CASE WHEN deliv_seq >= 2 AND (julianday(order_purchase_timestamp) - julianday(prev_deliv_ts)) >= 1.0 THEN order_gmv_brl ELSE 0 END), 2)
    FROM delivered_buyer_seq

    UNION ALL

    SELECT
        8,
        'LEAKAGE A: Unavailable Orders (Paid -> Seller Stockout Failure)',
        COUNT(*),
        COUNT(DISTINCT customer_unique_id),
        ROUND(SUM(order_gmv_brl), 2)
    FROM enriched_orders
    WHERE order_status = 'unavailable'

    UNION ALL

    SELECT
        9,
        'LEAKAGE B: Canceled Orders (Pre- & Post-Approval Cancellations)',
        COUNT(*),
        COUNT(DISTINCT customer_unique_id),
        ROUND(SUM(order_gmv_brl), 2)
    FROM enriched_orders
    WHERE order_status = 'canceled'

    UNION ALL

    SELECT
        10,
        'LEAKAGE C: Stuck In-Flight (Shipped / Invoiced / Processing Never Delivered)',
        COUNT(*),
        COUNT(DISTINCT customer_unique_id),
        ROUND(SUM(order_gmv_brl), 2)
    FROM enriched_orders
    WHERE order_status IN ('shipped', 'invoiced', 'processing', 'created', 'approved')
)
SELECT
    stage_num,
    funnel_stage,
    order_count,
    unique_buyers,
    ROUND(100.0 * unique_buyers / MAX(CASE WHEN stage_num = 1 THEN unique_buyers END) OVER (), 2) AS pct_of_all_buyers,
    ROUND(100.0 * unique_buyers / MAX(CASE WHEN stage_num = 4 THEN unique_buyers END) OVER (), 2) AS pct_of_delivered_buyers,
    stage_gmv_brl,
    ROUND(100.0 * stage_gmv_brl / MAX(CASE WHEN stage_num = 1 THEN stage_gmv_brl END) OVER (), 2) AS pct_of_gross_gmv
FROM funnel_stages
ORDER BY stage_num;


-- @query_id: q03_seller_dispatch_sla_bottlenecks
-- @title: Fulfillment Failure Attribution — Seller Handoff SLA Breach vs Carrier Transit Delay
WITH order_sla_base AS (
    SELECT
        o.order_id,
        c.customer_unique_id,
        MIN(oi.shipping_limit_date) AS earliest_shipping_limit_ts,
        MAX(oi.seller_id) AS primary_seller_id,
        SUM(oi.price + oi.freight_value) AS order_gmv_brl,
        o.order_delivered_carrier_date,
        o.order_delivered_customer_date,
        o.order_estimated_delivery_date,
        CASE
            WHEN DATE(o.order_delivered_carrier_date) > DATE(MIN(oi.shipping_limit_date)) THEN 1
            ELSE 0
        END AS seller_breached_dispatch_sla,
        CAST(julianday(DATE(o.order_delivered_customer_date)) - julianday(DATE(o.order_estimated_delivery_date)) AS INTEGER) AS customer_eta_delay_days
    FROM orders o
    JOIN customers c ON o.customer_id = c.customer_id
    JOIN order_items oi ON o.order_id = oi.order_id
    WHERE o.order_status = 'delivered'
      AND o.order_delivered_carrier_date IS NOT NULL
      AND o.order_delivered_customer_date IS NOT NULL
      AND o.order_estimated_delivery_date IS NOT NULL
    GROUP BY o.order_id, c.customer_unique_id, o.order_delivered_carrier_date,
             o.order_delivered_customer_date, o.order_estimated_delivery_date
),
dedup_reviews AS (
    SELECT
        order_id,
        review_score,
        ROW_NUMBER() OVER (
            PARTITION BY order_id
            ORDER BY review_answer_timestamp DESC, review_creation_date DESC
        ) AS rn
    FROM order_reviews
),
fault_matrix AS (
    SELECT
        CASE
            WHEN b.seller_breached_dispatch_sla = 0 AND b.customer_eta_delay_days <= 0
                THEN '1. Clean Fulfillment (Seller On-Time + Carrier On-Time)'
            WHEN b.seller_breached_dispatch_sla = 1 AND b.customer_eta_delay_days <= 0
                THEN '2. Carrier Absorbed Seller Slip (Seller Late Handoff, Still Arrived On-Time)'
            WHEN b.seller_breached_dispatch_sla = 0 AND b.customer_eta_delay_days > 0
                THEN '3. Pure Carrier / Last-Mile Breach (Seller On-Time, Carrier Delivered Late)'
            WHEN b.seller_breached_dispatch_sla = 1 AND b.customer_eta_delay_days > 0
                THEN '4. Compounded Seller Dispatch Breach (Seller Late Handoff -> Customer Late Delivery)'
        END AS fulfillment_fault_bucket,
        b.order_id,
        b.customer_unique_id,
        b.order_gmv_brl,
        b.customer_eta_delay_days,
        r.review_score
    FROM order_sla_base b
    LEFT JOIN dedup_reviews r ON b.order_id = r.order_id AND r.rn = 1
)
SELECT
    fulfillment_fault_bucket,
    COUNT(*) AS delivered_orders,
    ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS share_of_delivered_pct,
    ROUND(SUM(order_gmv_brl), 2) AS total_gmv_brl,
    ROUND(AVG(customer_eta_delay_days), 2) AS avg_days_vs_promised_eta,
    ROUND(AVG(review_score), 2) AS avg_review_score,
    ROUND(100.0 * SUM(CASE WHEN review_score = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(review_score), 0), 2) AS one_star_rate_pct
FROM fault_matrix
GROUP BY fulfillment_fault_bucket
ORDER BY fulfillment_fault_bucket;


-- @query_id: q04_eta_breach_vs_rating_and_repeat
-- @title: First-Order Delivery Delay vs Promised ETA -> 1-Star Detractor Spike & Repeat Conversion
WITH order_items_agg AS (
    SELECT
        order_id,
        SUM(price) AS item_price_brl,
        SUM(freight_value) AS freight_brl,
        SUM(price + freight_value) AS total_gmv_brl
    FROM order_items
    GROUP BY order_id
),
dedup_reviews AS (
    SELECT
        order_id,
        review_score,
        ROW_NUMBER() OVER (
            PARTITION BY order_id
            ORDER BY review_answer_timestamp DESC, review_creation_date DESC
        ) AS rn
    FROM order_reviews
),
customer_delivered_orders AS (
    SELECT
        c.customer_unique_id,
        o.order_id,
        o.order_purchase_timestamp,
        o.order_delivered_customer_date,
        o.order_estimated_delivery_date,
        CAST(julianday(DATE(o.order_delivered_customer_date)) - julianday(DATE(o.order_estimated_delivery_date)) AS INTEGER) AS eta_delay_days,
        ia.total_gmv_brl,
        dr.review_score,
        ROW_NUMBER() OVER (
            PARTITION BY c.customer_unique_id
            ORDER BY o.order_purchase_timestamp, o.order_id
        ) AS order_num,
        COUNT(*) OVER (PARTITION BY c.customer_unique_id) AS lifetime_delivered_orders,
        LEAD(o.order_purchase_timestamp) OVER (
            PARTITION BY c.customer_unique_id
            ORDER BY o.order_purchase_timestamp, o.order_id
        ) AS second_order_ts
    FROM orders o
    JOIN customers c ON o.customer_id = c.customer_id
    JOIN order_items_agg ia ON o.order_id = ia.order_id
    LEFT JOIN dedup_reviews dr ON o.order_id = dr.order_id AND dr.rn = 1
    WHERE o.order_status = 'delivered'
      AND o.order_delivered_customer_date IS NOT NULL
      AND o.order_estimated_delivery_date IS NOT NULL
),
first_orders_bucketed AS (
    SELECT
        customer_unique_id,
        eta_delay_days,
        CASE
            WHEN eta_delay_days < -3 THEN '1. Early (>3d before ETA)'
            WHEN eta_delay_days BETWEEN -3 AND 0 THEN '2. On-Time (0 to 3d early)'
            WHEN eta_delay_days BETWEEN 1 AND 3 THEN '3. Late 1-3d'
            WHEN eta_delay_days BETWEEN 4 AND 7 THEN '4. Late 4-7d'
            ELSE '5. Late >7d (Severe SLA Breach)'
        END AS eta_performance_bucket,
        review_score,
        total_gmv_brl,
        CASE WHEN lifetime_delivered_orders >= 2 THEN 1 ELSE 0 END AS placed_any_2nd_order,
        CASE WHEN julianday(second_order_ts) - julianday(order_purchase_timestamp) BETWEEN 0 AND 60
             THEN 1 ELSE 0 END AS repeat_within_60d,
        CASE
            WHEN second_order_ts IS NOT NULL
             AND (julianday(second_order_ts) - julianday(order_purchase_timestamp)) >= 1.0
            THEN 1 ELSE 0
        END AS placed_true_return_order_gt24h,
        CASE
            WHEN DATE(order_purchase_timestamp) <= '2018-06-30' THEN 1 ELSE 0
        END AS has_60d_followup_window
    FROM customer_delivered_orders
    WHERE order_num = 1
)
SELECT
    eta_performance_bucket,
    COUNT(*) AS first_time_buyers,
    ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS buyer_share_pct,
    ROUND(AVG(eta_delay_days), 2) AS avg_eta_delta_days,
    ROUND(AVG(review_score), 2) AS avg_star_rating,
    ROUND(100.0 * SUM(CASE WHEN review_score = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(review_score), 0), 2) AS one_star_review_rate_pct,
    ROUND(100.0 * SUM(CASE WHEN review_score = 5 THEN 1 ELSE 0 END) / NULLIF(COUNT(review_score), 0), 2) AS five_star_review_rate_pct,
    SUM(placed_any_2nd_order) AS repeat_buyers_any,
    ROUND(100.0 * AVG(placed_any_2nd_order), 2) AS repeat_rate_any_pct,
    SUM(has_60d_followup_window) AS eligible_60d,
    SUM(has_60d_followup_window * repeat_within_60d) AS repeats_60d,
    ROUND(100.0 * SUM(CASE WHEN has_60d_followup_window = 1 THEN repeat_within_60d ELSE 0 END)
          / NULLIF(SUM(has_60d_followup_window), 0), 2) AS repeat_rate_60d_uncensored_pct,
    ROUND(100.0 * AVG(placed_true_return_order_gt24h), 2) AS true_return_gt24h_rate_pct,
    ROUND(SUM(total_gmv_brl), 2) AS first_order_gmv_brl
FROM first_orders_bucketed
GROUP BY eta_performance_bucket
ORDER BY eta_performance_bucket;


-- @query_id: q05_freight_ratio_shock_on_repeat
-- @title: Shipping-Fee Shock Audit — First-Order Freight-to-Item-Price Ratio vs Repeat Behavior
WITH order_items_agg AS (
    SELECT
        oi.order_id,
        SUM(oi.price) AS item_price_brl,
        SUM(oi.freight_value) AS freight_brl,
        MAX(CASE WHEN s.seller_state != c_inner.customer_state THEN 1 ELSE 0 END) AS is_interstate_lane
    FROM order_items oi
    JOIN orders o_inner ON oi.order_id = o_inner.order_id
    JOIN customers c_inner ON o_inner.customer_id = c_inner.customer_id
    JOIN sellers s ON oi.seller_id = s.seller_id
    GROUP BY oi.order_id
),
dedup_reviews AS (
    SELECT
        order_id,
        review_score,
        ROW_NUMBER() OVER (
            PARTITION BY order_id
            ORDER BY review_answer_timestamp DESC, review_creation_date DESC
        ) AS rn
    FROM order_reviews
),
buyer_orders AS (
    SELECT
        c.customer_unique_id,
        o.order_id,
        o.order_purchase_timestamp,
        ia.item_price_brl,
        ia.freight_brl,
        ia.is_interstate_lane,
        (1.0 * ia.freight_brl / NULLIF(ia.item_price_brl, 0)) AS freight_to_price_ratio,
        dr.review_score,
        ROW_NUMBER() OVER (
            PARTITION BY c.customer_unique_id
            ORDER BY o.order_purchase_timestamp, o.order_id
        ) AS order_num,
        COUNT(*) OVER (PARTITION BY c.customer_unique_id) AS lifetime_orders,
        LEAD(o.order_purchase_timestamp) OVER (
            PARTITION BY c.customer_unique_id
            ORDER BY o.order_purchase_timestamp, o.order_id
        ) AS next_order_ts
    FROM orders o
    JOIN customers c ON o.customer_id = c.customer_id
    JOIN order_items_agg ia ON o.order_id = ia.order_id
    LEFT JOIN dedup_reviews dr ON o.order_id = dr.order_id AND dr.rn = 1
    WHERE o.order_status = 'delivered'
      AND ia.item_price_brl > 0
),
bucketed AS (
    SELECT
        CASE
            WHEN freight_to_price_ratio <= 0.10 THEN '1. Low Friction (<=10% of item price)'
            WHEN freight_to_price_ratio <= 0.20 THEN '2. Moderate Freight (10-20%)'
            WHEN freight_to_price_ratio <= 0.35 THEN '3. Heavy Freight (20-35%)'
            WHEN freight_to_price_ratio <= 0.50 THEN '4. Freight Shock (35-50%)'
            ELSE '5. Extreme Freight (>50% of item price)'
        END AS freight_burden_bucket,
        item_price_brl,
        freight_brl,
        freight_to_price_ratio,
        is_interstate_lane,
        review_score,
        CASE WHEN lifetime_orders >= 2 THEN 1 ELSE 0 END AS is_repeat_buyer,
        CASE
            WHEN next_order_ts IS NOT NULL
             AND (julianday(next_order_ts) - julianday(order_purchase_timestamp)) >= 1.0
            THEN 1 ELSE 0
        END AS is_true_return_gt24h
    FROM buyer_orders
    WHERE order_num = 1
)
SELECT
    freight_burden_bucket,
    COUNT(*) AS first_time_buyers,
    ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS share_of_buyers_pct,
    ROUND(AVG(item_price_brl), 2) AS avg_item_basket_brl,
    ROUND(AVG(freight_brl), 2) AS avg_freight_paid_brl,
    ROUND(100.0 * AVG(freight_to_price_ratio), 2) AS avg_freight_to_price_pct,
    ROUND(100.0 * AVG(is_interstate_lane), 2) AS interstate_shipment_pct,
    ROUND(AVG(review_score), 2) AS avg_review_score,
    ROUND(100.0 * AVG(is_repeat_buyer), 2) AS repeat_purchase_rate_pct,
    ROUND(100.0 * AVG(is_true_return_gt24h), 2) AS true_return_gt24h_rate_pct
FROM bucketed
GROUP BY freight_burden_bucket
ORDER BY freight_burden_bucket;


-- @query_id: q06_satisfied_but_silent_passive_churn
-- @title: The "Satisfied-but-Silent Passive Churn" Paradox (Experience x Rating Retention Matrix)
WITH dedup_reviews AS (
    SELECT
        order_id,
        review_score,
        ROW_NUMBER() OVER (
            PARTITION BY order_id
            ORDER BY review_answer_timestamp DESC, review_creation_date DESC
        ) AS rn
    FROM order_reviews
),
order_gmv AS (
    SELECT
        order_id,
        SUM(price + freight_value) AS total_gmv_brl
    FROM order_items
    GROUP BY order_id
),
buyer_first_order AS (
    SELECT
        c.customer_unique_id,
        o.order_id,
        o.order_purchase_timestamp,
        CAST(julianday(DATE(o.order_delivered_customer_date)) - julianday(DATE(o.order_estimated_delivery_date)) AS INTEGER) AS eta_delay_days,
        dr.review_score,
        og.total_gmv_brl,
        ROW_NUMBER() OVER (
            PARTITION BY c.customer_unique_id
            ORDER BY o.order_purchase_timestamp, o.order_id
        ) AS order_num,
        COUNT(*) OVER (PARTITION BY c.customer_unique_id) AS lifetime_delivered_orders,
        LEAD(o.order_purchase_timestamp) OVER (
            PARTITION BY c.customer_unique_id
            ORDER BY o.order_purchase_timestamp, o.order_id
        ) AS next_order_ts
    FROM orders o
    JOIN customers c ON o.customer_id = c.customer_id
    JOIN order_gmv og ON o.order_id = og.order_id
    LEFT JOIN dedup_reviews dr ON o.order_id = dr.order_id AND dr.rn = 1
    WHERE o.order_status = 'delivered'
      AND o.order_delivered_customer_date IS NOT NULL
      AND o.order_estimated_delivery_date IS NOT NULL
),
experience_segments AS (
    SELECT
        CASE
            WHEN eta_delay_days <= 0 AND review_score = 5
                THEN '1. Happy & On-Time (5-Star + On-Time/Early)'
            WHEN eta_delay_days <= 0 AND review_score = 4
                THEN '2. Satisfied & On-Time (4-Star + On-Time/Early)'
            WHEN eta_delay_days <= 0 AND review_score IN (1, 2, 3)
                THEN '3. Product/Fit Dissatisfied (1-3 Star Despite On-Time Delivery)'
            WHEN eta_delay_days > 0 AND review_score IN (4, 5)
                THEN '4. Forgiving Late Buyers (4-5 Star Despite Late Delivery)'
            WHEN eta_delay_days > 0 AND review_score IN (1, 2, 3)
                THEN '5. SLA Detractors (1-3 Star + Late Delivery Breach)'
            ELSE '6. Unreviewed Delivered Orders'
        END AS experience_sentiment_quadrant,
        total_gmv_brl,
        CASE WHEN lifetime_delivered_orders >= 2 THEN 1 ELSE 0 END AS repeated_any,
        CASE WHEN lifetime_delivered_orders = 1 THEN 1 ELSE 0 END AS churned_after_one_order,
        CASE
            WHEN next_order_ts IS NOT NULL
             AND (julianday(next_order_ts) - julianday(order_purchase_timestamp)) >= 1.0
            THEN 1 ELSE 0
        END AS repeated_gt24h
    FROM buyer_first_order
    WHERE order_num = 1
)
SELECT
    experience_sentiment_quadrant,
    COUNT(*) AS first_order_buyers,
    ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct_of_all_delivered_buyers,
    SUM(churned_after_one_order) AS one_and_done_buyers,
    ROUND(100.0 * AVG(churned_after_one_order), 2) AS one_and_done_churn_rate_pct,
    ROUND(100.0 * AVG(repeated_any), 2) AS repeat_rate_any_pct,
    ROUND(100.0 * AVG(repeated_gt24h), 2) AS true_return_gt24h_rate_pct,
    ROUND(SUM(total_gmv_brl), 2) AS segment_first_order_gmv_brl,
    ROUND(100.0 * SUM(churned_after_one_order) / SUM(SUM(churned_after_one_order)) OVER (), 2) AS share_of_total_marketplace_churn_pct
FROM experience_segments
GROUP BY experience_sentiment_quadrant
ORDER BY experience_sentiment_quadrant;


-- @query_id: q07_monthly_cohort_retention_matrix
-- @title: Monthly First-Purchase Cohort Retention Matrix (M0 to M+6, Right-Censoring Protected)
WITH valid_delivered AS (
    SELECT
        c.customer_unique_id,
        o.order_id,
        o.order_purchase_timestamp,
        substr(o.order_purchase_timestamp, 1, 7) AS order_ym,
        (CAST(substr(o.order_purchase_timestamp, 1, 4) AS INTEGER) * 12
         + CAST(substr(o.order_purchase_timestamp, 6, 2) AS INTEGER)) AS order_month_idx
    FROM orders o
    JOIN customers c ON o.customer_id = c.customer_id
    WHERE o.order_status = 'delivered'
      AND substr(o.order_purchase_timestamp, 1, 7) BETWEEN '2017-01' AND '2018-08'
),
user_cohorts AS (
    SELECT
        customer_unique_id,
        MIN(order_ym) AS cohort_ym,
        MIN(order_month_idx) AS cohort_month_idx
    FROM valid_delivered
    GROUP BY customer_unique_id
),
cohort_activity AS (
    SELECT
        uc.cohort_ym,
        uc.cohort_month_idx,
        uc.customer_unique_id,
        (vd.order_month_idx - uc.cohort_month_idx) AS month_offset
    FROM user_cohorts uc
    JOIN valid_delivered vd ON uc.customer_unique_id = vd.customer_unique_id
    GROUP BY uc.cohort_ym, uc.cohort_month_idx, uc.customer_unique_id, month_offset
),
same_month_repeats AS (
    SELECT
        uc.cohort_ym,
        COUNT(DISTINCT vd.customer_unique_id) AS m0_multi_order_buyers
    FROM user_cohorts uc
    JOIN (
        SELECT customer_unique_id, order_month_idx, COUNT(*) AS orders_in_month
        FROM valid_delivered
        GROUP BY customer_unique_id, order_month_idx
        HAVING COUNT(*) >= 2
    ) vd ON uc.customer_unique_id = vd.customer_unique_id
        AND uc.cohort_month_idx = vd.order_month_idx
    GROUP BY uc.cohort_ym
),
cohort_pivoted AS (
    SELECT
        ca.cohort_ym,
        ca.cohort_month_idx,
        COUNT(DISTINCT CASE WHEN ca.month_offset = 0 THEN ca.customer_unique_id END) AS cohort_size_m0,
        COUNT(DISTINCT CASE WHEN ca.month_offset = 1 THEN ca.customer_unique_id END) AS m1_buyers,
        COUNT(DISTINCT CASE WHEN ca.month_offset = 2 THEN ca.customer_unique_id END) AS m2_buyers,
        COUNT(DISTINCT CASE WHEN ca.month_offset = 3 THEN ca.customer_unique_id END) AS m3_buyers,
        COUNT(DISTINCT CASE WHEN ca.month_offset = 4 THEN ca.customer_unique_id END) AS m4_buyers,
        COUNT(DISTINCT CASE WHEN ca.month_offset = 5 THEN ca.customer_unique_id END) AS m5_buyers,
        COUNT(DISTINCT CASE WHEN ca.month_offset = 6 THEN ca.customer_unique_id END) AS m6_buyers,
        COUNT(DISTINCT CASE WHEN ca.month_offset BETWEEN 1 AND 6 THEN ca.customer_unique_id END) AS any_m1_to_m6_buyers
    FROM cohort_activity ca
    GROUP BY ca.cohort_ym, ca.cohort_month_idx
)
SELECT
    cp.cohort_ym,
    cp.cohort_size_m0,
    COALESCE(smr.m0_multi_order_buyers, 0) AS m0_same_month_repeat_buyers,
    ROUND(100.0 * COALESCE(smr.m0_multi_order_buyers, 0) / cp.cohort_size_m0, 3) AS m0_same_month_repeat_pct,
    CASE WHEN cp.cohort_month_idx + 1 <= (2018 * 12 + 8) THEN ROUND(100.0 * cp.m1_buyers / cp.cohort_size_m0, 3) END AS m1_retention_pct,
    CASE WHEN cp.cohort_month_idx + 2 <= (2018 * 12 + 8) THEN ROUND(100.0 * cp.m2_buyers / cp.cohort_size_m0, 3) END AS m2_retention_pct,
    CASE WHEN cp.cohort_month_idx + 3 <= (2018 * 12 + 8) THEN ROUND(100.0 * cp.m3_buyers / cp.cohort_size_m0, 3) END AS m3_retention_pct,
    CASE WHEN cp.cohort_month_idx + 4 <= (2018 * 12 + 8) THEN ROUND(100.0 * cp.m4_buyers / cp.cohort_size_m0, 3) END AS m4_retention_pct,
    CASE WHEN cp.cohort_month_idx + 5 <= (2018 * 12 + 8) THEN ROUND(100.0 * cp.m5_buyers / cp.cohort_size_m0, 3) END AS m5_retention_pct,
    CASE WHEN cp.cohort_month_idx + 6 <= (2018 * 12 + 8) THEN ROUND(100.0 * cp.m6_buyers / cp.cohort_size_m0, 3) END AS m6_retention_pct,
    CASE WHEN cp.cohort_month_idx + 6 <= (2018 * 12 + 8) THEN ROUND(100.0 * cp.any_m1_to_m6_buyers / cp.cohort_size_m0, 3) END AS cumulative_m1_m6_retention_pct
FROM cohort_pivoted cp
LEFT JOIN same_month_repeats smr ON cp.cohort_ym = smr.cohort_ym
WHERE cp.cohort_ym <= '2018-07'
ORDER BY cp.cohort_ym;


-- @query_id: q08_interpurchase_timing_and_habit_curve
-- @title: Inter-Purchase Latency Curve & Same-Category Loyalty Among Repeat Orders
WITH order_primary_cat AS (
    SELECT
        order_id,
        category_en,
        order_gmv_brl
    FROM (
        SELECT
            oi.order_id,
            COALESCE(
                t.product_category_name_english,
                CASE p.product_category_name
                    WHEN 'pc_gamer' THEN 'pc_gamer'
                    WHEN 'portateis_cozinha_e_preparadores_de_alimentos' THEN 'kitchen_portables_food_prep'
                    ELSE 'uncategorized'
                END
            ) AS category_en,
            SUM(oi.price + oi.freight_value) OVER (PARTITION BY oi.order_id) AS order_gmv_brl,
            ROW_NUMBER() OVER (
                PARTITION BY oi.order_id
                ORDER BY oi.price DESC, oi.order_item_id ASC
            ) AS rn
        FROM order_items oi
        LEFT JOIN products p ON oi.product_id = p.product_id
        LEFT JOIN product_category_name_translation t ON p.product_category_name = t.product_category_name
    )
    WHERE rn = 1
),
repeat_transitions AS (
    SELECT
        c.customer_unique_id,
        o.order_id,
        o.order_purchase_timestamp,
        opc.category_en,
        opc.order_gmv_brl,
        ROW_NUMBER() OVER (
            PARTITION BY c.customer_unique_id
            ORDER BY o.order_purchase_timestamp, o.order_id
        ) AS deliv_seq,
        LAG(o.order_purchase_timestamp) OVER (
            PARTITION BY c.customer_unique_id
            ORDER BY o.order_purchase_timestamp, o.order_id
        ) AS prev_purchase_ts,
        LAG(opc.category_en) OVER (
            PARTITION BY c.customer_unique_id
            ORDER BY o.order_purchase_timestamp, o.order_id
        ) AS prev_category_en
    FROM orders o
    JOIN customers c ON o.customer_id = c.customer_id
    JOIN order_primary_cat opc ON o.order_id = opc.order_id
    WHERE o.order_status = 'delivered'
),
latency_buckets AS (
    SELECT
        (julianday(order_purchase_timestamp) - julianday(prev_purchase_ts)) AS days_since_prev_order,
        CASE
            WHEN (julianday(order_purchase_timestamp) - julianday(prev_purchase_ts)) < 1.0
                THEN '1. Same-Day (<24h Multi-Seller Split Checkout)'
            WHEN (julianday(order_purchase_timestamp) - julianday(prev_purchase_ts)) <= 7.0
                THEN '2. Days 1-7 (Immediate Add-On Impulse)'
            WHEN (julianday(order_purchase_timestamp) - julianday(prev_purchase_ts)) <= 21.0
                THEN '3. Days 8-21 (Post-Delivery Satisfaction Window)'
            WHEN (julianday(order_purchase_timestamp) - julianday(prev_purchase_ts)) <= 45.0
                THEN '4. Days 22-45 (Primary Replenishment Window)'
            WHEN (julianday(order_purchase_timestamp) - julianday(prev_purchase_ts)) <= 90.0
                THEN '5. Days 46-90 (Quarterly Habit Window)'
            WHEN (julianday(order_purchase_timestamp) - julianday(prev_purchase_ts)) <= 180.0
                THEN '6. Days 91-180 (Semi-Annual Return)'
            ELSE '7. Days >180 (Long-Tail Reactivation)'
        END AS interpurchase_window,
        CASE WHEN category_en = prev_category_en THEN 1 ELSE 0 END AS is_same_category_repeat,
        order_gmv_brl
    FROM repeat_transitions
    WHERE deliv_seq = 2
)
SELECT
    interpurchase_window,
    COUNT(*) AS second_orders,
    ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS share_of_all_2nd_orders_pct,
    ROUND(
        100.0 * CASE WHEN interpurchase_window NOT LIKE '1.%' THEN COUNT(*) ELSE 0 END
        / NULLIF(SUM(CASE WHEN interpurchase_window NOT LIKE '1.%' THEN COUNT(*) ELSE 0 END) OVER (), 0),
        2
    ) AS share_of_true_gt24h_returns_pct,
    ROUND(AVG(days_since_prev_order), 1) AS avg_days_elapsed,
    ROUND(100.0 * AVG(is_same_category_repeat), 2) AS same_category_repeat_pct,
    ROUND(AVG(order_gmv_brl), 2) AS avg_2nd_order_gmv_brl,
    ROUND(SUM(order_gmv_brl), 2) AS total_2nd_order_gmv_brl
FROM latency_buckets
GROUP BY interpurchase_window
ORDER BY interpurchase_window;


-- @query_id: q09_category_repeat_propensity_unit_economics
-- @title: Category Repeat Propensity vs Blanket Coupon Unit-Economics Simulation (>=500 Buyers)
WITH order_primary_cat AS (
    SELECT
        order_id,
        category_en,
        item_price_brl,
        freight_brl
    FROM (
        SELECT
            oi.order_id,
            COALESCE(
                t.product_category_name_english,
                CASE p.product_category_name
                    WHEN 'pc_gamer' THEN 'pc_gamer'
                    WHEN 'portateis_cozinha_e_preparadores_de_alimentos' THEN 'kitchen_portables_food_prep'
                    ELSE 'uncategorized'
                END
            ) AS category_en,
            SUM(oi.price) OVER (PARTITION BY oi.order_id) AS item_price_brl,
            SUM(oi.freight_value) OVER (PARTITION BY oi.order_id) AS freight_brl,
            ROW_NUMBER() OVER (
                PARTITION BY oi.order_id
                ORDER BY oi.price DESC, oi.order_item_id ASC
            ) AS rn
        FROM order_items oi
        LEFT JOIN products p ON oi.product_id = p.product_id
        LEFT JOIN product_category_name_translation t ON p.product_category_name = t.product_category_name
    )
    WHERE rn = 1
),
buyer_seq AS (
    SELECT
        c.customer_unique_id,
        o.order_id,
        o.order_purchase_timestamp,
        opc.category_en,
        opc.item_price_brl,
        opc.freight_brl,
        ROW_NUMBER() OVER (
            PARTITION BY c.customer_unique_id
            ORDER BY o.order_purchase_timestamp, o.order_id
        ) AS order_num,
        COUNT(*) OVER (PARTITION BY c.customer_unique_id) AS lifetime_orders,
        LEAD(o.order_purchase_timestamp) OVER (
            PARTITION BY c.customer_unique_id
            ORDER BY o.order_purchase_timestamp, o.order_id
        ) AS second_order_ts,
        LEAD(opc.category_en) OVER (
            PARTITION BY c.customer_unique_id
            ORDER BY o.order_purchase_timestamp, o.order_id
        ) AS second_category_en
    FROM orders o
    JOIN customers c ON o.customer_id = c.customer_id
    JOIN order_primary_cat opc ON o.order_id = opc.order_id
    WHERE o.order_status = 'delivered'
),
cat_summary AS (
    SELECT
        category_en AS first_order_category,
        COUNT(*) AS first_order_buyers,
        SUM(CASE WHEN lifetime_orders >= 2 THEN 1 ELSE 0 END) AS repeat_buyers_any,
        ROUND(100.0 * AVG(CASE WHEN lifetime_orders >= 2 THEN 1.0 ELSE 0.0 END), 2) AS repeat_rate_any_pct,
        SUM(CASE WHEN second_order_ts IS NOT NULL AND (julianday(second_order_ts) - julianday(order_purchase_timestamp)) >= 1.0 THEN 1 ELSE 0 END) AS true_return_buyers_gt24h,
        ROUND(100.0 * AVG(CASE WHEN second_order_ts IS NOT NULL AND (julianday(second_order_ts) - julianday(order_purchase_timestamp)) >= 1.0 THEN 1.0 ELSE 0.0 END), 2) AS true_return_gt24h_pct,
        ROUND(100.0 * SUM(CASE WHEN lifetime_orders >= 2 AND second_category_en = category_en THEN 1 ELSE 0 END)
              / NULLIF(SUM(CASE WHEN lifetime_orders >= 2 THEN 1 ELSE 0 END), 0), 2) AS same_category_retention_pct,
        ROUND(AVG(CASE WHEN second_order_ts IS NOT NULL AND (julianday(second_order_ts) - julianday(order_purchase_timestamp)) >= 1.0
                       THEN (julianday(second_order_ts) - julianday(order_purchase_timestamp)) END), 1) AS avg_days_to_true_return,
        ROUND(AVG(item_price_brl), 2) AS avg_item_price_brl,
        ROUND(AVG(freight_brl), 2) AS avg_freight_brl,
        ROUND(100.0 * AVG(freight_brl / NULLIF(item_price_brl, 0)), 2) AS avg_freight_to_price_pct,
        -- Marketplace gross take rate modeled at 14% of item GMV (standard Brazilian 3P marketplace take rate)
        ROUND(0.14 * AVG(item_price_brl), 2) AS est_gross_take_margin_per_order_brl,
        -- Net margin on a repeat order if subsidized by a blanket R$15 discount voucher
        ROUND(0.14 * AVG(item_price_brl) - 15.00, 2) AS net_margin_after_r15_blanket_coupon_brl
    FROM buyer_seq
    WHERE order_num = 1
      AND category_en != 'uncategorized'
    GROUP BY category_en
    HAVING COUNT(*) >= 500
)
SELECT
    DENSE_RANK() OVER (ORDER BY repeat_rate_any_pct DESC, true_return_gt24h_pct DESC) AS repeat_propensity_rank,
    first_order_category,
    first_order_buyers,
    repeat_buyers_any,
    repeat_rate_any_pct,
    true_return_buyers_gt24h,
    true_return_gt24h_pct,
    same_category_retention_pct,
    avg_days_to_true_return,
    avg_item_price_brl,
    avg_freight_brl,
    avg_freight_to_price_pct,
    est_gross_take_margin_per_order_brl,
    net_margin_after_r15_blanket_coupon_brl,
    CASE
        WHEN repeat_rate_any_pct >= 3.20 AND est_gross_take_margin_per_order_brl >= 12.0
            THEN 'TARGET: High-Propensity Replenishment / Min-Basket Bundle'
        WHEN repeat_rate_any_pct >= 3.20 AND est_gross_take_margin_per_order_brl < 12.0
            THEN 'BUNDLE-ONLY: Require Min R$120 Multi-Unit Basket (Single-Item Margin Too Thin)'
        ELSE 'EXCLUDE FROM PROMO: Low-Repeat Durable / One-Off (Blanket Coupon Burns Margin)'
    END AS growth_pm_policy
FROM cat_summary
ORDER BY repeat_propensity_rank, first_order_buyers DESC;


-- @query_id: q10_rfm_ntile_customer_segmentation
-- @title: NTILE(5) RFM & Satisfaction Customer Segmentation (93,358 Delivered Buyers)
WITH order_items_agg AS (
    SELECT
        order_id,
        SUM(price + freight_value) AS order_gmv_brl
    FROM order_items
    GROUP BY order_id
),
dedup_reviews AS (
    SELECT
        order_id,
        review_score,
        ROW_NUMBER() OVER (
            PARTITION BY order_id
            ORDER BY review_answer_timestamp DESC, review_creation_date DESC
        ) AS rn
    FROM order_reviews
),
customer_rfm_raw AS (
    SELECT
        c.customer_unique_id,
        CAST(julianday('2018-09-01') - julianday(MAX(DATE(o.order_purchase_timestamp))) AS INTEGER) AS recency_days,
        COUNT(DISTINCT o.order_id) AS frequency_orders,
        SUM(ia.order_gmv_brl) AS monetary_gmv_brl,
        AVG(dr.review_score) AS avg_review_score,
        MAX(CASE WHEN DATE(o.order_delivered_customer_date) > DATE(o.order_estimated_delivery_date) THEN 1 ELSE 0 END) AS experienced_late_delivery
    FROM orders o
    JOIN customers c ON o.customer_id = c.customer_id
    JOIN order_items_agg ia ON o.order_id = ia.order_id
    LEFT JOIN dedup_reviews dr ON o.order_id = dr.order_id AND dr.rn = 1
    WHERE o.order_status = 'delivered'
    GROUP BY c.customer_unique_id
),
rfm_scored AS (
    SELECT
        customer_unique_id,
        recency_days,
        frequency_orders,
        monetary_gmv_brl,
        avg_review_score,
        experienced_late_delivery,
        -- Higher R score = more recent buyer (smallest recency_days gets 5)
        (6 - NTILE(5) OVER (ORDER BY recency_days ASC, monetary_gmv_brl DESC)) AS r_score,
        -- Higher M score = larger spend (highest monetary_gmv_brl gets 5)
        NTILE(5) OVER (ORDER BY monetary_gmv_brl ASC, recency_days DESC) AS m_score
    FROM customer_rfm_raw
),
segmented AS (
    SELECT
        CASE
            WHEN frequency_orders >= 2
                THEN '1. Active Repeat Loyalists (2+ Orders)'
            WHEN experienced_late_delivery = 1 AND COALESCE(avg_review_score, 3) <= 3
                THEN '2. SLA-Burned Detractors (1 Order, Late + Low Score -> Prong 1 Rescue)'
            WHEN r_score >= 4 AND m_score >= 3 AND COALESCE(avg_review_score, 5) >= 4
                THEN '3. Prime Recent High-Value Single Buyers (R>=4, M>=3, 4-5 Star -> Prong 2 Target)'
            WHEN r_score >= 3 AND COALESCE(avg_review_score, 5) >= 4
                THEN '4. Warm Satisfied Single Buyers (R=3 or Lower Ticket, 4-5 Star)'
            WHEN r_score <= 2 AND COALESCE(avg_review_score, 5) >= 4
                THEN '5. Lapsed Passive-Churned Happy Buyers (R<=2, >11 Months Dormant)'
            ELSE '6. Low-Sentiment / Product-Mismatch Dormant Single Buyers'
        END AS rfm_growth_segment,
        recency_days,
        frequency_orders,
        monetary_gmv_brl,
        avg_review_score
    FROM rfm_scored
)
SELECT
    rfm_growth_segment,
    COUNT(*) AS unique_buyers,
    ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS share_of_buyers_pct,
    ROUND(AVG(recency_days), 1) AS avg_recency_days,
    ROUND(AVG(frequency_orders), 2) AS avg_orders_per_buyer,
    ROUND(AVG(monetary_gmv_brl), 2) AS avg_ltv_gmv_brl,
    ROUND(SUM(monetary_gmv_brl), 2) AS total_segment_gmv_brl,
    ROUND(100.0 * SUM(monetary_gmv_brl) / SUM(SUM(monetary_gmv_brl)) OVER (), 2) AS share_of_marketplace_gmv_pct,
    ROUND(AVG(avg_review_score), 2) AS avg_star_rating
FROM segmented
GROUP BY rfm_growth_segment
ORDER BY rfm_growth_segment;


-- @query_id: q11_targetable_experiment_cohort_sizing
-- @title: Steady-State 2018 Monthly Traffic & Unit-Economics Baseline for Prong 1 & Prong 2 A/B Tests
WITH order_primary_cat AS MATERIALIZED (
    SELECT
        order_id,
        category_en,
        item_price_brl,
        freight_brl
    FROM (
        SELECT
            oi.order_id,
            COALESCE(
                t.product_category_name_english,
                CASE p.product_category_name
                    WHEN 'pc_gamer' THEN 'pc_gamer'
                    WHEN 'portateis_cozinha_e_preparadores_de_alimentos' THEN 'kitchen_portables_food_prep'
                    ELSE 'uncategorized'
                END
            ) AS category_en,
            SUM(oi.price) OVER (PARTITION BY oi.order_id) AS item_price_brl,
            SUM(oi.freight_value) OVER (PARTITION BY oi.order_id) AS freight_brl,
            ROW_NUMBER() OVER (
                PARTITION BY oi.order_id
                ORDER BY oi.price DESC, oi.order_item_id ASC
            ) AS rn
        FROM order_items oi
        LEFT JOIN products p ON oi.product_id = p.product_id
        LEFT JOIN product_category_name_translation t ON p.product_category_name = t.product_category_name
    )
    WHERE rn = 1
),
dedup_reviews AS MATERIALIZED (
    SELECT
        order_id,
        review_score,
        ROW_NUMBER() OVER (
            PARTITION BY order_id
            ORDER BY review_answer_timestamp DESC, review_creation_date DESC
        ) AS rn
    FROM order_reviews
),
all_delivered_enriched AS MATERIALIZED (
    SELECT
        o.order_id,
        c.customer_unique_id,
        substr(o.order_purchase_timestamp, 1, 7) AS ym,
        CAST(julianday(DATE(o.order_delivered_customer_date)) - julianday(DATE(o.order_estimated_delivery_date)) AS INTEGER) AS eta_delay_days,
        dr.review_score,
        opc.category_en,
        opc.item_price_brl,
        opc.freight_brl,
        COUNT(*) OVER (PARTITION BY c.customer_unique_id) AS total_deliv_orders
    FROM orders o
    JOIN customers c ON o.customer_id = c.customer_id
    JOIN order_primary_cat opc ON o.order_id = opc.order_id
    LEFT JOIN dedup_reviews dr ON o.order_id = dr.order_id AND dr.rn = 1
    WHERE o.order_status = 'delivered'
      AND o.order_delivered_customer_date IS NOT NULL
      AND o.order_estimated_delivery_date IS NOT NULL
),
high_propensity_cats AS MATERIALIZED (
    SELECT
        category_en
    FROM all_delivered_enriched
    GROUP BY category_en
    HAVING COUNT(DISTINCT customer_unique_id) >= 500
       AND (100.0 * COUNT(DISTINCT CASE WHEN total_deliv_orders >= 2 THEN customer_unique_id END)
            / COUNT(DISTINCT customer_unique_id)) >= 3.0
),
steady_state_2018 AS MATERIALIZED (
    SELECT
        ade.*,
        CASE WHEN ade.category_en IN (SELECT category_en FROM high_propensity_cats) THEN 1 ELSE 0 END AS is_high_repeat_cat,
        CASE WHEN ade.total_deliv_orders >= 2 THEN 1 ELSE 0 END AS is_repeat_customer
    FROM all_delivered_enriched ade
    WHERE ade.ym BETWEEN '2018-01' AND '2018-08'
)
SELECT
    'Prong 1: ETA-Slip >48h Rescue Eligible (Delay >= 2 Calendar Days)' AS experiment_cohort,
    COUNT(*) AS total_8mo_2018_orders,
    COUNT(DISTINCT customer_unique_id) AS unique_8mo_2018_buyers,
    ROUND(COUNT(DISTINCT customer_unique_id) / 8.0, 1) AS avg_monthly_eligible_users,
    ROUND(AVG(item_price_brl), 2) AS avg_item_price_brl,
    ROUND(AVG(freight_brl), 2) AS avg_freight_brl,
    ROUND(AVG(review_score), 2) AS baseline_avg_star_rating,
    ROUND(100.0 * SUM(CASE WHEN review_score = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(review_score), 0), 2) AS baseline_one_star_pct,
    ROUND(100.0 * AVG(is_repeat_customer), 2) AS baseline_repeat_rate_pct
FROM steady_state_2018
WHERE eta_delay_days >= 2

UNION ALL

SELECT
    'Prong 2: Day-21 Replenishment Eligible (On-Time + 4/5-Star + High-Repeat Category)',
    COUNT(*),
    COUNT(DISTINCT customer_unique_id),
    ROUND(COUNT(DISTINCT customer_unique_id) / 8.0, 1),
    ROUND(AVG(item_price_brl), 2),
    ROUND(AVG(freight_brl), 2),
    ROUND(AVG(review_score), 2),
    ROUND(100.0 * SUM(CASE WHEN review_score = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(review_score), 0), 2),
    ROUND(100.0 * AVG(is_repeat_customer), 2)
FROM steady_state_2018
WHERE eta_delay_days <= 0
  AND review_score IN (4, 5)
  AND is_high_repeat_cat = 1

UNION ALL

SELECT
    'Excluded Control Proof: On-Time 4/5-Star in Low-Propensity Durable Categories',
    COUNT(*),
    COUNT(DISTINCT customer_unique_id),
    ROUND(COUNT(DISTINCT customer_unique_id) / 8.0, 1),
    ROUND(AVG(item_price_brl), 2),
    ROUND(AVG(freight_brl), 2),
    ROUND(AVG(review_score), 2),
    ROUND(100.0 * SUM(CASE WHEN review_score = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(review_score), 0), 2),
    ROUND(100.0 * AVG(is_repeat_customer), 2)
FROM steady_state_2018
WHERE eta_delay_days <= 0
  AND review_score IN (4, 5)
  AND is_high_repeat_cat = 0;


-- @query_id: q12_payment_method_and_installment_diagnostics
-- @title: Payment Rail, Approval Latency, Stockout Failure & Installment Repeat Diagnostics
WITH primary_payment AS (
    SELECT
        order_id,
        payment_type,
        payment_installments,
        total_payment_brl,
        used_voucher_flag
    FROM (
        SELECT
            order_id,
            payment_type,
            payment_installments,
            SUM(payment_value) OVER (PARTITION BY order_id) AS total_payment_brl,
            MAX(CASE WHEN payment_type = 'voucher' THEN 1 ELSE 0 END) OVER (PARTITION BY order_id) AS used_voucher_flag,
            ROW_NUMBER() OVER (
                PARTITION BY order_id
                ORDER BY payment_value DESC, payment_sequential ASC
            ) AS rn
        FROM order_payments
    )
    WHERE rn = 1
),
buyer_lifetime AS (
    SELECT
        c.customer_unique_id,
        COUNT(DISTINCT CASE WHEN o.order_status = 'delivered' THEN o.order_id END) AS deliv_orders
    FROM orders o
    JOIN customers c ON o.customer_id = c.customer_id
    GROUP BY c.customer_unique_id
),
payment_slices AS (
    SELECT
        CASE
            WHEN pp.payment_type = 'credit_card' AND pp.payment_installments <= 1
                THEN '1. Credit Card (1x Full Pay)'
            WHEN pp.payment_type = 'credit_card' AND pp.payment_installments BETWEEN 2 AND 3
                THEN '2. Credit Card (2-3x Installments)'
            WHEN pp.payment_type = 'credit_card' AND pp.payment_installments BETWEEN 4 AND 6
                THEN '3. Credit Card (4-6x Installments)'
            WHEN pp.payment_type = 'credit_card' AND pp.payment_installments >= 7
                THEN '4. Credit Card (7+ Long Installments)'
            WHEN pp.payment_type = 'boleto'
                THEN '5. Boleto Bancario (Cash Invoice)'
            WHEN pp.payment_type = 'voucher' OR pp.used_voucher_flag = 1
                THEN '6. Voucher / Store Credit Primary'
            WHEN pp.payment_type = 'debit_card'
                THEN '7. Debit Card'
            ELSE '8. Other / Undefined'
        END AS payment_segment,
        o.order_status,
        pp.total_payment_brl,
        pp.used_voucher_flag,
        CASE
            WHEN o.order_approved_at IS NOT NULL
             AND julianday(o.order_approved_at) >= julianday(o.order_purchase_timestamp)
            THEN (julianday(o.order_approved_at) - julianday(o.order_purchase_timestamp)) * 24.0
        END AS approval_latency_hours,
        CASE WHEN bl.deliv_orders >= 2 THEN 1 ELSE 0 END AS buyer_is_repeat
    FROM orders o
    JOIN customers c ON o.customer_id = c.customer_id
    JOIN primary_payment pp ON o.order_id = pp.order_id
    JOIN buyer_lifetime bl ON c.customer_unique_id = bl.customer_unique_id
)
SELECT
    payment_segment,
    COUNT(*) AS total_orders,
    ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS order_share_pct,
    ROUND(AVG(approval_latency_hours), 2) AS avg_approval_latency_hours,
    ROUND(100.0 * SUM(CASE WHEN order_status IN ('canceled', 'unavailable') THEN 1 ELSE 0 END) / COUNT(*), 2) AS cancel_or_unavailable_rate_pct,
    ROUND(100.0 * SUM(CASE WHEN order_status = 'unavailable' THEN 1 ELSE 0 END) / COUNT(*), 2) AS stockout_unavailable_rate_pct,
    ROUND(AVG(total_payment_brl), 2) AS avg_order_value_brl,
    ROUND(SUM(total_payment_brl), 2) AS gross_payment_volume_brl,
    ROUND(100.0 * AVG(buyer_is_repeat), 2) AS repeat_buyer_rate_pct
FROM payment_slices
GROUP BY payment_segment
ORDER BY payment_segment;
