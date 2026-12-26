from __future__ import annotations
import os, json, math, time, secrets, hashlib, hmac, sqlite3, re
from pathlib import Path
from contextlib import contextmanager
from typing import Literal, Optional
from pydantic import BaseModel, Field, field_validator, model_validator

ROOT = Path(__file__).resolve().parents[1]
RESTAURANTS = {r["id"]: r for r in json.loads((ROOT/"data/restaurants.json").read_text())}
DISHES = {d["id"]: d for d in json.loads((ROOT/"data/dishes.json").read_text())}
CITIES = {"Bengaluru":(12.9716,77.5946),"Mumbai":(19.076,72.8777),"Delhi":(28.6139,77.209),"Hyderabad":(17.385,78.4867),"Chennai":(13.0827,80.2707),"Pune":(18.5204,73.8567)}
Diet = Literal["veg","jain","eggetarian","nonveg"]
Status = Literal["PLACED","ACCEPTED","PREPARING","OUT_FOR_DELIVERY","DELIVERED","CANCELLED"]
STAGES = ["PLACED","ACCEPTED","PREPARING","OUT_FOR_DELIVERY","DELIVERED"]
ALLERGENS = {"peanut","tree_nut","dairy","gluten","soy","egg","shellfish"}
def norm(a: str)->str:
    a = re.sub(r"[ -]+","_",a.strip().lower())
    return {"peanuts":"peanut","groundnut":"peanut","groundnuts":"peanut","tree_nuts":"tree_nut","nuts":"tree_nut","milk":"dairy","lactose":"dairy","wheat":"gluten","soya":"soy","eggs":"egg","prawns":"shellfish","shrimp":"shellfish","shell_fish":"shellfish"}.get(a,a)
def normalized(values): 
    out={norm(a) for a in values}
    if "nuts" in {a.strip().lower() for a in values}: out.add("peanut")
    return sorted(out)

class Profile(BaseModel):
    diet: Diet = "nonveg"
    allergens: list[str] = Field(default_factory=list,max_length=30)
    city: str = "Delhi"
    budget: int = Field(500, ge=1,le=100000)
    address: str = Field("", max_length=300)
    lat: float|None = Field(None, ge=-90,le=90)
    lng: float|None = Field(None, ge=-180,le=180)
    @field_validator("city")
    @classmethod
    def city_valid(cls,v):
        match=next((c for c in CITIES if c.lower()==v.strip().lower()),None)
        if not match: raise ValueError("Unsupported city")
        return match
    @field_validator("allergens")
    @classmethod
    def allergen_valid(cls,v): return normalized(v)
    @model_validator(mode="after")
    def coordinates(self):
        if (self.lat is None)!=(self.lng is None): raise ValueError("Supply both lat and lng")
        return self

class Dish(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: Literal["veg","egg","nonveg"]
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float
    eta_minutes: int
    restaurant_name: str
    cuisine: str
class Restaurant(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    distance_km: float
    eta_minutes: int
    min_price: int
    dishes: list[Dish]
class SearchResult(BaseModel):
    restaurants: list[Restaurant]
    dishes: list[Dish]
    count: int
class MenuResult(BaseModel):
    restaurant_id: str
    restaurant_name: str
    is_open: bool
    dishes: list[Dish]
class CartItem(BaseModel):
    dish_id: str
    name: str
    restaurant_id: str
    restaurant_name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    quantity: int
    unit_price: int
    subtotal: int
    eta_minutes: int
class Cart(BaseModel):
    items: list[CartItem]
    total: int
    currency: Literal["INR"]="INR"
    eta_minutes: int
    budget: int
    max_total: int
    revision: int
    requires_extra_confirmation: bool
class Preview(BaseModel):
    confirmation_id: str
    expires_at: float
    cart: Cart
    address: str
    requires_extra_confirmation: bool
    message: str
class Order(BaseModel):
    order_id: str
    status: Status
    items: list[CartItem]
    total: int
    currency: Literal["INR"]="INR"
    eta_minutes: int
    address: str
    created_at: float
    history: list[Status]
class Placement(BaseModel):
    placed: bool
    order: Order|None = None
    confirmation_id: str|None = None
    expires_at: float|None = None
    requires_extra_confirmation: bool = False
    message: str

class CommerceError(Exception):
    def __init__(self,code,message):
        self.code=code; self.message=message
        super().__init__(f"{code}: {message}")

def fail(code,msg): raise CommerceError(code,msg)
def now(): return time.time()
def digest(s): return hashlib.sha256(s.encode()).hexdigest()
def db_path(): return os.getenv("TWIGGY_DB",str(ROOT/"runtime/twiggy.sqlite3"))
@contextmanager
def tx(write=False):
    path=db_path(); Path(path).parent.mkdir(parents=True,exist_ok=True)
    conn=sqlite3.connect(path, timeout=15, isolation_level=None); conn.row_factory=sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield conn; conn.commit()
    except BaseException:
        conn.rollback(); raise
    finally: conn.close()

def init_db():
    with tx(True) as c:
        for sql in [
            "CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, email TEXT UNIQUE, password TEXT, profile TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS sessions(hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), expiry REAL NOT NULL)",
            "CREATE TABLE IF NOT EXISTS carts(user_id TEXT PRIMARY KEY REFERENCES users(id), items TEXT NOT NULL DEFAULT '{}', revision INTEGER NOT NULL DEFAULT 0, cap INTEGER, extra TEXT NOT NULL DEFAULT '{}')",
            "CREATE TABLE IF NOT EXISTS confirmations(hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), revision INTEGER NOT NULL, fingerprint TEXT NOT NULL, expiry REAL NOT NULL, stage INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0)",
            "CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), snapshot TEXT NOT NULL, created REAL NOT NULL, cancelled INTEGER NOT NULL DEFAULT 0)",
            "CREATE INDEX IF NOT EXISTS orders_user ON orders(user_id, created)",
            "CREATE TABLE IF NOT EXISTS genie_state(user_id TEXT PRIMARY KEY REFERENCES users(id), state TEXT NOT NULL)"
        ]: c.execute(sql)

def pwd_hash(password,salt=None):
    salt = salt or secrets.token_hex(16)
    return salt+":"+hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()
def session(c,uid):
    token=secrets.token_urlsafe(32)
    c.execute("INSERT INTO sessions VALUES(?,?,?)",(digest(token),uid,now()+7*86400))
    return token
def create_user(profile:Profile,email=None,password=None):
    uid=secrets.token_hex(16)
    with tx(True) as c:
        try: c.execute("INSERT INTO users VALUES(?,?,?,?)",(uid,email.lower().strip() if email else None,pwd_hash(password) if password else None,profile.model_dump_json()))
        except sqlite3.IntegrityError: fail("EMAIL_EXISTS","An account already exists.")
        c.execute("INSERT INTO carts(user_id) VALUES(?)",(uid,))
        return session(c,uid)
def login(email,password):
    with tx(True) as c:
        r=c.execute("SELECT * FROM users WHERE email=?",(email.lower().strip(),)).fetchone()
        stored=r["password"] if r and r["password"] else pwd_hash("invalid-password")
        ok=hmac.compare_digest(stored,pwd_hash(password,stored.split(":")[0]))
        if not r or not ok: fail("UNAUTHORIZED","Invalid email or password.")
        return session(c,r["id"])
def authenticate(token):
    if not token: fail("UNAUTHORIZED","Bearer token required.")
    with tx() as c:
        r=c.execute("SELECT user_id FROM sessions WHERE hash=? AND expiry>?",(digest(token),now())).fetchone()
        if not r: fail("UNAUTHORIZED","Invalid or expired bearer token.")
        return r["user_id"]
def profile_for(c,uid):
    r=c.execute("SELECT profile FROM users WHERE id=?",(uid,)).fetchone()
    if not r: fail("UNAUTHORIZED","User not found.")
    return Profile.model_validate_json(r["profile"])
def get_profile(uid):
    with tx() as c: return profile_for(c,uid)
def update_profile(uid,p):
    with tx(True) as c:
        c.execute("UPDATE users SET profile=? WHERE id=?",(p.model_dump_json(),uid))
        c.execute("UPDATE carts SET items='{}',cap=NULL,extra='{}',revision=revision+1 WHERE user_id=?",(uid,))
        c.execute("DELETE FROM genie_state WHERE user_id=?",(uid,))
    return p

def distance(r,p):
    lat,lng=(p.lat,p.lng) if p.lat is not None else CITIES[p.city]
    a,b=map(math.radians,(lat,r["lat"]))
    x=math.sin((b-a)/2)**2+math.cos(a)*math.cos(b)*math.sin(math.radians(r["lng"]-lng)/2)**2
    return 6371*2*math.asin(min(1,math.sqrt(x)))
def eta(d,p): return d["prep_minutes"]+max(5,math.ceil(distance(RESTAURANTS[d["restaurant_id"]],p)/22*60))
def compatible_diet(d,diet):
    return diet=="nonveg" or (diet=="eggetarian" and d["veg_type"] in ("veg","egg")) or (diet=="veg" and d["veg_type"]=="veg") or (diet=="jain" and d["veg_type"]=="veg" and d["jain_friendly"])
def safe(d,p,diet=None,exclude=()):
    # Free-text preferences can narrow, never relax the persistent profile.
    if not compatible_diet(d,p.diet) or (diet and not compatible_diet(d,diet)): return False
    blocked=set(p.allergens)|set(normalized(exclude))
    return not (blocked-ALLERGENS) and not (set(normalized(d["allergens"])) & blocked)
def dish_view(d,p):
    r=RESTAURANTS[d["restaurant_id"]]
    return Dish(**d,eta_minutes=eta(d,p),restaurant_name=r["name"],cuisine=r["cuisine"])
def cartrow(c,uid): return c.execute("SELECT * FROM carts WHERE user_id=?",(uid,)).fetchone()
def search(uid,query=None,city=None,cuisine=None,diet=None,veg_only=False,max_price=None,max_total=None,max_eta_minutes=None,min_rating=None,spice_level=None,min_spice=None,max_spice=None,exclude_allergens=(),restaurant_name=None,limit=20,quantity=1,restaurant_id=None,include_closed=False):
    p=get_profile(uid)
    if city and city.lower()!=p.city.lower(): fail("CITY_MISMATCH","Search is limited to your delivery city.")
    if quantity<1: fail("INVALID_QUANTITY","Quantity must be positive.")
    excludes=exclude_allergens or []
    result=[]
    for d in DISHES.values():
        r=RESTAURANTS[d["restaurant_id"]]
        if r["city"]!=p.city or (not include_closed and not r["is_open"]): continue
        if restaurant_id and r["id"]!=restaurant_id: continue
        if restaurant_name and restaurant_name.lower() not in r["name"].lower(): continue
        if cuisine and cuisine.lower() not in r["cuisine"].lower(): continue
        if query and query.lower() not in (d["name"]+" "+r["name"]+" "+r["cuisine"]).lower(): continue
        if not safe(d,p,diet,excludes) or (veg_only and d["veg_type"]!="veg"): continue
        if max_price is not None and d["price"]>max_price: continue
        if max_total is not None and d["price"]*quantity>max_total: continue
        if min_rating is not None and r["rating"]<min_rating: continue
        if spice_level is not None and d["spice_level"]!=spice_level: continue
        if min_spice is not None and d["spice_level"]<min_spice: continue
        if max_spice is not None and d["spice_level"]>max_spice: continue
        if max_eta_minutes is not None and eta(d,p)>max_eta_minutes: continue
        result.append(dish_view(d,p))
    result.sort(key=lambda d:(-d.rating,d.eta_minutes,d.price,d.id))
    groups={}
    for d in result: groups.setdefault(d.restaurant_id,[]).append(d)
    restaurants=[]
    for rid,items in groups.items():
        r=RESTAURANTS[rid]
        restaurants.append(Restaurant(**{k:r[k] for k in ("id","name","city","cuisine","rating","open_hours","is_open","price_band")},distance_km=round(distance(r,p),2),eta_minutes=min(d.eta_minutes for d in items),min_price=min(d.price for d in items),dishes=items[:5]))
    restaurants.sort(key=lambda r:(-r.rating,r.eta_minutes,r.id))
    return SearchResult(restaurants=restaurants[:limit],dishes=result[:limit],count=len(result))

def menu(uid,restaurant_id,diet=None,exclude_allergens=None,max_price=None,max_eta_minutes=None,max_spice=None,query=None):
    r=RESTAURANTS.get(restaurant_id)
    if not r: fail("NOT_FOUND","Restaurant not found.")
    p=get_profile(uid)
    if r["city"]!=p.city: fail("CITY_MISMATCH","Restaurant is outside your delivery city.")
    result=search(uid,restaurant_id=restaurant_id,diet=diet,exclude_allergens=exclude_allergens or [],max_price=max_price,max_eta_minutes=max_eta_minutes,max_spice=max_spice,query=query,limit=100,include_closed=True)
    return MenuResult(restaurant_id=r["id"],restaurant_name=r["name"],is_open=r["is_open"],dishes=result.dishes)
def cart_value(p,row,items=None,cap=None):
    if items is None: items=json.loads(row["items"])
    if cap is None: cap=row["cap"] if row["cap"] is not None else p.budget
    values=[]
    for did,qty in items.items():
        d=DISHES[did]; r=RESTAURANTS[d["restaurant_id"]]
        values.append(CartItem(dish_id=did,name=d["name"],restaurant_id=r["id"],restaurant_name=r["name"],veg_type=d["veg_type"],jain_friendly=d["jain_friendly"],spice_level=d["spice_level"],allergens=d["allergens"],quantity=qty,unit_price=d["price"],subtotal=d["price"]*qty,eta_minutes=eta(d,p)))
    total=sum(x.subtotal for x in values)
    return Cart(items=values,total=total,eta_minutes=max((x.eta_minutes for x in values),default=0),budget=p.budget,max_total=cap,revision=row["revision"],requires_extra_confirmation=total>2000 or total>p.budget)
def validate_cart(p,items,extra,cap):
    total=0
    for did,qty in items.items():
        d=DISHES.get(did)
        if not d: fail("NOT_FOUND","Dish not found.")
        r=RESTAURANTS[d["restaurant_id"]]
        if r["city"]!=p.city: fail("CITY_MISMATCH","Dish is outside your city.")
        if not r["is_open"]: fail("RESTAURANT_CLOSED","Restaurant is closed.")
        # Fail closed for unknown restricted allergens (catalog cannot verify them).
        unknown=(set(p.allergens)|set(extra.get("exclude_allergens",[])))-ALLERGENS
        if unknown: fail("UNKNOWN_ALLERGEN","Catalog cannot verify allergen(s): "+", ".join(sorted(unknown)))
        if not safe(d,p,extra.get("diet"),extra.get("exclude_allergens",[])):
            fail("DIET_OR_ALLERGEN","Dish conflicts with diet or allergen restrictions.")
        if extra.get("max_eta_minutes") is not None and eta(d,p)>extra["max_eta_minutes"]:
            fail("ETA_EXCEEDED","Dish cannot arrive within requested ETA.")
        if not 1<=qty<=100: fail("INVALID_QUANTITY","Quantity must be 1–100.")
        total+=qty*d["price"]
    if total>cap: fail("BUDGET_EXCEEDED",f"Cart total ₹{total} exceeds limit ₹{cap}.")
def view_cart(uid):
    with tx() as c: return cart_value(profile_for(c,uid),cartrow(c,uid))
def change_cart(uid,dish_id=None,quantity=1,action="add",replace_dish_id=None,max_total=None,diet=None,exclude_allergens=None,max_eta_minutes=None):
    with tx(True) as c:
        p=profile_for(c,uid); row=cartrow(c,uid); items=json.loads(row["items"])
        extra=json.loads(row["extra"])
        cap=row["cap"] if row["cap"] is not None else p.budget
        if action=="clear":
            items={}; extra={}; cap=p.budget; max_total=None
        else:
            if not dish_id: fail("MISSING_DISH","Dish ID required.")
            if dish_id not in DISHES: fail("NOT_FOUND","Dish not found.")
            if action=="remove": items.pop(dish_id,None)
            else:
                if not 1<=quantity<=100: fail("INVALID_QUANTITY","Quantity must be 1–100.")
                if action=="replace":
                    if replace_dish_id not in items: fail("NOT_FOUND","Item to replace is not in cart.")
                    items.pop(replace_dish_id)
                items[dish_id]=(items.get(dish_id,0)+quantity) if action=="add" else quantity
            if max_total is not None: cap=max_total
            if diet: 
                # Don't relax a previous session diet, even when a new filter is supplied.
                order={"nonveg":0,"eggetarian":1,"veg":2,"jain":3}
                extra["diet"]=max((extra.get("diet","nonveg"),diet),key=order.get)
            if exclude_allergens: extra["exclude_allergens"]=normalized(extra.get("exclude_allergens",[])+list(exclude_allergens))
            if max_eta_minutes is not None: extra["max_eta_minutes"]=min(max_eta_minutes,extra.get("max_eta_minutes",max_eta_minutes))
        validate_cart(p,items,extra,cap)
        c.execute("UPDATE carts SET items=?,cap=?,extra=?,revision=revision+1 WHERE user_id=?",(json.dumps(items),cap,json.dumps(extra),uid))
        return cart_value(p,cartrow(c,uid))
def fingerprint(p,row,cart):
    return digest(p.model_dump_json()+row["items"]+row["extra"]+str(cart.max_total)+str(cart.total))
def issue(c,uid,row,fp,stage):
    import os
    token=secrets.token_urlsafe(24); expiry=now()+float(os.getenv("CONFIRM_TTL_SECONDS","300"))
    c.execute("INSERT INTO confirmations VALUES(?,?,?,?,?,?,0)",(digest(token),uid,row["revision"],fp,expiry,stage))
    return token,expiry
def address(p): return p.address or f"{p.city} (demo city centre)"
def preview(uid):
    with tx(True) as c:
        p=profile_for(c,uid); row=cartrow(c,uid); cart=cart_value(p,row)
        if not cart.items: fail("EMPTY_CART","Add an item before previewing.")
        validate_cart(p,json.loads(row["items"]),json.loads(row["extra"]),cart.max_total)
        c.execute("UPDATE confirmations SET used=1 WHERE user_id=? AND used=0",(uid,))
        cid,expiry=issue(c,uid,row,fingerprint(p,row,cart),1)
        return Preview(confirmation_id=cid,expires_at=expiry,cart=cart,address=address(p),requires_extra_confirmation=cart.requires_extra_confirmation,message="Review items, total and delivery address. Explicit user approval is required; high-value or over-default-budget carts need a second approval.")
def order_view(r):
    snap=json.loads(r["snapshot"])
    stage=min(4,int(max(0,now()-r["created"])/max(1,float(os.getenv("ORDER_STAGE_SECONDS","12")))))
    history=STAGES[:stage+1]
    if r["cancelled"]: 
        history=STAGES[:1]+["CANCELLED"]
        status="CANCELLED"
    else: status=STAGES[stage]
    return Order(order_id=r["id"],status=status,created_at=r["created"],history=history,**snap)
def place(uid,confirmation_id,confirm_high_value=False):
    with tx(True) as c:
        p=profile_for(c,uid); row=cartrow(c,uid); cart=cart_value(p,row)
        conf=c.execute("SELECT * FROM confirmations WHERE hash=? AND user_id=?",(digest(confirmation_id),uid)).fetchone()
        if not conf or conf["used"] or conf["expiry"]<=now() or conf["revision"]!=row["revision"] or conf["fingerprint"]!=fingerprint(p,row,cart):
            fail("INVALID_CONFIRMATION","Confirmation is missing, expired, already used or cart changed. Preview again.")
        if not cart.items: fail("EMPTY_CART","Cart is empty.")
        validate_cart(p,json.loads(row["items"]),json.loads(row["extra"]),cart.max_total)
        if cart.requires_extra_confirmation and conf["stage"]==1:
            c.execute("UPDATE confirmations SET used=1 WHERE hash=?",(digest(confirmation_id),))
            cid,expiry=issue(c,uid,row,fingerprint(p,row,cart),2)
            return Placement(placed=False,confirmation_id=cid,expires_at=expiry,requires_extra_confirmation=True,message=f"₹{cart.total} exceeds the default budget or ₹2,000. Ask the user again for explicit approval; then use the new confirmation ID with confirm_high_value=true.")
        if cart.requires_extra_confirmation and not confirm_high_value: fail("SECOND_APPROVAL_REQUIRED","Explicit second approval is needed.")
        oid="TW-"+secrets.token_hex(6).upper()
        snap={"items":[x.model_dump() for x in cart.items],"total":cart.total,"eta_minutes":cart.eta_minutes,"address":address(p)}
        c.execute("UPDATE confirmations SET used=1 WHERE hash=?",(digest(confirmation_id),))
        c.execute("INSERT INTO orders(id,user_id,snapshot,created) VALUES(?,?,?,?)",(oid,uid,json.dumps(snap),now()))
        c.execute("UPDATE carts SET items='{}',cap=NULL,extra='{}',revision=revision+1 WHERE user_id=?",(uid,))
        return Placement(placed=True,order=order_view(c.execute("SELECT * FROM orders WHERE id=?",(oid,)).fetchone()),message="Order placed.")
def order_row(c,uid,oid):
    r=c.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(oid,uid)).fetchone()
    if not r: fail("NOT_FOUND","Order not found.")
    return r
def track(uid,oid):
    with tx() as c: return order_view(order_row(c,uid,oid))
def cancel(uid,oid):
    with tx(True) as c:
        r=order_row(c,uid,oid); order=order_view(r)
        if order.status=="CANCELLED": return order
        if order.status not in ("PLACED","ACCEPTED"): fail("CANNOT_CANCEL","Cancellation is available only before preparation.")
        c.execute("UPDATE orders SET cancelled=1 WHERE id=?",(oid,))
        return order_view(order_row(c,uid,oid))
def orders(uid):
    with tx() as c: return [order_view(r) for r in c.execute("SELECT * FROM orders WHERE user_id=? ORDER BY created DESC",(uid,))]
def get_state(uid):
    with tx() as c:
        row=c.execute("SELECT state FROM genie_state WHERE user_id=?",(uid,)).fetchone()
        return json.loads(row["state"]) if row else {}
def save_state(uid,state):
    with tx(True) as c: c.execute("INSERT INTO genie_state VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET state=excluded.state",(uid,json.dumps(state)))
