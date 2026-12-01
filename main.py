import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from database import (
    MenuItem,
    Order,
    OrderItem,
    SessionLocal,
    User,
    hash_password,
    init_db,
    verify_password,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Fast Food Billing System (FFBS) v1.1",
    description="Full-Scope POS & Kitchen Billing System: Auth, Menu Admin, Add-ons/Notes, Discount & CGST/SGST Engine, Cash/UPI/Card Settlement, KOT & Tax Invoice, Daily EOD Reports",
    version="1.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

ACTIVE_SESSIONS: Dict[str, dict] = {}
GST_RATE_HALF = 0.025  # 2.5% CGST + 2.5% SGST = 5.0% GST


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# --- Schemas ---
class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=40)
    full_name: str = Field(..., min_length=2, max_length=80)
    role: str = Field(default="Cashier")
    password: str = Field(..., min_length=4, max_length=100)


class LoginRequest(BaseModel):
    username: str
    password: str


class MenuCreateRequest(BaseModel):
    sku: str = Field(..., min_length=2, max_length=20)
    name: str = Field(..., min_length=2, max_length=120)
    category: str = Field(..., min_length=2, max_length=50)
    price: float = Field(..., gt=0)
    description: str = ""
    is_veg: bool = True
    in_stock: bool = True


class MenuUpdateRequest(BaseModel):
    name: Optional[str] = None
    category: Optional[str] = None
    price: Optional[float] = Field(default=None, gt=0)
    description: Optional[str] = None
    is_veg: Optional[bool] = None
    in_stock: Optional[bool] = None


class CartItemInput(BaseModel):
    menu_item_id: int
    quantity: int = Field(..., ge=1, le=99)
    addon_name: str = ""
    addon_price: float = Field(default=0.0, ge=0.0)
    kitchen_note: str = ""


class BillingPreviewRequest(BaseModel):
    items: List[CartItemInput]
    discount_type: str = "none"  # none | flat | percent
    discount_value: float = Field(default=0.0, ge=0.0)
    payment_mode: str = "Cash"
    amount_tendered: float = Field(default=0.0, ge=0.0)


class OrderCreateRequest(BaseModel):
    order_type: str = "Dine-In"
    table_or_token: str = "Token #1"
    items: List[CartItemInput]
    discount_type: str = "none"
    discount_value: float = Field(default=0.0, ge=0.0)
    payment_mode: str = "Cash"  # Cash | UPI | Card
    payment_ref: str = ""
    amount_tendered: float = Field(default=0.0, ge=0.0)


def get_current_user(authorization: Optional[str] = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Not authenticated. Please log in.")
    token = authorization.split(" ", 1)[1].strip()
    user = ACTIVE_SESSIONS.get(token)
    if not user:
        raise HTTPException(status_code=401, detail="Session expired or invalid. Please log in again.")
    return user


def require_manager(user: dict = Depends(get_current_user)) -> dict:
    if user.get("role") != "Manager":
        raise HTTPException(status_code=403, detail="Manager access required.")
    return user


def compute_billing_totals(
    db: Session,
    items: List[CartItemInput],
    discount_type: str,
    discount_value: float,
    payment_mode: str,
    amount_tendered: float,
):
    if not items:
        raise HTTPException(status_code=400, detail="Order cart cannot be empty.")

    resolved_lines = []
    gross_subtotal = 0.0

    for item in items:
        m = db.query(MenuItem).filter(MenuItem.id == item.menu_item_id).first()
        if not m:
            raise HTTPException(status_code=404, detail=f"Menu item ID {item.menu_item_id} not found.")
        if not m.in_stock:
            raise HTTPException(status_code=400, detail=f"Item '{m.name}' is currently out of stock.")
        unit_total = round(m.price + item.addon_price, 2)
        line_total = round(unit_total * item.quantity, 2)
        gross_subtotal = round(gross_subtotal + line_total, 2)
        resolved_lines.append({
            "menu_item_id": m.id,
            "sku": m.sku,
            "item_name": m.name,
            "unit_price": m.price,
            "addon_name": item.addon_name.strip(),
            "addon_price": round(item.addon_price, 2),
            "quantity": item.quantity,
            "kitchen_note": item.kitchen_note.strip(),
            "line_total": line_total,
        })

    dtype = (discount_type or "none").lower()
    if dtype == "percent":
        pct = min(max(discount_value, 0.0), 100.0)
        discount_amount = round(gross_subtotal * (pct / 100.0), 2)
    elif dtype == "flat":
        discount_amount = round(min(max(discount_value, 0.0), gross_subtotal), 2)
    else:
        dtype = "none"
        discount_amount = 0.0

    taxable_amount = round(max(gross_subtotal - discount_amount, 0.0), 2)
    cgst_amount = round(taxable_amount * GST_RATE_HALF, 2)
    sgst_amount = round(taxable_amount * GST_RATE_HALF, 2)
    net_total = round(taxable_amount + cgst_amount + sgst_amount, 2)

    pmode = payment_mode if payment_mode in ("Cash", "UPI", "Card") else "Cash"
    if pmode == "Cash":
        tendered = round(amount_tendered, 2)
        change_returned = round(max(tendered - net_total, 0.0), 2)
    else:
        tendered = net_total
        change_returned = 0.0

    return {
        "lines": resolved_lines,
        "gross_subtotal": gross_subtotal,
        "discount_type": dtype,
        "discount_value": round(discount_value, 2),
        "discount_amount": discount_amount,
        "taxable_amount": taxable_amount,
        "cgst_amount": cgst_amount,
        "sgst_amount": sgst_amount,
        "net_total": net_total,
        "payment_mode": pmode,
        "amount_tendered": tendered,
        "change_returned": change_returned,
    }


def serialize_order(order: Order) -> dict:
    return {
        "id": order.id,
        "order_number": order.order_number,
        "kot_number": order.kot_number,
        "order_type": order.order_type,
        "table_or_token": order.table_or_token,
        "cashier_name": order.cashier_name,
        "gross_subtotal": order.gross_subtotal,
        "discount_type": order.discount_type,
        "discount_value": order.discount_value,
        "discount_amount": order.discount_amount,
        "taxable_amount": order.taxable_amount,
        "cgst_amount": order.cgst_amount,
        "sgst_amount": order.sgst_amount,
        "net_total": order.net_total,
        "payment_mode": order.payment_mode,
        "payment_ref": order.payment_ref,
        "amount_tendered": order.amount_tendered,
        "change_returned": order.change_returned,
        "status": order.status,
        "created_at": order.created_at.strftime("%Y-%m-%d %H:%M:%S"),
        "items": [
            {
                "id": it.id,
                "order_id": it.order_id,
                "menu_item_id": it.menu_item_id,
                "sku": it.sku,
                "item_name": it.item_name,
                "unit_price": it.unit_price,
                "addon_name": it.addon_name,
                "addon_price": it.addon_price,
                "quantity": it.quantity,
                "kitchen_note": it.kitchen_note,
                "line_total": it.line_total,
            }
            for it in order.items
        ],
    }


# --- Auth Routes ---
@app.post("/api/auth/register")
def register_staff(req: RegisterRequest, db: Session = Depends(get_db)):
    uname = req.username.strip().lower()
    if db.query(User).filter(User.username == uname).first():
        raise HTTPException(status_code=400, detail="Username already exists.")
    role = req.role if req.role in ("Cashier", "Manager") else "Cashier"
    user = User(
        username=uname,
        full_name=req.full_name.strip(),
        role=role,
        password_hash=hash_password(req.password),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    token = secrets.token_urlsafe(24)
    profile = {"id": user.id, "username": user.username, "full_name": user.full_name, "role": user.role}
    ACTIVE_SESSIONS[token] = profile
    return {"token": token, "user": profile}


@app.post("/api/auth/login")
def login_staff(req: LoginRequest, db: Session = Depends(get_db)):
    uname = req.username.strip().lower()
    user = db.query(User).filter(User.username == uname).first()
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid username or password.")
    token = secrets.token_urlsafe(24)
    profile = {"id": user.id, "username": user.username, "full_name": user.full_name, "role": user.role}
    ACTIVE_SESSIONS[token] = profile
    return {"token": token, "user": profile}


@app.post("/api/auth/logout")
def logout_staff(authorization: Optional[str] = Header(default=None)):
    if authorization and authorization.startswith("Bearer "):
        token = authorization.split(" ", 1)[1].strip()
        ACTIVE_SESSIONS.pop(token, None)
    return {"message": "Logged out"}


@app.get("/api/auth/me")
def get_me(user: dict = Depends(get_current_user)):
    return {"user": user}


# --- Menu Routes ---
@app.get("/api/menu")
def list_menu(
    category: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    query = db.query(MenuItem)
    if category and category != "All":
        query = query.filter(MenuItem.category == category)
    items = query.order_by(MenuItem.id.asc()).all()
    if q:
        ql = q.strip().lower()
        items = [
            m for m in items
            if ql in m.name.lower() or ql in m.sku.lower() or ql in m.category.lower()
        ]
    return [
        {
            "id": m.id,
            "sku": m.sku,
            "name": m.name,
            "category": m.category,
            "price": m.price,
            "description": m.description,
            "is_veg": m.is_veg,
            "in_stock": m.in_stock,
        }
        for m in items
    ]


@app.post("/api/menu")
def create_menu_item(req: MenuCreateRequest, user: dict = Depends(require_manager), db: Session = Depends(get_db)):
    sku_up = req.sku.strip().upper()
    if db.query(MenuItem).filter(MenuItem.sku == sku_up).first():
        raise HTTPException(status_code=400, detail=f"SKU '{sku_up}' already exists.")
    item = MenuItem(
        sku=sku_up,
        name=req.name.strip(),
        category=req.category.strip(),
        price=round(req.price, 2),
        description=req.description.strip(),
        is_veg=req.is_veg,
        in_stock=req.in_stock,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return {
        "id": item.id,
        "sku": item.sku,
        "name": item.name,
        "category": item.category,
        "price": item.price,
        "description": item.description,
        "is_veg": item.is_veg,
        "in_stock": item.in_stock,
    }


@app.patch("/api/menu/{item_id}")
def update_menu_item(
    item_id: int,
    req: MenuUpdateRequest,
    user: dict = Depends(require_manager),
    db: Session = Depends(get_db),
):
    item = db.query(MenuItem).filter(MenuItem.id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Menu item not found.")
    if req.name is not None:
        cleaned_name = req.name.strip()
        if not cleaned_name:
            raise HTTPException(status_code=400, detail="Name cannot be empty.")
        item.name = cleaned_name
    if req.category is not None:
        cleaned_cat = req.category.strip()
        if not cleaned_cat:
            raise HTTPException(status_code=400, detail="Category cannot be empty.")
        item.category = cleaned_cat
    if req.price is not None:
        item.price = round(req.price, 2)
    if req.description is not None:
        item.description = req.description.strip()
    if req.is_veg is not None:
        item.is_veg = req.is_veg
    if req.in_stock is not None:
        item.in_stock = req.in_stock
    db.commit()
    db.refresh(item)
    return {
        "id": item.id,
        "sku": item.sku,
        "name": item.name,
        "category": item.category,
        "price": item.price,
        "description": item.description,
        "is_veg": item.is_veg,
        "in_stock": item.in_stock,
    }


@app.delete("/api/menu/{item_id}")
def delete_menu_item(item_id: int, user: dict = Depends(require_manager), db: Session = Depends(get_db)):
    item = db.query(MenuItem).filter(MenuItem.id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Menu item not found.")
    db.delete(item)
    db.commit()
    return {"deleted": item_id}


# --- Billing & Orders Routes ---
@app.post("/api/billing/preview")
def preview_billing(req: BillingPreviewRequest, db: Session = Depends(get_db)):
    return compute_billing_totals(
        db=db,
        items=req.items,
        discount_type=req.discount_type,
        discount_value=req.discount_value,
        payment_mode=req.payment_mode,
        amount_tendered=req.amount_tendered,
    )


@app.post("/api/orders")
def create_order(req: OrderCreateRequest, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    pmode = req.payment_mode if req.payment_mode in ("Cash", "UPI", "Card") else "Cash"
    calc = compute_billing_totals(
        db=db,
        items=req.items,
        discount_type=req.discount_type,
        discount_value=req.discount_value,
        payment_mode=pmode,
        amount_tendered=req.amount_tendered,
    )
    if pmode == "Cash" and calc["amount_tendered"] < calc["net_total"]:
        raise HTTPException(
            status_code=400,
            detail=f"Cash tendered (₹{calc['amount_tendered']:.2f}) is less than Net Total (₹{calc['net_total']:.2f}).",
        )

    count_today = db.query(Order).count() + 1
    now_utc = datetime.now(timezone.utc)
    stamp = now_utc.strftime("%Y%m%d")
    order_number = f"INV-{stamp}-{count_today:04d}"
    kot_number = f"KOT-{count_today:03d}"

    order = Order(
        order_number=order_number,
        kot_number=kot_number,
        order_type=req.order_type or "Dine-In",
        table_or_token=(req.table_or_token or "Token #1").strip(),
        cashier_name=user["full_name"],
        gross_subtotal=calc["gross_subtotal"],
        discount_type=calc["discount_type"],
        discount_value=calc["discount_value"],
        discount_amount=calc["discount_amount"],
        taxable_amount=calc["taxable_amount"],
        cgst_amount=calc["cgst_amount"],
        sgst_amount=calc["sgst_amount"],
        net_total=calc["net_total"],
        payment_mode=pmode,
        payment_ref=(req.payment_ref or "").strip(),
        amount_tendered=calc["amount_tendered"],
        change_returned=calc["change_returned"],
        status="Paid",
        created_at=now_utc,
    )
    for ln in calc["lines"]:
        order.items.append(
            OrderItem(
                menu_item_id=ln["menu_item_id"],
                sku=ln["sku"],
                item_name=ln["item_name"],
                unit_price=ln["unit_price"],
                addon_name=ln["addon_name"],
                addon_price=ln["addon_price"],
                quantity=ln["quantity"],
                kitchen_note=ln["kitchen_note"],
                line_total=ln["line_total"],
            )
        )
    db.add(order)
    db.commit()
    db.refresh(order)
    return serialize_order(order)


@app.get("/api/orders")
def list_orders(q: Optional[str] = Query(default=None), db: Session = Depends(get_db)):
    orders = db.query(Order).order_by(Order.id.desc()).all()
    if q:
        ql = q.strip().lower()
        orders = [
            o for o in orders
            if ql in o.order_number.lower()
            or ql in o.kot_number.lower()
            or ql in o.cashier_name.lower()
            or ql in o.payment_mode.lower()
        ]
    return [serialize_order(o) for o in orders]


@app.get("/api/orders/{order_id}")
def get_order(order_id: int, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found.")
    return serialize_order(order)


@app.patch("/api/orders/{order_id}/complete")
def complete_order_kot(order_id: int, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found.")
    order.status = "Completed"
    db.commit()
    db.refresh(order)
    return serialize_order(order)


@app.post("/api/orders/clear-kot")
def clear_all_kot(user: dict = Depends(require_manager), db: Session = Depends(get_db)):
    active_orders = db.query(Order).filter(Order.status != "Completed").all()
    count = len(active_orders)
    for o in active_orders:
        o.status = "Completed"
    db.commit()
    return {"cleared": count}


@app.delete("/api/orders")
def clear_all_orders(user: dict = Depends(require_manager), db: Session = Depends(get_db)):
    count = db.query(Order).count()
    db.query(OrderItem).delete(synchronize_session=False)
    db.query(Order).delete(synchronize_session=False)
    db.commit()
    return {"deleted": count}


@app.get("/api/reports/daily")
def daily_sales_report(db: Session = Depends(get_db)):
    orders = db.query(Order).all()
    total_orders = len(orders)
    gross_sales = round(sum(o.gross_subtotal for o in orders), 2)
    total_discounts = round(sum(o.discount_amount for o in orders), 2)
    total_cgst = round(sum(o.cgst_amount for o in orders), 2)
    total_sgst = round(sum(o.sgst_amount for o in orders), 2)
    net_revenue = round(sum(o.net_total for o in orders), 2)

    by_mode = {"Cash": 0.0, "UPI": 0.0, "Card": 0.0}
    for o in orders:
        if o.payment_mode in by_mode:
            by_mode[o.payment_mode] = round(by_mode[o.payment_mode] + o.net_total, 2)

    return {
        "report_date": datetime.now(timezone.utc).date().isoformat(),
        "total_orders": total_orders,
        "gross_sales": gross_sales,
        "total_discounts": total_discounts,
        "total_cgst": total_cgst,
        "total_sgst": total_sgst,
        "total_gst": round(total_cgst + total_sgst, 2),
        "net_revenue": net_revenue,
        "payment_breakdown": by_mode,
    }


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def serve_index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))
