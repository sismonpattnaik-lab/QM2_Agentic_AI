"""Streamlit entry point for the e-commerce profitability dashboard."""

from __future__ import annotations

from hashlib import sha256

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from analytics import DIMENSIONS, REQUIRED, DataError, Levers, Results, ScenarioModel, load_orders, seek_goal

TEAL = "#087d71"
RED = "#b33e54"
NAVY = "#234a72"
LEVER_LABELS = (
    "Discount reduction (pp)",
    "Historical returns prevented (%)",
    "Delivery cost reduction (%)",
)
ACTION_LABELS = ("Tighten discounting", "Prevent returns", "Reduce delivery cost")


def money(value: float) -> str:
    return f"{'−' if value < 0 else ''}₹{abs(value):,.2f}"


def percent(value: float | None) -> str:
    return "—" if value is None else f"{value:,.2f}%"


def difference(new: float | None, old: float | None) -> str | None:
    return None if new is None or old is None else f"{new - old:+,.2f} pp"


def clear_analysis() -> None:
    for key in list(st.session_state):
        if key.startswith("analysis_"):
            del st.session_state[key]


def filter_orders(data: pd.DataFrame) -> pd.DataFrame:
    selected = data
    with st.sidebar:
        st.header("Filters")
        st.caption("Selections apply to historical results and scenarios.")
        for field, label in DIMENSIONS.items():
            if field not in data:
                continue
            values = data[field].fillna("(Unspecified)")
            chosen = st.multiselect(label, sorted(values.unique()), key=f"analysis_filter_{field}")
            if chosen:
                selected = selected.loc[values.loc[selected.index].isin(chosen)]
        returned = st.radio("Order outcome", ["All orders", "Kept", "Returned"], key="analysis_outcome")
        if returned != "All orders":
            selected = selected.loc[selected["Returned"].eq(returned == "Returned")]
        if "Order_Date" in data and data["Order_Date"].notna().any():
            if st.checkbox("Filter by order date", key="analysis_use_date"):
                earliest = data["Order_Date"].min().date()
                latest = data["Order_Date"].max().date()
                dates = st.date_input(
                    "Order dates", (earliest, latest), min_value=earliest, max_value=latest,
                    key="analysis_dates",
                )
                if len(dates) != 2:
                    st.info("Select both dates to apply the range.")
                else:
                    selected = selected.loc[
                        selected["Order_Date"].between(pd.Timestamp(dates[0]), pd.Timestamp(dates[1]))
                    ]
        st.metric("Orders in view", f"{len(selected):,} / {len(data):,}")
    return selected


def chart(figure: go.Figure, *, height: int = 340) -> None:
    figure.update_layout(
        height=height,
        margin={"l": 8, "r": 18, "t": 12, "b": 8},
        hoverlabel={"namelength": -1},
        legend={"orientation": "h", "y": 1.12, "title_text": ""},
    )
    st.plotly_chart(figure, width="stretch", config={"displaylogo": False})


def show_kpis(data: pd.DataFrame, actual: Results) -> None:
    for column, (label, value, help_text) in zip(st.columns(3), (
        ("Gross sales", money(actual.gross), "Order value before discounts and refunds."),
        ("Recognized revenue", money(actual.revenue), "Checkout sales less refunds on returned orders."),
        ("Contribution profit", money(actual.profit), "Recognized revenue less product, delivery and return-handling costs."),
    ), strict=True):
        column.metric(label, value, help=help_text, border=True)

    rating = data.get("Customer_Rating", pd.Series(dtype=float)).dropna()
    delivered = data.get("On time", pd.Series(dtype="boolean")).dropna()
    for column, (label, value, note) in zip(st.columns(4), (
        ("Contribution margin", percent(actual.margin), "Profit ÷ recognized revenue"),
        ("Return rate", percent(actual.return_rate), f"{actual.returns:,.0f} returned orders"),
        ("Customer rating", f"{rating.mean():.2f} / 5" if len(rating) else "—", f"{len(rating):,} valid ratings"),
        ("On-time delivery", percent(100 * delivered.mean() if len(delivered) else None), f"{len(delivered):,} orders with both timings"),
    ), strict=True):
        with column.container(border=True):
            st.metric(label, value)
            st.caption(note)


def contribution_bridge(actual: Results) -> None:
    st.subheader("From gross sales to contribution")
    steps = ["Gross sales", "Discounts", "Checkout sales", "Return refunds", "Recognized revenue",
             "Product cost", "Delivery cost", "Return handling", "Contribution"]
    amounts = [actual.gross, -actual.discounts, actual.checkout, -actual.refunds, actual.revenue,
               -actual.product, -actual.delivery, -actual.handling, actual.profit]
    figure = go.Figure(go.Waterfall(
        x=steps,
        y=[actual.gross, -actual.discounts, 0, -actual.refunds, 0,
           -actual.product, -actual.delivery, -actual.handling, 0],
        measure=["absolute", "relative", "total", "relative", "total", "relative", "relative", "relative", "total"],
        customdata=[money(value) for value in amounts],
        hovertemplate="%{x} · %{customdata}<extra></extra>",
        connector={"line": {"color": "#9aacc0"}},
        increasing={"marker": {"color": TEAL}},
        decreasing={"marker": {"color": RED}},
        totals={"marker": {"color": NAVY}},
    ))
    figure.update_yaxes(tickprefix="₹", title="Amount (INR)", zeroline=True)
    chart(figure, height=360)


def group_summary(data: pd.DataFrame, field: str) -> pd.DataFrame:
    grouped = data.groupby(data[field].astype("string").fillna("(Unspecified)"), sort=False)
    result = grouped.agg(
        Orders=("Returned", "size"),
        Returns=("Returned", "sum"),
        Gross=("Gross_Sales_INR", "sum"),
        Revenue=("Revenue", "sum"),
        Contribution=("Profit", "sum"),
        Discounts=("Booked discounts", "sum"),
    )
    result["Margin %"] = 100 * (result["Contribution"] / result["Revenue"].where(result["Revenue"] > 0))
    result["Returns %"] = 100 * result["Returns"] / result["Orders"]
    result["Discount %"] = 100 * (result["Discounts"] / result["Gross"].where(result["Gross"] > 0))
    if "On time" in data:
        result["On time %"] = 100 * grouped["On time"].mean().astype(float)
    if "Customer_Rating" in data:
        result["Rating"] = grouped["Customer_Rating"].mean()
    return result.sort_values("Contribution")


def management_insights(data: pd.DataFrame, actual: Results, segments: pd.DataFrame, label: str) -> None:
    st.subheader("Management Insights")
    with st.container(border=True):
        loss = data["Profit"].lt(0)
        total_loss = float(-data.loc[loss, "Profit"].sum())
        return_loss = float(-data.loc[loss & data["Returned"], "Profit"].sum())
        st.markdown("**Loss-making orders**")
        if total_loss:
            st.text(
                f"{int(loss.sum()):,} orders contributed a total loss of {money(total_loss)}. "
                f"Returns account for {return_loss / total_loss:.1%} of that loss."
            )
        else:
            st.text("No orders in this selection recorded negative contribution.")
        st.markdown("**Where to investigate**")
        if not segments.empty:
            name, row = segments.iloc[0].name, segments.iloc[0]
            description = "largest contribution loss" if row["Contribution"] < 0 else "lowest total contribution"
            st.text(
                f"Across {label.lower()} groups, {name} has the {description} "
                f"({money(row['Contribution'])} across {int(row['Orders']):,} orders, "
                f"{percent(row['Margin %']) if pd.notna(row['Margin %']) else 'unavailable'} margin)."
            )
        if actual.gross > 0:
            st.text(f"Booked discounts account for {actual.discounts / actual.gross:.1%} of gross sales. Refunds reversed {money(actual.refunds)} of checkout sales.")
        if "Return_Reason" in data:
            reasons = data.loc[data["Returned"], "Return_Reason"].value_counts()
            if not reasons.empty:
                st.text(f"{reasons.index[0]} was the most recorded return reason ({reasons.iloc[0]:,} of {reasons.sum():,} returns with a reason).")
        if "On time" in data:
            late = data.loc[data["On time"].eq(False), "Returned"]
            on_time = data.loc[data["On time"].eq(True), "Returned"]
            if len(late) and len(on_time):
                st.markdown("**Delivery and returns**")
                st.text(
                    f"Return rates were {late.mean():.1%} across {len(late):,} late orders and "
                    f"{on_time.mean():.1%} across {len(on_time):,} on-time orders."
                )
                st.caption("This comparison describes historical groups. It cannot establish the effect of changing delivery speed.")


def segment_chart(segments: pd.DataFrame, label: str) -> None:
    low = segments.head(6)
    high = segments.tail(6)
    displayed = pd.concat([low, high.loc[~high.index.isin(low.index)]]).sort_values("Contribution")
    # Treat uploaded labels as plain text in Plotly's HTML-aware renderer.
    names = [str(name).replace("<", "‹").replace(">", "›") for name in displayed.index]
    figure = go.Figure(go.Bar(
        x=displayed["Contribution"], y=names, orientation="h",
        marker_color=[RED if value < 0 else TEAL for value in displayed["Contribution"]],
        customdata=displayed[["Orders", "Revenue"]].to_numpy(),
        hovertemplate="%{y}<br>Contribution ₹%{x:,.2f}<br>Orders %{customdata[0]:,.0f}<br>Revenue ₹%{customdata[1]:,.2f}<extra></extra>",
    ))
    figure.update_xaxes(title="Contribution profit (INR)", tickprefix="₹")
    figure.update_yaxes(automargin=True, title=label, type="category")
    chart(figure, height=max(260, 32 * len(displayed) + 68))
    st.caption(f"Showing {len(displayed):,} of {len(segments):,} groups, ranked by total contribution. The table includes all groups.")
    table = segments.drop(columns=["Returns", "Discounts"]).rename(columns={"Gross": "Gross sales", "Contribution": "Contribution profit"})
    config = {
        field: st.column_config.NumberColumn(field, format="₹ %.2f")
        for field in ("Gross sales", "Revenue", "Contribution profit")
    }
    config.update({
        field: st.column_config.NumberColumn(field, format="%.2f%%")
        for field in table if field.endswith("%")
    })
    if "Rating" in table:
        config["Rating"] = st.column_config.NumberColumn("Rating", format="%.2f")
    st.dataframe(table.rename_axis(label), column_config=config, width="stretch", height=300)


def diagnostics(data: pd.DataFrame) -> None:
    st.subheader("Discounts, returns and margin")
    with st.container(border=True):
        eligible = data.loc[data["Gross_Sales_INR"].gt(0)].copy()
        if not eligible.empty:
            effective = 100 * (eligible["Booked discounts"] / eligible["Gross_Sales_INR"])
            eligible["Discount band"] = pd.cut(
                effective, bins=[-0.01, 0, 10, 20, 30, 50, 100],
                labels=["0%", ">0–10%", ">10–20%", ">20–30%", ">30–50%", ">50–100%"],
            )
            bands = group_summary(eligible, "Discount band").reindex(eligible["Discount band"].cat.categories).dropna(subset=["Orders"])
            plot = go.Figure()
            for label, color in (("Margin %", TEAL), ("Returns %", NAVY)):
                plot.add_bar(
                    name=label, x=bands.index, y=bands[label], marker_color=color,
                    customdata=bands["Orders"], hovertemplate="%{x}<br>%{y:.2f}%<br>%{customdata:,.0f} orders<extra>%{fullData.name}</extra>",
                )
            plot.update_layout(barmode="group")
            plot.update_yaxes(ticksuffix="%")
            plot.update_xaxes(title="Booked discounts as a share of gross sales")
            chart(plot, height=300)
            st.caption("Order mix and promotions differ across discount bands. These comparisons describe historical associations.")
        else:
            st.info("Discount bands require orders with positive gross sales.")
    if "Order_Date" in data and data["Order_Date"].notna().any():
        st.subheader("Weekly performance")
        dated = data.dropna(subset=["Order_Date"]).set_index("Order_Date")
        weekly = dated[["Revenue", "Profit"]].resample("W-MON", label="left", closed="left").sum(min_count=1)
        trend = px.line(
            weekly.rename(columns={"Profit": "Contribution profit"}), markers=True,
            color_discrete_sequence=[NAVY, TEAL],
            labels={"value": "Amount (INR)", "Order_Date": "Week starting"},
        )
        trend.update_yaxes(tickprefix="₹")
        chart(trend, height=290)


def history(data: pd.DataFrame, actual: Results) -> None:
    available = [field for field in DIMENSIONS if field in data]
    if available:
        selection = st.selectbox(
            "Compare and diagnose by", available, format_func=DIMENSIONS.get, key="analysis_grouping",
        )
        label = DIMENSIONS[selection]
        segments = group_summary(data, selection)
    else:
        label = ""
        segments = pd.DataFrame()
    management_insights(data, actual, segments, label)
    contribution_bridge(actual)
    if not segments.empty:
        st.subheader(f"Profitability by {label.lower()}")
        segment_chart(segments, label)
    diagnostics(data)


def review_controls(prefix: str, defaults: tuple[float, float, float]) -> Levers:
    columns = st.columns(3)
    return Levers(*(
        column.number_input(label, min_value=0.0, max_value=100.0, value=value, step=0.25,
                            format="%.2f", key=f"analysis_{prefix}_{index}")
        for index, (column, label, value) in enumerate(zip(columns, LEVER_LABELS, defaults, strict=True))
    ))


def scenario_comparison(actual: Results, simulated: Results) -> None:
    for column, (label, value, delta) in zip(st.columns(4), (
        ("Estimated contribution", money(simulated.profit), money(simulated.profit - actual.profit)),
        ("Estimated margin", percent(simulated.margin), difference(simulated.margin, actual.margin)),
        ("Estimated revenue", money(simulated.revenue), money(simulated.revenue - actual.revenue)),
        ("Estimated return rate", percent(simulated.return_rate), difference(simulated.return_rate, actual.return_rate)),
    ), strict=True):
        column.metric(label, value, delta, delta_color="inverse" if label == "Estimated return rate" else "normal", border=True)

    lines = (
        ("Gross sales", actual.gross, simulated.gross),
        ("Booked discounts", actual.discounts, simulated.discounts),
        ("Checkout sales", actual.checkout, simulated.checkout),
        ("Full return refunds", actual.refunds, simulated.refunds),
        ("Recognized revenue", actual.revenue, simulated.revenue),
        ("Product cost", actual.product, simulated.product),
        ("Delivery cost", actual.delivery, simulated.delivery),
        ("Return handling", actual.handling, simulated.handling),
        ("Contribution profit", actual.profit, simulated.profit),
    )
    table = pd.DataFrame(lines, columns=["Measure", "Historical", "Scenario"]).set_index("Measure")
    table["Change"] = table["Scenario"] - table["Historical"]
    with st.expander("Compare the full financial bridge"):
        st.dataframe(table, column_config={
            column: st.column_config.NumberColumn(column, format="₹ %.2f") for column in table
        }, width="stretch")


def sensitivity(model: ScenarioModel, actual: Results, limits: Levers) -> None:
    values = (limits.discount, limits.returns, limits.delivery)
    isolated = (Levers(discount=values[0]), Levers(returns=values[1]), Levers(delivery=values[2]))
    rows = sorted(zip(ACTION_LABELS, values, (
        model.evaluate(lever).profit - actual.profit for lever in isolated
    ), strict=True), key=lambda row: row[2], reverse=True)
    comparison = pd.DataFrame(rows, columns=["Intervention", "Limit", "Estimated contribution lift (INR)"])
    comparison["Limit"] = comparison["Limit"].map(lambda value: f"{value:.2f}")
    st.dataframe(comparison, hide_index=True, column_config={
        "Limit": st.column_config.TextColumn("Scale (pp or %)"),
        "Estimated contribution lift (INR)": st.column_config.NumberColumn(format="₹ %.2f"),
    }, width="stretch")
    if rows[0][2] > 0:
        st.info(f"{rows[0][0]} has the largest stand-alone estimated lift at the entered limits ({money(rows[0][2])}). Consider testing its feasibility and implementation cost first.")
    st.caption("Each intervention is tested on its own. The combined model recalculates discounts and refunds together, so the individual lifts should not be added.")


def goal_panel(model: ScenarioModel, actual: Results, limits: Levers) -> None:
    st.subheader("Find a path to a target")
    target_type = st.radio(
        "Target measure", ["Contribution profit (INR)", "Contribution margin (%)"],
        horizontal=True, key="analysis_goal_metric",
    )
    metric = "profit" if target_type.startswith("Contribution profit") else "margin"
    initial = actual.profit if metric == "profit" else (actual.margin or 0)
    desired = st.text_input(
        target_type, str(initial), key=f"analysis_target_{metric}",
        help="Enter a number without a currency or percent sign.",
    )
    try:
        target = float(desired.replace(",", "").strip())
    except ValueError:
        st.error("Enter a valid numeric target.")
        return
    try:
        goal = seek_goal(model, metric, target, limits)
    except ValueError as exc:
        st.error(str(exc))
        return

    if goal.status == "already_met":
        st.success("The selected historical results already meet this target.")
    elif goal.status == "unattainable":
        best = goal.limits_result
        value = money(best.profit) if metric == "profit" else percent(best.margin)
        st.warning(f"Unattainable within these limits and model assumptions. The best result at all three limits is {value}." if value != "—" else
                   "Unattainable within these limits. Recognized revenue is zero even at all three limits, so a margin cannot be calculated.")
    elif goal.status == "not_found":
        st.warning("The best-case result reaches the target, but the search did not verify a package at the displayed precision.")
    else:
        levers, result = goal.levers, goal.result
        st.success(f"One feasible package estimates {money(result.profit)} contribution at {percent(result.margin)} margin.")
        for column, (label, value) in zip(st.columns(3), zip(LEVER_LABELS, (
            levers.discount, levers.returns, levers.delivery
        ), strict=True), strict=True):
            column.metric(label, f"{value:.2f}")
    st.caption("The search increases all three interventions by the same fraction of their respective limits. It checks the all-limit outcome first. The suggested package does not optimize implementation cost.")


def scenarios(model: ScenarioModel, actual: Results) -> None:
    st.subheader("Compare an intervention with history")
    st.write("Adjust the assumptions for the filtered orders. Estimated results hold the order mix and volume fixed.")
    levers = review_controls("scenario", (0.0, 0.0, 0.0))
    scenario_comparison(actual, model.evaluate(levers))
    st.subheader("Prioritize interventions")
    st.write("Set practical maximums to compare stand-alone effects and bound the target search.")
    limits = review_controls("limits", (5.0, 20.0, 10.0))
    sensitivity(model, actual, limits)
    goal_panel(model, actual, limits)


def methodology(quality: dict[str, int]) -> None:
    st.subheader("How contribution is calculated")
    st.markdown("""
- **Gross sales** sum the recorded pre-discount order amounts. **Booked discounts** equal gross sales less recorded checkout sales (`Net_Sales_INR`).
- **Recognized revenue** equals checkout sales less a full checkout refund on every returned order.
- **Product cost** equals units × unit cost. Product and outbound delivery costs are retained for all orders, including returns. Return handling is deducted once as recorded. There is no inventory recovery or salvage credit.
- **Contribution profit** equals recognized revenue less product, delivery and return-handling costs. It excludes fixed overhead, taxes, campaign spend and any fees the CSV does not separately record.
- **Contribution margin** divides contribution profit by recognized revenue and is undefined when revenue is zero. Return rate uses all selected orders. Ratings average the valid 1–5 scores. On-time delivery uses orders with both delivery durations and counts actual hours at or below the promise.
- The source contribution column and displayed discount rate are reconciliation checks. The application uses recorded monetary fields for the financial bridge.
""")
    st.subheader("Assumptions behind the estimates")
    st.markdown("""
- **Discount reduction** recovers the stated percentage points of each order's gross sales, capped at its booked discount. It does not model demand, conversion, or changes to which orders return.
- **Return prevention** converts the stated share of historically returned orders to retained orders, proportionally across those orders. It recovers their scenario checkout revenue and avoids the same share of their handling expense. Product and delivery costs stay with the order. Estimated return counts can be fractional.
- **Delivery savings** apply to recorded outbound delivery costs across kept and returned orders. This intervention does not simulate speed or customer ratings.
- Combined estimates calculate revised checkout sales before refunds, so they account for how discount changes affect recovered revenue. Volumes, mix, product costs, and other expenses stay fixed. Implementation costs and behavioral responses need separate validation. The estimates are conditional and do not establish causal effects.
""")
    st.subheader("Upload quality")
    st.caption("These counts are for the whole file. Optional invalid values are omitted from their own measures. Blank optional segments appear as unspecified.")
    quality_table = pd.DataFrame(quality.items(), columns=["Check", "Count"])
    st.dataframe(quality_table, hide_index=True, width="stretch")


def main() -> None:
    st.set_page_config(page_title="Profitability Review", layout="wide")
    st.title("Profitability Review")
    st.write("Review contribution, diagnose losses, and compare interventions for e-commerce orders.")
    with st.sidebar:
        st.header("Order data")
        upload = st.file_uploader(
            "Upload a CSV", type=["csv"], max_upload_size=25, key="orders_upload", on_change=clear_analysis,
        )
        st.caption("Public classroom app. Do not upload confidential or personal data.")
    if upload is None:
        clear_analysis()
        st.info("Upload an order CSV from the sidebar to start the review.")
        with st.expander("See the required CSV columns"):
            st.code(", ".join(REQUIRED), language=None, wrap_lines=True)
            st.caption("Use one row per order and a UTF-8 comma-separated file up to 25 MB.")
        return

    # The signature and parsed rows live only in the active Streamlit session.
    contents = upload.getvalue()
    signature = (upload.name, sha256(contents).digest())
    if st.session_state.get("analysis_signature") != signature:
        clear_analysis()
        try:
            st.session_state["analysis_data"] = load_orders(contents)
        except DataError as exc:
            st.error(str(exc))
            return
        st.session_state["analysis_signature"] = signature
    data, quality = st.session_state["analysis_data"]
    selected = filter_orders(data)
    if selected.empty:
        st.warning("No orders match these filters. Clear a filter or choose a different combination.")
        return

    excluded = quality["Invalid order rows excluded"]
    if excluded:
        st.warning(f"{excluded:,} invalid order rows were excluded. See Methodology for the upload quality checks.")
    st.caption(f"Historical results for {len(selected):,} selected orders of {len(data):,} usable orders · INR")
    model = ScenarioModel(selected)
    actual = model.evaluate()
    show_kpis(selected, actual)
    historical_tab, scenario_tab, methodology_tab = st.tabs(["Performance", "What-if & targets", "Methodology"])
    with historical_tab:
        history(selected, actual)
    with scenario_tab:
        scenarios(model, actual)
    with methodology_tab:
        methodology(quality)


if __name__ == "__main__":
    main()
