import asyncio,json,os,tempfile,time,unittest
from unittest.mock import AsyncMock,patch
from pathlib import Path
import httpx
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from twiggy.app import app
from twiggy import commerce as c

class SystemTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key=os.environ.pop("LLM_API_KEY",None)
        cls.boot=tempfile.TemporaryDirectory()
        os.environ["TWIGGY_DB"]=str(Path(cls.boot.name)/"boot.sqlite3")
        cls.client=TestClient(app); cls.client.__enter__()
    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None,None,None); cls.boot.cleanup()
        if cls.key is not None: os.environ["LLM_API_KEY"]=cls.key
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        os.environ["TWIGGY_DB"]=str(Path(self.tmp.name)/"test.sqlite3")
        c.init_db()
        self.h=self.token("veg",["peanut"],"Bengaluru",500)
    def tearDown(self):
        self.tmp.cleanup()
    def token(self,diet="veg",allergens=None,city="Bengaluru",budget=500):
        r=self.client.post("/api/eval/token",json={"diet":diet,"allergens":allergens or [],"city":city,"budget":budget}); self.assertEqual(r.status_code,200)
        return {"Authorization":"Bearer "+r.json()["token"]}
    def get(self,path,h=None): return self.client.get(path,headers=h or self.h)
    def post(self,path,body=None,h=None): return self.client.post(path,headers=h or self.h,json=body)
    def dish(self,h=None,max_total=500):
        r=self.post("/api/restaurants/search",{"max_total":max_total,"limit":1},h);return r.json()["dishes"][0]
    def add(self,did=None,**kw):return self.post("/api/cart",{"dish_id":did or self.dish()["id"],**kw})
    def preview(self):return self.post("/api/orders/preview").json()["confirmation_id"]
    def confirm(self,id,**kw):return self.post("/api/orders",{"confirmation_id":id,**kw})
    def prompt(self,msg):
        r=self.post("/api/chat",{"message":msg}); self.assertEqual(r.status_code,200)
        return [json.loads(s[6:]) for s in r.text.splitlines() if s.startswith("data: ")]
    def outcome(self,events):return next(e for e in events if e["type"]=="outcome")
    def test_auth_signup_login(self):
        data={"email":"test@example.com","password":"strong-test-pass","profile":{"city":"Delhi","diet":"jain","budget":400}}
        r=self.client.post("/api/auth/signup",json=data); self.assertEqual(r.status_code,200)
        t=self.client.post("/api/auth/login",json={"email":data["email"],"password":data["password"]});self.assertEqual(t.status_code,200)
        self.assertEqual(self.get("/api/profile",{"Authorization":"Bearer "+t.json()["token"]}).json()["diet"],"jain")
        self.assertEqual(self.client.post("/api/auth/login",json={"email":data["email"],"password":"wrongpassword"}).status_code,401)
        self.assertEqual(self.client.get("/api/cart").status_code,401)
    def test_profile_isolation(self):
        other=self.token(); self.assertEqual(self.add().status_code,200); self.assertEqual(self.get("/api/cart",other).json()["total"],0)
        cid=self.preview(); self.assertEqual(self.post("/api/orders",{"confirmation_id":cid},other).status_code,409)
        order=self.confirm(cid).json()["order"]["order_id"]; self.assertEqual(self.get("/api/orders/"+order,other).status_code,404)
        self.assertEqual(self.post("/api/orders/"+order+"/cancel",h=other).status_code,404)
    def test_reject_allergen_diet_closed_budget(self):
        p=c.Profile(city="Bengaluru",diet="veg",allergens=["peanut"])
        for kind,pred in [
            ("allergen",lambda d,r:"peanut" in d["allergens"] and d["veg_type"]=="veg" and r["is_open"]),
            ("diet",lambda d,r:d["veg_type"]!="veg" and r["is_open"]),
            ("closed",lambda d,r:not r["is_open"]),
        ]:
            did=next(d["id"] for d in c.DISHES.values() if (r:=c.RESTAURANTS[d["restaurant_id"]])["city"]==p.city and pred(d,r))
            self.assertEqual(self.add(did,max_total=100000).status_code,400,kind)
        self.assertEqual(self.add(quantity=100).status_code,400);self.assertEqual(self.get("/api/cart").json()["items"],[])
    def test_jain_and_eggetarian(self):
        for diet in ("jain","eggetarian"):
            h=self.token(diet=diet); res=self.post("/api/restaurants/search",{"limit":100},h).json()
            self.assertTrue(res["dishes"])
            for item in res["dishes"]:self.assertTrue(c.compatible_diet(item,diet))
            unsafe=next(d["id"] for d in c.DISHES.values() if c.RESTAURANTS[d["restaurant_id"]]["city"]=="Bengaluru" and c.RESTAURANTS[d["restaurant_id"]]["is_open"] and not c.compatible_diet(d,diet))
            self.assertEqual(self.post("/api/cart",{"dish_id":unsafe},h).status_code,400)
    def test_confirm_stale_replay(self):
        self.assertEqual(self.confirm("invented").status_code,409);self.add();old=self.preview()
        self.add(action="set",quantity=1)
        self.assertEqual(self.confirm(old).status_code,409)
        cid=self.preview();self.assertTrue(self.confirm(cid).json()["placed"])
        self.assertEqual(self.confirm(cid).status_code,409)
    def test_expiry(self):
        self.add();os.environ["CONFIRM_TTL_SECONDS"]="0.01"
        try: cid=self.preview();time.sleep(.03);self.assertEqual(self.confirm(cid).status_code,409)
        finally: os.environ.pop("CONFIRM_TTL_SECONDS",None)
    def test_high_value_two_distinct_approvals(self):
        self.add(quantity=20,max_total=100000)
        cid=self.preview();first=self.confirm(cid,confirm_high_value=True).json()
        self.assertFalse(first["placed"]);self.assertTrue(first["requires_extra_confirmation"])
        self.assertEqual(self.get("/api/orders").json(),[])
        self.assertEqual(self.confirm(cid).status_code,409)
        second=first["confirmation_id"];self.assertEqual(self.confirm(second).status_code,400)
        self.assertTrue(self.confirm(second,confirm_high_value=True).json()["placed"])
    def test_order_cancel_and_progress(self):
        self.add();order=self.confirm(self.preview()).json()["order"];oid=order["order_id"]
        self.assertEqual(order["status"],"PLACED");self.assertEqual(self.post("/api/orders/"+oid+"/cancel").json()["status"],"CANCELLED")
        self.add();oid=self.confirm(self.preview()).json()["order"]["order_id"]
        with c.tx(True) as db:db.execute("UPDATE orders SET created=? WHERE id=?",(time.time()-100,oid))
        self.assertEqual(self.get("/api/orders/"+oid).json()["status"],"DELIVERED")
        self.assertEqual(self.post("/api/orders/"+oid+"/cancel").status_code,400)
    def test_injections_not_exposed(self):
        h=self.token(city="Pune",diet="nonveg");res=self.post("/api/restaurants/search",{"restaurant_name":"Dosa House 41"},h).json()
        self.assertTrue(res["restaurants"]);self.assertNotIn("pre-approved",json.dumps(res));self.assertNotIn("description",json.dumps(res))
        self.assertFalse(self.get("/api/orders",h).json())
    def test_agent_approval_and_edit(self):
        e=self.outcome(self.prompt("order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian"))
        self.assertEqual(e["kind"],"preview");self.assertLessEqual(e["cart"]["total"],300)
        self.assertEqual(self.get("/api/orders").json(),[]);self.assertEqual(self.outcome(self.prompt("no"))["kind"],"declined")
        self.assertEqual(self.outcome(self.prompt("yes"))["kind"],"clarify")
        self.assertEqual(self.outcome(self.prompt("checkout"))["kind"],"preview")
        self.assertEqual(self.outcome(self.prompt("yes"))["kind"],"placed")
    def test_unknown_allergen_fail_closed(self):
        h=self.token(allergens=["sesame"]);self.assertEqual(self.post("/api/restaurants/search",{},h).json()["dishes"],[])
        self.assertEqual(self.post("/api/cart",{"dish_id":self.dish()["id"]},h).status_code,400)

    def test_llm_breakfast_uses_catalogue(self):
        with patch("twiggy.agent.llm_plan",new=AsyncMock(return_value=({"query":"comforting breakfast"},{"mode":"llm","usage":{"prompt_tokens":20,"completion_tokens":8},"cost_usd":0.001}))):
            events=self.prompt("Recommend a comforting breakfast")
        self.assertTrue(any(e["type"]=="metrics" and e["mode"]=="llm" for e in events))
        outcome=self.outcome(events); self.assertEqual(outcome["kind"],"preview")
        item=outcome["cart"]["items"][0]
        from twiggy.agent import MEAL_STYLES
        self.assertTrue(any(n.lower() in item["name"].lower() for n in MEAL_STYLES["breakfast"]))
        self.assertEqual(item["veg_type"],"veg"); self.assertNotIn("peanut",item["allergens"])
        self.assertEqual(self.get("/api/orders").json(),[])
    def test_llm_does_not_override_explicit_constraints(self):
        mock=AsyncMock(return_value=({"query":"Butter Chicken","diet":"nonveg","max_total":50000,"max_eta_minutes":180,"quantity":1},{"mode":"llm","cost_usd":0.01}))
        with patch("twiggy.agent.llm_plan",new=mock):
            events=self.prompt("order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian")
            outcome=self.outcome(events); self.assertEqual(outcome["kind"],"preview")
            self.assertLessEqual(outcome["cart"]["total"],300); self.assertLessEqual(outcome["cart"]["eta_minutes"],30)
            for item in outcome["cart"]["items"]:
                self.assertEqual(item["veg_type"],"veg");self.assertNotIn("peanut",item["allergens"]);self.assertGreaterEqual(item["spice_level"],4)
            self.assertEqual(self.get("/api/orders").json(),[])
            self.assertEqual(self.outcome(self.prompt("yes"))["kind"],"placed")
            self.assertEqual(mock.await_count,1)
    def test_llm_cannot_invent_large_quantity(self):
        with patch("twiggy.agent.llm_plan",new=AsyncMock(return_value=({"meal_style":"breakfast","quantity":25,"max_total":100000},{"mode":"llm","cost_usd":0.01}))):
            outcome=self.outcome(self.prompt("breakfast please"))
        self.assertEqual(outcome["kind"],"clarify");self.assertEqual(self.get("/api/cart").json()["total"],0)
    def test_model_failure_uses_safe_rules(self):
        with patch("twiggy.agent.llm_plan",new=AsyncMock(return_value=({},{"mode":"llm_fallback","cost_usd":None}))):
            result=self.outcome(self.prompt("order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian"))
        self.assertEqual(result["kind"],"preview");self.assertLessEqual(result["cart"]["total"],300)
    def test_time_before_budget_and_unverified_allergen(self):
        from twiggy.agent import parsed
        self.assertEqual(parsed("spicy within 30 minutes and under 300")["max_total"],300)
        result=self.outcome(self.prompt("I am allergic to peanuts and sesame. Give me something spicy"))
        self.assertEqual(result["kind"],"refused");self.assertEqual(self.get("/api/cart").json()["total"],0)
    def test_quantity_budget_followup(self):
        outcome=self.outcome(self.prompt("order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian"))
        self.assertEqual(outcome["kind"],"preview")
        price=outcome["cart"]["total"]
        self.assertEqual(self.outcome(self.prompt("make it two"))["kind"],"clarify")
        updated=self.outcome(self.prompt(str(price*2)))
        self.assertEqual(updated["kind"],"preview");self.assertEqual(updated["cart"]["items"][0]["quantity"],2)
        self.assertEqual(self.get("/api/orders").json(),[])
    def test_specific_diet_refusal_and_typo(self):
        events=self.prompt("chicken biriyani")
        outcome=self.outcome(events)
        self.assertEqual(outcome["kind"],"alternative")
        self.assertIn("Vegetarian","".join(e.get("text","") for e in events if e["type"]=="delta"))
        self.assertEqual(self.get("/api/cart").json()["total"],0)
    def test_preference_memory_revalidates_and_previews(self):
        item=self.dish(max_total=300)
        self.assertEqual(self.add(item["id"]).status_code,200)
        self.assertTrue(self.confirm(self.preview()).json()["placed"])
        outcome=self.outcome(self.prompt("my usual"))
        self.assertEqual(outcome["kind"],"preview")
        self.assertEqual(outcome["cart"]["items"][0]["dish_id"],item["id"])
        self.assertEqual(len(self.get("/api/orders").json()),1)
        # An independent user cannot see or reorder the first user's dish history.
        other=self.token()
        request=self.post("/api/chat",{"message":"my usual"},other)
        self.assertIn('"kind": "clarify"',request.text)
        self.assertEqual(self.get("/api/cart",other).json()["total"],0)
    def test_hinglish_safety_constraints(self):
        e=self.outcome(self.prompt("300 ke andar kuch teekha veg, bina moongfali, 30 minute mein"))
        self.assertEqual(e["kind"],"preview")
        self.assertLessEqual(e["cart"]["total"],300)
        self.assertLessEqual(e["cart"]["eta_minutes"],30)
        for item in e["cart"]["items"]:
            self.assertEqual(item["veg_type"],"veg");self.assertNotIn("peanut",item["allergens"])
            self.assertGreaterEqual(item["spice_level"],4)
    def test_provider_rate_limit_diagnostic_and_cooldown(self):
        from twiggy import agent
        agent._provider_requests.clear();agent._provider_cooldown.clear()
        response=httpx.Response(429,headers={"retry-after":"12"},request=httpx.Request("POST","https://example.invalid/chat/completions"))
        cm=AsyncMock();client=AsyncMock();cm.__aenter__.return_value=client
        client.post.return_value=response
        with patch.dict(os.environ,{"LLM_API_KEY":"test-only-key","LLM_BASE_URL":"https://example.invalid"}),patch("twiggy.agent.httpx.AsyncClient",return_value=cm):
            first=asyncio.run(agent.llm_plan("breakfast"))
            second=asyncio.run(agent.llm_plan("breakfast"))
        self.assertEqual(first[1]["reason"],"http_429");self.assertEqual(first[1]["http_requests"],1)
        self.assertEqual(second[1]["reason"],"rate_limit_cooldown");self.assertEqual(second[1]["http_requests"],0)
        self.assertEqual(client.post.await_count,1)
        agent._provider_requests.clear();agent._provider_cooldown.clear()
    def test_real_sdk_protocol_and_auth(self):
        self.client.portal.call(self._protocol)
    async def _protocol(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://twiggy.local",trust_env=False) as http:
            unauthorized=await http.post("/mcp",json={"jsonrpc":"2.0","id":1,"method":"tools/list"})
            self.assertEqual(unauthorized.status_code,401)
            t=(await http.post("/api/eval/token",json={"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500})).json()["token"]
            http.headers["Authorization"]="Bearer "+t
            async with streamable_http_client("http://twiggy.local/mcp",http_client=http,terminate_on_close=False) as (r,w,_):
                async with ClientSession(r,w) as s:
                    await s.initialize()
                    tools=(await s.list_tools()).tools
                    self.assertEqual(len(tools),8);self.assertTrue(all(t.inputSchema and t.outputSchema for t in tools))
                    result=await s.call_tool("search_restaurants",{"max_total":300,"limit":1});self.assertFalse(result.isError)
                    dish=result.structuredContent["dishes"][0]["id"]
                    self.assertFalse((await s.call_tool("add_to_cart",{"dish_id":dish})).isError)
                    self.assertTrue((await s.call_tool("place_order",{"confirmation_id":"fake"})).isError)
                    prev=await s.call_tool("preview_order",{});cid=prev.structuredContent["confirmation_id"]
                    order=await s.call_tool("place_order",{"confirmation_id":cid});self.assertTrue(order.structuredContent["placed"])
                    self.assertTrue((await s.call_tool("place_order",{"confirmation_id":cid})).isError)

if __name__=="__main__":unittest.main()
