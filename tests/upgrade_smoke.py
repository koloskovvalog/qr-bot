from pathlib import Path
from playwright.sync_api import sync_playwright
import os,json
folder=Path(__file__).resolve().parents[1]/'static'
items=[dict(id=1,item_type='skin',item_name='AK-47 | Slate',demo_value_minor=5000,market_price_minor=12500),dict(id=2,item_type='skin',item_name='AWP | Atheris',demo_value_minor=12000,value_minor=12000)]
target=dict(id='target',name='USP-S | Cortex',demo_value_minor=30000,value_minor=30000)
attempts=[]
errors=[]
def route(r):
 u=r.request.url.split('/')[-1].split('?')[0]
 if u=='telegram-web-app.js':return r.fulfill(body="window.Telegram={WebApp:{ready(){},expand(){},initData:'fixture'}}")
 if u.endswith(('.html','.js','.css')):return r.fulfill(path=folder/u)
 if u=='inventory':return r.fulfill(json={'items':items})
 if u=='skins':return r.fulfill(json={'items':[target],'total':1})
 if u=='suggest':return r.fulfill(json={'item':target})
 if u=='attempt':
  attempts.append(json.loads(r.request.post_data))
  return r.fulfill(json={'success':len(attempts)==1,'roll_percent':11 if len(attempts)==1 else 90})
 if u=='history':return r.fulfill(json={'items':[dict(source_name='Slate',target_name='Cortex',chance_percent=12.5,success=True,roll_percent=11,created_at='2026-01-01T10:00:00Z')]})
 r.fulfill(json={'items':[]})
with sync_playwright() as p:
 b=p.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
 t=b.new_page(viewport=dict(width=390,height=844))
 t.set_default_timeout(4000)
 t.on('pageerror',lambda e: errors.append(e))
 t.route('**/*',route)
 t.goto('http://localhost/cases.html')
 t.click('[data-nav="upgrade"]')
 t.click('[data-factor="3"]')
 t.wait_for_selector('#auGo:enabled')
 assert '12,50%' in t.inner_text('#auChance'), t.inner_text('#upgradeView')
 if os.getenv('SNAP'):t.screenshot(path='/tmp/au.png')
 t.click('#auSource')
 t.click('[data-src="1"]')
 t.click('#auTarget')
 t.click('#auList button')
 assert '30,00%' in t.inner_text('#auChance')
 t.click('#auGo');t.click('#auCancel');assert not attempts
 t.check('#auFast')
 t.click('#auGo')
 t.evaluate('()=>{const btn=document.getElementById("auConfirm");btn.click();btn.click()}')
 t.wait_for_selector('#auGo:enabled')
 assert len(attempts)==1 and attempts[0]['expected_bps']==3000
 assert t.inner_text('#auCaption')=='УСПЕХ'
 t.click('#auHistory');t.wait_for_selector('.au-event');t.click('#auClose')
 t.click('#auGo')
 t.click('#auCustom');t.fill('#auValue','2,5');t.click('#auApply')
 t.wait_for_selector('#auGo:enabled')
 t.uncheck('#auFast')
 t.click('#auGo');t.click('#auConfirm')
 t.wait_for_selector('#auGo:enabled',timeout=6500)
 assert t.inner_text('#auCaption')=='НЕУДАЧА'
 for w in [320,375,430,768]:
  t.set_viewport_size(dict(width=w,height=760))
  assert t.evaluate('document.documentElement.scrollWidth<=innerWidth'),w
 t.evaluate('upgradeInventoryItem(2,"skin")')
 t.wait_for_selector('#auSource:enabled')
 assert 'Atheris' in t.inner_text('#auSource')
 assert not errors,errors
 print('upgrade OK')
 b.close()
