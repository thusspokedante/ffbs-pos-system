# Fast Food Billing System (FFBS) — Full v1.1 Application

Complete, runnable POS & Kitchen Billing System built with **Python + FastAPI + SQLAlchemy/SQLite + Responsive HTML/CSS/JS** (plus a zero-dependency standard-library `server.py` mirror so it runs out of the box anywhere).

## Quick Start

### Option A: Zero-Dependency Run (Built-in Python 3 — No `pip install` needed)
```bash
cd ffbs_app_v1
python server.py
```
Open **http://127.0.0.1:8000** in your browser.

### Option B: FastAPI + SQLAlchemy + Uvicorn Run
```bash
cd ffbs_app_v1
pip install -r requirements.txt
uvicorn main:app --reload
```
Open **http://127.0.0.1:8000** (or **http://127.0.0.1:8000/docs** for interactive Swagger API docs).

## Demo Staff Accounts
- **Outlet Manager:** `sahil` / `sahil123`
- **Counter Cashier:** `cashier` / `cashier123`
- Or register a new Cashier/Manager account directly on the login screen.

## Implemented Features
1. **Staff Authentication & Role Session Control:** PBKDF2-SHA256 salted password hashing, Bearer session tokens, Login & Registration.
2. **POS Billing Counter:** Category filtering, live SKU/name search, Veg/Non-Veg indicators, Out-of-Stock lock, Dine-In/Takeaway + Table/Token assignment.
3. **Item Modifiers & Kitchen Notes:** Add-on modifiers (+Extra Cheese, +Peri-Peri Dust, +Dip, +Combo Upgrade) and custom kitchen prep notes per line item.
4. **Discount & GST Tax Engine:** Percentage (%) or Flat (₹) discounts, automated **CGST (2.5%) + SGST (2.5%)** calculation, and cash change-due computation.
5. **Multi-Mode Payment Settlement & Dual Slip Print:** Cash, UPI QR, and Card checkout generating both a **Customer GST Tax Invoice (`INV-...`)** and a **Kitchen Order Ticket (`KOT-...`)**.
6. **Live Kitchen KOT Queue:** Dedicated kitchen ticket view displaying items, modifiers, and prep notes.
7. **Menu & Stock Admin:** Add new SKUs, toggle In-Stock / Out-of-Stock live, and delete menu items.
8. **Orders & EOD Sales Dashboard:** KPI cards (Total Orders, Gross Sales, Discounts, Total GST, Net Revenue, Cash/UPI/Card split) and searchable invoice archive with reprint support.
