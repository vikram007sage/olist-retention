# Olist · Who ordered again?

[Explore the decision](https://olist-aryanrajak.vercel.app/) · [Inspect all 12 queries](sql/marketplace_retention_audit.sql)

Late buyers left worse reviews. Did they also stop buying? Aryan Rajak built a SQLite warehouse, traced repeat purchases across 99,441 orders and modelled what a voucher would cost.

## One-minute walkthrough

[Open the interactive dashboard](https://olist-aryanrajak.vercel.app/dashboard.html) to compare delivery groups, categories and monthly cohorts. Q04 counts a second purchase within 60 days of the first for buyers starting through June 2018. Both orders must be delivered.

Switch from one-star reviews to 60-day repeat purchases. Comparing on-time orders with those over seven days late, one-star reviews rose from 8.10% to 69.88%. Repeat purchases moved from 1.61% to 1.88%. That small gap does not establish causation. I would test revised delivery estimates and a support link first. Track one-star reviews per eligible order alongside response rate.

Change the voucher amount and organic redemptions to see when the margin disappears. Then choose July 2018 in the cohort explorer. Missing months are unobserved, not zero. The voucher model is a projection. No treatment was run.

## Reproduce

Open web/index.html or run these from the repository root. The downloader uses public mirrors of the [Olist dataset](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce). The repository includes aggregate tables only.

~~~sh
python -m pip install -r requirements.txt
python data/download_olist.py
python src/run_sql_audit.py
python specs/ab_experiment_and_roi_model.py
~~~

Compare Q04 for delivery timing, Q07 for monthly retention and Q09 for the sensitivity of repeat rates to purchases within 24 hours. The original experiment model in specs describes the credit alternative.

[Inspect all twelve results](https://olist-aryanrajak.vercel.app/#queries). Pick a business question, filter rows, sort any column and open the exact SQLite query. Tables are saved results from the warehouse. Blank months have no observation.
