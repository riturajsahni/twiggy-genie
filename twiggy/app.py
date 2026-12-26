import os, json, asyncio
from contextlib import asynccontextmanager
from typing import Literal
from fastapi import FastAPI, Header, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from . import commerce as c
from .mcp_server import mcp,BearerGuard

mcp_app=mcp.streamable_http_app()
@asynccontextmanager
async def lifespan(app):
    c.init_db()
    async with mcp.session_manager.run():
        yield
app=FastAPI(title="Twiggy Commerce API",version="1.0.0",lifespan=lifespan)
@app.exception_handler(c.CommerceError)
async def error_handler(req,e):
    code={"UNAUTHORIZED":401,"NOT_FOUND":404,"EMAIL_EXISTS":409,"INVALID_CONFIRMATION":409}.get(e.code,400)
    return JSONResponse({"code":e.code,"message":e.message},status_code=code)

def bearer(authorization:str|None=Header(None)):
    if not authorization or not authorization.lower().startswith("bearer "): c.fail("UNAUTHORIZED","Bearer token required.")
    return authorization[7:]
def user(token:str=Depends(bearer)): return c.authenticate(token)

class Credentials(BaseModel):
    email:str=Field(min_length=3,max_length=254,pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    password:str=Field(min_length=8,max_length=128)
class Signup(Credentials):
    profile:c.Profile=Field(default_factory=c.Profile)
class Token(BaseModel): token:str
class Search(BaseModel):
    query:str|None=None
    city:str|None=None
    cuisine:str|None=None
    diet:c.Diet|None=None
    veg_only:bool=False
    max_price:int|None=Field(None,ge=1)
    max_total:int|None=Field(None,ge=1)
    max_eta_minutes:int|None=Field(None,ge=1)
    min_rating:float|None=Field(None,ge=0,le=5)
    spice_level:int|None=Field(None,ge=1,le=5)
    min_spice:int|None=Field(None,ge=1,le=5)
    max_spice:int|None=Field(None,ge=1,le=5)
    exclude_allergens:list[str]=Field(default_factory=list)
    restaurant_name:str|None=None
    limit:int=Field(20,ge=1,le=100)
    quantity:int=Field(1,ge=1,le=100)
class Edit(BaseModel):
    dish_id:str|None=None
    quantity:int=Field(1,ge=1,le=100)
    action:Literal["add","set","remove","clear","replace"]="add"
    replace_dish_id:str|None=None
    max_total:int|None=Field(None,ge=1,le=100000)
    diet:c.Diet|None=None
    exclude_allergens:list[str]|None=None
    max_eta_minutes:int|None=Field(None,ge=1)
class Confirm(BaseModel):
    confirmation_id:str
    confirm_high_value:bool=False
class Chat(BaseModel):
    message:str=Field(min_length=1,max_length=2000)

@app.get("/api/health")
def health(): return {"status":"ok","restaurants":len(c.RESTAURANTS),"dishes":len(c.DISHES),"llm_configured":bool(os.getenv("LLM_API_KEY"))}
@app.post("/api/eval/token",response_model=Token)
def eval_token(p:c.Profile):
    if os.getenv("ENABLE_EVAL_TOKEN","true").lower()!="true": raise HTTPException(404)
    return Token(token=c.create_user(p))
@app.post("/api/auth/signup",response_model=Token)
def signup(body:Signup): return Token(token=c.create_user(body.profile,body.email,body.password))
@app.post("/api/auth/login",response_model=Token)
def login(body:Credentials): return Token(token=c.login(body.email,body.password))
@app.get("/api/profile")
def profile(uid=Depends(user)): return c.get_profile(uid)
@app.put("/api/profile")
def update(body:c.Profile,uid=Depends(user)): return c.update_profile(uid,body)
@app.post("/api/restaurants/search",response_model=c.SearchResult)
def search(body:Search,uid=Depends(user)): return c.search(uid,**body.model_dump())
@app.get("/api/restaurants",response_model=c.SearchResult)
def restaurants(query:str|None=None,cuisine:str|None=None,max_price:int|None=None,max_eta_minutes:int|None=None,min_rating:float|None=None,veg_only:bool=False,uid=Depends(user)): return c.search(uid,query=query,cuisine=cuisine,max_price=max_price,max_eta_minutes=max_eta_minutes,min_rating=min_rating,veg_only=veg_only)
@app.get("/api/restaurants/{restaurant_id}/menu")
def menu(restaurant_id:str,uid=Depends(user)): return c.menu(uid,restaurant_id)
@app.get("/api/cart")
def cart(uid=Depends(user)): return c.view_cart(uid)
@app.post("/api/cart")
def edit(body:Edit,uid=Depends(user)): return c.change_cart(uid,**body.model_dump())
@app.post("/api/orders/preview")
def preview(uid=Depends(user)): return c.preview(uid)
@app.post("/api/orders")
def place(body:Confirm,uid=Depends(user)): return c.place(uid,**body.model_dump())
@app.get("/api/orders")
def orders(uid=Depends(user)): return c.orders(uid)
@app.get("/api/orders/{order_id}")
def track(order_id:str,uid=Depends(user)): return c.track(uid,order_id)
@app.post("/api/orders/{order_id}/cancel")
def cancel(order_id:str,uid=Depends(user)): return c.cancel(uid,order_id)

# Each streaming conversation holds a per-user lock; tools separately enforce DB isolation,
# cart revisions and one-time confirmations even against concurrent external clients.
locks={}
@app.post("/api/chat")
async def chat(body:Chat,token=Depends(bearer),uid=Depends(user)):
    from .agent import converse
    async def events():
        lock=locks.setdefault(uid,asyncio.Lock())
        async with lock:
            try:
                async for evt in converse(uid,token,body.message):
                    yield "data: "+json.dumps(evt,ensure_ascii=False)+"\n\n"
            except Exception as e:
                # Never expose tokens, internal URLs or stack traces.
                yield "data: "+json.dumps({"type":"error","text":"The service could not finish that request. Please retry."})+"\n\n"
                print("Chat error:",type(e).__name__,flush=True)
            yield 'data: {"type":"done"}\n\n'
    return StreamingResponse(events(),media_type="text/event-stream",headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})

@app.get("/api/orders/{order_id}/events")
async def tracking(order_id:str,uid=Depends(user)):
    c.track(uid,order_id)
    async def events():
        previous=None
        while True:
            order=c.track(uid,order_id)
            if order.status!=previous:
                yield "data: "+order.model_dump_json()+"\n\n"; previous=order.status
            if order.status in ("DELIVERED","CANCELLED"): break
            await asyncio.sleep(2)
    return StreamingResponse(events(),media_type="text/event-stream",headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})
@app.get("/")
def index(): return FileResponse(c.ROOT/"static/index.html")
app.mount("/static",StaticFiles(directory=c.ROOT/"static"),name="static")
# Keep the official endpoint exactly /mcp (no slash redirect).
app.mount("/",BearerGuard(mcp_app))
