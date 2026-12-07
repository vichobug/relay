"""Reorder points and safety stock for the main warehouse SKUs."""
import math
import logging
from datetime import date

import pandas as pd

logger = logging.getLogger(__name__)

sales = pd.read_csv("data/daily_sales.csv", parse_dates=["sale_date"])
stock = pd.read_csv("data/stock_on_hand.csv")
suppliers = pd.read_csv("data/supplier_lead_times.csv")

sales = sales.rename(columns={"sku_id": "sku", "qty_sold": "qty"})

# use the last 90 days of demand
cutoff = pd.Timestamp(date.today()) - pd.Timedelta(days=90)
recent = sales[sales["sale_date"] >= cutoff]

# drop the black friday spike so it doesn't inflate the average
recent = recent[~recent["sale_date"].between("2026-11-25", "2026-11-30")]

# exclude discontinued items
recent = recent[~recent["sku"].str.startswith("DISC-")]

recent = recent[recent["warehouse"] != "OUTLET"]

daily = recent.groupby("sku")["qty"].agg(["mean", "std"]).reset_index()
daily.columns = ["sku", "avg_daily", "std_daily"]
daily["std_daily"] = daily["std_daily"].fillna(0)

df = daily.merge(suppliers, on="sku", how="left").merge(stock, on="sku", how="left")

# suppliers without history get 14 days
df["lead_days"] = df["lead_days"].fillna(14)
df["on_hand"] = df["on_hand"].fillna(0)

# 1.65 z-score for a 95% service level, agreed with ops in the Q1 review
Z = 1.65

df["safety_stock"] = Z * df["std_daily"] * df["lead_days"].apply(math.sqrt)
df["reorder_point"] = df["avg_daily"] * df["lead_days"] + df["safety_stock"]

# keep the cash tied up in slow movers down
df.loc[df["avg_daily"] < 0.5, "safety_stock"] = 0

df["safety_stock"] = df["safety_stock"].clip(upper=400)

df["reorder_point"] = df["reorder_point"].apply(math.ceil)

df["needs_reorder"] = df["on_hand"] <= df["reorder_point"]

# order enough for 30 days
df["order_qty"] = (df["avg_daily"] * 30).apply(math.ceil)

# round up to the case pack
df["order_qty"] = (df["order_qty"] / 12).apply(math.ceil) * 12

df.loc[df["order_qty"] < 24, "order_qty"] = 24

to_order = df[df["needs_reorder"]].sort_values("on_hand")
logger.info("%d SKUs below reorder point", len(to_order))
print(to_order[["sku", "on_hand", "reorder_point", "order_qty"]].head(20))

to_order.to_csv("out/reorder_list.csv", index=False)
