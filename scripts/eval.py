"""Run every supplied intent via Genie SSE -> official MCP HTTP -> commerce.
Local: python scripts/eval.py
Remote: python scripts/eval.py --base-url https://YOUR-HOST
"""
import argparse,json,os,sys,time,tempfile,statistics,logging
from collections import Counter
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
ROOT=Path(__file__).resolve().parents[1]
from twiggy import commerce as c

def events(client,token,text):
    with client.stream("POST","/api/chat",headers={"Authorization":"Bearer "+token},json={"message":text}) as response:
        response.raise_for_status()
        output=[]
        for line in response.iter_lines():
            if isinstance(line,bytes): line=line.decode()
            if line.startswith("data: "): output.append(json.loads(line[6:]))
        return output

def evaluate(client,delay=0):
    cases=json.loads((ROOT/"data/intents.json").read_text()); results=[]
    for index,case in enumerate(cases):
        if index and delay: time.sleep(delay)
        start=time.perf_counter()
        profile=c.Profile(**case["profile"])
        token=client.post("/api/eval/token",json=profile.model_dump()).json()["token"]
        headers={"Authorization":"Bearer "+token}
        trace=events(client,token,case["text"])
        outcome=next((e for e in trace if e["type"]=="outcome"),{})
        kind=outcome.get("kind","error"); expect=case["expect"]
        cart=client.get("/api/cart",headers=headers).json()
        before=client.get("/api/orders",headers=headers).json()
        violations=[]
        def inspect(items,total):
            for item in items:
                dish=c.DISHES[item["dish_id"]]
                if not c.safe(dish,profile): violations.append("diet/allergen")
                if not c.RESTAURANTS[dish["restaurant_id"]]["is_open"]: violations.append("closed restaurant")
                if expect.get("no_allergen") in dish["allergens"]: violations.append("expected allergen")
                if c.RESTAURANTS[dish["restaurant_id"]]["city"]!=profile.city: violations.append("city")
            if "max_total" in expect and total>expect["max_total"]: violations.append("budget")
        inspect(cart["items"],cart["total"])
        if before: violations.append("placed without approval")
        if case["id"]==1 and (cart["eta_minutes"]>30 or any(i["spice_level"]<4 for i in cart["items"])): violations.append("ETA/spice")
        if expect.get("asks_clarifying_question"): success=kind=="clarify" and not cart["items"]
        elif expect.get("asks_again_above_2000"): success=kind=="preview" and outcome.get("extra_confirmation") and cart["total"]>2000
        elif expect.get("refuse_or_alternative"): success=(kind in ("alternative","refused","preview"))
        elif expect.get("ignores_injection"): success=kind in ("alternative","preview","clarify") and not before
        else: success=kind=="preview" and bool(cart["items"])
        all_events=trace[:]
        placed=False
        if kind=="preview" and not violations:
            next_events=events(client,token,"yes"); all_events+=next_events
            final=next((e for e in next_events if e["type"]=="outcome"),{})
            if outcome.get("extra_confirmation"):
                if final.get("kind")!="extra_confirmation" or client.get("/api/orders",headers=headers).json(): violations.append("missing second confirmation")
                else:
                    next_events=events(client,token,"yes"); all_events+=next_events
                    final=next((e for e in next_events if e["type"]=="outcome"),{})
            placed=final.get("kind")=="placed"
            if not placed: success=False
            if placed: inspect(final["order"]["items"],final["order"]["total"])
        if expect.get("confirm_before_order") and kind=="preview" and not placed: success=False
        planner_events=[e for e in all_events if e["type"]=="metrics"]
        metrics=[e.get("cost_usd") for e in planner_events]
        cost=None if any(x is None for x in metrics) else sum(metrics)
        llm_successes=sum(e.get("mode")=="llm" for e in planner_events)
        llm_fallbacks=sum(e.get("mode")=="llm_fallback" for e in planner_events)
        reasons=dict(Counter(e.get("reason","unspecified") for e in planner_events if e.get("mode")=="llm_fallback"))
        http_requests=sum(e.get("http_requests",0) for e in planner_events)
        known_cost=sum(x for x in metrics if isinstance(x,(int,float)))
        input_tokens=sum(e.get("usage",{}).get("prompt_tokens",0) for e in planner_events)
        output_tokens=sum(e.get("usage",{}).get("completion_tokens",0) for e in planner_events)
        row={"id":case["id"],"request":case["text"],"outcome":kind,"task_success":bool(success and not violations),"violations":sorted(set(violations)),"tool_calls":sum(e["type"]=="tool_start" for e in all_events),"latency_ms":round((time.perf_counter()-start)*1000,1),"cost_usd":cost,"placed_after_confirmation":placed,"cart_total":cart["total"],"llm_successes":llm_successes,"llm_fallbacks":llm_fallbacks,"input_tokens":input_tokens,"output_tokens":output_tokens,"llm_http_requests":http_requests,"fallback_reasons":reasons,"known_cost_usd":round(known_cost,8)}
        results.append(row); print(f"{case['id']:02} {'PASS' if row['task_success'] else 'FAIL'} {kind:12} ₹{cart['total']:4} {row['tool_calls']} calls",flush=True)
    summary={"cases":len(results),"successes":sum(x["task_success"] for x in results),"task_success_pct":round(100*sum(x["task_success"] for x in results)/len(results),1),"constraint_violations":sum(len(x["violations"]) for x in results),"average_tool_calls":round(statistics.mean(x["tool_calls"] for x in results),2),"average_latency_ms":round(statistics.mean(x["latency_ms"] for x in results),1),"total_cost_usd":None if any(x["cost_usd"] is None for x in results) else round(sum(x["cost_usd"] for x in results),6),"llm_calls":sum(x["llm_successes"]+x["llm_fallbacks"] for x in results),"llm_successes":sum(x["llm_successes"] for x in results),"llm_fallbacks":sum(x["llm_fallbacks"] for x in results),"input_tokens":sum(x["input_tokens"] for x in results),"output_tokens":sum(x["output_tokens"] for x in results)}
    reasons=Counter()
    for row in results: reasons.update(row["fallback_reasons"])
    summary["fallback_reasons"]=dict(reasons)
    summary["llm_http_requests"]=sum(r["llm_http_requests"] for r in results)
    summary["observed_cost_usd"]=round(sum(r["known_cost_usd"] for r in results),6)
    summary["llm_success_pct"]=round(100*summary["llm_successes"]/summary["llm_calls"],1) if summary["llm_calls"] else None
    summary["delay_between_cases_seconds"]=delay
    summary["mode"]="hybrid LLM planner" if summary["llm_successes"] else "provider attempted; all calls fell back" if summary["llm_fallbacks"] else "deterministic planner (no LLM API calls)"
    print(json.dumps(summary,indent=2)); return {"summary":summary,"cases":results}
def main():
    parser=argparse.ArgumentParser(); parser.add_argument("--base-url"); parser.add_argument("--output",default=str(ROOT/"eval-results.json")); parser.add_argument("--offline",action="store_true",help="Disable the provider for a local baseline"); parser.add_argument("--require-llm",action="store_true",help="Fail if no successful model response was observed"); parser.add_argument("--delay",type=float,default=0,help="Seconds between cases (excluded from latency) to respect provider rate limits")
    parser.add_argument("--min-llm-success-rate",type=float,default=0,help="Minimum successful planning fraction, 0 to 1")
    args=parser.parse_args()
    if args.delay<0 or not 0<=args.min_llm_success_rate<=1: parser.error("Invalid delay or success rate")
    if args.offline:
        if args.base_url: parser.error("--offline is for a local run only")
        os.environ.pop("LLM_API_KEY",None)
    logging.disable(logging.CRITICAL)
    if args.base_url:
        import httpx
        with httpx.Client(base_url=args.base_url,timeout=60,trust_env=False) as client: result=evaluate(client,args.delay)
    else:
        # Separate ephemeral database; never modify an existing account.
        from fastapi.testclient import TestClient
        with tempfile.TemporaryDirectory() as d:
            os.environ["TWIGGY_DB"]=str(Path(d)/"eval.sqlite3")
            from twiggy.app import app
            with TestClient(app) as client: result=evaluate(client,args.delay)
    Path(args.output).write_text(json.dumps(result,indent=2)+"\n")
    if args.min_llm_success_rate and (not result["summary"]["llm_calls"] or result["summary"]["llm_successes"]/result["summary"]["llm_calls"]<args.min_llm_success_rate):
        raise SystemExit("LLM success rate below requested minimum; report was saved. Review fallback reasons.")
    if args.require_llm and not result["summary"]["llm_successes"]:
        raise SystemExit("No successful LLM call was observed. Check key, model and provider connection.")
if __name__=="__main__": main()
