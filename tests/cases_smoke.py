from playwright.sync_api import sync_playwright
from pathlib import Path
import json,os
folder=Path(__file__).resolve().parents[1]/'static'
items=[dict(name='Aurora '+str(i),rarity='Rare',chance_percent=5,inventory_id=i,market_price_minor=12500 if i else None,value_minor=5000) for i in range(20)]
cases=[dict(id=i+1,reference_price_minor=1,market_price_minor=2900+i*10000,reference_currency="RUB",title=n+' Case',items=items,items_total=20) for i,n in enumerate(['Spectrum 2','Revolution','Operation Broken Fang','Prisma','Horizon','Gamma','Gallery','Chroma 3'])]
def route(r):
 u=r.request.url.split('/')[-1].split('?')[0]
 if u=='telegram-web-app.js':return r.fulfill(body="window.Telegram={WebApp:{ready(){},expand(){},initData:'fixture'}}")
 if u.endswith(('.html','.js','.css','.svg')):return r.fulfill(path=folder/u)
 r.fulfill(json=dict(items=cases if u=='cases' else items[:json.loads(r.request.post_data)['count']] if u=='open' else [],case_id=1))
p=sync_playwright().start()
b=p.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
t=b.new_page(viewport=dict(width=390,height=844))
errors=[]
t.on('pageerror',lambda e: errors.append(e))
t.route('**/*',route)
t.goto('http://localhost/cases.html')
t.wait_for_selector(".tile")
assert t.locator(".action").first.inner_text().startswith("29 ₽")
t.select_option("#caseSort","expensive")
assert t.locator(".action").first.inner_text().startswith("729 ₽")
t.select_option("#caseSort","cheap")
t.locator('[data-case-select]').first.click(timeout=2000)

assert "Нет цены" in t.inner_text("#caseItems")
assert "125 ₽" in t.inner_text("#caseItems")
t.click('[data-qty="5"]')
t.click('#quickOpenCase')
t.wait_for_selector('.case-win-card',timeout=2000)
assert t.locator('.case-win-card').count()==5
t.click('[data-qty="1"]')
t.click('#openCase')
t.wait_for_selector('.landed',timeout=7000)

assert abs(t.evaluate('''()=>{let center=x=>x.getBoundingClientRect().x+x.offsetWidth/2;return center(document.querySelector(".landed"))-center(caseReel)}'''))<2
t.click('#backToCases')
t.click('[data-save="1"]')
t.reload()
t.wait_for_selector('.tile')
t.click('#savedFilter')
assert t.locator('.tile').count()==1
t.click('#savedFilter')
for w in (320,375,430,768):
 t.set_viewport_size(dict(width=w,height=760))
 assert t.evaluate('document.documentElement.scrollWidth<=innerWidth'),w
 t.click('[data-case-select="1"]')
 t.wait_for_timeout(350)
 assert t.evaluate('document.documentElement.scrollWidth<=innerWidth'),w
 t.click('#backToCases')
print('OK')
t.fill('#caseSearch','prisma')
t.wait_for_timeout(200)
assert t.locator('.tile').count()==1
t.fill('#caseSearch','')
t.wait_for_timeout(200)
t.click('[data-case-select="1"]')
t.route('**/api/cases/1/open',lambda r:r.fulfill(status=503,json={'message':'Тест ошибки'}))
t.click('#quickOpenCase')
t.wait_for_selector('#caseResult .case-result')
assert 'Тест ошибки' in t.inner_text('#caseResult') and t.is_enabled('#backToCases')
print('error recovery OK')
assert not errors,errors
b.close()
p.stop()
