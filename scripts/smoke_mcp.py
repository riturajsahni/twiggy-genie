"""Exercise every advertised tool via the official SDK and real HTTP.
Creates fresh synthetic eval accounts and cancels its own simulated order.
"""
import argparse
import asyncio
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

EXPECTED={"search_restaurants","get_menu","add_to_cart","view_cart","preview_order","place_order","track_order","cancel_order"}

async def main(base):
    async with httpx.AsyncClient(trust_env=False,timeout=30) as h:
        profile={"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}
        r=await h.post(base+"/api/eval/token",json=profile)
        r.raise_for_status()
        h.headers["Authorization"]="Bearer "+r.json()["token"]
        async with streamable_http_client(base+"/mcp",http_client=h) as (read,write,_):
            async with ClientSession(read,write) as s:
                print("Server:",(await s.initialize()).serverInfo.name)
                tools=(await s.list_tools()).tools
                names={t.name for t in tools}
                print("Tools:",sorted(names))
                assert names==EXPECTED
                assert all(t.inputSchema and t.outputSchema for t in tools)
                async def call(name,arguments=None):
                    result=await s.call_tool(name,arguments or {})
                    assert not result.isError,result.content
                    return result.structuredContent
                search=await call("search_restaurants",{"max_total":300,"max_eta_minutes":30,"min_spice":4,"limit":1})
                dish=search["dishes"][0]
                assert dish["veg_type"]=="veg" and "peanut" not in dish["allergens"] and dish["price"]<=300 and dish["eta_minutes"]<=30
                print("Example:",dish)
                menu=await call("get_menu",{"restaurant_id":dish["restaurant_id"]})
                assert menu["is_open"] and any(d["id"]==dish["id"] for d in menu["dishes"])
                assert (await call("view_cart"))["total"]==0
                assert (await s.call_tool("place_order",{"confirmation_id":"invented"})).isError
                cart=await call("add_to_cart",{"dish_id":dish["id"],"max_total":300,"max_eta_minutes":30})
                assert cart["total"]==dish["price"]
                preview=await call("preview_order")
                placed=await call("place_order",{"confirmation_id":preview["confirmation_id"]})
                assert placed["placed"]
                oid=placed["order"]["order_id"]
                assert (await s.call_tool("place_order",{"confirmation_id":preview["confirmation_id"]})).isError
                assert (await call("track_order",{"order_id":oid}))["order_id"]==oid
                assert (await call("cancel_order",{"order_id":oid}))["status"]=="CANCELLED"
                assert (await call("view_cart"))["total"]==0
                print("PASS — all eight authenticated MCP tools, safe search, confirmation, replay rejection, tracking and cancellation")
if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--base-url",default="http://127.0.0.1:8000")
    args=p.parse_args()
    asyncio.run(main(args.base_url.rstrip("/")))
