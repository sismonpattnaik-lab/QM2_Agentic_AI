"""In-memory order validation, contribution accounting, and scenario modelling."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from io import StringIO

import numpy as np
import pandas as pd

DIMENSIONS = {
    "Category": "Category",
    "Campaign": "Campaign",
    "City": "City",
    "Product": "Product",
    "Sales_Channel": "Channel",
}
FINANCIAL_FIELDS = (
    "Units", "Gross_Sales_INR", "Net_Sales_INR", "Unit_Cost_INR",
    "Delivery_Cost_INR", "Return_Handling_Cost_INR",
)
REQUIRED = ("Order_ID", *FINANCIAL_FIELDS, "Returned")
OPTIONAL_NUMBERS = {
    "List_Price_INR": (0, None),
    "Discount_Pct": (0, 100),
    "Customer_Rating": (1, 5),
    "Promised_Delivery_Hours": (0, None),
    "Actual_Delivery_Hours": (0, None),
    "Contribution_Profit_INR": (None, None),
}


class DataError(ValueError):
    """A file validation issue safe to display without exposing order data."""


def number(series: pd.Series) -> pd.Series:
    result = pd.to_numeric(series, errors="coerce").astype(float)
    return result.where(np.isfinite(result))


def load_orders(contents: bytes) -> tuple[pd.DataFrame, dict[str, int]]:
    if b"\x00" in contents:
        raise DataError("The file contains binary data. Export a UTF-8 comma-separated CSV.")
    try:
        records = csv.reader(StringIO(contents.decode("utf-8-sig"), newline=""), strict=True)
        header = [value.strip() for value in next(records, [])]
        if not header:
            raise DataError("The file is empty. Export a CSV with a header and at least one order.")
        if len(header) != len(set(header)):
            raise DataError("Column names must be unique after trimming whitespace.")
        missing = [name for name in REQUIRED if name not in header]
        if missing:
            raise DataError("Missing required columns — " + ", ".join(missing) + ".")
        accepted = [name for name in header if name in {
            *REQUIRED, *OPTIONAL_NUMBERS, *DIMENSIONS, "Order_Date", "Return_Reason",
        }]
        positions = [header.index(name) for name in accepted]
        rows = []
        for row in records:
            if not row:
                continue
            if len(row) != len(header):
                raise DataError("A row has a different number of fields than the header. Check the CSV delimiter and quotes.")
            rows.append([row[index].strip() for index in positions])
    except UnicodeDecodeError as exc:
        raise DataError("The file is not UTF-8. Export it as a UTF-8 comma-separated CSV.") from exc
    except csv.Error as exc:
        raise DataError("The CSV has invalid quoting or fields that are too large. Export it again as a standard CSV.") from exc

    if not rows:
        raise DataError("The CSV has a header but contains no orders.")
    data = pd.DataFrame(rows, columns=accepted)
    quality = {"Input rows": len(data)}
    invalid = data["Order_ID"].eq("")
    for field in FINANCIAL_FIELDS:
        data[field] = number(data[field])
        invalid |= data[field].isna() | data[field].lt(0)
    units = data["Units"]
    invalid |= units.le(0) | units.mod(1).ne(0)
    invalid |= data["Net_Sales_INR"].gt(data["Gross_Sales_INR"])
    data["Returned"] = data["Returned"].str.casefold().map(
        {"yes": True, "no": False, "true": True, "false": False, "1": True, "0": False}
    )
    invalid |= data["Returned"].isna()
    with np.errstate(over="ignore", invalid="ignore"):
        product_cost = units * data["Unit_Cost_INR"]
        cost_total = product_cost + data["Delivery_Cost_INR"] + data["Return_Handling_Cost_INR"]
    invalid |= ~np.isfinite(cost_total)
    quality["Invalid order rows excluded"] = int(invalid.sum())
    data = data.loc[~invalid].copy()
    if data.empty:
        raise DataError("No usable orders. Check order IDs, positive whole units, nonnegative financial amounts, checkout sales no higher than gross sales, and Yes/No return flags.")

    for field, (minimum, maximum) in OPTIONAL_NUMBERS.items():
        if field not in data:
            continue
        raw = data[field]
        values = number(raw)
        if minimum is not None:
            values = values.where(values.ge(minimum))
        if maximum is not None:
            values = values.where(values.le(maximum))
        quality[f"Invalid {field} values excluded"] = int((raw.ne("") & values.isna()).sum())
        data[field] = values
    if "Order_Date" in data:
        raw = data["Order_Date"]
        parsed = pd.to_datetime(raw, format="ISO8601", errors="coerce", utc=True)
        quality["Invalid order dates excluded from date views"] = int((raw.ne("") & parsed.isna()).sum())
        data["Order_Date"] = parsed.dt.tz_convert(None).dt.normalize()
    for field in (*DIMENSIONS, "Return_Reason"):
        if field in data:
            data[field] = data[field].replace("", pd.NA)

    before = len(data)
    data = data.drop_duplicates().reset_index(drop=True)
    quality["Duplicate rows removed"] = before - len(data)
    if data["Order_ID"].duplicated().any():
        raise DataError("Some Order_ID values refer to different rows. Supply one row per order with a unique Order_ID.")
    data["Returned"] = data["Returned"].astype(bool)
    data["Product cost"] = data["Units"] * data["Unit_Cost_INR"]
    data["Booked discounts"] = data["Gross_Sales_INR"] - data["Net_Sales_INR"]
    checkout = data["Net_Sales_INR"]
    data["Refunds"] = checkout.where(data["Returned"], 0.0)
    data["Revenue"] = checkout - data["Refunds"]
    with np.errstate(over="ignore", invalid="ignore"):
        total_sales_and_costs = (
            data["Gross_Sales_INR"] + data["Product cost"] + data["Delivery_Cost_INR"]
            + data["Return_Handling_Cost_INR"]
        ).sum()
    if not np.isfinite(total_sales_and_costs):
        raise DataError("Financial amounts exceed the calculation range. Check amounts and monetary units.")
    data["Profit"] = (
        data["Revenue"] - data["Product cost"] - data["Delivery_Cost_INR"]
        - data["Return_Handling_Cost_INR"]
    )
    quality["Usable orders"] = len(data)
    if "Contribution_Profit_INR" in data:
        reported = data["Contribution_Profit_INR"]
        quality["Orders with source contribution profit"] = int(reported.notna().sum())
        quality["Source profit differences above ₹0.01"] = discrepancy(reported, data["Profit"])
    if "Discount_Pct" in data:
        expected_checkout = data["Gross_Sales_INR"] * (1 - data["Discount_Pct"] / 100)
        quality["Checkout sales differences vs displayed discount above ₹0.01"] = discrepancy(
            data["Net_Sales_INR"], expected_checkout
        )
    if "List_Price_INR" in data:
        quality["Gross sales differences vs list price × units above ₹0.01"] = discrepancy(
            data["Gross_Sales_INR"], data["Units"] * data["List_Price_INR"]
        )
    if {"Actual_Delivery_Hours", "Promised_Delivery_Hours"} <= set(data):
        actual = data["Actual_Delivery_Hours"]
        promised = data["Promised_Delivery_Hours"]
        data["On time"] = actual.le(promised).where(actual.notna() & promised.notna()).astype("boolean")
    return data, quality


def discrepancy(reported: pd.Series, calculated: pd.Series) -> int:
    return int((reported.sub(calculated).abs() > 0.0100001).sum())


@dataclass(frozen=True)
class Levers:
    discount: float = 0.0
    returns: float = 0.0
    delivery: float = 0.0

    def __post_init__(self) -> None:
        if not all(np.isfinite(value) and 0 <= value <= 100 for value in (
            self.discount, self.returns, self.delivery
        )):
            raise ValueError("Interventions must be between 0 and 100.")

    def scale(self, share: float) -> Levers:
        return Levers(self.discount * share, self.returns * share, self.delivery * share)


@dataclass(frozen=True)
class Results:
    orders: int
    gross: float
    discounts: float
    checkout: float
    refunds: float
    revenue: float
    product: float
    delivery: float
    handling: float
    returns: float

    @property
    def profit(self) -> float:
        return self.revenue - self.product - self.delivery - self.handling

    @property
    def margin(self) -> float | None:
        return 100 * (self.profit / self.revenue) if self.revenue > 0 else None

    @property
    def return_rate(self) -> float | None:
        return 100 * self.returns / self.orders if self.orders else None


class ScenarioModel:
    def __init__(self, data: pd.DataFrame) -> None:
        self.gross = data["Gross_Sales_INR"].to_numpy()
        self.booked_discount = data["Booked discounts"].to_numpy()
        self.checkout = data["Net_Sales_INR"].to_numpy()
        self.returned = data["Returned"].to_numpy()
        self.product = float(data["Product cost"].sum())
        self.delivery = float(data["Delivery_Cost_INR"].sum())
        self.handling = float(data["Return_Handling_Cost_INR"].sum())
        self.returned_handling = float(data.loc[data["Returned"], "Return_Handling_Cost_INR"].sum())

    def evaluate(self, levers: Levers = Levers()) -> Results:
        prevented_share = levers.returns / 100
        discount_recovery = np.minimum(self.booked_discount, self.gross * (levers.discount / 100))
        checkout = self.checkout + discount_recovery
        refunded_share = 1 - prevented_share
        returned_checkout = float(checkout[self.returned].sum())
        # Add retained and recovered revenue directly to avoid cancellation near zero.
        revenue = float(checkout[~self.returned].sum()) + returned_checkout * prevented_share
        return Results(
            orders=len(self.gross),
            gross=float(self.gross.sum()),
            discounts=float((self.booked_discount - discount_recovery).sum()),
            checkout=float(checkout.sum()),
            refunds=returned_checkout * refunded_share,
            revenue=revenue,
            product=self.product,
            delivery=self.delivery * (1 - levers.delivery / 100),
            handling=self.handling - self.returned_handling * prevented_share,
            returns=float(self.returned.sum()) * refunded_share,
        )


@dataclass(frozen=True)
class Goal:
    status: str
    limits_result: Results
    levers: Levers | None = None
    result: Results | None = None


def seek_goal(model: ScenarioModel, metric: str, target: float, limits: Levers) -> Goal:
    if metric not in {"profit", "margin"} or not np.isfinite(target):
        raise ValueError("Select a valid metric and enter a finite target.")
    if metric == "margin" and target > 100:
        raise ValueError("A contribution margin target of more than 100% is invalid.")

    def meets(result: Results) -> bool:
        value = getattr(result, metric)
        return value is not None and value >= target

    baseline = model.evaluate()
    maximum = model.evaluate(limits)
    if meets(baseline):
        return Goal("already_met", maximum, Levers(), baseline)
    # Revenue only rises and costs only fall. For positive revenue, 1 - costs/revenue rises.
    if not meets(maximum):
        return Goal("unattainable", maximum)

    lower, upper = 0.0, 1.0
    for _ in range(45):
        midpoint = (lower + upper) / 2
        if meets(model.evaluate(limits.scale(midpoint))):
            upper = midpoint
        else:
            lower = midpoint

    # Round up to match the percentages shown to managers and recheck those inputs.
    raw = limits.scale(upper)
    levers = Levers(*(
        min(limit, np.ceil(value * 100) / 100)
        for value, limit in zip(
            (raw.discount, raw.returns, raw.delivery),
            (limits.discount, limits.returns, limits.delivery),
            strict=True,
        )
    ))
    result = model.evaluate(levers)
    if not meets(result):
        return Goal("not_found", maximum)
    return Goal("found", maximum, levers, result)
