"""Swarna Bridal Jewels - Flask web application backed by AWS DynamoDB and EC2 IAM."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import wraps
import hmac
import logging
import os
import re
import secrets
from urllib.parse import urlparse
import uuid

import boto3
from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
import click
from dotenv import load_dotenv
from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

# Load .env if present (never loads .env.example automatically)
load_dotenv()

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("swarna_bridal_jewels")

app = Flask(__name__)

# Secret key and session configuration
_PLACEHOLDER_SECRETS = {
    "",
    "replace-with-a-64-char-random-hex-string",
    "dev-secret-key",
}
_app_env = os.getenv("APP_ENV", "production").strip().lower()
_configured_secret = os.getenv("FLASK_SECRET_KEY", "").strip()

if _configured_secret in _PLACEHOLDER_SECRETS:
    if _app_env == "development":
        logger.warning(
            "FLASK_SECRET_KEY is not set; using temporary ephemeral secret key for development only."
        )
        _configured_secret = secrets.token_hex(32)
    else:
        raise RuntimeError(
            "FLASK_SECRET_KEY must be set to a strong random value in .env when APP_ENV=production."
        )

app.config["SECRET_KEY"] = _configured_secret
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = (
    os.getenv("SESSION_COOKIE_SECURE", "false").strip().lower() == "true"
)
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=8)

# AWS & DynamoDB configuration (credentials are supplied automatically by EC2 IAM Instance Profile)
AWS_REGION = os.getenv("AWS_REGION", "us-east-1").strip() or "us-east-1"
DYNAMODB_ENDPOINT_URL = os.getenv("DYNAMODB_ENDPOINT_URL", "").strip() or None

USERS_TABLE_NAME = os.getenv("DYNAMODB_USERS_TABLE", "SwarnaJewels_Users").strip()
JEWELRY_TABLE_NAME = os.getenv("DYNAMODB_JEWELRY_TABLE", "SwarnaJewels_Jewelry").strip()
WISHLISTS_TABLE_NAME = os.getenv("DYNAMODB_WISHLISTS_TABLE", "SwarnaJewels_Wishlists").strip()
CARTS_TABLE_NAME = os.getenv("DYNAMODB_CARTS_TABLE", "SwarnaJewels_Carts").strip()
COUPONS_TABLE_NAME = os.getenv("DYNAMODB_COUPONS_TABLE", "SwarnaJewels_Coupons").strip()
ORDERS_TABLE_NAME = os.getenv("DYNAMODB_ORDERS_TABLE", "SwarnaJewels_Orders").strip()

MAX_CART_DISTINCT_ITEMS = 25
MAX_ITEM_QUANTITY = 10
MAX_ACTIVE_COUPONS_PER_USER = 3
ORDER_STATUSES = ("Confirmed", "Packed", "Dispatched", "Delivered")
JEWELRY_CATEGORIES = (
    "Necklace",
    "Haram",
    "Earrings",
    "Bangle",
    "Waistband",
    "Headpiece",
)
CRAFTSMANSHIP_STYLES = (
    "Temple Kemp",
    "Antique Nakshi",
    "Kasu Mala",
    "Manga Mala",
    "Palakka",
    "Gutta Pusalu",
)
OCCASIONS = ("Muhurtham", "Reception", "Haldi & Mehendi", "Sangeet")
MOTIF_TYPES = (
    "kemp_necklace",
    "kasu_haram",
    "jhumka",
    "vanki",
    "oddiyanam",
    "netti_chutti",
)

_serializer = TypeSerializer()

# South Indian Bridal Heritage Quiz (graded strictly server-side)
QUIZ_QUESTIONS = [
    {
        "id": "q1",
        "question": "Which traditional South Indian bridal necklace is crafted with rows of overlapping gold coins embossed with Goddess Lakshmi?",
        "options": {
            "a": "Kasu Mala",
            "b": "Palakka Mala",
            "c": "Oddiyanam",
            "d": "Netti Chutti",
        },
        "answer": "a",
        "explanation": "Kasu Mala ('Kasu' means coin in Tamil and Malayalam) features overlapping gold coins symbolizing prosperity and Goddess Lakshmi's blessings.",
    },
    {
        "id": "q2",
        "question": "What stones give Nagercoil and Madurai 'Temple Kemp' jewelry its iconic deep crimson and emerald brilliance?",
        "options": {
            "a": "Polki uncut diamonds",
            "b": "Cabochon red and green Kemp stones set in silver-gold foil",
            "c": "Blue sapphire beads",
            "d": "Black onyx inlays",
        },
        "answer": "b",
        "explanation": "Temple Kemp jewelry uses rich crimson (ruby-toned) and green cabochon Kemp stones traditionally hand-set by artisans in Kanyakumari/Nagercoil.",
    },
    {
        "id": "q3",
        "question": "Which South Indian bridal ornament is worn around the waist over a Kanjeevaram silk saree?",
        "options": {
            "a": "Vanki",
            "b": "Jhumka",
            "c": "Oddiyanam (Vaddanam)",
            "d": "Attigai",
        },
        "answer": "c",
        "explanation": "The Oddiyanam (Tamil/Malayalam) or Vaddanam (Telugu) is an ornate bridal waist belt that secures the saree pleats and highlights temple motifs.",
    },
    {
        "id": "q4",
        "question": "What does the 'Manga' motif in a traditional Chettinad Manga Mala represent?",
        "options": {
            "a": "Lotus petals",
            "b": "Peacock feathers",
            "c": "Temple bells",
            "d": "Mango (paisley) symbolizing fertility and auspiciousness",
        },
        "answer": "d",
        "explanation": "Manga Mala features stylized mango ('manga') drops symbolizing love, fertility, and auspicious beginnings in South Indian weddings.",
    },
    {
        "id": "q5",
        "question": "Where is the traditional V-shaped South Indian bridal ornament called a 'Vanki' (Bajubandh) worn?",
        "options": {
            "a": "On the upper arm",
            "b": "On the forehead and hair parting",
            "c": "On the ankles",
            "d": "As a choker on the neck",
        },
        "answer": "a",
        "explanation": "The Vanki is a V-shaped bridal armlet worn on the upper arm, often adorned with peacocks, goddess motifs, and Kemp stones.",
    },
]

SEED_JEWELRY_ITEMS = [
    {
        "item_id": "JWL-001",
        "name": "Madurai Temple Kemp Attigai Choker",
        "category": "Necklace",
        "craftsmanship": "Temple Kemp",
        "metal_finish": "22K Gold Plated 92.5 Silver",
        "weight_grams": Decimal("68.5"),
        "price_inr": Decimal("24500"),
        "stock_qty": 8,
        "occasion": "Muhurtham",
        "motif_type": "kemp_necklace",
        "heritage_story": (
            "Hand-set by third-generation Nagercoil artisans, this close-fitting Attigai choker pairs "
            "deep crimson Kemp cabochons with emerald accents and pearl drops. Traditionally worn as the "
            "first bridal collar during Tamil and Kannada Muhurtham rituals."
        ),
        "is_active": True,
    },
    {
        "item_id": "JWL-002",
        "name": "Thanjavur Lakshmi Kasu Mala Haram",
        "category": "Haram",
        "craftsmanship": "Kasu Mala",
        "metal_finish": "22K Yellow Gold Finish",
        "weight_grams": Decimal("112.0"),
        "price_inr": Decimal("54000"),
        "stock_qty": 5,
        "occasion": "Muhurtham",
        "motif_type": "kasu_haram",
        "heritage_story": (
            "Inspired by Chola-era temple offerings, 48 overlapping Lakshmi coins cascade along a "
            "long bridal haram. Layered over an Attigai choker, the Kasu Mala invokes abundance and "
            "timeless heirloom grace."
        ),
        "is_active": True,
    },
    {
        "item_id": "JWL-003",
        "name": "Chettinad Manga Mala Mango Necklace",
        "category": "Necklace",
        "craftsmanship": "Manga Mala",
        "metal_finish": "22K Gold Plated Silver",
        "weight_grams": Decimal("84.0"),
        "price_inr": Decimal("32000"),
        "stock_qty": 6,
        "occasion": "Muhurtham",
        "motif_type": "kemp_necklace",
        "heritage_story": (
            "A signature heirloom of Karaikudi Chettinad brides, each sculpted mango ('manga') unit "
            "is inlaid with ruby-toned Kemp stones symbolizing auspicious new beginnings and lifelong "
            "prosperity."
        ),
        "is_active": True,
    },
    {
        "item_id": "JWL-004",
        "name": "Kanchipuram Antique Nakshi Jhumkas",
        "category": "Earrings",
        "craftsmanship": "Antique Nakshi",
        "metal_finish": "22K Matte Antique Gold",
        "weight_grams": Decimal("36.0"),
        "price_inr": Decimal("14500"),
        "stock_qty": 12,
        "occasion": "Reception",
        "motif_type": "jhumka",
        "heritage_story": (
            "Fine Nakshi embossing depicts temple gopurams and dancing peacocks along a bell-shaped "
            "dome fringed with gold ghungroo beads. Designed to pair effortlessly with heavy bridal "
            "Kanjeevaram silk sarees."
        ),
        "is_active": True,
    },
    {
        "item_id": "JWL-005",
        "name": "Chola Peacock Temple Vanki Armlet",
        "category": "Bangle",
        "craftsmanship": "Temple Kemp",
        "metal_finish": "22K Gold Plated Silver",
        "weight_grams": Decimal("52.0"),
        "price_inr": Decimal("19800"),
        "stock_qty": 7,
        "occasion": "Muhurtham",
        "motif_type": "vanki",
        "heritage_story": (
            "The iconic V-shaped South Indian bridal armlet features twin mayura (peacock) motifs "
            "flanking a central ruby Kemp medallion, worn on the upper arm above silk blouse sleeves."
        ),
        "is_active": True,
    },
    {
        "item_id": "JWL-006",
        "name": "Gajalakshmi Kemp Bridal Oddiyanam",
        "category": "Waistband",
        "craftsmanship": "Temple Kemp",
        "metal_finish": "22K Gold Plated Silver",
        "weight_grams": Decimal("165.0"),
        "price_inr": Decimal("46000"),
        "stock_qty": 4,
        "occasion": "Muhurtham",
        "motif_type": "oddiyanam",
        "heritage_story": (
            "Anchored by a sculpted Gajalakshmi centerpiece flanked by ceremonial elephants, this "
            "adjustable bridal waist belt holds Kanjeevaram saree pleats neatly in place through "
            "every wedding ritual."
        ),
        "is_active": True,
    },
    {
        "item_id": "JWL-007",
        "name": "Kumbakonam Surya-Chandra Netti Chutti",
        "category": "Headpiece",
        "craftsmanship": "Antique Nakshi",
        "metal_finish": "22K Gold Plated Silver",
        "weight_grams": Decimal("28.5"),
        "price_inr": Decimal("11200"),
        "stock_qty": 10,
        "occasion": "Muhurtham",
        "motif_type": "netti_chutti",
        "heritage_story": (
            "Complete with delicate side chains and Surya-Chandra (sun and moon) temple hair pins, "
            "this traditional forehead ornament frames the bride's face and honors classical "
            "Bharatanatyam and temple heritage."
        ),
        "is_active": True,
    },
    {
        "item_id": "JWL-008",
        "name": "Travancore Emerald Palakka Mala",
        "category": "Necklace",
        "craftsmanship": "Palakka",
        "metal_finish": "22K Yellow Gold Finish",
        "weight_grams": Decimal("48.0"),
        "price_inr": Decimal("21500"),
        "stock_qty": 9,
        "occasion": "Haldi & Mehendi",
        "motif_type": "kemp_necklace",
        "heritage_story": (
            "Rooted in Kerala bridal tradition, the Palakka Mala features leaf-shaped green enamel "
            "and Kemp motifs rimmed in gold, representing lush nature and harmony alongside Kasavu "
            "and silk attire."
        ),
        "is_active": True,
    },
    {
        "item_id": "JWL-009",
        "name": "Andhra Pearl Gutta Pusalu Haram",
        "category": "Haram",
        "craftsmanship": "Gutta Pusalu",
        "metal_finish": "22K Gold Finish with Freshwater Pearls",
        "weight_grams": Decimal("95.0"),
        "price_inr": Decimal("38500"),
        "stock_qty": 6,
        "occasion": "Reception",
        "motif_type": "kasu_haram",
        "heritage_story": (
            "Originating from coastal Andhra Pradesh, 'Gutta Pusalu' translates to a shoal of small "
            "pearls cascading like golden fringes beneath ruby-studded floral clusters."
        ),
        "is_active": True,
    },
    {
        "item_id": "JWL-010",
        "name": "Nagercoil Kempu Kada Bridal Bangles (Pair)",
        "category": "Bangle",
        "craftsmanship": "Temple Kemp",
        "metal_finish": "22K Gold Plated Silver",
        "weight_grams": Decimal("64.0"),
        "price_inr": Decimal("22900"),
        "stock_qty": 10,
        "occasion": "Sangeet",
        "motif_type": "vanki",
        "heritage_story": (
            "Hinged screw-clasp bridal kadas studded with alternating crimson and emerald Kemp "
            "stones, designed to frame silk bangles during Sangeet, Mehendi, and Muhurtham celebrations."
        ),
        "is_active": True,
    },
]


# ---------------------------------------------------------------------------
# AWS DynamoDB helpers
# ---------------------------------------------------------------------------

def _boto_kwargs():
    kwargs = {"region_name": AWS_REGION}
    if DYNAMODB_ENDPOINT_URL:
        kwargs["endpoint_url"] = DYNAMODB_ENDPOINT_URL
    return kwargs


def get_dynamodb_resource():
    return boto3.resource("dynamodb", **_boto_kwargs())


def get_dynamodb_client():
    return boto3.client("dynamodb", **_boto_kwargs())


def get_table(table_name):
    return get_dynamodb_resource().Table(table_name)


def scan_all_items(table, **kwargs):
    """Scan a DynamoDB table handling LastEvaluatedKey pagination completely."""
    items = []
    response = table.scan(**kwargs)
    items.extend(response.get("Items", []))
    while "LastEvaluatedKey" in response:
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
        response = table.scan(**kwargs)
        items.extend(response.get("Items", []))
    return items


def query_all_items(table, **kwargs):
    """Query a DynamoDB table or GSI handling LastEvaluatedKey pagination completely."""
    items = []
    response = table.query(**kwargs)
    items.extend(response.get("Items", []))
    while "LastEvaluatedKey" in response:
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
        response = table.query(**kwargs)
        items.extend(response.get("Items", []))
    return items


def ddb_serialize_map(data):
    """Convert Python dict (with Decimal/int/str/bool/list) to DynamoDB AttributeValue map."""
    return {k: _serializer.serialize(v) for k, v in data.items()}


def utc_now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def to_decimal(value, default=None):
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return default


def round_currency(amount):
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def is_safe_local_redirect(target):
    if not target:
        return False
    parsed = urlparse(target)
    return parsed.scheme == "" and parsed.netloc == "" and target.startswith("/")


def normalize_email(email):
    return (email or "").strip().lower()


def is_valid_email(email):
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email or ""))


# ---------------------------------------------------------------------------
# CSRF, Auth & Template Helpers
# ---------------------------------------------------------------------------

def get_csrf_token():
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


@app.before_request
def validate_csrf_for_posts():
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        session_token = session.get("_csrf_token", "")
        submitted_token = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
        if not session_token or not submitted_token or not hmac.compare_digest(
            session_token, submitted_token
        ):
            logger.warning("CSRF validation failed on %s %s", request.method, request.path)
            flash("Your session form token expired or was invalid. Please try again.", "error")
            abort(403)


def login_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not session.get("user_email"):
            flash("Please sign in to access that page.", "info")
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        return view_func(*args, **kwargs)

    return wrapped


def admin_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not session.get("user_email"):
            flash("Please sign in with an administrator account.", "info")
            return redirect(url_for("login", next=request.path))
        if session.get("user_role") != "admin":
            flash("Administrator access is required for the shop management dashboard.", "error")
            abort(403)
        return view_func(*args, **kwargs)

    return wrapped


@app.template_filter("inr")
def format_inr(value):
    dec = to_decimal(value, Decimal("0"))
    rounded = dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP) if dec == dec.to_integral_value() else dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"₹{rounded:,.0f}" if rounded == rounded.to_integral_value() else f"₹{rounded:,.2f}"


@app.context_processor
def inject_globals():
    cart_count = 0
    wishlist_count = 0
    user_email = session.get("user_email")
    if user_email:
        try:
            cart_items = query_all_items(
                get_table(CARTS_TABLE_NAME),
                KeyConditionExpression=Key("user_email").eq(user_email),
            )
            cart_count = sum(int(item.get("quantity", 0)) for item in cart_items)
            wishlist_items = query_all_items(
                get_table(WISHLISTS_TABLE_NAME),
                KeyConditionExpression=Key("user_email").eq(user_email),
            )
            wishlist_count = len(wishlist_items)
        except (ClientError, BotoCoreError, NoCredentialsError) as exc:
            logger.warning("Unable to load header counts from DynamoDB: %s", exc)

    return {
        "csrf_token": get_csrf_token,
        "current_user_email": user_email,
        "current_user_name": session.get("user_name"),
        "current_user_role": session.get("user_role"),
        "header_cart_count": cart_count,
        "header_wishlist_count": wishlist_count,
        "categories": JEWELRY_CATEGORIES,
        "craftsmanship_styles": CRAFTSMANSHIP_STYLES,
        "occasions": OCCASIONS,
        "motif_types": MOTIF_TYPES,
        "order_statuses": ORDER_STATUSES,
    }


def _load_jewelry_map(include_inactive=False):
    items = scan_all_items(get_table(JEWELRY_TABLE_NAME))
    result = {}
    for item in items:
        if include_inactive or item.get("is_active", True):
            result[item["item_id"]] = item
    return result


def _load_cart_details(user_email):
    cart_rows = query_all_items(
        get_table(CARTS_TABLE_NAME),
        KeyConditionExpression=Key("user_email").eq(user_email),
    )
    if not cart_rows:
        return [], Decimal("0.00"), []

    jewelry_map = _load_jewelry_map(include_inactive=True)
    enriched = []
    issues = []
    subtotal = Decimal("0.00")

    for row in cart_rows:
        item_id = row["item_id"]
        qty = int(row.get("quantity", 1))
        jewelry = jewelry_map.get(item_id)
        if not jewelry or not jewelry.get("is_active", True):
            issues.append(f"Item {item_id} is no longer available and should be removed.")
            continue
        stock_qty = int(jewelry.get("stock_qty", 0))
        if stock_qty < qty:
            issues.append(
                f"'{jewelry['name']}' only has {stock_qty} left in stock (requested {qty})."
            )
        unit_price = to_decimal(jewelry.get("price_inr"), Decimal("0"))
        line_total = round_currency(unit_price * qty)
        subtotal += line_total
        enriched.append(
            {
                "item_id": item_id,
                "name": jewelry["name"],
                "category": jewelry.get("category", ""),
                "craftsmanship": jewelry.get("craftsmanship", ""),
                "motif_type": jewelry.get("motif_type", "kemp_necklace"),
                "unit_price_inr": unit_price,
                "quantity": qty,
                "stock_qty": stock_qty,
                "line_total_inr": line_total,
            }
        )

    enriched.sort(key=lambda x: x["name"])
    return enriched, round_currency(subtotal), issues


def _load_user_coupons(user_email):
    coupons = query_all_items(
        get_table(COUPONS_TABLE_NAME),
        IndexName="UserEmailIndex",
        KeyConditionExpression=Key("user_email").eq(user_email),
        ScanIndexForward=False,
    )
    now_iso = utc_now_iso()
    for c in coupons:
        if c.get("is_used"):
            c["status_label"] = "Used"
        elif c.get("expires_at", "") <= now_iso:
            c["status_label"] = "Expired"
        else:
            c["status_label"] = "Active"
    return coupons


def _validate_coupon_for_user(coupon_code, user_email):
    code = (coupon_code or "").strip().upper()
    if not code:
        return None, "Please enter a coupon code."

    resp = get_table(COUPONS_TABLE_NAME).get_item(Key={"coupon_code": code})
    coupon = resp.get("Item")
    if not coupon:
        return None, f"Coupon '{code}' was not found."
    if coupon.get("user_email") != user_email:
        return None, "This coupon belongs to a different customer account."
    if coupon.get("is_used"):
        return None, f"Coupon '{code}' has already been redeemed."
    if coupon.get("expires_at", "") <= utc_now_iso():
        return None, f"Coupon '{code}' has expired."
    return coupon, None


def _handle_aws_error(exc, user_message="Unable to reach the cloud database right now. Please try again."):
    logger.error("AWS DynamoDB error: %s", exc)
    flash(user_message, "error")


# ---------------------------------------------------------------------------
# Public & Catalog Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    search_query = request.args.get("q", "").strip()
    selected_category = request.args.get("category", "").strip()
    selected_craft = request.args.get("craftsmanship", "").strip()
    selected_occasion = request.args.get("occasion", "").strip()
    sort_by = request.args.get("sort", "featured").strip()

    items = []
    wishlist_ids = set()
    try:
        all_items = scan_all_items(get_table(JEWELRY_TABLE_NAME))
        items = [i for i in all_items if i.get("is_active", True)]

        if search_query:
            q_low = search_query.lower()
            items = [
                i
                for i in items
                if q_low in i.get("name", "").lower()
                or q_low in i.get("craftsmanship", "").lower()
                or q_low in i.get("heritage_story", "").lower()
                or q_low in i.get("category", "").lower()
            ]
        if selected_category:
            items = [i for i in items if i.get("category") == selected_category]
        if selected_craft:
            items = [i for i in items if i.get("craftsmanship") == selected_craft]
        if selected_occasion:
            items = [i for i in items if i.get("occasion") == selected_occasion]

        if sort_by == "price_asc":
            items.sort(key=lambda x: to_decimal(x.get("price_inr"), Decimal("0")))
        elif sort_by == "price_desc":
            items.sort(key=lambda x: to_decimal(x.get("price_inr"), Decimal("0")), reverse=True)
        elif sort_by == "name":
            items.sort(key=lambda x: x.get("name", "").lower())
        else:
            items.sort(key=lambda x: x.get("item_id", ""))

        if session.get("user_email"):
            wish_rows = query_all_items(
                get_table(WISHLISTS_TABLE_NAME),
                KeyConditionExpression=Key("user_email").eq(session["user_email"]),
            )
            wishlist_ids = {row["item_id"] for row in wish_rows}
    except (ClientError, BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc, "Could not load jewelry collection from DynamoDB.")

    return render_template(
        "index.html",
        jewelry_items=items,
        wishlist_ids=wishlist_ids,
        search_query=search_query,
        selected_category=selected_category,
        selected_craft=selected_craft,
        selected_occasion=selected_occasion,
        sort_by=sort_by,
    )


@app.route("/jewelry/<item_id>")
def item_detail(item_id):
    try:
        resp = get_table(JEWELRY_TABLE_NAME).get_item(Key={"item_id": item_id})
        item = resp.get("Item")
        if not item or (not item.get("is_active", True) and session.get("user_role") != "admin"):
            abort(404)

        in_wishlist = False
        if session.get("user_email"):
            wish_resp = get_table(WISHLISTS_TABLE_NAME).get_item(
                Key={"user_email": session["user_email"], "item_id": item_id}
            )
            in_wishlist = "Item" in wish_resp
    except (ClientError, BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc)
        return redirect(url_for("index"))

    return render_template("item_detail.html", item=item, in_wishlist=in_wishlist)


# ---------------------------------------------------------------------------
# Authentication Routes
# ---------------------------------------------------------------------------

@app.route("/register", methods=["GET", "POST"])
def register():
    if session.get("user_email"):
        return redirect(url_for("index"))

    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = normalize_email(request.form.get("email", ""))
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        errors = []
        if len(full_name) < 2 or len(full_name) > 80:
            errors.append("Full name must be between 2 and 80 characters.")
        if not is_valid_email(email):
            errors.append("Please enter a valid email address.")
        if phone and not re.match(r"^[0-9+\-\s]{7,18}$", phone):
            errors.append("Phone number must contain 7 to 18 digits/characters.")
        if len(password) < 8:
            errors.append("Password must be at least 8 characters long.")
        if password != confirm_password:
            errors.append("Password and confirmation do not match.")

        if errors:
            for err in errors:
                flash(err, "error")
            return render_template("register.html", full_name=full_name, email=email, phone=phone)

        user_record = {
            "email": email,
            "user_id": f"USR-{uuid.uuid4().hex[:10].upper()}",
            "full_name": full_name,
            "phone": phone,
            "password_hash": generate_password_hash(password),
            "role": "customer",
            "created_at": utc_now_iso(),
        }

        try:
            get_table(USERS_TABLE_NAME).put_item(
                Item=user_record,
                ConditionExpression="attribute_not_exists(email)",
            )
            flash("Account created successfully! Please sign in to start exploring.", "success")
            return redirect(url_for("login"))
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                flash("An account with that email address already exists.", "error")
            else:
                _handle_aws_error(exc, "Registration failed due to a database error.")
        except (BotoCoreError, NoCredentialsError) as exc:
            _handle_aws_error(exc)

        return render_template("register.html", full_name=full_name, email=email, phone=phone)

    return render_template("register.html", full_name="", email="", phone="")


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_email"):
        return redirect(url_for("index"))

    next_url = request.args.get("next", "") or request.form.get("next", "")

    if request.method == "POST":
        email = normalize_email(request.form.get("email", ""))
        password = request.form.get("password", "")

        if not is_valid_email(email) or not password:
            flash("Please provide both a valid email address and password.", "error")
            return render_template("login.html", email=email, next_url=next_url)

        try:
            resp = get_table(USERS_TABLE_NAME).get_item(Key={"email": email})
            user = resp.get("Item")
            if not user or not check_password_hash(user.get("password_hash", ""), password):
                flash("Invalid email address or password.", "error")
                return render_template("login.html", email=email, next_url=next_url)

            # Rotate session CSRF token on login
            session.clear()
            session.permanent = True
            session["user_email"] = user["email"]
            session["user_id"] = user["user_id"]
            session["user_name"] = user["full_name"]
            session["user_role"] = user.get("role", "customer")
            session["_csrf_token"] = secrets.token_urlsafe(32)

            flash(f"Welcome back, {user['full_name']}!", "success")
            if is_safe_local_redirect(next_url):
                return redirect(next_url)
            if user.get("role") == "admin":
                return redirect(url_for("admin_dashboard"))
            return redirect(url_for("index"))
        except (ClientError, BotoCoreError, NoCredentialsError) as exc:
            _handle_aws_error(exc, "Sign-in failed due to a database connection issue.")

        return render_template("login.html", email=email, next_url=next_url)

    return render_template("login.html", email="", next_url=next_url)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been signed out safely.", "info")
    return redirect(url_for("index"))


# ---------------------------------------------------------------------------
# Wishlist Routes
# ---------------------------------------------------------------------------

@app.route("/wishlist")
@login_required
def wishlist():
    user_email = session["user_email"]
    saved_items = []
    try:
        wish_rows = query_all_items(
            get_table(WISHLISTS_TABLE_NAME),
            KeyConditionExpression=Key("user_email").eq(user_email),
        )
        jewelry_map = _load_jewelry_map(include_inactive=True)
        for row in wish_rows:
            item = jewelry_map.get(row["item_id"])
            if item:
                saved_items.append({"added_at": row.get("added_at", ""), "item": item})
        saved_items.sort(key=lambda x: x["added_at"], reverse=True)
    except (ClientError, BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc, "Could not load your wishlist.")

    return render_template("wishlist.html", saved_items=saved_items)


@app.route("/wishlist/add/<item_id>", methods=["POST"])
@login_required
def add_to_wishlist(item_id):
    user_email = session["user_email"]
    next_url = request.form.get("next", "")
    try:
        j_resp = get_table(JEWELRY_TABLE_NAME).get_item(Key={"item_id": item_id})
        item = j_resp.get("Item")
        if not item or not item.get("is_active", True):
            flash("That jewelry piece is unavailable.", "error")
            return redirect(url_for("index"))

        get_table(WISHLISTS_TABLE_NAME).put_item(
            Item={
                "user_email": user_email,
                "item_id": item_id,
                "added_at": utc_now_iso(),
            }
        )
        flash(f"Saved '{item['name']}' to your wishlist.", "success")
    except (ClientError, BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc)

    if is_safe_local_redirect(next_url):
        return redirect(next_url)
    return redirect(url_for("wishlist"))


@app.route("/wishlist/remove/<item_id>", methods=["POST"])
@login_required
def remove_from_wishlist(item_id):
    user_email = session["user_email"]
    next_url = request.form.get("next", "")
    try:
        get_table(WISHLISTS_TABLE_NAME).delete_item(
            Key={"user_email": user_email, "item_id": item_id}
        )
        flash("Removed item from your wishlist.", "info")
    except (ClientError, BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc)

    if is_safe_local_redirect(next_url):
        return redirect(next_url)
    return redirect(url_for("wishlist"))


@app.route("/wishlist/move-to-cart/<item_id>", methods=["POST"])
@login_required
def move_wishlist_to_cart(item_id):
    user_email = session["user_email"]
    try:
        j_resp = get_table(JEWELRY_TABLE_NAME).get_item(Key={"item_id": item_id})
        item = j_resp.get("Item")
        if not item or not item.get("is_active", True) or int(item.get("stock_qty", 0)) < 1:
            flash("This piece is currently out of stock.", "error")
            return redirect(url_for("wishlist"))

        cart_table = get_table(CARTS_TABLE_NAME)
        existing = cart_table.get_item(Key={"user_email": user_email, "item_id": item_id}).get("Item")
        if not existing:
            current_cart = query_all_items(
                cart_table,
                KeyConditionExpression=Key("user_email").eq(user_email),
            )
            if len(current_cart) >= MAX_CART_DISTINCT_ITEMS:
                flash(f"Cart is limited to {MAX_CART_DISTINCT_ITEMS} distinct items.", "error")
                return redirect(url_for("wishlist"))

        current_qty = int(existing.get("quantity", 0)) if existing else 0
        max_allowed = min(MAX_ITEM_QUANTITY, int(item.get("stock_qty", 0)))
        new_qty = min(current_qty + 1, max_allowed)

        cart_table.put_item(
            Item={
                "user_email": user_email,
                "item_id": item_id,
                "quantity": new_qty,
                "updated_at": utc_now_iso(),
            }
        )
        get_table(WISHLISTS_TABLE_NAME).delete_item(
            Key={"user_email": user_email, "item_id": item_id}
        )
        flash(f"Moved '{item['name']}' to your cart.", "success")
    except (ClientError, BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc)

    return redirect(url_for("cart"))


# ---------------------------------------------------------------------------
# Cart Routes
# ---------------------------------------------------------------------------

@app.route("/cart")
@login_required
def cart():
    user_email = session["user_email"]
    cart_items = []
    subtotal = Decimal("0.00")
    issues = []
    active_coupons = []
    try:
        cart_items, subtotal, issues = _load_cart_details(user_email)
        all_coupons = _load_user_coupons(user_email)
        active_coupons = [c for c in all_coupons if c["status_label"] == "Active"]
    except (ClientError, BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc, "Could not load your shopping cart.")

    return render_template(
        "cart.html",
        cart_items=cart_items,
        subtotal=subtotal,
        issues=issues,
        active_coupons=active_coupons,
    )


@app.route("/cart/add/<item_id>", methods=["POST"])
@login_required
def add_to_cart(item_id):
    user_email = session["user_email"]
    next_url = request.form.get("next", "")
    try:
        qty_to_add = int(request.form.get("quantity", "1"))
    except ValueError:
        qty_to_add = 1

    if qty_to_add < 1 or qty_to_add > MAX_ITEM_QUANTITY:
        flash(f"Quantity must be between 1 and {MAX_ITEM_QUANTITY}.", "error")
        return redirect(url_for("item_detail", item_id=item_id))

    try:
        item = get_table(JEWELRY_TABLE_NAME).get_item(Key={"item_id": item_id}).get("Item")
        if not item or not item.get("is_active", True):
            flash("This jewelry piece is no longer available.", "error")
            return redirect(url_for("index"))

        stock_qty = int(item.get("stock_qty", 0))
        if stock_qty < 1:
            flash("This jewelry piece is currently out of stock.", "error")
            return redirect(url_for("item_detail", item_id=item_id))

        cart_table = get_table(CARTS_TABLE_NAME)
        existing = cart_table.get_item(Key={"user_email": user_email, "item_id": item_id}).get("Item")
        if not existing:
            current_cart = query_all_items(
                cart_table,
                KeyConditionExpression=Key("user_email").eq(user_email),
            )
            if len(current_cart) >= MAX_CART_DISTINCT_ITEMS:
                flash(
                    f"You can hold up to {MAX_CART_DISTINCT_ITEMS} distinct items in your cart.",
                    "error",
                )
                return redirect(url_for("cart"))

        current_qty = int(existing.get("quantity", 0)) if existing else 0
        max_allowed = min(MAX_ITEM_QUANTITY, stock_qty)
        new_qty = min(current_qty + qty_to_add, max_allowed)

        cart_table.put_item(
            Item={
                "user_email": user_email,
                "item_id": item_id,
                "quantity": new_qty,
                "updated_at": utc_now_iso(),
            }
        )
        if current_qty + qty_to_add > max_allowed:
            flash(
                f"Added '{item['name']}' to cart (capped at maximum available quantity of {max_allowed}).",
                "info",
            )
        else:
            flash(f"Added '{item['name']}' to your cart.", "success")
    except (ClientError, BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc)

    if is_safe_local_redirect(next_url):
        return redirect(next_url)
    return redirect(url_for("cart"))


@app.route("/cart/update/<item_id>", methods=["POST"])
@login_required
def update_cart(item_id):
    user_email = session["user_email"]
    try:
        new_qty = int(request.form.get("quantity", "1"))
    except ValueError:
        flash("Invalid quantity specified.", "error")
        return redirect(url_for("cart"))

    try:
        cart_table = get_table(CARTS_TABLE_NAME)
        if new_qty <= 0:
            cart_table.delete_item(Key={"user_email": user_email, "item_id": item_id})
            flash("Removed item from cart.", "info")
            return redirect(url_for("cart"))

        item = get_table(JEWELRY_TABLE_NAME).get_item(Key={"item_id": item_id}).get("Item")
        if not item or not item.get("is_active", True):
            cart_table.delete_item(Key={"user_email": user_email, "item_id": item_id})
            flash("Item is no longer active and was removed from your cart.", "info")
            return redirect(url_for("cart"))

        stock_qty = int(item.get("stock_qty", 0))
        max_allowed = min(MAX_ITEM_QUANTITY, stock_qty)
        if new_qty > max_allowed:
            flash(f"Only {max_allowed} unit(s) can be ordered for '{item['name']}'.", "error")
            return redirect(url_for("cart"))

        cart_table.update_item(
            Key={"user_email": user_email, "item_id": item_id},
            UpdateExpression="SET quantity = :q, updated_at = :ts",
            ConditionExpression="attribute_exists(item_id)",
            ExpressionAttributeValues={":q": new_qty, ":ts": utc_now_iso()},
        )
        flash("Cart quantity updated.", "success")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            flash("That item is no longer in your cart.", "info")
        else:
            _handle_aws_error(exc)
    except (BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc)

    return redirect(url_for("cart"))


@app.route("/cart/remove/<item_id>", methods=["POST"])
@login_required
def remove_from_cart(item_id):
    user_email = session["user_email"]
    try:
        get_table(CARTS_TABLE_NAME).delete_item(
            Key={"user_email": user_email, "item_id": item_id}
        )
        flash("Item removed from your cart.", "info")
    except (ClientError, BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc)
    return redirect(url_for("cart"))


# ---------------------------------------------------------------------------
# Heritage Quiz & Coupon Routes
# ---------------------------------------------------------------------------

@app.route("/quiz", methods=["GET", "POST"])
def quiz():
    user_email = session.get("user_email")
    user_coupons = []
    quiz_result = None
    submitted_answers = {}

    if user_email:
        try:
            user_coupons = _load_user_coupons(user_email)
        except (ClientError, BotoCoreError, NoCredentialsError) as exc:
            _handle_aws_error(exc, "Unable to load your coupon history.")

    if request.method == "POST":
        if not user_email:
            flash("Please sign in or register to submit the quiz and save earned coupons.", "info")
            return redirect(url_for("login", next=url_for("quiz")))

        missing = []
        for q in QUIZ_QUESTIONS:
            ans = request.form.get(q["id"], "").strip().lower()
            if ans not in q["options"]:
                missing.append(q["id"])
            submitted_answers[q["id"]] = ans

        if missing:
            flash("Please answer all 5 heritage quiz questions before submitting.", "error")
            return render_template(
                "quiz.html",
                questions=QUIZ_QUESTIONS,
                user_coupons=user_coupons,
                quiz_result=None,
                submitted_answers=submitted_answers,
            )

        score = 0
        breakdown = []
        for q in QUIZ_QUESTIONS:
            chosen = submitted_answers[q["id"]]
            correct = chosen == q["answer"]
            if correct:
                score += 1
            breakdown.append(
                {
                    "question": q["question"],
                    "chosen_text": q["options"][chosen],
                    "correct_text": q["options"][q["answer"]],
                    "is_correct": correct,
                    "explanation": q["explanation"],
                }
            )

        total = len(QUIZ_QUESTIONS)
        earned_coupon = None
        discount_percent = 15 if score >= 4 else (10 if score == 3 else 0)

        if discount_percent > 0:
            active_count = sum(1 for c in user_coupons if c["status_label"] == "Active")
            if active_count >= MAX_ACTIVE_COUPONS_PER_USER:
                flash(
                    f"Great score ({score}/{total})! You already hold {MAX_ACTIVE_COUPONS_PER_USER} active coupons—redeem one at checkout before generating another.",
                    "info",
                )
            else:
                created_at = datetime.now(timezone.utc).replace(microsecond=0)
                expires_at = created_at + timedelta(days=30)
                coupon_code = f"SWARNA{discount_percent}-{secrets.token_hex(3).upper()}"
                coupon_item = {
                    "coupon_code": coupon_code,
                    "user_email": user_email,
                    "discount_percent": discount_percent,
                    "quiz_score": score,
                    "quiz_total": total,
                    "is_used": False,
                    "used_order_id": "",
                    "created_at": created_at.isoformat(),
                    "expires_at": expires_at.isoformat(),
                }
                try:
                    get_table(COUPONS_TABLE_NAME).put_item(
                        Item=coupon_item,
                        ConditionExpression="attribute_not_exists(coupon_code)",
                    )
                    earned_coupon = coupon_item
                    session["applied_coupon"] = coupon_code
                    user_coupons = _load_user_coupons(user_email)
                    flash(
                        f"Congratulations! You scored {score}/{total} and earned {discount_percent}% OFF coupon {coupon_code}.",
                        "success",
                    )
                except (ClientError, BotoCoreError, NoCredentialsError) as exc:
                    _handle_aws_error(exc, "Quiz graded, but failed to save your coupon to DynamoDB.")
        else:
            flash(
                f"You scored {score}/{total}. Score at least 3/5 to unlock a 10% or 15% bridal discount coupon!",
                "info",
            )

        quiz_result = {
            "score": score,
            "total": total,
            "discount_percent": discount_percent,
            "earned_coupon": earned_coupon,
            "breakdown": breakdown,
        }

    return render_template(
        "quiz.html",
        questions=QUIZ_QUESTIONS,
        user_coupons=user_coupons,
        quiz_result=quiz_result,
        submitted_answers=submitted_answers,
    )


# ---------------------------------------------------------------------------
# Checkout & Orders Routes
# ---------------------------------------------------------------------------

def _build_checkout_summary(user_email):
    cart_items, subtotal, issues = _load_cart_details(user_email)
    all_coupons = _load_user_coupons(user_email)
    active_coupons = [c for c in all_coupons if c["status_label"] == "Active"]

    applied_code = session.get("applied_coupon", "").strip().upper()
    applied_coupon = None
    discount_percent = 0
    discount_amount = Decimal("0.00")

    if applied_code:
        coupon, err = _validate_coupon_for_user(applied_code, user_email)
        if coupon:
            applied_coupon = coupon
            discount_percent = int(coupon.get("discount_percent", 0))
            discount_amount = round_currency(subtotal * Decimal(discount_percent) / Decimal("100"))
        else:
            session.pop("applied_coupon", None)
            flash(err, "info")

    final_total = round_currency(max(Decimal("0.00"), subtotal - discount_amount))
    return {
        "cart_items": cart_items,
        "subtotal": subtotal,
        "issues": issues,
        "active_coupons": active_coupons,
        "applied_coupon": applied_coupon,
        "discount_percent": discount_percent,
        "discount_amount": discount_amount,
        "final_total": final_total,
    }


@app.route("/checkout/apply-coupon", methods=["POST"])
@login_required
def apply_coupon():
    user_email = session["user_email"]
    code = request.form.get("coupon_code", "").strip().upper()
    try:
        coupon, err = _validate_coupon_for_user(code, user_email)
        if err:
            flash(err, "error")
        else:
            session["applied_coupon"] = coupon["coupon_code"]
            flash(
                f"Applied coupon {coupon['coupon_code']} for {int(coupon['discount_percent'])}% off.",
                "success",
            )
    except (ClientError, BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc)
    return redirect(url_for("checkout"))


@app.route("/checkout/clear-coupon", methods=["POST"])
@login_required
def clear_coupon():
    session.pop("applied_coupon", None)
    flash("Coupon removed from checkout.", "info")
    return redirect(url_for("checkout"))


@app.route("/checkout", methods=["GET", "POST"])
@login_required
def checkout():
    user_email = session["user_email"]
    try:
        summary = _build_checkout_summary(user_email)
    except (ClientError, BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc, "Unable to load checkout details.")
        return redirect(url_for("cart"))

    if not summary["cart_items"]:
        flash("Your cart is empty. Add bridal jewelry before checking out.", "info")
        return redirect(url_for("index"))

    shipping_name = session.get("user_name", "")
    shipping_phone = ""
    shipping_address = ""
    order_note = ""

    if request.method == "POST":
        shipping_name = request.form.get("shipping_name", "").strip()
        shipping_phone = request.form.get("shipping_phone", "").strip()
        shipping_address = request.form.get("shipping_address", "").strip()
        order_note = request.form.get("order_note", "").strip()
        submitted_code = request.form.get("coupon_code", "").strip().upper()

        if submitted_code:
            try:
                coupon, err = _validate_coupon_for_user(submitted_code, user_email)
                if err:
                    flash(err, "error")
                    return render_template(
                        "checkout.html",
                        shipping_name=shipping_name,
                        shipping_phone=shipping_phone,
                        shipping_address=shipping_address,
                        order_note=order_note,
                        **summary,
                    )
                session["applied_coupon"] = coupon["coupon_code"]
                summary = _build_checkout_summary(user_email)
            except (ClientError, BotoCoreError, NoCredentialsError) as exc:
                _handle_aws_error(exc)
                return redirect(url_for("checkout"))

        errors = []
        if len(shipping_name) < 2 or len(shipping_name) > 80:
            errors.append("Recipient name must be between 2 and 80 characters.")
        if not re.match(r"^[0-9+\-\s]{7,18}$", shipping_phone):
            errors.append("Please enter a valid contact phone number (7-18 digits).")
        if len(shipping_address) < 10 or len(shipping_address) > 300:
            errors.append("Please enter a complete delivery address (at least 10 characters).")
        if summary["issues"]:
            errors.extend(summary["issues"])

        if errors:
            for err in errors:
                flash(err, "error")
            return render_template(
                "checkout.html",
                shipping_name=shipping_name,
                shipping_phone=shipping_phone,
                shipping_address=shipping_address,
                order_note=order_note,
                **summary,
            )

        now_iso = utc_now_iso()
        order_id = f"ORD-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{secrets.token_hex(3).upper()}"
        order_items = [
            {
                "item_id": ci["item_id"],
                "name": ci["name"],
                "unit_price_inr": ci["unit_price_inr"],
                "quantity": ci["quantity"],
                "line_total_inr": ci["line_total_inr"],
            }
            for ci in summary["cart_items"]
        ]

        applied_coupon = summary["applied_coupon"]
        order_record = {
            "order_id": order_id,
            "user_email": user_email,
            "items": order_items,
            "subtotal_inr": summary["subtotal"],
            "coupon_code": applied_coupon["coupon_code"] if applied_coupon else "NONE",
            "discount_percent": summary["discount_percent"],
            "discount_amount_inr": summary["discount_amount"],
            "final_total_inr": summary["final_total"],
            "shipping_name": shipping_name,
            "shipping_phone": shipping_phone,
            "shipping_address": shipping_address,
            "order_note": order_note[:250],
            "status": "Confirmed",
            "created_at": now_iso,
        }

        transact_items = [
            {
                "Put": {
                    "TableName": ORDERS_TABLE_NAME,
                    "Item": ddb_serialize_map(order_record),
                    "ConditionExpression": "attribute_not_exists(order_id)",
                }
            }
        ]

        for ci in summary["cart_items"]:
            transact_items.append(
                {
                    "Update": {
                        "TableName": JEWELRY_TABLE_NAME,
                        "Key": ddb_serialize_map({"item_id": ci["item_id"]}),
                        "UpdateExpression": "SET stock_qty = stock_qty - :qty",
                        "ConditionExpression": "is_active = :active AND stock_qty >= :qty",
                        "ExpressionAttributeValues": ddb_serialize_map(
                            {":qty": ci["quantity"], ":active": True}
                        ),
                    }
                }
            )
            transact_items.append(
                {
                    "Delete": {
                        "TableName": CARTS_TABLE_NAME,
                        "Key": ddb_serialize_map(
                            {"user_email": user_email, "item_id": ci["item_id"]}
                        ),
                        "ConditionExpression": "attribute_exists(item_id)",
                    }
                }
            )

        if applied_coupon:
            transact_items.append(
                {
                    "Update": {
                        "TableName": COUPONS_TABLE_NAME,
                        "Key": ddb_serialize_map({"coupon_code": applied_coupon["coupon_code"]}),
                        "UpdateExpression": "SET is_used = :used, used_order_id = :oid",
                        "ConditionExpression": (
                            "attribute_exists(coupon_code) AND user_email = :email "
                            "AND is_used = :not_used AND expires_at > :now"
                        ),
                        "ExpressionAttributeValues": ddb_serialize_map(
                            {
                                ":used": True,
                                ":oid": order_id,
                                ":email": user_email,
                                ":not_used": False,
                                ":now": now_iso,
                            }
                        ),
                    }
                }
            )

        try:
            get_dynamodb_client().transact_write_items(TransactItems=transact_items)
            session.pop("applied_coupon", None)
            flash(
                f"Order {order_id} confirmed! Thank you for shopping with Swarna Bridal Jewels.",
                "success",
            )
            return redirect(url_for("orders"))
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "TransactionCanceledException":
                reasons = exc.response.get("CancellationReasons", [])
                logger.warning("Checkout transaction cancelled for %s: %s", user_email, reasons)
                flash(
                    "Checkout could not be completed because item stock or coupon validity changed. Please review your cart and coupon.",
                    "error",
                )
            else:
                _handle_aws_error(exc, "Checkout failed due to a database error.")
        except (BotoCoreError, NoCredentialsError) as exc:
            _handle_aws_error(exc)

    return render_template(
        "checkout.html",
        shipping_name=shipping_name,
        shipping_phone=shipping_phone,
        shipping_address=shipping_address,
        order_note=order_note,
        **summary,
    )


@app.route("/orders")
@login_required
def orders():
    user_email = session["user_email"]
    user_orders = []
    try:
        user_orders = query_all_items(
            get_table(ORDERS_TABLE_NAME),
            IndexName="UserOrdersIndex",
            KeyConditionExpression=Key("user_email").eq(user_email),
            ScanIndexForward=False,
        )
    except (ClientError, BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc, "Could not load your order history.")

    return render_template("orders.html", orders=user_orders)


# ---------------------------------------------------------------------------
# Shop Admin Routes
# ---------------------------------------------------------------------------

@app.route("/admin")
@admin_required
def admin_dashboard():
    jewelry_items = []
    all_orders = []
    all_coupons = []
    stats = {
        "active_items": 0,
        "total_orders": 0,
        "total_revenue": Decimal("0.00"),
        "coupons_issued": 0,
        "coupons_redeemed": 0,
    }
    try:
        jewelry_items = scan_all_items(get_table(JEWELRY_TABLE_NAME))
        jewelry_items.sort(key=lambda x: x.get("item_id", ""))

        all_orders = scan_all_items(get_table(ORDERS_TABLE_NAME))
        all_orders.sort(key=lambda x: x.get("created_at", ""), reverse=True)

        all_coupons = scan_all_items(get_table(COUPONS_TABLE_NAME))
        all_coupons.sort(key=lambda x: x.get("created_at", ""), reverse=True)

        stats["active_items"] = sum(1 for i in jewelry_items if i.get("is_active", True))
        stats["total_orders"] = len(all_orders)
        stats["total_revenue"] = sum(
            (to_decimal(o.get("final_total_inr"), Decimal("0")) for o in all_orders),
            Decimal("0.00"),
        )
        stats["coupons_issued"] = len(all_coupons)
        stats["coupons_redeemed"] = sum(1 for c in all_coupons if c.get("is_used"))
    except (ClientError, BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc, "Could not load shop management metrics.")

    return render_template(
        "admin_dashboard.html",
        jewelry_items=jewelry_items,
        orders=all_orders[:25],
        coupons=all_coupons[:25],
        stats=stats,
    )


@app.route("/admin/jewelry/add", methods=["POST"])
@admin_required
def admin_add_jewelry():
    name = request.form.get("name", "").strip()
    category = request.form.get("category", "").strip()
    craftsmanship = request.form.get("craftsmanship", "").strip()
    metal_finish = request.form.get("metal_finish", "").strip()
    occasion = request.form.get("occasion", "").strip()
    motif_type = request.form.get("motif_type", "kemp_necklace").strip()
    heritage_story = request.form.get("heritage_story", "").strip()
    weight = to_decimal(request.form.get("weight_grams", ""))
    price = to_decimal(request.form.get("price_inr", ""))

    try:
        stock_qty = int(request.form.get("stock_qty", "0"))
    except ValueError:
        stock_qty = -1

    errors = []
    if len(name) < 3 or len(name) > 100:
        errors.append("Jewelry name must be between 3 and 100 characters.")
    if category not in JEWELRY_CATEGORIES:
        errors.append("Invalid jewelry category.")
    if craftsmanship not in CRAFTSMANSHIP_STYLES:
        errors.append("Invalid craftsmanship style.")
    if occasion not in OCCASIONS:
        errors.append("Invalid occasion.")
    if motif_type not in MOTIF_TYPES:
        errors.append("Invalid motif selection.")
    if len(metal_finish) < 3:
        errors.append("Please describe the metal finish.")
    if weight is None or weight <= 0:
        errors.append("Weight must be a positive number.")
    if price is None or price <= 0:
        errors.append("Price (INR) must be a positive number.")
    if stock_qty < 0 or stock_qty > 500:
        errors.append("Stock quantity must be between 0 and 500.")
    if len(heritage_story) < 15:
        errors.append("Please provide a traditional heritage story (at least 15 characters).")

    if errors:
        for err in errors:
            flash(err, "error")
        return redirect(url_for("admin_dashboard"))

    item_id = f"JWL-{secrets.token_hex(3).upper()}"
    new_item = {
        "item_id": item_id,
        "name": name,
        "category": category,
        "craftsmanship": craftsmanship,
        "metal_finish": metal_finish,
        "weight_grams": weight,
        "price_inr": price,
        "stock_qty": stock_qty,
        "occasion": occasion,
        "motif_type": motif_type,
        "heritage_story": heritage_story,
        "is_active": True,
        "created_at": utc_now_iso(),
    }

    try:
        get_table(JEWELRY_TABLE_NAME).put_item(
            Item=new_item,
            ConditionExpression="attribute_not_exists(item_id)",
        )
        flash(f"Added '{name}' ({item_id}) to the bridal collection.", "success")
    except (ClientError, BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc)

    return redirect(url_for("admin_dashboard"))


@app.route("/admin/jewelry/update/<item_id>", methods=["POST"])
@admin_required
def admin_update_jewelry(item_id):
    price = to_decimal(request.form.get("price_inr", ""))
    try:
        stock_qty = int(request.form.get("stock_qty", "-1"))
    except ValueError:
        stock_qty = -1
    is_active = request.form.get("is_active") == "true"

    if price is None or price <= 0 or stock_qty < 0 or stock_qty > 500:
        flash("Please enter valid positive price and stock between 0 and 500.", "error")
        return redirect(url_for("admin_dashboard"))

    try:
        get_table(JEWELRY_TABLE_NAME).update_item(
            Key={"item_id": item_id},
            UpdateExpression="SET price_inr = :p, stock_qty = :s, is_active = :a",
            ConditionExpression="attribute_exists(item_id)",
            ExpressionAttributeValues={":p": price, ":s": stock_qty, ":a": is_active},
        )
        flash(f"Updated inventory for {item_id}.", "success")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            flash(f"Jewelry item {item_id} was not found.", "error")
        else:
            _handle_aws_error(exc)
    except (BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc)

    return redirect(url_for("admin_dashboard"))


@app.route("/admin/orders/update/<order_id>", methods=["POST"])
@admin_required
def admin_update_order_status(order_id):
    new_status = request.form.get("status", "").strip()
    if new_status not in ORDER_STATUSES:
        flash("Invalid order status.", "error")
        return redirect(url_for("admin_dashboard"))

    try:
        get_table(ORDERS_TABLE_NAME).update_item(
            Key={"order_id": order_id},
            UpdateExpression="SET #st = :s",
            ConditionExpression="attribute_exists(order_id)",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={":s": new_status},
        )
        flash(f"Updated order {order_id} status to '{new_status}'.", "success")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            flash(f"Order {order_id} was not found.", "error")
        else:
            _handle_aws_error(exc)
    except (BotoCoreError, NoCredentialsError) as exc:
        _handle_aws_error(exc)

    return redirect(url_for("admin_dashboard"))


# ---------------------------------------------------------------------------
# Health Check & Error Handlers
# ---------------------------------------------------------------------------

@app.route("/health")
def health():
    try:
        resp = get_dynamodb_client().describe_table(TableName=JEWELRY_TABLE_NAME)
        table_status = resp["Table"]["TableStatus"]
        return (
            jsonify(
                {
                    "status": "ok",
                    "aws_region": AWS_REGION,
                    "jewelry_table": JEWELRY_TABLE_NAME,
                    "table_status": table_status,
                }
            ),
            200,
        )
    except (ClientError, BotoCoreError, NoCredentialsError) as exc:
        logger.error("Health check failed: %s", exc)
        return jsonify({"status": "error", "detail": "DynamoDB unreachable"}), 503


@app.errorhandler(403)
def forbidden(err):
    return render_template("error.html", code=403, title="Access Denied", message="You do not have permission to perform this action or your session token expired."), 403


@app.errorhandler(404)
def not_found(err):
    return render_template("error.html", code=404, title="Page Not Found", message="The bridal piece or page you requested could not be found."), 404


@app.errorhandler(500)
def internal_error(err):
    logger.exception("Unhandled server error: %s", err)
    return render_template("error.html", code=500, title="Server Error", message="An unexpected error occurred. Please try again."), 500


# ---------------------------------------------------------------------------
# Flask CLI Commands for Initialization & Seeding
# ---------------------------------------------------------------------------

@app.cli.command("init-tables")
def init_tables_command():
    """Verify or create the 6 required DynamoDB tables (optional helper if not created via Console)."""
    client = get_dynamodb_client()
    existing = set()
    paginator = client.get_paginator("list_tables")
    for page in paginator.paginate():
        existing.update(page.get("TableNames", []))

    definitions = [
        {
            "TableName": USERS_TABLE_NAME,
            "KeySchema": [{"AttributeName": "email", "KeyType": "HASH"}],
            "AttributeDefinitions": [{"AttributeName": "email", "AttributeType": "S"}],
        },
        {
            "TableName": JEWELRY_TABLE_NAME,
            "KeySchema": [{"AttributeName": "item_id", "KeyType": "HASH"}],
            "AttributeDefinitions": [{"AttributeName": "item_id", "AttributeType": "S"}],
        },
        {
            "TableName": WISHLISTS_TABLE_NAME,
            "KeySchema": [
                {"AttributeName": "user_email", "KeyType": "HASH"},
                {"AttributeName": "item_id", "KeyType": "RANGE"},
            ],
            "AttributeDefinitions": [
                {"AttributeName": "user_email", "AttributeType": "S"},
                {"AttributeName": "item_id", "AttributeType": "S"},
            ],
        },
        {
            "TableName": CARTS_TABLE_NAME,
            "KeySchema": [
                {"AttributeName": "user_email", "KeyType": "HASH"},
                {"AttributeName": "item_id", "KeyType": "RANGE"},
            ],
            "AttributeDefinitions": [
                {"AttributeName": "user_email", "AttributeType": "S"},
                {"AttributeName": "item_id", "AttributeType": "S"},
            ],
        },
        {
            "TableName": COUPONS_TABLE_NAME,
            "KeySchema": [{"AttributeName": "coupon_code", "KeyType": "HASH"}],
            "AttributeDefinitions": [
                {"AttributeName": "coupon_code", "AttributeType": "S"},
                {"AttributeName": "user_email", "AttributeType": "S"},
                {"AttributeName": "created_at", "AttributeType": "S"},
            ],
            "GlobalSecondaryIndexes": [
                {
                    "IndexName": "UserEmailIndex",
                    "KeySchema": [
                        {"AttributeName": "user_email", "KeyType": "HASH"},
                        {"AttributeName": "created_at", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
        },
        {
            "TableName": ORDERS_TABLE_NAME,
            "KeySchema": [{"AttributeName": "order_id", "KeyType": "HASH"}],
            "AttributeDefinitions": [
                {"AttributeName": "order_id", "AttributeType": "S"},
                {"AttributeName": "user_email", "AttributeType": "S"},
                {"AttributeName": "created_at", "AttributeType": "S"},
            ],
            "GlobalSecondaryIndexes": [
                {
                    "IndexName": "UserOrdersIndex",
                    "KeySchema": [
                        {"AttributeName": "user_email", "KeyType": "HASH"},
                        {"AttributeName": "created_at", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
        },
    ]

    for spec in definitions:
        tname = spec["TableName"]
        if tname in existing:
            click.echo(f"[OK] Table already exists: {tname}")
            continue
        click.echo(f"Creating table {tname}...")
        client.create_table(BillingMode="PAY_PER_REQUEST", **spec)
        client.get_waiter("table_exists").wait(TableName=tname)
        click.echo(f"[CREATED] {tname} is ACTIVE.")


@app.cli.command("seed-data")
def seed_data_command():
    """Seed the SwarnaJewels_Jewelry table idempotently with 10 traditional bridal items."""
    table = get_table(JEWELRY_TABLE_NAME)
    inserted = 0
    skipped = 0
    now_iso = utc_now_iso()

    for raw in SEED_JEWELRY_ITEMS:
        item = dict(raw)
        item["created_at"] = now_iso
        try:
            table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(item_id)",
            )
            inserted += 1
            click.echo(f"[INSERTED] {item['item_id']} - {item['name']}")
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                skipped += 1
                click.echo(f"[SKIPPED]  {item['item_id']} already exists.")
            else:
                raise

    click.echo(f"Seed complete: {inserted} inserted, {skipped} already existed.")


@app.cli.command("create-admin")
@click.option("--email", prompt="Admin email", help="Email address for the shop owner account.")
@click.option("--name", prompt="Admin full name", help="Full name of the shop owner.")
@click.option(
    "--password",
    prompt=True,
    hide_input=True,
    confirmation_prompt=True,
    help="Admin password (min 8 characters).",
)
def create_admin_command(email, name, password):
    """Create a shop administrator account securely without hardcoding credentials."""
    clean_email = normalize_email(email)
    if not is_valid_email(clean_email):
        raise click.BadParameter("Invalid email address.")
    if len(password) < 8:
        raise click.BadParameter("Password must be at least 8 characters.")

    admin_record = {
        "email": clean_email,
        "user_id": f"ADM-{uuid.uuid4().hex[:8].upper()}",
        "full_name": name.strip(),
        "phone": "",
        "password_hash": generate_password_hash(password),
        "role": "admin",
        "created_at": utc_now_iso(),
    }

    try:
        get_table(USERS_TABLE_NAME).put_item(
            Item=admin_record,
            ConditionExpression="attribute_not_exists(email)",
        )
        click.echo(f"[CREATED] Admin account created for {clean_email}.")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise click.ClickException(f"User {clean_email} already exists.")
        raise


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    debug_mode = _app_env == "development"
    app.run(host="0.0.0.0", port=port, debug=debug_mode)
