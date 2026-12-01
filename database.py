import hashlib
import secrets
from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    create_engine,
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

DATABASE_URL = "sqlite:///./ffbs_v1.db"

engine = create_engine(
    DATABASE_URL, connect_args={"check_same_thread": False}
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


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


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, nullable=False, index=True)
    full_name = Column(String(100), nullable=False)
    role = Column(String(20), nullable=False, default="Cashier")
    password_hash = Column(String(200), nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class MenuItem(Base):
    __tablename__ = "menu_items"

    id = Column(Integer, primary_key=True, index=True)
    sku = Column(String(20), unique=True, nullable=False, index=True)
    name = Column(String(120), nullable=False)
    category = Column(String(50), nullable=False, index=True)
    price = Column(Float, nullable=False)
    description = Column(String(255), default="")
    is_veg = Column(Boolean, default=True)
    in_stock = Column(Boolean, default=True)


class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    order_number = Column(String(30), unique=True, nullable=False, index=True)
    kot_number = Column(String(30), unique=True, nullable=False, index=True)
    order_type = Column(String(20), nullable=False, default="Dine-In")
    table_or_token = Column(String(30), default="Token #1")
    cashier_name = Column(String(100), nullable=False)
    gross_subtotal = Column(Float, nullable=False)
    discount_type = Column(String(20), default="none")  # none | flat | percent
    discount_value = Column(Float, default=0.0)
    discount_amount = Column(Float, default=0.0)
    taxable_amount = Column(Float, nullable=False)
    cgst_amount = Column(Float, nullable=False)
    sgst_amount = Column(Float, nullable=False)
    net_total = Column(Float, nullable=False)
    payment_mode = Column(String(20), nullable=False, default="Cash")  # Cash | UPI | Card
    payment_ref = Column(String(80), default="")
    amount_tendered = Column(Float, nullable=False)
    change_returned = Column(Float, nullable=False, default=0.0)
    status = Column(String(20), default="Paid")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    items = relationship("OrderItem", back_populates="order", cascade="all, delete-orphan")


class OrderItem(Base):
    __tablename__ = "order_items"

    id = Column(Integer, primary_key=True, index=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False)
    menu_item_id = Column(Integer, ForeignKey("menu_items.id"), nullable=False)
    sku = Column(String(20), nullable=False)
    item_name = Column(String(120), nullable=False)
    unit_price = Column(Float, nullable=False)
    addon_name = Column(String(80), default="")
    addon_price = Column(Float, default=0.0)
    quantity = Column(Integer, nullable=False)
    kitchen_note = Column(String(160), default="")
    line_total = Column(Float, nullable=False)

    order = relationship("Order", back_populates="items")


INITIAL_MENU = [
    ("BRG-01", "Classic Veg Burger", "Burgers", 120.00, "Crispy herb patty, lettuce, tomato & house mayo", True, True),
    ("BRG-02", "Double Cheese Smash Burger", "Burgers", 190.00, "Double flame-grilled patty with aged cheddar slice", False, True),
    ("BRG-03", "Peri-Peri Paneer Burger", "Burgers", 165.00, "Spiced grilled cottage cheese with jalapeno slaw", True, True),
    ("BRG-04", "Crispy Chicken Zinger", "Burgers", 175.00, "Crunchy spiced chicken fillet & chipotle sauce", False, True),
    ("SID-01", "Salted Crinkle Fries", "Sides", 80.00, "Golden crispy fries seasoned with sea salt", True, True),
    ("SID-02", "Peri-Peri Cheese Fries", "Sides", 115.00, "Loaded fries topped with warm cheddar & peri-peri dust", True, True),
    ("SID-03", "Crispy Chicken Nuggets (6 pc)", "Sides", 130.00, "Bite-sized golden chicken nuggets with garlic dip", False, True),
    ("SID-04", "Loaded Jalapeno Nachos", "Sides", 140.00, "Tortilla chips, salsa & cheese (Out of Stock demo item)", True, False),
    ("BEV-01", "Chilled Cola (330 ml)", "Beverages", 60.00, "Ice-cold carbonated cola beverage", True, True),
    ("BEV-02", "Fresh Mint Lime Soda", "Beverages", 75.00, "Refreshing sweet & salted lime fizz with crushed mint", True, True),
    ("BEV-03", "Belgian Cold Coffee", "Beverages", 110.00, "Blended espresso cold coffee with chocolate drizzle", True, True),
    ("CMB-01", "Veg Burger + Fries + Cola Combo", "Combos", 230.00, "Classic Veg Burger, Regular Fries & Chilled Cola", True, True),
    ("CMB-02", "Chicken Zinger + Fries + Cola Combo", "Combos", 285.00, "Crispy Chicken Zinger, Regular Fries & Chilled Cola", False, True),
]


def init_db():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        if db.query(User).count() == 0:
            db.add_all([
                User(
                    username="sahil",
                    full_name="Mohammad Sahil Ahmed",
                    role="Manager",
                    password_hash=hash_password("sahil123"),
                ),
                User(
                    username="cashier",
                    full_name="Counter Cashier 01",
                    role="Cashier",
                    password_hash=hash_password("cashier123"),
                ),
            ])
        if db.query(MenuItem).count() == 0:
            for sku, name, cat, price, desc, is_veg, in_stock in INITIAL_MENU:
                db.add(
                    MenuItem(
                        sku=sku,
                        name=name,
                        category=cat,
                        price=price,
                        description=desc,
                        is_veg=is_veg,
                        in_stock=in_stock,
                    )
                )
        db.commit()
    finally:
        db.close()
