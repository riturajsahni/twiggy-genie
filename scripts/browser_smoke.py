"""Optional Playwright browser smoke: pip install playwright; playwright install chromium."""
import argparse,os
from playwright.sync_api import sync_playwright
def main(base):
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True,executable_path=os.getenv("CHROMIUM_PATH") or None,args=["--no-sandbox"])
        page=browser.new_page(viewport={"width":1440,"height":900})
        errors=[];page.on("pageerror",lambda e:errors.append(str(e)))
        page.goto(base,wait_until="networkidle")
        page.locator("#authForm select[name=city]").select_option("Bengaluru")
        page.locator("#authForm input[name=allergens]").fill("peanut")
        page.locator("#authSubmit").click()
        page.wait_for_function("document.querySelector('#cityLabel').innerText === 'Bengaluru'")
        page.locator("[data-prompt]").first.click()
        page.get_by_role("button",name="Yes, place order").wait_for(timeout=15000)
        assert page.locator("#cartTotal").inner_text()!="₹0"
        page.screenshot(path="runtime/genie-preview.png")
        page.get_by_role("button",name="Yes, place order").click()
        page.wait_for_function("document.querySelector('#messages').innerText.includes('Order placed!')")
        assert not errors,errors
        print("PASS — demo profile, chat, cart preview, explicit confirmation, order tracking")
        browser.close()
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--base-url",default="http://127.0.0.1:8000");main(p.parse_args().base_url)
