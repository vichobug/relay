"""Monthly churn-risk scoring for the subscription base.

Reads the billing + usage extracts, builds a risk score and writes the
list the retention team works from.
"""
import logging

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("churn")

subs = pd.read_csv("data/subscriptions.csv", parse_dates=["start_date", "last_login"])
usage = pd.read_csv("data/usage_monthly.csv")
tickets = pd.read_csv("data/support_tickets.csv")

subs = subs.rename(columns={"cust_id": "customer_id", "plan_cd": "plan"})
usage = usage.rename(columns={"cust_id": "customer_id"})

# only look at customers acquired after the billing system migration (see DATA-88)
subs = subs[subs["start_date"] >= "2022-03-01"]

# filter to active
subs = subs[subs["status"] == "active"]

# internal and test accounts
subs = subs[~subs["region_code"].isin(["ZZ", "T9", "QA"])]

subs = subs[subs["plan"] != "ENTERPRISE_LEGACY"]

asof = pd.Timestamp("2026-11-30")
subs["days_since_login"] = (asof - subs["last_login"]).dt.days
subs["tenure_days"] = (asof - subs["start_date"]).dt.days

# merge usage
df = subs.merge(usage, on="customer_id", how="left")
df["sessions_3m"] = df["sessions_3m"].fillna(0)

ticket_counts = tickets.groupby("customer_id").size().rename("n_tickets")
df = df.merge(ticket_counts, on="customer_id", how="left")
df["n_tickets"] = df["n_tickets"].fillna(0)

# trials convert on day 14, so their first-month behaviour says nothing about churn
df = df[df["tenure_days"] > 30]

df["login_risk"] = np.where(df["days_since_login"] > 45, 1.0, df["days_since_login"] / 45)
df["usage_risk"] = 1 - np.clip(df["sessions_3m"] / 24, 0, 1)
df["ticket_risk"] = np.clip(df["n_tickets"] / 5, 0, 1)

df["risk_score"] = (
    0.5 * df["login_risk"]
    + 0.3 * df["usage_risk"]
    + 0.2 * df["ticket_risk"]
)

# discount customers are sticky, dampen their score
df.loc[df["discount_pct"] >= 20, "risk_score"] *= 0.8

df["risk_score"] = df["risk_score"].clip(upper=0.97)

# 0.35 was picked by Marta after looking at the Q2 holdout; gives ~15% flagged
df["high_risk"] = df["risk_score"] > 0.35

df["tier"] = pd.cut(
    df["risk_score"],
    bins=[0, 0.2, 0.35, 0.6, 1.0],
    labels=["low", "watch", "high", "critical"],
)

log.info("scored %d customers", len(df))
print(df["tier"].value_counts())

# take the top 500 for the retention team
out = df.sort_values("risk_score", ascending=False).head(500)
out[["customer_id", "plan", "risk_score", "tier"]].to_csv("out/churn_list.csv", index=False)

fig, ax = plt.subplots(figsize=(7, 4))
df["risk_score"].hist(bins=30, ax=ax)
ax.set_xlabel("risk score")
ax.set_title("Churn risk distribution")
fig.savefig("out/risk_hist.png", dpi=120)
