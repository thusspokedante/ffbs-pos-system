import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import server  # noqa: E402

TEST_PORT = 8765
BASE = f"http://127.0.0.1:{TEST_PORT}"


def req(path, method="GET", data=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps(data).encode("utf-8") if data is not None else None
    r = urllib.request.Request(BASE + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(r) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        try:
            return err.code, json.loads(err.read().decode("utf-8"))
        finally:
            err.close()


class TestFFBSv1(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig_db_path = server.DB_PATH
        cls._tmp_dir = tempfile.TemporaryDirectory()
        server.DB_PATH = os.path.join(cls._tmp_dir.name, "test_ffbs_v1.db")
        server.ACTIVE_SESSIONS.clear()
        server.init_db()

        cls._httpd = ThreadingHTTPServer(("127.0.0.1", TEST_PORT), server.FFBSHandler)
        cls._thread = threading.Thread(target=cls._httpd.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls):
        cls._httpd.shutdown()
        cls._httpd.server_close()
        cls._thread.join(timeout=2)
        server.ACTIVE_SESSIONS.clear()
        server.DB_PATH = cls._orig_db_path
        cls._tmp_dir.cleanup()

    def _login(self, username, password):
        st, auth = req("/api/auth/login", "POST", {"username": username, "password": password})
        self.assertEqual(st, 200)
        return auth["token"], auth["user"]

    def test_invalid_login_rejection(self):
        st, body = req("/api/auth/login", "POST", {"username": "sahil", "password": "wrong-password"})
        self.assertEqual(st, 401)
        self.assertIn("invalid", body["detail"].lower())

        st, body = req("/api/auth/login", "POST", {"username": "nonexistent", "password": "password123"})
        self.assertEqual(st, 401)
        self.assertIn("invalid", body["detail"].lower())

    def test_out_of_stock_order_rejection(self):
        token, _ = self._login("cashier", "cashier123")
        st, menu = req("/api/menu")
        self.assertEqual(st, 200)
        oos_item = next(m for m in menu if not m["in_stock"])

        st, body = req(
            "/api/orders",
            "POST",
            {
                "order_type": "Takeaway",
                "table_or_token": "Token #9",
                "items": [{"menu_item_id": oos_item["id"], "quantity": 1}],
                "payment_mode": "UPI",
            },
            token=token,
        )
        self.assertEqual(st, 400)
        self.assertIn("out of stock", body["detail"].lower())

    def test_insufficient_cash_tender_rejection(self):
        token, _ = self._login("cashier", "cashier123")
        st, menu = req("/api/menu")
        self.assertEqual(st, 200)
        veg_burger = next(m for m in menu if m["sku"] == "BRG-01")  # ₹120 -> ₹126.00 with 5% GST

        st, body = req(
            "/api/orders",
            "POST",
            {
                "order_type": "Dine-In",
                "table_or_token": "Table 2",
                "items": [{"menu_item_id": veg_burger["id"], "quantity": 1}],
                "discount_type": "none",
                "discount_value": 0,
                "payment_mode": "Cash",
                "amount_tendered": 100.0,
            },
            token=token,
        )
        self.assertEqual(st, 400)
        self.assertIn("less than net total", body["detail"].lower())

    def test_discount_and_gst_math(self):
        st, menu = req("/api/menu")
        self.assertEqual(st, 200)
        veg_burger = next(m for m in menu if m["sku"] == "BRG-01")  # ₹120.00
        fries = next(m for m in menu if m["sku"] == "SID-01")       # ₹80.00
        # Gross subtotal = ₹200.00

        # Percentage discount: 10% -> ₹20.00 off -> ₹180.00 taxable -> 2.5% CGST ₹4.50 + 2.5% SGST ₹4.50 -> ₹189.00
        st, pct_calc = req(
            "/api/billing/preview",
            "POST",
            {
                "items": [
                    {"menu_item_id": veg_burger["id"], "quantity": 1},
                    {"menu_item_id": fries["id"], "quantity": 1},
                ],
                "discount_type": "percent",
                "discount_value": 10,
                "payment_mode": "Cash",
                "amount_tendered": 200,
            },
        )
        self.assertEqual(st, 200)
        self.assertEqual(pct_calc["gross_subtotal"], 200.0)
        self.assertEqual(pct_calc["discount_amount"], 20.0)
        self.assertEqual(pct_calc["taxable_amount"], 180.0)
        self.assertEqual(pct_calc["cgst_amount"], 4.5)
        self.assertEqual(pct_calc["sgst_amount"], 4.5)
        self.assertEqual(pct_calc["net_total"], 189.0)
        self.assertEqual(pct_calc["change_returned"], 11.0)

        # Flat discount: ₹50 off -> ₹150.00 taxable -> 2.5% CGST ₹3.75 + 2.5% SGST ₹3.75 -> ₹157.50
        st, flat_calc = req(
            "/api/billing/preview",
            "POST",
            {
                "items": [
                    {"menu_item_id": veg_burger["id"], "quantity": 1},
                    {"menu_item_id": fries["id"], "quantity": 1},
                ],
                "discount_type": "flat",
                "discount_value": 50,
                "payment_mode": "UPI",
                "amount_tendered": 0,
            },
        )
        self.assertEqual(st, 200)
        self.assertEqual(flat_calc["gross_subtotal"], 200.0)
        self.assertEqual(flat_calc["discount_amount"], 50.0)
        self.assertEqual(flat_calc["taxable_amount"], 150.0)
        self.assertEqual(flat_calc["cgst_amount"], 3.75)
        self.assertEqual(flat_calc["sgst_amount"], 3.75)
        self.assertEqual(flat_calc["net_total"], 157.5)
        self.assertEqual(flat_calc["change_returned"], 0.0)

    def test_role_permissions_cashier_vs_manager(self):
        cashier_token, _ = self._login("cashier", "cashier123")
        manager_token, _ = self._login("sahil", "sahil123")

        st, menu = req("/api/menu")
        self.assertEqual(st, 200)
        first_item = next(m for m in menu if m["in_stock"])

        # Cashier cannot add, edit, or delete menu items, nor clear entire KOT queue
        st, _ = req(
            "/api/menu",
            "POST",
            {"sku": "TST-99", "name": "Test Item", "category": "Sides", "price": 50},
            token=cashier_token,
        )
        self.assertEqual(st, 403)

        st, _ = req(
            f"/api/menu/{first_item['id']}",
            "PATCH",
            {"price": 999.0, "category": "Combos"},
            token=cashier_token,
        )
        self.assertEqual(st, 403)

        st, _ = req(f"/api/menu/{first_item['id']}", "DELETE", token=cashier_token)
        self.assertEqual(st, 403)

        st, _ = req("/api/orders/clear-kot", "POST", token=cashier_token)
        self.assertEqual(st, 403)

        st, _ = req("/api/orders", "DELETE", token=cashier_token)
        self.assertEqual(st, 403)

        # Cashier CAN place orders and bump individual KOTs
        st, order = req(
            "/api/orders",
            "POST",
            {
                "order_type": "Dine-In",
                "table_or_token": "Table 1",
                "items": [{"menu_item_id": first_item["id"], "quantity": 1}],
                "payment_mode": "Card",
            },
            token=cashier_token,
        )
        self.assertEqual(st, 200)
        st, bumped = req(f"/api/orders/{order['id']}/complete", "PATCH", token=cashier_token)
        self.assertEqual(st, 200)
        self.assertEqual(bumped["status"], "Completed")

        # Manager CAN add, inline-edit price/category, and delete menu items
        st, created = req(
            "/api/menu",
            "POST",
            {
                "sku": "TST-01",
                "name": "Temp Test Burger",
                "category": "Burgers",
                "price": 150.0,
                "description": "Temp test item",
                "is_veg": True,
                "in_stock": True,
            },
            token=manager_token,
        )
        self.assertEqual(st, 200)
        self.assertEqual(created["sku"], "TST-01")

        st, edited = req(
            f"/api/menu/{created['id']}",
            "PATCH",
            {"price": 175.0, "category": "Combos"},
            token=manager_token,
        )
        self.assertEqual(st, 200)
        self.assertEqual(edited["price"], 175.0)
        self.assertEqual(edited["category"], "Combos")

        st, deleted = req(f"/api/menu/{created['id']}", "DELETE", token=manager_token)
        self.assertEqual(st, 200)
        self.assertEqual(deleted["deleted"], created["id"])

    def test_end_to_end_order_kot_queue_clearing_and_report(self):
        token, _ = self._login("sahil", "sahil123")
        st, menu = req("/api/menu")
        self.assertEqual(st, 200)
        in_stock_item = next(m for m in menu if m["in_stock"])

        # Order 1 with add-on, kitchen note, 10% discount, Cash settlement
        st, order1 = req(
            "/api/orders",
            "POST",
            {
                "order_type": "Dine-In",
                "table_or_token": "Table 4",
                "items": [
                    {
                        "menu_item_id": in_stock_item["id"],
                        "quantity": 2,
                        "addon_name": "Extra Cheese Slice",
                        "addon_price": 25.0,
                        "kitchen_note": "Extra spicy",
                    }
                ],
                "discount_type": "percent",
                "discount_value": 10,
                "payment_mode": "Cash",
                "amount_tendered": 500,
            },
            token=token,
        )
        self.assertEqual(st, 200)
        self.assertTrue(order1["order_number"].startswith("INV-"))
        self.assertTrue(order1["kot_number"].startswith("KOT-"))
        self.assertGreater(order1["cgst_amount"], 0)
        self.assertEqual(order1["cgst_amount"], order1["sgst_amount"])
        self.assertEqual(order1["status"], "Paid")

        # Order 2 left active for bulk clear-kot test
        st, order2 = req(
            "/api/orders",
            "POST",
            {
                "order_type": "Takeaway",
                "table_or_token": "Token #12",
                "items": [{"menu_item_id": in_stock_item["id"], "quantity": 1}],
                "payment_mode": "UPI",
            },
            token=token,
        )
        self.assertEqual(st, 200)
        self.assertEqual(order2["status"], "Paid")

        # Bump Order 1 individually
        st, bumped = req(f"/api/orders/{order1['id']}/complete", "PATCH", token=token)
        self.assertEqual(st, 200)
        self.assertEqual(bumped["status"], "Completed")

        # Clear remaining active KOTs as Manager
        st, cleared = req("/api/orders/clear-kot", "POST", token=token)
        self.assertEqual(st, 200)
        self.assertGreaterEqual(cleared["cleared"], 1)

        # Second clear-kot should report 0 cleared
        st, cleared_again = req("/api/orders/clear-kot", "POST", token=token)
        self.assertEqual(st, 200)
        self.assertEqual(cleared_again["cleared"], 0)

        # Daily sales report retains all completed orders
        st, rep = req("/api/reports/daily")
        self.assertEqual(st, 200)
        self.assertGreaterEqual(rep["total_orders"], 2)
        self.assertGreater(rep["net_revenue"], 0)

        # Clear all orders as Manager
        st, cleared_orders = req("/api/orders", "DELETE", token=token)
        self.assertEqual(st, 200)
        self.assertGreaterEqual(cleared_orders["deleted"], 2)

        st, remaining_orders = req("/api/orders")
        self.assertEqual(st, 200)
        self.assertEqual(remaining_orders, [])

        st, rep_after = req("/api/reports/daily")
        self.assertEqual(st, 200)
        self.assertEqual(rep_after["total_orders"], 0)
        self.assertEqual(rep_after["net_revenue"], 0.0)


if __name__ == "__main__":
    unittest.main()
