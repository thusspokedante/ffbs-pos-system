"""
Zero-dependency Python 3 HTTP + SQLite server for Fast Food Billing System (FFBS) v1.1.
Implements the full SRS feature set so it runs immediately via `python server.py`.
"""
import hashlib
import json
import os
import secrets
import sqlite3
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "ffbs_v1.db")
STATIC_DIR = os.path.join(BASE_DIR, "static")
GST_RATE_HALF = 0.025  # 2.5% CGST + 2.5% SGST = 5.0% GST
ACTIVE_SESSIONS = {}

INITIAL_MENU = [
    ("BRG-01", "Classic Veg Burger", "Burgers", 120.00, "Crispy herb patty, lettuce, tomato & house mayo", 1, 1),
    ("BRG-02", "Double Cheese Smash Burger", "Burgers", 190.00, "Double flame-grilled patty with aged cheddar slice", 0, 1),
    ("BRG-03", "Peri-Peri Paneer Burger", "Burgers", 165.00, "Spiced grilled cottage cheese with jalapeno slaw", 1, 1),
    ("BRG-04", "Crispy Chicken Zinger", "Burgers", 175.00, "Crunchy spiced chicken fillet & chipotle sauce", 0, 1),
    ("SID-01", "Salted Crinkle Fries", "Sides", 80.00, "Golden crispy fries seasoned with sea salt", 1, 1),
    ("SID-02", "Peri-Peri Cheese Fries", "Sides", 115.00, "Loaded fries topped with warm cheddar & peri-peri dust", 1, 1),
    ("SID-03", "Crispy Chicken Nuggets (6 pc)", "Sides", 130.00, "Bite-sized golden chicken nuggets with garlic dip", 0, 1),
    ("SID-04", "Loaded Jalapeno Nachos", "Sides", 140.00, "Tortilla chips, salsa & cheese (Out of Stock demo item)", 1, 0),
    ("BEV-01", "Chilled Cola (330 ml)", "Beverages", 60.00, "Ice-cold carbonated cola beverage", 1, 1),
    ("BEV-02", "Fresh Mint Lime Soda", "Beverages", 75.00, "Refreshing sweet & salted lime fizz with crushed mint", 1, 1),
    ("BEV-03", "Belgian Cold Coffee", "Beverages", 110.00, "Blended espresso cold coffee with chocolate drizzle", 1, 1),
    ("CMB-01", "Veg Burger + Fries + Cola Combo", "Combos", 230.00, "Classic Veg Burger, Regular Fries & Chilled Cola", 1, 1),
    ("CMB-02", "Chicken Zinger + Fries + Cola Combo", "Combos", 285.00, "Crispy Chicken Zinger, Regular Fries & Chilled Cola", 0, 1),
]


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000
    ).hex()
    return f"{salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt, _ = stored_hash.split("$", 1)
    except ValueError:
        return False
    return secrets.compare_digest(hash_password(password, salt), stored_hash)


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db():
    conn = get_conn()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                full_name TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'Cashier',
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS menu_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sku TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                price REAL NOT NULL,
                description TEXT DEFAULT '',
                is_veg INTEGER DEFAULT 1,
                in_stock INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_number TEXT UNIQUE NOT NULL,
                kot_number TEXT UNIQUE NOT NULL,
                order_type TEXT NOT NULL DEFAULT 'Dine-In',
                table_or_token TEXT DEFAULT 'Token #1',
                cashier_name TEXT NOT NULL,
                gross_subtotal REAL NOT NULL,
                discount_type TEXT DEFAULT 'none',
                discount_value REAL DEFAULT 0.0,
                discount_amount REAL DEFAULT 0.0,
                taxable_amount REAL NOT NULL,
                cgst_amount REAL NOT NULL,
                sgst_amount REAL NOT NULL,
                net_total REAL NOT NULL,
                payment_mode TEXT NOT NULL DEFAULT 'Cash',
                payment_ref TEXT DEFAULT '',
                amount_tendered REAL NOT NULL,
                change_returned REAL NOT NULL DEFAULT 0.0,
                status TEXT DEFAULT 'Paid',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS order_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
                menu_item_id INTEGER NOT NULL,
                sku TEXT NOT NULL,
                item_name TEXT NOT NULL,
                unit_price REAL NOT NULL,
                addon_name TEXT DEFAULT '',
                addon_price REAL DEFAULT 0.0,
                quantity INTEGER NOT NULL,
                kitchen_note TEXT DEFAULT '',
                line_total REAL NOT NULL
            );
            """
        )
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            conn.executemany(
                "INSERT INTO users (username, full_name, role, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                [
                    ("sahil", "Mohammad Sahil Ahmed", "Manager", hash_password("sahil123"), now_str),
                    ("cashier", "Counter Cashier 01", "Cashier", hash_password("cashier123"), now_str),
                ],
            )
        if conn.execute("SELECT COUNT(*) FROM menu_items").fetchone()[0] == 0:
            conn.executemany(
                "INSERT INTO menu_items (sku, name, category, price, description, is_veg, in_stock) VALUES (?, ?, ?, ?, ?, ?, ?)",
                INITIAL_MENU,
            )
        conn.commit()
    finally:
        conn.close()


def compute_billing(conn, items, discount_type, discount_value, payment_mode, amount_tendered):
    if not items:
        return None, (400, "Order cart cannot be empty.")

    lines = []
    gross_subtotal = 0.0
    for it in items:
        mid = int(it.get("menu_item_id", 0))
        qty = int(it.get("quantity", 1))
        addon_name = str(it.get("addon_name", "")).strip()
        addon_price = round(float(it.get("addon_price", 0.0)), 2)
        kitchen_note = str(it.get("kitchen_note", "")).strip()
        if qty < 1:
            return None, (400, "Quantity must be at least 1.")
        row = conn.execute("SELECT * FROM menu_items WHERE id = ?", (mid,)).fetchone()
        if not row:
            return None, (404, f"Menu item ID {mid} not found.")
        if not row["in_stock"]:
            return None, (400, f"Item '{row['name']}' is currently out of stock.")
        unit_total = round(float(row["price"]) + addon_price, 2)
        line_total = round(unit_total * qty, 2)
        gross_subtotal = round(gross_subtotal + line_total, 2)
        lines.append({
            "menu_item_id": row["id"],
            "sku": row["sku"],
            "item_name": row["name"],
            "unit_price": float(row["price"]),
            "addon_name": addon_name,
            "addon_price": addon_price,
            "quantity": qty,
            "kitchen_note": kitchen_note,
            "line_total": line_total,
        })

    dtype = str(discount_type or "none").lower()
    dval = float(discount_value or 0.0)
    if dtype == "percent":
        pct = min(max(dval, 0.0), 100.0)
        discount_amount = round(gross_subtotal * (pct / 100.0), 2)
    elif dtype == "flat":
        discount_amount = round(min(max(dval, 0.0), gross_subtotal), 2)
    else:
        dtype = "none"
        discount_amount = 0.0

    taxable_amount = round(max(gross_subtotal - discount_amount, 0.0), 2)
    cgst_amount = round(taxable_amount * GST_RATE_HALF, 2)
    sgst_amount = round(taxable_amount * GST_RATE_HALF, 2)
    net_total = round(taxable_amount + cgst_amount + sgst_amount, 2)

    pmode = payment_mode if payment_mode in ("Cash", "UPI", "Card") else "Cash"
    if pmode == "Cash":
        tendered = round(float(amount_tendered or 0.0), 2)
        change_returned = round(max(tendered - net_total, 0.0), 2)
    else:
        tendered = net_total
        change_returned = 0.0

    return {
        "lines": lines,
        "gross_subtotal": gross_subtotal,
        "discount_type": dtype,
        "discount_value": round(dval, 2),
        "discount_amount": discount_amount,
        "taxable_amount": taxable_amount,
        "cgst_amount": cgst_amount,
        "sgst_amount": sgst_amount,
        "net_total": net_total,
        "payment_mode": pmode,
        "amount_tendered": tendered,
        "change_returned": change_returned,
    }, None


def fetch_order_dict(conn, order_id: int):
    o = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not o:
        return None
    items = conn.execute("SELECT * FROM order_items WHERE order_id = ? ORDER BY id ASC", (order_id,)).fetchall()
    d = dict(o)
    d["items"] = [dict(it) for it in items]
    return d


class FFBSHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send_json(self, status: int, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length == 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw)

    def _get_user(self):
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return None
        token = auth.split(" ", 1)[1].strip()
        return ACTIVE_SESSIONS.get(token)

    def _require_user(self, manager_only: bool = False):
        user = self._get_user()
        if not user:
            self._send_json(401, {"detail": "Not authenticated."})
            return None
        if manager_only and user.get("role") != "Manager":
            self._send_json(403, {"detail": "Manager access required."})
            return None
        return user

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/" or path == "/index.html":
            index_file = os.path.join(STATIC_DIR, "index.html")
            with open(index_file, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return

        if path == "/api/auth/me":
            user = self._get_user()
            if not user:
                return self._send_json(401, {"detail": "Not authenticated."})
            return self._send_json(200, {"user": user})

        if path == "/api/menu":
            cat = qs.get("category", [None])[0]
            q = qs.get("q", [None])[0]
            conn = get_conn()
            try:
                rows = conn.execute("SELECT * FROM menu_items ORDER BY id ASC").fetchall()
                res = []
                for r in rows:
                    if cat and cat != "All" and r["category"] != cat:
                        continue
                    if q:
                        ql = q.strip().lower()
                        if ql not in r["name"].lower() and ql not in r["sku"].lower() and ql not in r["category"].lower():
                            continue
                    item = dict(r)
                    item["is_veg"] = bool(item["is_veg"])
                    item["in_stock"] = bool(item["in_stock"])
                    res.append(item)
                return self._send_json(200, res)
            finally:
                conn.close()

        if path == "/api/orders":
            q = qs.get("q", [None])[0]
            conn = get_conn()
            try:
                rows = conn.execute("SELECT id FROM orders ORDER BY id DESC").fetchall()
                orders = [fetch_order_dict(conn, r["id"]) for r in rows]
                if q:
                    ql = q.strip().lower()
                    orders = [
                        o for o in orders
                        if ql in o["order_number"].lower()
                        or ql in o["kot_number"].lower()
                        or ql in o["cashier_name"].lower()
                        or ql in o["payment_mode"].lower()
                    ]
                return self._send_json(200, orders)
            finally:
                conn.close()

        if path.startswith("/api/orders/"):
            try:
                oid = int(path.split("/")[-1])
            except ValueError:
                return self._send_json(400, {"detail": "Invalid order ID."})
            conn = get_conn()
            try:
                od = fetch_order_dict(conn, oid)
                if not od:
                    return self._send_json(404, {"detail": "Order not found."})
                return self._send_json(200, od)
            finally:
                conn.close()

        if path == "/api/reports/daily":
            conn = get_conn()
            try:
                rows = conn.execute("SELECT * FROM orders").fetchall()
                total_orders = len(rows)
                gross_sales = round(sum(r["gross_subtotal"] for r in rows), 2)
                total_discounts = round(sum(r["discount_amount"] for r in rows), 2)
                total_cgst = round(sum(r["cgst_amount"] for r in rows), 2)
                total_sgst = round(sum(r["sgst_amount"] for r in rows), 2)
                net_revenue = round(sum(r["net_total"] for r in rows), 2)
                by_mode = {"Cash": 0.0, "UPI": 0.0, "Card": 0.0}
                for r in rows:
                    if r["payment_mode"] in by_mode:
                        by_mode[r["payment_mode"]] = round(by_mode[r["payment_mode"]] + r["net_total"], 2)
                return self._send_json(200, {
                    "report_date": datetime.now(timezone.utc).date().isoformat(),
                    "total_orders": total_orders,
                    "gross_sales": gross_sales,
                    "total_discounts": total_discounts,
                    "total_cgst": total_cgst,
                    "total_sgst": total_sgst,
                    "total_gst": round(total_cgst + total_sgst, 2),
                    "net_revenue": net_revenue,
                    "payment_breakdown": by_mode,
                })
            finally:
                conn.close()

        self._send_json(404, {"detail": "Not found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        data = self._read_json()

        if path == "/api/auth/register":
            uname = str(data.get("username", "")).strip().lower()
            full_name = str(data.get("full_name", "")).strip()
            role = data.get("role", "Cashier")
            password = str(data.get("password", ""))
            if len(uname) < 3 or len(full_name) < 2 or len(password) < 4:
                return self._send_json(400, {"detail": "Please fill valid username, full name, and password (min 4 chars)."})
            role = role if role in ("Cashier", "Manager") else "Cashier"
            conn = get_conn()
            try:
                if conn.execute("SELECT id FROM users WHERE username = ?", (uname,)).fetchone():
                    return self._send_json(400, {"detail": "Username already exists."})
                now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                cur = conn.execute(
                    "INSERT INTO users (username, full_name, role, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                    (uname, full_name, role, hash_password(password), now_str),
                )
                conn.commit()
                token = secrets.token_urlsafe(24)
                profile = {"id": cur.lastrowid, "username": uname, "full_name": full_name, "role": role}
                ACTIVE_SESSIONS[token] = profile
                return self._send_json(200, {"token": token, "user": profile})
            finally:
                conn.close()

        if path == "/api/auth/login":
            uname = str(data.get("username", "")).strip().lower()
            password = str(data.get("password", ""))
            conn = get_conn()
            try:
                u = conn.execute("SELECT * FROM users WHERE username = ?", (uname,)).fetchone()
                if not u or not verify_password(password, u["password_hash"]):
                    return self._send_json(401, {"detail": "Invalid username or password."})
                token = secrets.token_urlsafe(24)
                profile = {"id": u["id"], "username": u["username"], "full_name": u["full_name"], "role": u["role"]}
                ACTIVE_SESSIONS[token] = profile
                return self._send_json(200, {"token": token, "user": profile})
            finally:
                conn.close()

        if path == "/api/auth/logout":
            auth = self.headers.get("Authorization", "")
            if auth.startswith("Bearer "):
                ACTIVE_SESSIONS.pop(auth.split(" ", 1)[1].strip(), None)
            return self._send_json(200, {"message": "Logged out"})

        if path == "/api/menu":
            user = self._require_user(manager_only=True)
            if not user:
                return
            sku = str(data.get("sku", "")).strip().upper()
            name = str(data.get("name", "")).strip()
            cat = str(data.get("category", "")).strip()
            price = float(data.get("price", 0))
            desc = str(data.get("description", "")).strip()
            is_veg = 1 if data.get("is_veg", True) else 0
            in_stock = 1 if data.get("in_stock", True) else 0
            if not sku or not name or not cat or price <= 0:
                return self._send_json(400, {"detail": "SKU, Name, Category, and positive Price are required."})
            conn = get_conn()
            try:
                if conn.execute("SELECT id FROM menu_items WHERE sku = ?", (sku,)).fetchone():
                    return self._send_json(400, {"detail": f"SKU '{sku}' already exists."})
                cur = conn.execute(
                    "INSERT INTO menu_items (sku, name, category, price, description, is_veg, in_stock) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (sku, name, cat, round(price, 2), desc, is_veg, in_stock),
                )
                conn.commit()
                row = dict(conn.execute("SELECT * FROM menu_items WHERE id = ?", (cur.lastrowid,)).fetchone())
                row["is_veg"] = bool(row["is_veg"])
                row["in_stock"] = bool(row["in_stock"])
                return self._send_json(200, row)
            finally:
                conn.close()

        if path == "/api/billing/preview":
            conn = get_conn()
            try:
                calc, err = compute_billing(
                    conn,
                    data.get("items", []),
                    data.get("discount_type", "none"),
                    data.get("discount_value", 0.0),
                    data.get("payment_mode", "Cash"),
                    data.get("amount_tendered", 0.0),
                )
                if err:
                    return self._send_json(err[0], {"detail": err[1]})
                return self._send_json(200, calc)
            finally:
                conn.close()

        if path == "/api/orders":
            user = self._get_user()
            if not user:
                return self._send_json(401, {"detail": "Not authenticated."})
            conn = get_conn()
            try:
                calc, err = compute_billing(
                    conn,
                    data.get("items", []),
                    data.get("discount_type", "none"),
                    data.get("discount_value", 0.0),
                    data.get("payment_mode", "Cash"),
                    data.get("amount_tendered", 0.0),
                )
                if err:
                    return self._send_json(err[0], {"detail": err[1]})
                if calc["payment_mode"] == "Cash" and calc["amount_tendered"] < calc["net_total"]:
                    return self._send_json(
                        400,
                        {"detail": f"Cash tendered (₹{calc['amount_tendered']:.2f}) is less than Net Total (₹{calc['net_total']:.2f})."},
                    )
                count_today = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] + 1
                now_utc = datetime.now(timezone.utc)
                stamp = now_utc.strftime("%Y%m%d")
                order_number = f"INV-{stamp}-{count_today:04d}"
                kot_number = f"KOT-{count_today:03d}"
                now_str = now_utc.strftime("%Y-%m-%d %H:%M:%S")
                cur = conn.execute(
                    """
                    INSERT INTO orders (
                        order_number, kot_number, order_type, table_or_token, cashier_name,
                        gross_subtotal, discount_type, discount_value, discount_amount,
                        taxable_amount, cgst_amount, sgst_amount, net_total,
                        payment_mode, payment_ref, amount_tendered, change_returned, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Paid', ?)
                    """,
                    (
                        order_number,
                        kot_number,
                        data.get("order_type", "Dine-In"),
                        str(data.get("table_or_token", "Token #1")).strip(),
                        user["full_name"],
                        calc["gross_subtotal"],
                        calc["discount_type"],
                        calc["discount_value"],
                        calc["discount_amount"],
                        calc["taxable_amount"],
                        calc["cgst_amount"],
                        calc["sgst_amount"],
                        calc["net_total"],
                        calc["payment_mode"],
                        str(data.get("payment_ref", "")).strip(),
                        calc["amount_tendered"],
                        calc["change_returned"],
                        now_str,
                    ),
                )
                oid = cur.lastrowid
                for ln in calc["lines"]:
                    conn.execute(
                        """
                        INSERT INTO order_items (
                            order_id, menu_item_id, sku, item_name, unit_price,
                            addon_name, addon_price, quantity, kitchen_note, line_total
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            oid,
                            ln["menu_item_id"],
                            ln["sku"],
                            ln["item_name"],
                            ln["unit_price"],
                            ln["addon_name"],
                            ln["addon_price"],
                            ln["quantity"],
                            ln["kitchen_note"],
                            ln["line_total"],
                        ),
                    )
                conn.commit()
                return self._send_json(200, fetch_order_dict(conn, oid))
            finally:
                conn.close()

        if path == "/api/orders/clear-kot":
            user = self._require_user(manager_only=True)
            if not user:
                return
            conn = get_conn()
            try:
                cur = conn.execute("UPDATE orders SET status = 'Completed' WHERE status != 'Completed'")
                conn.commit()
                return self._send_json(200, {"cleared": cur.rowcount})
            finally:
                conn.close()

        self._send_json(404, {"detail": "Not found"})

    def do_PATCH(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path.startswith("/api/orders/") and path.endswith("/complete"):
            user = self._get_user()
            if not user:
                return self._send_json(401, {"detail": "Not authenticated."})
            parts = path.strip("/").split("/")
            try:
                oid = int(parts[2])
            except (IndexError, ValueError):
                return self._send_json(400, {"detail": "Invalid order ID."})
            conn = get_conn()
            try:
                row = conn.execute("SELECT id FROM orders WHERE id = ?", (oid,)).fetchone()
                if not row:
                    return self._send_json(404, {"detail": "Order not found."})
                conn.execute("UPDATE orders SET status = 'Completed' WHERE id = ?", (oid,))
                conn.commit()
                return self._send_json(200, fetch_order_dict(conn, oid))
            finally:
                conn.close()

        if not path.startswith("/api/menu/"):
            return self._send_json(404, {"detail": "Not found"})
        user = self._require_user(manager_only=True)
        if not user:
            return
        try:
            mid = int(path.split("/")[-1])
        except ValueError:
            return self._send_json(400, {"detail": "Invalid menu item ID."})
        data = self._read_json()
        conn = get_conn()
        try:
            row = conn.execute("SELECT * FROM menu_items WHERE id = ?", (mid,)).fetchone()
            if not row:
                return self._send_json(404, {"detail": "Menu item not found."})
            name = str(data["name"]).strip() if "name" in data and data["name"] is not None else row["name"]
            cat = str(data["category"]).strip() if "category" in data and data["category"] is not None else row["category"]
            price = round(float(data["price"]), 2) if "price" in data and data["price"] is not None else row["price"]
            if not name or not cat or price <= 0:
                return self._send_json(400, {"detail": "Name, Category, and positive Price are required."})
            desc = str(data["description"]).strip() if "description" in data and data["description"] is not None else row["description"]
            is_veg = (1 if data["is_veg"] else 0) if "is_veg" in data and data["is_veg"] is not None else row["is_veg"]
            in_stock = (1 if data["in_stock"] else 0) if "in_stock" in data and data["in_stock"] is not None else row["in_stock"]
            conn.execute(
                "UPDATE menu_items SET name=?, category=?, price=?, description=?, is_veg=?, in_stock=? WHERE id=?",
                (name, cat, price, desc, is_veg, in_stock, mid),
            )
            conn.commit()
            updated = dict(conn.execute("SELECT * FROM menu_items WHERE id = ?", (mid,)).fetchone())
            updated["is_veg"] = bool(updated["is_veg"])
            updated["in_stock"] = bool(updated["in_stock"])
            return self._send_json(200, updated)
        finally:
            conn.close()

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/api/orders":
            user = self._require_user(manager_only=True)
            if not user:
                return
            conn = get_conn()
            try:
                count = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
                conn.execute("DELETE FROM order_items")
                conn.execute("DELETE FROM orders")
                conn.commit()
                return self._send_json(200, {"deleted": count})
            finally:
                conn.close()

        if not path.startswith("/api/menu/"):
            return self._send_json(404, {"detail": "Not found"})
        user = self._require_user(manager_only=True)
        if not user:
            return
        try:
            mid = int(path.split("/")[-1])
        except ValueError:
            return self._send_json(400, {"detail": "Invalid menu item ID."})
        conn = get_conn()
        try:
            row = conn.execute("SELECT id FROM menu_items WHERE id = ?", (mid,)).fetchone()
            if not row:
                return self._send_json(404, {"detail": "Menu item not found."})
            conn.execute("DELETE FROM menu_items WHERE id = ?", (mid,))
            conn.commit()
            return self._send_json(200, {"deleted": mid})
        finally:
            conn.close()


if __name__ == "__main__":
    init_db()
    port = int(os.environ.get("PORT", "8000"))
    server = ThreadingHTTPServer(("127.0.0.1", port), FFBSHandler)
    print(f"FFBS v1.1 Server running at http://127.0.0.1:{port} (Press Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down FFBS server...")
    finally:
        server.server_close()
        print("Server stopped cleanly.")
