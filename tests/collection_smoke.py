"""Mobile tests for a long case, an older inventory page and the player profile."""
from pathlib import Path
from urllib.parse import urlparse,parse_qs
from playwright.sync_api import sync_playwright
import os

folder=Path(__file__).resolve().parents[1]/"static"
skins=[dict(id=i, name=f"AK-47 | Aurora {i}",rarity="Mil-Spec Grade",weapon="AK-47",
            value_minor=5000,chance_percent=0.003 if i==79 else 1.26) for i in range(80)]
case=dict(id=1,title="Clutch Case",reference_price_minor=21000,items=skins,items_total=len(skins))
inventory=[dict(id=i,item_type="skin",item_name=f"AK-47 | Slate {i}",rarity="Mil-Spec Grade",
                value_minor=5000,demo_value_minor=5000,is_favorite=i==1) for i in range(101,0,-1)]
def respond(r):
    url=urlparse(r.request.url)
    path=url.path.split("/")[-1]
    q=parse_qs(url.query)
    if path=="telegram-web-app.js":
        return r.fulfill(body="window.Telegram={WebApp:{ready(){},expand(){},initData:'fixture',initDataUnsafe:{user:{first_name:'Александр'}}}}")
    if path.endswith((".html",".js",".css")):return r.fulfill(path=folder/path)
    data={}
    if path=="cases":
        data={"case":case} if "case" in q else {"items":[dict(case,id=i,title=title,items=skins[:4]) for i,title in enumerate(["Clutch Case","Revolution Case","Золотой билет","Spectrum Case"],1)]}
    if path=="live-drops":
        data={"items":[dict(type="case",title="Slate",context="Clutch Case",created_at="2026-10-10T00:00:00Z")]}
    if path=="inventory":
        data={"items":inventory[100:]} if "before" in q else {"items":inventory[:100],"next_cursor":2}
    if path=="stats":data=dict(openings=105,owned=101,attempts=8,successes=4)
    if path=="profile":data={"case_drops":[dict(inventory[0],case_id=1,case_title="Clutch Case",created_at="2026-10-10T00:00:00Z")]}
    if path=="skins":data={"items":skins[:40] if q.get("page")==["0"] else skins[40:]}
    r.fulfill(json=data)

with sync_playwright() as pw:
    browser=pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
    t=browser.new_page(viewport=dict(width=390,height=844),is_mobile=True,has_touch=True)
    t.set_default_timeout(3500)
    errors=[]
    t.on("pageerror",lambda e: errors.append(e))
    t.route("**/*",respond)
    t.goto("http://localhost/cases.html")
    def check(view):
        t.wait_for_timeout(400)
        if os.getenv("SNAP"):t.screenshot(path="/tmp/"+view+".png")
        for width in [320,375,430,768,390]:
            t.set_viewport_size(dict(width=width,height=844))
            assert t.evaluate("document.documentElement.scrollWidth <= innerWidth"),(view,width)
    t.wait_for_selector(".tile")
    check("catalog")
    t.click("#openFeed")
    t.wait_for_selector("#liveDropsList .sd-event")
    t.click("#closeFeed")
    t.click('[data-shelf="special"]')
    assert t.locator('.tile').count()==1
    t.click('[data-shelf="all"]')
    t.click('[data-case-select="1"]')
    t.wait_for_selector("#poolMore")
    check("detail")
    t.fill("#poolQuery","Aurora 79")
    assert "<0,01%" in t.inner_text("#caseItems")
    t.click("#backToCases")
    t.click('[data-nav="inventory"]')
    t.wait_for_selector("[data-inv-upgrade]")
    check("collection")
    t.select_option("#inventoryFilter","favorites")
    t.click('[data-inv-upgrade="1"]')
    t.wait_for_selector("#auSource:enabled")
    assert "Slate 1" in t.inner_text("#auSource")
    t.click('[data-nav="profile"]')
    t.wait_for_selector("#caseDropHistory .sd-event")
    assert "4 / 8" in t.inner_text("#profileStats")
    check("profile")
    t.click("#caseDropHistory .sd-event")
    t.wait_for_selector("#poolMore")
    t.click('[data-nav="crafting"]')
    t.wait_for_selector(".craft-skin")
    check("craft")
    t.evaluate("Math.random=()=>0")
    t.check("#craftFast")
    for n in range(3):
        t.click(f'[data-craft-roll="{n}"]')
    t.click("#craftClaim")
    assert "завершена" in t.inner_text("#craftClaimHint")
    t.click("#craftReset")
    assert t.inner_text("#craftMatches")=="0"
    assert not errors,errors
    browser.close()
    print("Collection checks passed")
