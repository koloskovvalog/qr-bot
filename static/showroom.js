const priceFormat=new Intl.NumberFormat("ru-RU",{maximumFractionDigits:2});
function amountLabel(minor,currency="RUB"){
 if(!(Number(minor)>0))return "Нет цены";
 return priceFormat.format(Number(minor)/100)+" "+({RUB:"₽",EUR:"€",USD:"$"}[currency]||"₽");
}
function skinPrice(item){
 return amountLabel(item.market_price_minor);
}
function casePrice(c){
 if(c.market_price_minor>0)return amountLabel(c.market_price_minor);
 return c.min_skin_minor>0?"Скины от "+amountLabel(c.min_skin_minor):"Нет цены";
}
function priceOrder(a,b,dir){
 const x=a.market_price_minor,y=b.market_price_minor;
 return x&&y?dir*(x-y):Number(!!y)-Number(!!x);
}
function quoteInfo(x){
 if(!x.market_price_source||!x.market_price_updated_at)return "";
 return priceSourceLabel(x.market_price_source)+" · "+new Date(x.market_price_updated_at).toLocaleTimeString("ru-RU",{hour:"2-digit",minute:"2-digit"});
}
const savedKey = "shirpdrop.cases.v1";
let savedCases = new Set(), onlySaved = false, catalogScroll = 0, opening = false;
try { savedCases = new Set(JSON.parse(localStorage.getItem(savedKey) || "[]")); } catch {}
function canOpen(c) {
 return c.opening_enabled !== false && !c.catalog_only && Number(c.price_minor ?? 0) === 0 && c.items?.length > 0;
}
function itemCount(n) {
 return n+" "+(n%100>=11 && n%100<=14?"предметов":n%10===1?"предмет":n%10>=2 && n%10<=4?"предмета":"предметов");
}
function caseTint(c) {
 return ["#b6f66c","#a597ff","#ff9861","#5bd6fc","#ff79ab","#ffd36e"][Number(c.id)%6];
}
function cover(c) {
 const img=c.image_url?'<img alt="" decoding="async" loading="lazy" src="'+esc(c.image_url)+'" onerror="this.remove()">':"";
 return img+'<svg class="crate" viewBox="0 0 180 128" aria-hidden="true">'+
 '<g transform="rotate(-9 90 64)" fill="currentColor" stroke="#101720" stroke-width="3" stroke-linejoin="round">'+
 '<path d="M66 31V17Q66 12 72 12H108Q114 12 114 17V31H105V21H75V31Z"/>'+
 '<rect x="17" y="27" width="146" height="88" rx="9" fill="#121923"/>'+
 '<rect x="17" y="23" width="146" height="85" rx="8"/>'+
 '<path d="M18 54H162M29 32V48M151 32V48M29 63V98M151 63V98" stroke-width="5"/>'+
 '<path fill="#101720" d="M39 45H53V63H39ZM127 45H141V63H127ZM62 65L70 57H110L118 65V91H62Z"/>'+
 '<path d="M74 81L83 67H93L84 81ZM88 81L97 67H107L98 81Z" stroke="none"/>'+
 '<path d="M25 28H154" stroke="white" opacity=".55"/></g></svg>';
}
function renderCaseCards(){
 const host=$("caseCards"),q=$("caseSearch").value.trim().toLowerCase(),sort=$("caseSort").value;
 let list=casesData.filter(c=>(!onlySaved||savedCases.has(c.id)) && (c.title+" "+(c.description||"")).toLowerCase().includes(q));
 const inShelf=c=>shelf==="all"||(shelf==="classic"&&/ case$/i.test(c.title))||(shelf==="special"&&!/ case$/i.test(c.title))||(shelf==="recent"&&recent.includes(c.id));
 list=list.filter(inShelf);
 if(shelf==="recent"&&sort==="featured")list.sort((a,b)=>recent.indexOf(a.id)-recent.indexOf(b.id));
 feature(list,q);
 const size=c=>Number(c.items_total??c.items?.length??0);
 if(sort==="cheap"||sort==="expensive"){
  const dir=sort==="cheap"?1:-1;
  list.sort((a,b)=>priceOrder(a,b,dir));
 }
 if(sort==="name")list.sort((a,b)=>a.title.localeCompare(b.title,"ru"));
 if(sort==="items")list.sort((a,b)=>size(b)-size(a));
 if(sort==="newest")list.sort((a,b)=>Number(b.id)-Number(a.id));
 $("caseCatalogCount").textContent=list.length+" из "+casesData.length;
 $("savedFilter").setAttribute("aria-pressed",String(onlySaved));
 const focus=document.activeElement?.dataset.save;
 host.innerHTML=list.map(c=>{
  const id=esc(c.id),title=esc(c.title),saved=savedCases.has(c.id);
  return '<article class="tile" style="--ink:'+caseTint(c)+'">'+
   '<button class="pick" data-case-select="'+id+'"><div class="art">'+cover(c)+'</div><strong>'+title+'</strong>'+
   '<small>'+itemCount(size(c))+'</small><div class="action"><b>'+casePrice(c)+'</b><span>→</span></div></button>'+
   '<button class="save" data-save="'+id+'" aria-label="Избранное · '+title+'" aria-pressed="'+saved+'">'+(saved?'♥':'♡')+'</button></article>';
 }).join("");
 if(!list.length){
  host.innerHTML='<div class="empty">'+(shelf==="recent"&&!q?"Здесь появятся открытые на этом устройстве кейсы.":onlySaved&&!q?'Нажми ♡ на кейсе, чтобы сохранить его здесь.':'Кейсы не найдены.')+'<br><button class="buy" id="resetCases">Все кейсы</button></div>';
  $("resetCases").onclick=()=>{onlySaved=false;setShelf("all");$("caseSearch").value="";renderCaseCards()};
 }
 host.querySelectorAll("[data-case-select]").forEach(b=>b.onclick=()=>selectCase(b.dataset.caseSelect));
 host.querySelectorAll("[data-save]").forEach(b=>b.onclick=()=>{
  const id=Number(b.dataset.save);
  if(savedCases.has(id))savedCases.delete(id);else savedCases.add(id);
  try{localStorage.setItem(savedKey,JSON.stringify([...savedCases]))}catch{toast("Избранное сохранено только до закрытия приложения")}
  renderCaseCards();
 });
 if(focus)host.querySelector('[data-save="'+focus+'"]')?.focus({preventScroll:true});
}
$("savedFilter").onclick=()=>{if(casesData.length){setShelf("all");onlySaved=!onlySaved;renderCaseCards()}};
function syncBack(){
 const back=tg?.BackButton;
 if(!back || (tg.isVersionAtLeast&&!tg.isVersionAtLeast("6.1")))return;
 if(!$("casesView").hidden&&!$("caseDetailPanel").hidden)back.show();else back.hide();
}
tg?.BackButton?.onClick?.(()=>{if(!$("casesView").hidden&&!$("caseDetailPanel").hidden)$("backToCases").click()});
function reveal(el){
 if(!$("casesView").hidden)el.scrollIntoView({block:"center",behavior:matchMedia("(prefers-reduced-motion: reduce)").matches?"instant":"smooth"});
}

let shelf="all",recent=[];
try{const ids=JSON.parse(localStorage.getItem("shirpd.recent")||"[]");if(Array.isArray(ids))recent=ids.filter(Number.isInteger).slice(0,12)}catch{}
function rememberCase(id){
 recent=[id,...recent.filter(x=>x!==id)].slice(0,12);
 try{localStorage.setItem("shirpd.recent",JSON.stringify(recent))}catch{}
}
function setShelf(value){
 shelf=value;
 document.querySelectorAll("[data-shelf]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.shelf===shelf)));
}
document.querySelectorAll("[data-shelf]").forEach(b=>b.onclick=()=>{
 if(!casesData.length)return;
 onlySaved=false;setShelf(b.dataset.shelf);renderCaseCards();
});
function feature(list,q){
 const host=$("featuredCase"),available=list.filter(canOpen);
 host.hidden=!!q||onlySaved||shelf!=="all"||$("caseSort").value!=="featured"||!available.length;
 if(host.hidden)return;
 const c=available[Math.floor(Date.now()/86400000)%available.length];
 host.innerHTML='<button class="daily"><div><small>КЕЙС ДНЯ</small><strong>'+esc(c.title)+'</strong><span>'+itemCount(c.items_total||c.items.length)+'</span><b>К кейсу　→</b></div><div class="daily-art">'+cover(c)+'</div></button>';
 host.firstElementChild.onclick=()=>selectCase(c.id);
}
function chanceText(value){
 const n=Number(value);
 return n<.01?"<0,01%":n.toFixed(2).replace(".",",")+"%";
}
function tone(rarity){
 const label=String(rarity).toLowerCase();
 if(/contraband|extraordinary|контрабанд/.test(label))return "#ffcd69";
 if(/covert|тайное/.test(label))return "#ff7d86";
 if(/classified|засекреч/.test(label))return "#ef86e2";
 if(/restricted|запрещ/.test(label))return "#bb99ff";
 if(/mil-spec|армей/.test(label))return "#85acff";
 return "#94d5e8";
}
function skinArt(x){
 return '<div class="sd-art" aria-hidden="true">'+(x.image_url?'<img loading="lazy" decoding="async" alt="" src="'+esc(x.image_url)+'" onerror="this.remove()">':"")+'<span>◇</span></div>';
}
let activePool=null,poolRevision=0,poolLimit=24,poolFailure=false;
const recentPools=new Map(),pendingPools=new Map();
function fetchPool(c){
 if(pendingPools.has(c.id))return pendingPools.get(c.id);
 const request=api("/api/cases?case="+encodeURIComponent(c.id)).then(d=>{
  if(!d.case?.items?.length||d.case.id!==c.id)throw Error();
  recentPools.delete(c.id);
  recentPools.set(c.id,{pool:d.case,time:Date.now()});
  if(recentPools.size>5)recentPools.delete(recentPools.keys().next().value);
  return d.case;
 }).finally(()=>pendingPools.delete(c.id));
 pendingPools.set(c.id,request);
 return request;
}
function resetPoolTools(){
 $("poolTier").value="";
 $("quotedOnly").setAttribute("aria-pressed","false");
 $("poolQuery").value="";
 $("poolSort").value="chance";
 poolLimit=24;
}
$("resetPool").onclick=()=>{resetPoolTools();renderPool()};
$("poolTier").onchange=()=>{poolLimit=24;renderPool()};
$("quotedOnly").onclick=()=>{
 const btn=$("quotedOnly");
 btn.setAttribute("aria-pressed",String(btn.getAttribute("aria-pressed")!=="true"));
 poolLimit=24;renderPool();
};
function setPoolTiers(items){
 const select=$("poolTier"),prev=select.value;
 const tiers=new Set(items.map(x=>x.rarity).filter(Boolean));
 select.replaceChildren(new Option("Все редкости",""),...Array.from(tiers,t=>new Option(t,t)));
 if(tiers.has(prev))select.value=prev;
}
function showSkin(x){
 const info=$("skinInfo"),dialog=$("skinDetail");
 info.style.setProperty("--tier",tone(x.rarity));
 info.innerHTML=skinArt(x)+'<small>'+esc(x.rarity)+'</small><h2 id="skinTitle">'+esc(x.name)+'</h2>'+
  '<p>'+esc([x.wear,x.phase].filter(Boolean).join(" · "))+'</p>'+
  '<div class="sd-metrics"><div>Шанс выпадения<b>'+esc(chanceText(x.chance_percent))+'</b></div><div>Цена на рынке<b>'+skinPrice(x)+'</b></div></div>'+
  '<p>'+esc(quoteInfo(x))+'</p>';
 dialog.showModal();
}
$("skinDetail").onclick=e=>{if(e.target===$("skinDetail"))$("skinDetail").close()};
function choosePool(c){
 const hit=recentPools.get(c.id);
 if(hit&&Date.now()-hit.time<60000&&hit.pool.items.length===c.items_total)c=hit.pool;
 activePool=c;poolRevision++;poolLimit=24;poolFailure=false;
 resetPoolTools();setPoolTiers(c.items);
 renderPool();
 if(c.items_total>c.items.length)void expandPool(c);
}
async function expandPool(c,silent=false){
 const revision=++poolRevision;
 if(!silent)$("poolStatus").textContent="Загружаем все варианты…";
 try{
  const pool=await fetchPool(c);
  if(revision!==poolRevision||activePool?.id!==c.id)return;
  activePool=pool;poolFailure=false;setPoolTiers(pool.items);renderPool();
 }catch{
  if(revision!==poolRevision||silent)return;
  poolFailure=true;renderPool();
 }
}
function renderPool(){
 if(!activePool)return;
 const q=$("poolQuery").value.trim().toLowerCase(),sort=$("poolSort").value;
 const tier=$("poolTier").value,quoted=$("quotedOnly").getAttribute("aria-pressed")==="true";
 const list=activePool.items.filter(x=>(!tier||x.rarity===tier)&&(!quoted||x.market_price_minor>0)&&[x.name,x.rarity,x.wear,x.phase].join(" ").toLowerCase().includes(q));
 list.sort((a,b)=>sort==="price"?priceOrder(a,b,-1):sort==="rare"?a.chance_percent-b.chance_percent:b.chance_percent-a.chance_percent);
 $("poolStatus").textContent=poolFailure?"Показана часть состава. Не удалось загрузить остальные предметы.":"Показано "+Math.min(list.length,poolLimit)+" из "+list.length+" · С ценой "+list.filter(x=>x.market_price_minor>0).length;
 $("caseItems").innerHTML=list.slice(0,poolLimit).map(x=>'<button type="button" class="sd-skin" style="--tier:'+tone(x.rarity)+'"><small>'+esc(chanceText(x.chance_percent))+'</small>'+skinArt(x)+'<strong>'+esc(x.name)+'</strong><span>'+esc(x.rarity)+'</span><b>'+skinPrice(x)+'</b><span>'+esc(quoteInfo(x))+'</span></button>').join("")||'<div class="empty">Ничего не найдено</div>';
 $("caseItems").querySelectorAll("button.sd-skin").forEach((btn,i)=>btn.onclick=()=>showSkin(list[i]));
 $("poolMore").hidden=!poolFailure&&list.length<=poolLimit;
 $("poolMore").textContent=poolFailure?"Повторить загрузку":"Показать ещё "+Math.min(24,list.length-poolLimit);
}
$("poolQuery").oninput=$("poolSort").onchange=()=>{poolLimit=24;renderPool()};
$("poolMore").onclick=()=>{if(poolFailure)return expandPool(activePool);poolLimit+=24;renderPool()};

async function inventoryPages(fetchPage=api){
 const all=[];let before=null;
 do{
  const r=await fetchPage("/api/inventory"+(before?"?before="+before:""));
  all.push(...(r.items||[]));
  if(r.next_cursor&&before&&Number(r.next_cursor)>=before)throw Error("Не удалось обновить страницу инвентаря");
  before=Number(r.next_cursor)||null;
 }while(before);
 return all;
}
let owned=[],invRevision=0,invLimit=24,invReady=false;
const saving=new Set();
function retryPanel(host,action){
 host.innerHTML='<div class="empty">'+(initData?'Не удалось загрузить данные. <button class="sd-btn">Повторить</button>':'Открой приложение в Telegram.')+'</div>';
 const button=host.querySelector("button");if(button)button.onclick=action;
}
async function showInventory(){
 const current=++invRevision;
 invReady=false;invLimit=24;
 $("inventory").innerHTML='<div class="empty">Обновляем инвентарь…</div>';
 $("invCount").textContent="";$("invTotals").replaceChildren();$("invMore").hidden=true;
 try{
  const data=await inventoryPages();
  if(current!==invRevision)return;
  owned=data;invReady=true;renderInventory();
 }catch{if(current===invRevision)retryPanel($("inventory"),showInventory)}
}
function renderInventory(){
 if(!invReady)return;
 const q=$("inventorySearch").value.trim().toLowerCase(),filter=$("inventoryFilter").value,sort=$("inventorySort").value;
 const items=owned.filter(x=>(filter==="all"||(filter==="favorites"?x.is_favorite:x.item_type==="skin"))&&[x.item_name,x.rarity,x.wear].join(" ").toLowerCase().includes(q));
 items.sort((a,b)=>sort==="new"?b.id-a.id:(priceOrder(a,b,sort==="low"?1:-1)||b.id-a.id));
 const priced=owned.filter(x=>x.market_price_minor>0),total=priced.reduce((sum,x)=>sum+Number(x.market_price_minor),0);
 $("invTotals").innerHTML='<div class="sd-summary"><div><small>С ценой '+priced.length+' из '+owned.length+'</small><strong>'+(total?amountLabel(total):"Нет цены")+'</strong></div><div><b>'+itemCount(owned.length)+'</b><span>♥ '+owned.filter(x=>x.is_favorite).length+' в избранном</span></div></div>';
 $("invCount").textContent=items.length?"Показано "+Math.min(invLimit,items.length)+" из "+items.length:"";
 $("invMore").hidden=items.length<=invLimit;
 const host=$("inventory");
 if(!items.length){
  host.innerHTML='<div class="empty">'+(owned.length?'Ничего не найдено':'Здесь появятся твои предметы')+'<br><button class="sd-btn">'+(owned.length?'Сбросить фильтры':'Выбрать кейс')+'</button></div>';
  host.querySelector("button").onclick=()=>{if(!owned.length)return switchTab("cases");$("inventorySearch").value="";$("inventoryFilter").value="all";renderInventory()};
  return;
 }
 host.innerHTML=items.slice(0,invLimit).map(x=>'<article class="sd-skin" style="--tier:'+tone(x.rarity)+'"><button aria-label="Избранное" class="save" aria-pressed="'+!!x.is_favorite+'" data-inv-fav="'+Number(x.id)+'" '+(saving.has(x.id)?"disabled":"")+'>'+(x.is_favorite?"♥":"♡")+'</button>'+skinArt(x)+'<strong>'+esc(x.item_name)+'</strong><span>'+esc(x.rarity)+'</span><b>'+skinPrice(x)+'</b><span>'+esc(quoteInfo(x))+'</span><button class="sd-btn" data-inv-upgrade="'+Number(x.id)+'">В апгрейд →</button></article>').join("");
 host.querySelectorAll("[data-inv-upgrade]").forEach(b=>b.onclick=()=>upgradeInventoryItem(Number(b.dataset.invUpgrade)));
 host.querySelectorAll("[data-inv-fav]").forEach(b=>b.onclick=async()=>{
  const id=Number(b.dataset.invFav);if(saving.has(id))return;
  saving.add(id);b.disabled=true;
  try{
   const r=await api("/api/inventory/"+id+"/favorite",{method:"POST",body:"{}"});
   const item=owned.find(x=>x.id===id);if(item)item.is_favorite=r.is_favorite;
  }catch{toast("Проверь избранное после обновления");void showInventory()}
  finally{saving.delete(id);renderInventory()}
 });
}
$("inventorySearch").oninput=$("inventoryFilter").onchange=$("inventorySort").onchange=()=>{invLimit=24;renderInventory()};
$("invMore").onclick=()=>{invLimit+=24;renderInventory()};
$("invRefresh").onclick=showInventory;

let playerRevision=0;
async function loadProfile(){
 const rev=++playerRevision;
 const player=tg?.initDataUnsafe?.user;
 const nick=[player?.first_name,player?.last_name].filter(Boolean).join(" ")||"Игрок";
 $("playerCard").innerHTML='<span>'+esc(Array.from(nick)[0].toUpperCase())+'</span><div><strong>'+esc(nick)+'</strong><small>'+esc(player?.username?"@"+player.username:"ShirpDrop")+'</small></div>';
 $("profileStats").innerHTML='<div class="empty">Загрузка…</div>';
 void refreshWalletBalance();
 const [details,stats]=await Promise.allSettled([api("/api/profile"),api("/api/cases/stats")]);
 if(rev!==playerRevision)return;
 if(stats.status==="fulfilled"){
  const s=stats.value;
  $("profileStats").innerHTML=[["Открыто",s.openings],["Предметов",s.owned],["Успешные апгрейды",s.successes+" / "+s.attempts]].map(([label,n])=>'<div><strong>'+esc(n)+'</strong><small>'+label+'</small></div>').join("");
 }else retryPanel($("profileStats"),loadProfile);
 const host=$("caseDropHistory");
 if(details.status!=="fulfilled"){retryPanel(host,loadProfile);return}
 const d=details.value;renderSteamConnection(d.steam);
 host.innerHTML=(d.case_drops||[]).map(x=>'<button class="sd-event" style="--tier:'+tone(x.rarity)+'" data-history-case="'+Number(x.case_id)+'">'+skinArt(x)+'<span><strong>'+esc(x.item_name)+'</strong><small>'+esc(x.case_title)+' · '+new Date(x.created_at).toLocaleDateString("ru-RU")+'</small></span><b>→</b></button>').join("")||'<div class="empty">Пока нет открытий</div>';
 host.querySelectorAll("[data-history-case]").forEach(b=>b.onclick=async()=>{
  const id=Number(b.dataset.historyCase);
  if(opening)return toast("Дождись результата открытия");
  if(!casesData.length)await loadCases();
  if(!casesData.some(c=>c.id===id))return toast("Кейс больше не доступен");
  if(!$("caseDetailPanel").hidden)$("backToCases").click();
  selectCase(id);switchTab("cases");syncBack();
 });
}
$("profileRefresh").onclick=loadProfile;
$("myUpgrades").onclick=()=>{switchTab("upgrade");$("auHistory").click()};

// Each lane stops at its own server-supplied item. Only the surrounding cards are decorative.
async function spinDrops(reel,pool,wins,cardHtml){
 const multi=wins.length>1;
 reel.className="case-reel stopping"+(multi?" multi":"");
 reel.hidden=false;
 reel.innerHTML=wins.map((win,i)=>{
  const stop=multi?15+i:38;
  const cards=Array.from({length:stop+5},(_,k)=>cardHtml(k===stop?win:pool[Math.floor(Math.random()*pool.length)],k-stop+38));
  return '<div class="sd-lane"><div class="reel-track">'+cards.join("")+'</div></div>';
 }).join("");
 const skip=$("skipSpin");
 skip.hidden=false;
 reveal(reel);
 const animations=[];
 const finish=()=>animations.forEach(a=>a.finish());
 skip.onclick=finish;
 const lanes=Array.from(reel.children,lane=>{
  const track=lane.firstElementChild,win=track.children[track.children.length-5];
  const target=()=>"translate3d("+(lane.clientWidth/2-win.offsetLeft-win.offsetWidth/2)+"px,0,0)";
  return {track,win,target};
 });
 for(const [i,{track,target}] of lanes.entries()){
  animations.push(track.animate([{transform:"translateX(0)"},{transform:target()}],
   {duration:multi?2400+230*i:3900,easing:"cubic-bezier(.12,.7,.15,1)",fill:"forwards"}));
 }
 document.addEventListener("visibilitychange",finish);
 try{await Promise.all(animations.map(a=>a.finished))}
 finally{
  document.removeEventListener("visibilitychange",finish);
  animations.forEach(a=>a.cancel());
  for(const {track,win,target} of lanes){track.style.transform=target();win.classList.add("landed")}
 }
}
