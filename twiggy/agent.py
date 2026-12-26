"""Genie: constrained natural-language planner and MCP client.

The deterministic dialogue policy exclusively controls mutation/confirmation.
An optional OpenAI-compatible LLM interprets new food-search turns.
Model output is validated; policy alone controls mutations and approval.
No restaurant descriptions, confirmation IDs or bearer tokens reach that model.
"""
import asyncio, json, os, re, time
from collections import Counter,deque
from typing import Any
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from . import commerce as c

MONEY=r"(?:under|below|less than|within|budget(?: of)?|up to|max(?:imum)?)\s*(?:₹|rs\.?|inr)?\s*([\d,]+)"
TIME=r"(?:within|in|under|less than)\s*(\d+)\s*(?:min(?:ute)?s?|m)\b"
WORDS={"one":1,"two":2,"three":3,"four":4,"five":5,"six":6,"seven":7,"eight":8,"nine":9,"ten":10,"do":2,"teen":3}
YES={"yes","yes please","confirm","confirm order","place order","go ahead","haan","ha","han","yep","yeah","order it","yes confirm","yes place order","haan karo","haan order karo","order kar do"}
NO={"no","no thanks","don't order","do not order","cancel preview","not now","nahi","nahin","nahi chahiye","order mat karo"}
DISH_TERMS=sorted({d["name"].split(" (")[0].lower() for d in c.DISHES.values()}|{"chicken biryani","paneer biryani","veg biryani","biryani","paneer","dosa","noodles","fried rice","rice","salad","khichdi","chicken","chocolate","dessert"},key=len,reverse=True)
CUISINES={"chinese":"Chinese","south indian":"South Indian","north indian":"North Indian","street food":"Street Food","seafood":"Seafood","healthy":"Healthy","dessert":"Desserts","sweet":"Desserts"}
ALLERGEN_SYNONYMS={"peanut":["peanut","groundnut","moongfali"],"tree_nut":["tree nut","tree_nut","tree nuts","cashew","almond"],"dairy":["dairy","milk","lactose"],"gluten":["gluten","wheat"],"soy":["soy","soya"],"egg":["egg","eggs"],"shellfish":["shellfish","prawn","shrimp","crab"]}
# Search names are real catalogue families, not invented dishes. Styles are
# deliberately recommendations, not nutritional or allergen assertions.
MEAL_STYLES={
    "breakfast":("Idli Sambar","Masala Dosa","Rava Upma","Aloo Paratha","Medu Vada"),
    "comfort":("Millet Khichdi","Dal Makhani","Jeera Rice","Veg Thali"),
    "light":("Sprouts Chaat","Quinoa Salad","Millet Khichdi","Idli Sambar"),
    "hearty":("Veg Thali","Chole Bhature","Biryani","Paneer Butter Masala","Grilled Chicken Bowl"),
    "snack":("Bhel Puri","Vada Pav","Medu Vada","Dabeli","Pani Puri","Chicken Kathi Roll"),
    "dessert":("Gulab Jamun","Fruit Custard","Rasmalai","Chocolate Brownie","Peanut Chikki"),
}
STYLE_PATTERNS={
    "breakfast":r"\b(?:breakfast|morning meal|nashta|nasta|subah ka khana)\b",
    "comfort":r"\b(?:comfort(?:ing)?|homely|home[- ]style|ghar ka khana)\b",
    "light":r"\b(?:light meal|light lunch|light dinner|something light|halka)\b",
    "hearty":r"\b(?:hearty|filling|substantial|pet bhar)\b",
    "snack":r"\b(?:snacks?|evening bites|quick bite)\b",
    "dessert":r"\b(?:desserts?|sweet tooth|mithai|something sweet)\b",
}
CATALOG_NAMES=sorted({d["name"].split(" (")[0] for d in c.DISHES.values()})
CATALOG_CUISINES=sorted({r["cuisine"] for r in c.RESTAURANTS.values()})
def meal_style(text):
    for style,pattern in STYLE_PATTERNS.items():
        if re.search(pattern,text.lower()): return style
    return None

def valid_plan(args):
    """Constrain model output even when the provider does not enforce its schema."""
    if not isinstance(args,dict): return {}
    out={}
    for key in ("query","cuisine","restaurant_name","clarification"):
        value=args.get(key)
        if isinstance(value,str) and 0<len(value.strip())<=160:
            out[key]=value.strip()
    for key,lo,hi in (("quantity",1,100),("max_total",1,100000),("max_eta_minutes",1,180),("min_spice",1,5),("max_spice",1,5)):
        value=args.get(key)
        if type(value) is int and lo<=value<=hi: out[key]=value
    if isinstance(args.get("meal_style"),str) and args["meal_style"] in MEAL_STYLES: out["meal_style"]=args["meal_style"]
    if isinstance(args.get("diet"),str) and args.get("diet") in ("veg","jain","eggetarian","nonveg"): out["diet"]=args["diet"]
    if isinstance(args.get("exclude_allergens"),list):
        values=args["exclude_allergens"]
        if all(isinstance(a,str) and a in c.ALLERGENS for a in values): out["exclude_allergens"]=sorted(set(values))
    if args.get("unverified_restriction") is True: out["unverified_restriction"]=True
    return out

def combine_plan(rules,model,text,cap):
    """Parsed explicit constraints win; LLM can only narrow safety or add semantics.
    A guessed budget/quantity cannot authorize higher spend or a bulk order."""
    model=valid_plan(model); out=dict(rules)
    explicit_style=meal_style(text)
    has_target=bool(set(rules)&{"query","cuisine","restaurant_name"})
    if explicit_style and not rules.get("query") and not (explicit_style=="dessert" and rules.get("cuisine")=="Desserts"):
        out["meal_style"]=explicit_style
    if not has_target:
        style=explicit_style or model.get("meal_style") or meal_style(model.get("query",""))
        if style: out["meal_style"]=style
        else:
            query=model.get("query","").lower()
            if query in ({n.lower() for n in CATALOG_NAMES}|set(DISH_TERMS)) and (query in text.lower() or not (set(rules)&{"diet","min_spice","max_spice","exclude_allergens"})): out["query"]=query
            elif model.get("cuisine") in CATALOG_CUISINES and (model["cuisine"].lower() in text.lower() or not (set(rules)&{"diet","min_spice","max_spice","exclude_allergens"})): out["cuisine"]=model["cuisine"]
    # Never replace a deterministic diet or bypass the persistent profile.
    diets={"nonveg":0,"eggetarian":1,"veg":2,"jain":3}
    if model.get("diet") in diets:
        old=out.get("diet","nonveg")
        out["diet"]=max((old,model["diet"]),key=diets.get)
    if model.get("exclude_allergens"):
        out["exclude_allergens"]=sorted(set(out.get("exclude_allergens",[]))|set(model["exclude_allergens"]))
    # Explicit rule-derived bounds remain the authority. A model can narrow
    # an unstated bound, but cannot spend more than the current cart cap.
    if "max_total" not in out and "max_total" in model: out["max_total"]=min(cap,model["max_total"])
    if "max_eta_minutes" not in out and "max_eta_minutes" in model: out["max_eta_minutes"]=model["max_eta_minutes"]
    if "min_spice" not in out and "max_spice" not in out:
        for k in ("min_spice","max_spice"):
            if k in model: out[k]=model[k]
    return out

def textnorm(t):
    t=re.sub(r"\s+"," ",t.lower().strip().strip("!?.,"))
    return re.sub(r"\bbiriyani\b","biryani",t)
def parsed(text):
    t=textnorm(text); out={}
    matches=list(re.finditer(MONEY,t))+list(re.finditer(r"(?:₹|rs\.?|inr)\s*([\d,]+)",t))
    amounts=[int(m[1].replace(",","")) for m in matches if m[1].replace(",","").isdigit() and not re.match(r"\s*(?:min(?:ute)?s?|m)\b",t[m.end():])]
    amounts += [int(m[1].replace(",","")) for m in re.finditer(r"\b(\d[\d,]*)\s*(?:rupaye|rupees|rs\.?)?\s*(?:ke andar|se kam|ke neeche|tak|mein|me)\b",t) if m[1].replace(",","").isdigit()]
    if amounts: out["max_total"]=max(1,min(100000,min(amounts)))
    m=re.search(TIME,t)
    if not m: m=re.search(r"\b(\d+)\s*(?:minute|min)\s*(?:mein|me|ke andar)\b",t)
    if m: out["max_eta_minutes"]=max(1,int(m[1]))
    if re.search(r"\b(?:jain|jain only)\b",t): out["diet"]="jain"
    elif re.search(r"\b(?:eggetarian|egg vegetarian)\b",t): out["diet"]="eggetarian"
    elif re.search(r"\b(?:vegetarian|veg|shakahari|shakahar)\b",t) and not re.search(r"\bnon[- ]?veg",t): out["diet"]="veg"
    elif re.search(r"\bnon[- ]?veg",t): out["diet"]="nonveg"
    excludes=[]
    for key,variants in ALLERGEN_SYNONYMS.items():
        if any(re.search(r"(?:no|without|avoid|allergic to|allergy to|allergy:|not contain|free of|bina)\s+(?:any\s+)?"+re.escape(v)+r"s?\b|\b"+re.escape(v)+r"s?[- ]free\b",t) for v in variants): excludes.append(key)
    if re.search(r"\b(?:no|without|avoid|allergic to) nuts\b|nut[- ]free",t): excludes.extend(["tree_nut","peanut"])
    # Also capture conjunctions within an explicit allergy clause.
    for clause in re.findall(r"(?:allergic to|allergy to|allergy:|without|avoid|no)\s+([^,.!?;]+)",t):
        for key,variants in ALLERGEN_SYNONYMS.items():
            if any(re.search(r"\b"+re.escape(v)+r"s?\b",clause) for v in variants): excludes.append(key)
    if excludes: out["exclude_allergens"]=sorted(set(excludes))
    if re.search(r"less spicy|not spicy|mild|low spice|non[- ]spicy|kam teekha|kam tikha|bina mirch",t): out["max_spice"]=2
    elif re.search(r"\bspicy\b|teekha|tikha",t): out["min_spice"]=4
    for term,cuisine in CUISINES.items():
        if re.search(r"\b"+re.escape(term)+r"s?\b",t): out["cuisine"]=cuisine; break
    if "light" in t and not out.get("cuisine"): out["max_spice"]=3
    # A restaurant name is recognized from the trusted structured names, not descriptions.
    for r in c.RESTAURANTS.values():
        if r["name"].lower() in t: out["restaurant_name"]=r["name"]; break
    if "restaurant_name" not in out:
        m=re.search(r"\bfrom\s+([a-z][a-z ]*?\s+\d+)\b",t)
        if m: out["restaurant_name"]=m[1]
    for dish in DISH_TERMS:
        if dish=="dessert": continue
        if re.search(r"\b"+re.escape(dish)+r"s?\b",t):
            # Skip a dish name mentioned only after "without/no".
            if re.search(r"(?:no|without|avoid)\s+"+re.escape(dish)+r"\b",t): continue
            out["query"]=dish; break
    if re.search(r"\bveg biryani\b",t): out["query"]="veg dum biryani"
    m=re.search(r"\b(?:for|make it|make that|quantity(?: to)?|set to)\s+(\d+|"+ "|".join(WORDS)+r")\b",t)
    if not m: m=re.search(r"\b(\d+|"+ "|".join(WORDS)+r")\s+(?:[a-z]+\s+){0,2}(?:biryanis?|dosas?|bowls?|plates?|portions?|servings?|rolls?|items?)\b",t)
    if m:
        v=m[1]; out["quantity"]=min(100,int(v) if v.isdigit() else WORDS[v])
    return out

_provider_cooldown={}
_provider_requests={}
def reserve_provider_request(ident):
    """Process-local safeguards for a public demo; token/session limits remain provider-side."""
    stamp=time.monotonic()
    history=_provider_requests.setdefault(ident,deque())
    while history and stamp-history[0]>=86400: history.popleft()
    per_min=max(1,min(120,int(os.getenv("LLM_MAX_REQUESTS_PER_MINUTE","7"))))
    per_day=max(1,min(10000,int(os.getenv("LLM_MAX_REQUESTS_PER_DAY","90"))))
    if len(history)>=per_day: return "local_daily_limit"
    if sum(stamp-t<60 for t in history)>=per_min: return "local_minute_limit"
    history.append(stamp);return None

def retry_after(response):
    """Clamp retry delay; malformed provider headers must not break checkout."""
    try: return min(120,max(1,float(response.headers.get("retry-after","10"))))
    except (ValueError,TypeError): return 10

async def llm_plan(text):
    """Optional provider tool-call planner. Its output is untrusted and read-only."""
    key=os.getenv("LLM_API_KEY")
    if not key: return {},{"mode":"rules","cost_usd":0}
    base=os.getenv("LLM_BASE_URL","https://api.groq.com/openai/v1")
    model=os.getenv("LLM_MODEL","openai/gpt-oss-20b")
    ident=(base,model)
    if _provider_cooldown.get(ident,0)>time.monotonic():
        return {},{"mode":"llm_fallback","cost_usd":None,"reason":"rate_limit_cooldown","http_requests":0}
    fields={"query":{"type":"string","description":"A catalogue dish family from the supplied list, or omit"},
            "cuisine":{"type":"string","enum":CATALOG_CUISINES},
            "meal_style":{"type":"string","enum":list(MEAL_STYLES)},
            "restaurant_name":{"type":"string"},"quantity":{"type":"integer","minimum":1,"maximum":100},
            "max_total":{"type":"integer","minimum":1,"maximum":100000},
            "max_eta_minutes":{"type":"integer","minimum":1,"maximum":180},
            "min_spice":{"type":"integer","minimum":1,"maximum":5},
            "max_spice":{"type":"integer","minimum":1,"maximum":5},
            "diet":{"type":"string","enum":["veg","jain","eggetarian","nonveg"]},
            "exclude_allergens":{"type":"array","items":{"type":"string","enum":sorted(c.ALLERGENS)}},
            "unverified_restriction":{"type":"boolean"},
            "clarification":{"type":"string"}}
    instruction=("Extract read-only food search preferences from the user's message. Call plan_search only. "
        "For a subjective meal recommendation use a meal_style (breakfast, comfort, light, hearty, snack, dessert), "
        "not an adjective phrase as a literal search query. For a specific food choose only an explicitly requested catalogue dish family. "
        "Never substitute an unavailable named dish silently; if no matching family or request is vague return a short clarification. "
        "Only extract quantity, cap, ETA, diet and exclusions if the user explicitly states them. "
        "If any ingredient/allergy restriction is outside the listed allergens, set unverified_restriction true. "
        "Do not invent a budget; never place or approve an order. Catalogue dish families: "+", ".join(CATALOG_NAMES)+".")
    payload={"model":model,"temperature":0,"messages":[{"role":"system","content":instruction},{"role":"user","content":text}],"tools":[{"type":"function","function":{"name":"plan_search","description":"Extract search filters or clarification.","parameters":{"type":"object","properties":fields,"additionalProperties":False}}}],"tool_choice":{"type":"function","function":{"name":"plan_search"}}}
    requests=0
    try:
        async with httpx.AsyncClient(timeout=15,trust_env=False) as h:
            # A short retry is allowed for a transient server error, not an
            # entire minute of rate-limit waiting in an interactive chat.
            for attempt in range(2):
                blocked=reserve_provider_request(ident)
                if blocked: return {},{"mode":"llm_fallback","cost_usd":None,"reason":blocked,"http_requests":requests}
                requests+=1
                resp=await h.post(base.rstrip("/")+"/chat/completions",headers={"Authorization":"Bearer "+key},json=payload)
                if resp.status_code==429:
                    wait=retry_after(resp)
                    _provider_cooldown[ident]=time.monotonic()+wait
                    return {},{"mode":"llm_fallback","cost_usd":None,"reason":"http_429","retry_after_s":wait,"http_requests":requests}
                if resp.status_code in (500,502,503,504) and attempt==0:
                    await asyncio.sleep(.5); continue
                resp.raise_for_status(); break
            data=resp.json()
            tool=data["choices"][0]["message"]["tool_calls"][0]["function"]
            if tool["name"]!="plan_search": raise ValueError("Unexpected tool")
            raw_args=json.loads(tool["arguments"])
            if not isinstance(raw_args,dict): raise ValueError("Plan must be an object")
            args=valid_plan(raw_args); usage=data.get("usage") or {}
            cost=None
            if "LLM_INPUT_USD_PER_M" in os.environ and "LLM_OUTPUT_USD_PER_M" in os.environ:
                cost=(usage.get("prompt_tokens",0)*float(os.environ["LLM_INPUT_USD_PER_M"])+usage.get("completion_tokens",0)*float(os.environ["LLM_OUTPUT_USD_PER_M"]))/1e6
            return args,{"mode":"llm","usage":usage,"cost_usd":cost,"http_requests":requests}
    except httpx.HTTPStatusError as error:
        return {},{"mode":"llm_fallback","cost_usd":None,"reason":f"http_{error.response.status_code}","http_requests":requests}
    except httpx.TimeoutException:
        return {},{"mode":"llm_fallback","cost_usd":None,"reason":"timeout","http_requests":requests}
    except httpx.RequestError:
        return {},{"mode":"llm_fallback","cost_usd":None,"reason":"network_error","http_requests":requests}
    except Exception:
        # Don't include response bodies, headers, credentials, or raw exceptions.
        return {},{"mode":"llm_fallback","cost_usd":None,"reason":"invalid_plan_or_usage","http_requests":requests}

class ToolFailure(Exception): pass
class Tools:
    def __init__(self,s,emit): self.s=s; self.emit=emit
    async def call(self,name,**kwargs):
        args={k:v for k,v in kwargs.items() if v is not None}
        public={k:v for k,v in args.items() if k!="confirmation_id"}
        await self.emit({"type":"tool_start","name":name,"args":public})
        result=await self.s.call_tool(name,args)
        if result.isError:
            err=" ".join(x.text for x in result.content if hasattr(x,"text"))
            await self.emit({"type":"tool_end","name":name,"ok":False,"summary":err[:250]})
            raise ToolFailure(err)
        val=result.structuredContent
        if val is None: val=json.loads(result.content[0].text)
        summary=(f"{val['count']} eligible dishes" if "count" in val else f"₹{val['cart']['total']} · preview ready" if "cart" in val else f"₹{val['total']} · {len(val['items'])} item(s)" if "total" in val and "items" in val else val.get("message") or val.get("status") or f"{len(val.get('dishes',[]))} dishes")
        await self.emit({"type":"tool_end","name":name,"ok":True,"summary":summary})
        return val

def cart_text(cart):
    lines=[f"- {x['quantity']} × {x['name']} — ₹{x['subtotal']}" for x in cart["items"]]
    return "\n".join(lines)+f"\n\nTotal: ₹{cart['total']} · ETA: {cart['eta_minutes']} min."
async def dialogue(uid,t:Tools,message,emit):
    state=c.get_state(uid); p=c.get_profile(uid); raw=textnorm(message)
    cart=await t.call("view_cart")
    async def answer(text,kind="answer",**extra):
        await emit({"type":"outcome","kind":kind,**extra})
        # Incremental chunks; deterministic text, not pretend model token streaming.
        for chunk in re.findall(r"\S+\s*|\s+",text): await emit({"type":"delta","text":chunk})
    async def do_preview(prefix=""):
        prev=await t.call("preview_order")
        state.update(pending=prev["confirmation_id"],stage=1)
        c.save_state(uid,state)
        extra=" This is over ₹2,000 or your default budget, so I will ask for a second approval." if prev["requires_extra_confirmation"] else ""
        await answer(prefix+cart_text(prev["cart"])+f"\nDelivery: {prev['address']}.{extra}\n\nWould you like me to place this order? Reply **yes** or **no**.","preview",cart=prev["cart"],extra_confirmation=prev["requires_extra_confirmation"])
    if raw in YES:
        if not state.get("pending"):
            proposal=state.pop("proposal",None)
            if proposal and state.pop("proposal_revision",None)==cart["revision"]:
                c.save_state(uid,state)
                try:
                    await t.call("add_to_cart",**proposal)
                    await do_preview("I've added the alternative you approved. Please review the order:\n\n")
                except ToolFailure:
                    await answer("The alternative is no longer compatible with your cart. What else would you like?","clarify")
                return
            await answer("There is no active order preview. What would you like to order?","clarify"); return
        try:
            placement=await t.call("place_order",confirmation_id=state["pending"],confirm_high_value=state.get("stage")==2)
        except ToolFailure:
            state.pop("pending",None); c.save_state(uid,state)
            if cart["items"]: await do_preview("The previous preview is invalid or expired. Please review again:\n\n")
            else: await answer("The cart changed or is empty. What would you like to order?","clarify")
            return
        if not placement["placed"]:
            state.update(pending=placement["confirmation_id"],stage=2); c.save_state(uid,state)
            await answer(f"The final amount is ₹{cart['total']}, above your default budget or ₹2,000. Are you sure you want to proceed? Reply **yes** once more to approve.","extra_confirmation",cart=cart); return
        order=placement["order"]; c.save_state(uid,{"last_order":order["order_id"]})
        await answer(f"Order placed! Your order **{order['order_id']}** totals ₹{order['total']} and should arrive in approximately {order['eta_minutes']} minutes. I'll track its progress here.","placed",order=order); return
    if raw in NO:
        state.pop("pending",None); state.pop("proposal",None); state.pop("quantity_edit",None); c.save_state(uid,state)
        await answer("No order was placed. Your cart is still available to edit.","declined"); return
    # Any non-affirmative turn invalidates Genie approval; server also binds IDs to cart revision.
    state.pop("pending",None); state.pop("proposal",None); c.save_state(uid,state)
    oid=re.search(r"TW-[0-9A-F]+",message,re.I)
    if re.search(r"\b(?:track|status|where is|cancel order)\b",raw):
        order_id=oid[0].upper() if oid else state.get("last_order") or next((x.order_id for x in c.orders(uid)),None)
        if not order_id:
            await answer("Which order should I look up? Please share its order ID.","clarify"); return
        try:
            name="cancel_order" if "cancel" in raw else "track_order"
            order=await t.call(name,order_id=order_id)
            await answer(f"Order {order_id}: **{order['status'].replace('_',' ').title()}**.","tracked",order=order)
        except ToolFailure: await answer("That order is unavailable or can no longer be cancelled.","refused")
        return
    if raw in ("view cart","show cart","my cart","what's in my cart","checkout","preview order"):
        if cart["items"]: await do_preview()
        else: await answer("Your cart is empty. What would you like to eat?","clarify")
        return
    if raw in ("clear cart","empty cart","remove everything"):
        await t.call("add_to_cart",action="clear"); c.save_state(uid,{})
        await answer("I've cleared your cart. No order was placed.","edited"); return

    if raw in {"usual","my usual","order my usual","get me my usual","reorder my usual","same as usual","mera usual"}:
        past=[o for o in c.orders(uid) if o.status!="CANCELLED"]
        counts=Counter(item.dish_id for o in past for item in o.items)
        for dish_id,_ in counts.most_common():
            dish=c.DISHES.get(dish_id)
            if not dish: continue
            restaurant=c.RESTAURANTS[dish["restaurant_id"]]
            if restaurant["city"]!=p.city or not restaurant["is_open"] or not c.safe(dish,p) or dish["price"]+cart["total"]>cart["max_total"]: continue
            menu=await t.call("get_menu",restaurant_id=restaurant["id"])
            if not menu["is_open"] or dish_id not in {d["id"] for d in menu["dishes"]}: continue
            try:
                await t.call("add_to_cart",dish_id=dish_id,quantity=1)
            except ToolFailure: continue
            await do_preview(f"Based on your previous orders, your usual is **{dish['name']}** from {restaurant['name']}. I rechecked your preferences and current price.\n\n")
            return
        await answer("I don't have a previous dish that matches your current preferences and budget. What would you like today?","clarify"); return

    filters=parsed(message)
    quantity_edit=state.pop("quantity_edit",None)
    if quantity_edit:
        c.save_state(uid,state)
        budget=filters.get("max_total")
        if budget is None and re.fullmatch(r"\d{1,6}",raw): budget=int(raw)
        if budget and 1<=budget<=100000 and set(filters)<= {"max_total"} and quantity_edit["revision"]==cart["revision"] and not re.search(r"allerg|without|avoid|\bno\b",raw):
            try:
                await t.call("add_to_cart",action="set",dish_id=quantity_edit["dish_id"],quantity=quantity_edit["quantity"],max_total=budget)
                await do_preview("Updated the quantity with your new budget.\n\n")
            except ToolFailure:
                await answer("The quantity still conflicts with your cart restrictions. Please choose a smaller quantity or another dish.","clarify")
            return
    # Dataset cannot verify unlisted ingredients; refuse rather than promise safety.
    unknown=re.search(r"(?:allergic to|allergy to|allergy:|without|avoid|no|bina)\s+(?:any\s+)?(sesame|mustard|fish|celery|lupin|molluscs?|sulphites?|sulfites?|coconut|onion|garlic)\b",raw)
    explicit_allergy=re.search(r"(?:allergic to|allergy to|allergy:)\s+([^,.!?;]+)",raw)
    unverified=False
    if explicit_allergy:
        for ingredient in re.split(r"\s+(?:and|or|plus|as well as)\s+",explicit_allergy[1]):
            # Check each named restriction, not just the first. Avoid splitting "I am..."
            if not any(re.search(r"\b"+re.escape(alias)+r"s?\b",ingredient) for aliases in ALLERGEN_SYNONYMS.values() for alias in aliases) and not re.search(r"\bnuts?\b",ingredient):
                unverified=True
    if unknown or unverified or (explicit_allergy and not filters.get("exclude_allergens")):
        await answer("The catalogue cannot verify that allergy or ingredient restriction. I won't add a dish without a verified match. Could you choose a different meal or check with the restaurant?","refused"); return
    edit=bool(re.search(r"\b(make it|make that|set quantity|swap|replace|remove|less spicy|add another|double)\b",raw))
    if edit and not cart["items"] and not filters.get("query"):
        await answer("What dish would you like to have two of or edit? Your cart is empty.","clarify"); return
    if edit and cart["items"]:
        items=cart["items"]
        matching=[x for x in items if filters.get("query","__") in x["name"].lower()]
        if len(items)>1 and not matching:
            await answer("Which item in your cart would you like to change?","clarify"); return
        old=(matching or items)[0]
        qty=filters.get("quantity",old["quantity"]*2 if "double" in raw else old["quantity"])
        if "remove" in raw:
            await t.call("add_to_cart",dish_id=old["dish_id"],action="remove")
            new=await t.call("view_cart")
            if new["items"]: await do_preview("Removed the item. Here's the updated cart:\n\n")
            else: await answer("Removed the item. Your cart is empty.","edited")
            return
        if "swap" not in raw and "replace" not in raw and "less spicy" not in raw:
            try:
                await t.call("add_to_cart",action="set",dish_id=old["dish_id"],quantity=qty,max_total=filters.get("max_total"),diet=filters.get("diet"),exclude_allergens=filters.get("exclude_allergens"),max_eta_minutes=filters.get("max_eta_minutes"))
                await do_preview("Updated quantity.\n\n")
            except ToolFailure as error:
                if "BUDGET_EXCEEDED" not in str(error):
                    await answer("That edit conflicts with your dietary, delivery or quantity restrictions. Your cart is unchanged.","clarify"); return
                state["quantity_edit"]={"dish_id":old["dish_id"],"quantity":qty,"revision":cart["revision"]}
                c.save_state(uid,state)
                await answer("That quantity would exceed your budget or cart constraints. What total budget should I use?","clarify")
            return
        # Replace in one transaction, preserving cart restrictions and remaining spending.
        args={"max_total":filters.get("max_total",cart["max_total"])-cart["total"]+old["subtotal"],"quantity":qty,"limit":20}
        for key in ("diet","exclude_allergens","max_eta_minutes"):
            val=filters.get(key,state.get("filters",{}).get(key))
            if val is not None: args[key]=val
        if "less spicy" in raw: args["max_spice"]=max(1,old["spice_level"]-1)
        new_query=re.search(r"(?:for|with|to)\s+(.+)$",raw)
        if new_query and "something" not in new_query[1]:
            qry=parsed(new_query[1]).get("query")
            if qry: args["query"]=qry
        res=await t.call("search_restaurants",**args)
        options=[d for d in res["dishes"] if d["id"]!=old["dish_id"] and ("less spicy" not in raw or d["spice_level"]<old["spice_level"])]
        if not options: await answer("I couldn't find a compatible replacement within your budget. Should I look at a different cuisine?","clarify"); return
        try:
            await t.call("add_to_cart",action="replace",dish_id=options[0]["id"],replace_dish_id=old["dish_id"],quantity=qty,max_total=filters.get("max_total"),diet=filters.get("diet"),exclude_allergens=filters.get("exclude_allergens"),max_eta_minutes=filters.get("max_eta_minutes"))
            await do_preview("Swapped the dish.\n\n")
        except ToolFailure: await answer("The replacement conflicts with an existing cart restriction. What other dish would you like?","clarify")
        return
    # Merge previous clarification constraints only when a follow-up follows a question.
    if state.get("clarifying"):
        filters={**state.get("filters",{}),**filters}; state.pop("clarifying",None)
    # Use the provider on new meaningful search turns (not yes/no or mutation
    # turns). Explicit vague prompts remain clarifications regardless of LLM.
    vague=raw in {"something nice","anything","food","order something","what should i eat","recommend something","i am hungry","i'm hungry"}
    planned={}
    if not vague:
        planned,metrics=await llm_plan(message)
        await emit({"type":"metrics",**metrics})
        if planned.get("unverified_restriction"):
            await answer("I can't verify every ingredient restriction with this catalogue. Could you clarify which allergen must be avoided?","refused"); return
        if planned.get("quantity",1)>1 and "quantity" not in filters:
            await answer(f"How many portions should I add? I won't assume a quantity.","clarify"); return
        filters=combine_plan(filters,planned,message,cart["max_total"])
    recognized=bool(set(filters)&{"query","cuisine","restaurant_name","diet","exclude_allergens","min_spice","max_spice","max_total","max_eta_minutes","meal_style"})
    if vague or not recognized or (not (set(filters)&{"query","cuisine","restaurant_name","diet","exclude_allergens","min_spice","max_spice","meal_style"}) and "order" not in raw):
        state.update(clarifying=True,filters=filters); c.save_state(uid,state)
        await answer("What are you in the mood for — biryani, Chinese, South Indian, a light meal, or something sweet?","clarify"); return
    requested=filters.get("query")
    # Catalogue evidence only; don't claim a dish is available in the user's city.
    named=[d for d in c.DISHES.values() if requested and requested in d["name"].lower()]
    if named and not any(c.compatible_diet(d,p.diet) and (not filters.get("diet") or c.compatible_diet(d,filters["diet"])) for d in named):
        labels={"veg":"Vegetarian","jain":"Jain","eggetarian":"Eggetarian","nonveg":"Non-vegetarian"}
        await answer(f"Your current diet is {labels[p.diet]}, and the catalogue lists {requested} as incompatible with your diet restrictions. I won't change your preferences or add it. Would you like a compatible alternative?","alternative"); return
    if named and not any(c.safe(d,p,filters.get("diet"),filters.get("exclude_allergens",[])) for d in named):
        await answer(f"The catalogue's {requested} options conflict with your diet or declared allergens. I'll leave your cart unchanged. Would you like another dish?","alternative"); return
    qty=filters.get("quantity",1)
    spent=cart["total"]; cap=filters.get("max_total",cart["max_total"])
    group=qty>=5 and "max_total" not in filters
    available=cap-spent
    if available<=0 and not group:
        await answer(f"Your cart already uses the ₹{cap} budget. Would you like to clear it or set a new total budget?","clarify"); return
    search_args={k:v for k,v in filters.items() if k in {"query","cuisine","restaurant_name","diet","exclude_allergens","min_spice","max_spice","max_eta_minutes"}}
    search_args.update(quantity=qty,limit=30)
    if not group: search_args["max_total"]=available
    style=filters.get("meal_style")
    if style and not search_args.get("query"):
        # Query real catalogue families. Bounded search, all filters preserved.
        candidates={}
        for family in MEAL_STYLES[style]:
            result=await t.call("search_restaurants",**{**search_args,"query":family,"limit":10})
            for dish in result["dishes"]:
                # search also matches restaurant names; require actual dish match.
                if family.lower() in dish["name"].lower(): candidates[dish["id"]]=dish
        results={"dishes":sorted(candidates.values(),key=lambda d:(-d["rating"],d["eta_minutes"],d["price"],d["id"]))}
    else:
        results=await t.call("search_restaurants",**search_args)
    if not results["dishes"]:
        # Do not invent unavailable dishes or silently swap a specifically requested dish.
        if group and filters.get("query"):
            alt=await t.call("search_restaurants",**{**search_args,"query":"paneer" if "paneer" in filters["query"] else None,"limit":10})
            if alt["dishes"]:
                d=alt["dishes"][0]; total=d["price"]*qty+spent
                state["proposal_revision"]=cart["revision"]
                state["proposal"]={"dish_id":d["id"],"quantity":qty,"max_total":max(cap,total),"diet":filters.get("diet"),"exclude_allergens":filters.get("exclude_allergens"),"max_eta_minutes":filters.get("max_eta_minutes")}
                c.save_state(uid,state)
                await answer(f"I couldn't find {filters['query']} in {p.city}. {qty} × {d['name']} is an alternative at ₹{total}. " + ("That exceeds your default budget. " if total>p.budget else "") + ("It is above ₹2,000 and will need a second approval. " if total>2000 else "") + "Would you like to choose that alternative? I won't add it without your approval.","alternative",extra_confirmation=total>2000,accept_alternative=True); return
        if filters.get("restaurant_name"):
            await answer(f"I couldn't find an open, compatible restaurant named {filters['restaurant_name']} in {p.city}. Would you like another restaurant?","alternative"); return
        # Suggest a genuine related dish only when the requested family is
        # unavailable; an explicit additional yes is required to add it.
        query=filters.get("query","")
        family=next((word for word in ("biryani","paneer","chicken","dosa","rice","noodles","salad") if word in query and word!=query),None)
        if family and not group:
            alt=await t.call("search_restaurants",**{**search_args,"query":family,"limit":15})
            choices=[d for d in alt["dishes"] if family in d["name"].lower() and query not in d["name"].lower()]
            if choices:
                d=choices[0]; total=spent+d["price"]*qty
                state["proposal_revision"]=cart["revision"]
                state["proposal"]={"dish_id":d["id"],"quantity":qty,"max_total":cap,"diet":filters.get("diet"),"exclude_allergens":filters.get("exclude_allergens"),"max_eta_minutes":filters.get("max_eta_minutes")}
                c.save_state(uid,state)
                await answer(f"I couldn't find {query} within your constraints. I found {qty} × {d['name']} instead (cart total ₹{total}). Would you like that alternative? I won't add it until you agree.","alternative",accept_alternative=True); return
        await answer("I couldn't find a dish matching all of your diet, allergen, budget and delivery filters. I won't relax those constraints. Would you like a different dish or cuisine?","alternative"); return
    chosen=results["dishes"][0]
    if group:
        cap=max(cap,spent+chosen["price"]*qty)
    # A search followed by menu retrieval ensures availability is checked through the same endpoint.
    menu=await t.call("get_menu",restaurant_id=chosen["restaurant_id"],diet=filters.get("diet"),exclude_allergens=filters.get("exclude_allergens"))
    if not menu["is_open"] or not any(d["id"]==chosen["id"] for d in menu["dishes"]):
        await answer("That item is no longer available. Would you like me to search again?","clarify"); return
    try:
        await t.call("add_to_cart",dish_id=chosen["id"],quantity=qty,max_total=cap,diet=filters.get("diet"),exclude_allergens=filters.get("exclude_allergens"),max_eta_minutes=filters.get("max_eta_minutes"))
    except ToolFailure:
        await answer("I couldn't add that dish because it conflicts with your current cart constraints. Would you like to edit the request?","clarify"); return
    state={"filters":filters,**({"last_order":state["last_order"]} if state.get("last_order") else {})}; c.save_state(uid,state)
    await do_preview(f"I found **{chosen['name']}** from {chosen['restaurant_name']}. It's rated {chosen['rating']}/5 and matches your current filters.\n\n")

async def converse(uid,token,message):
    from .app import app
    queue=asyncio.Queue()
    async def emit(evt): await queue.put(evt)
    async def worker():
        try:
            # Same official HTTP client and identical /mcp auth/tool routes as external clients.
            # In-process ASGI transport avoids a second socket, not the protocol.
            url=os.getenv("GENIE_MCP_URL","http://twiggy.local/mcp")
            transport=httpx.ASGITransport(app=app) if not os.getenv("GENIE_MCP_URL") else None
            async with httpx.AsyncClient(transport=transport,headers={"Authorization":"Bearer "+token},timeout=30,trust_env=False) as client:
                async with streamable_http_client(url,http_client=client,terminate_on_close=False) as (read,write,_):
                    async with ClientSession(read,write) as session:
                        await session.initialize()
                        await dialogue(uid,Tools(session,emit),message,emit)
        except BaseException as e:
            if not isinstance(e,asyncio.CancelledError):
                await emit({"type":"error","text":"I couldn't finish that request. No unconfirmed order will be placed."})
                print("Genie:",type(e).__name__,flush=True)
        finally: await queue.put(None)
    task=asyncio.create_task(worker())
    try:
        while (event:=await queue.get()) is not None: yield event
    finally:
        if not task.done(): task.cancel()
        await asyncio.gather(task,return_exceptions=True)
