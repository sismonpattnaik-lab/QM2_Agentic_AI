# Profitability Review

A Streamlit decision-support application for e-commerce contribution, returns, delivery and customer satisfaction. Upload a CSV, filter to the business segment you want to investigate, and compare historical results with hypothetical interventions.

## Run locally

The project was tested on **Python 3.13**. Use the project interpreter explicitly for all package installation and execution.

### macOS and Linux

```bash
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m streamlit run app.py --server.address 127.0.0.1
```

If `.venv` already exists and uses Python 3.13 with `include-system-site-packages = false` in `.venv/pyvenv.cfg`, start at the installation command. For the current local setup, the standalone base runtime lives in the ignored `.venv-runtime/` directory and is needed by `.venv`.

### Windows PowerShell

```powershell
py -3.13 -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
.venv/Scripts/python.exe -m streamlit run app.py --server.address 127.0.0.1
```

Open [the local app](http://127.0.0.1:8501). The dashboard starts with an empty upload control and reads the selected file into memory for that session. Replacing or clearing the upload resets the analysis and filters. The app does not persist uploads, share them through a cache, log their contents, or send them to external services. Do not upload confidential or personal data to the public classroom app.

## CSV format

Use a UTF-8, comma-separated file of up to 25 MB with one row per order. The filename can vary. Column headers are case-sensitive. Whitespace around headers and text values is trimmed. Use plain numbers without thousands separators or currency symbols. Currency columns are in INR.

| Required column | Meaning |
| --- | --- |
| `Order_ID` | Unique order identifier |
| `Units` | Positive whole number of items in the order |
| `Gross_Sales_INR` | Recorded sales before discounts and refunds |
| `Net_Sales_INR` | Recorded checkout sales after discounts and before refunds |
| `Unit_Cost_INR` | Product cost per unit |
| `Delivery_Cost_INR` | Outbound delivery cost for the order |
| `Return_Handling_Cost_INR` | Return-handling cost recorded for the order, zero where there is no charge |
| `Returned` | Yes/No, true/false or 1/0 |

Optional fields support segmentation (`Category`, `Campaign`, `City`, `Product`, `Sales_Channel`), ISO-format dates (`Order_Date`), delivery (`Promised_Delivery_Hours`, `Actual_Delivery_Hours`), ratings (`Customer_Rating` from 1 to 5), return reasons (`Return_Reason`), and source checks (`Discount_Pct` from 0 to 100, `List_Price_INR`, `Contribution_Profit_INR`). Extra columns are ignored. Duplicate analysis rows are collapsed. Conflicting rows sharing an order ID cause validation to fail. Invalid financial or order rows are excluded and counted. Invalid optional values are excluded only from their relevant analyses. See **Methodology** for quality and reconciliation counts.

## Accounting and decisions

Booked discounts are gross sales minus recorded checkout sales. Recognized revenue is checkout sales less the full checkout amount of returned orders. Contribution subtracts units × unit cost, outbound delivery and recorded return handling from recognized revenue. Product and delivery costs remain on returned orders. Contribution margin uses recognized revenue as the denominator. Source profit and the nominal discount percentage serve as reconciliation checks. The model excludes overhead, unrecorded fees, campaign expenses, taxes and inventory recovery.

The **Performance** tab provides descriptive comparisons, with denominators and group sizes where applicable. **What-if & targets** applies percentage-point discount reductions capped at each recorded discount, proportionally prevents a share of observed returns, and reduces outbound delivery costs. Return prevention restores revised checkout revenue and removes associated handling expense. The combined model recalculates refunds after revising checkout sales. It holds volume, mix, product cost and unmodelled expenses fixed. Use the stand-alone lift ranking to choose interventions to investigate and validate feasibility, implementation cost, customer response and operating impact before acting.

Goal-seeking tests the upper limits, where contribution and any defined contribution margin are maximized under the model. It then searches a path that applies the same fraction of each intervention's maximum and checks the rounded package. The app distinguishes an infeasible target within model limits from a search that did not verify a package. An undefined margin means recognized revenue is zero.

## Deploy later to Streamlit Community Cloud

Keep `app.py`, `analytics.py`, `requirements.txt`, and `.streamlit/config.toml` in the repository. Keep all datasets, credentials, runtime directories and virtual environments outside version control. In Community Cloud choose the app repository, branch and `app.py` main file. Under **Advanced settings**, select **Python 3.13**, then deploy. The app needs no external APIs or secrets and starts with an upload prompt. [Community Cloud deployment guide](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app)
