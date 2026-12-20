const priceFormat=new Intl.NumberFormat("ru-RU",{maximumFractionDigits:2});
function amountLabel(minor,currency="RUB"){
 if(!(Number(minor)>0))return "Нет оценки";
 return priceFormat.format(Number(minor)/100)+" "+({RUB:"₽",EUR:"€",USD:"$"}[currency]||"₽");
}
function skinPrice(item){
 if(item.market_price_minor>0)return amountLabel(item.market_price_minor);
 const base=item.value_minor||item.demo_value_minor;
 return base>0?"≈ "+amountLabel(base):"Нет оценки";
}
function casePrice(c){
 const price=amountLabel(c.reference_price_minor,c.reference_currency||c.currency);
 return (c.reference_source==="estimate"?"≈ ":"")+price;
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
 const list=casesData.filter(c=>(!onlySaved||savedCases.has(c.id)) && (c.title+" "+(c.description||"")).toLowerCase().includes(q));
 const size=c=>Number(c.items_total??c.items?.length??0);
 if(sort==="cheap"||sort==="expensive"){
  const dir=sort==="cheap"?1:-1;
  list.sort((a,b)=>(a.reference_currency||"RUB").localeCompare(b.reference_currency||"RUB")||dir*(a.reference_price_minor-b.reference_price_minor));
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
  host.innerHTML='<div class="empty">'+(onlySaved&&!q?'Нажми ♡ на кейсе, чтобы сохранить его здесь.':'Кейсы не найдены.')+'<br><button class="buy" id="resetCases">Все кейсы</button></div>';
  $("resetCases").onclick=()=>{onlySaved=false;$("caseSearch").value="";renderCaseCards()};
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
$("savedFilter").onclick=()=>{if(casesData.length){onlySaved=!onlySaved;renderCaseCards()}};
function syncBack(){
 const back=tg?.BackButton;
 if(!back || (tg.isVersionAtLeast&&!tg.isVersionAtLeast("6.1")))return;
 if(!$("casesView").hidden&&!$("caseDetailPanel").hidden)back.show();else back.hide();
}
tg?.BackButton?.onClick?.(()=>{if(!$("casesView").hidden&&!$("caseDetailPanel").hidden)$("backToCases").click()});
function reveal(el){
 if(!$("casesView").hidden)el.scrollIntoView({block:"center",behavior:matchMedia("(prefers-reduced-motion: reduce)").matches?"instant":"smooth"});
}
