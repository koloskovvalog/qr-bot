// One in-flight attempt. A stale catalog or suggestion response cannot change the confirmed pair.
const arena=(()=>{
 const dlg=$("auDialog"),body=$("auBody"),go=$("auGo"),msg=$("auMessage");
 let source=null,target=null,inventory=[],busy=false,version=0,phase="idle",timer;
 const score=x=>Number(x.demo_value_minor||x.value_minor||0);
 const points=x=>priceFormat.format(score(x)/100)+" б.";
 const fmt=n=>Number(n).toFixed(2).replace(".",",");
 const odds=(a,b)=>Math.max(1,Math.min(7500,Math.floor((15000*score(a)+score(b))/(2*score(b)))));
 const name=x=>x.item_name||x.name;
 const click=(id,fn)=>$(id).onclick=fn;
 const query=async(path,payload)=>{
  const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),25000);
  try{return await api(path,{signal:controller.signal,...(payload?{method:"POST",body:JSON.stringify(payload)}:{})})}
  finally{clearTimeout(timeout)}
 };
 function art(x){
  const symbol=x?"◇":"+";
  return '<span class="au-art">'+(x?.image_url?'<img src="'+esc(x.image_url)+'" alt="" loading="lazy" decoding="async" onerror="this.parentElement.textContent=\'◇\'">':symbol)+'</span>';
 }
 function card(x,label){
  return '<span class="au-tag">'+esc(label)+'</span>'+art(x)+'<span class="au-item-name">'+(x?esc(name(x)):"Выбрать")+'</span><span class="au-meta">'+(x?points(x)+' · '+skinPrice(x):'—')+'</span>';
 }
 function show(title,html){
  clearTimeout(timer);version++;
  $("auTitle").textContent=title;body.innerHTML=html;
  if(!dlg.open)dlg.showModal();
  dlg.scrollTop=0;
 }
 function close(){clearTimeout(timer);version++;dlg.close()}
 click("auClose",close);
 dlg.oncancel=e=>{e.preventDefault();close()};
 dlg.onclick=e=>{if(e.target===dlg){const r=dlg.getBoundingClientRect();if(e.clientY<r.top||e.clientY>r.bottom)close()}};
 function status(text){msg.textContent=text}
 function render(text){
  const maxed=source&&score(source)>=80000;
  const valid=source&&target&&score(target)>score(source);
  const pct=valid?odds(source,target)/100:0;
  $("auSource").innerHTML=card(source,"МОЙ ПРЕДМЕТ");
  $("auTarget").innerHTML=card(target,"ЦЕЛЬ");
  $("auCaption").textContent="ШАНС УСПЕХА";
  $("auChance").textContent=valid?fmt(pct)+"%":"—";
  $("auRatio").textContent=valid?"×"+fmt(score(target)/score(source)):source?"Выбери цель":"Инвентарь";
  $("auDial").style.setProperty("--pct",pct+"%");
  $("auNeedle").style.transform="rotate(0deg)";
  $("auControls").hidden=!!maxed||source?.item_type==="case";
  document.querySelectorAll("#auControls button,#auSource,#auTarget").forEach(b=>b.disabled=busy);
  if(maxed)$("auTarget").disabled=true;
  go.disabled=busy;
  go.textContent=busy?"Загрузка…":maxed?"Сменить предмет":!source?(inventory.length?"Выбрать предмет":"К кейсам"):valid?"Улучшить · "+fmt(pct)+"%":"Выбрать цель";
  status(text||(valid?"При любой попытке исходный предмет расходуется.":source?"Выбери цель вручную или подбери ближайший шанс.":"Сначала выбери предмет из инвентаря."));
 }
 function resetPreset(){document.querySelectorAll("#auControls button").forEach(b=>b.classList.remove("chosen"))}
 async function start(id){
  if(busy)return;
  if(phase==="result"&&id===undefined)return;
  phase="idle";busy=true;
  const previous=id||source?.id;
  version++;resetPreset();source=target=null;
  render("Обновляем инвентарь…");
  try{
   if(!initData)throw Error("Открой ShirpDrop через Telegram.");
   inventory=await inventoryPages(query);
   source=inventory.find(x=>x.id===previous)||(!id&&inventory.find(x=>score(x)<80000))||(!id&&inventory[0])||null;
   busy=false;
   render(!inventory.length?"Инвентарь пуст. Открой бесплатный кейс.":!source?"Предмет уже использован или недоступен.":score(source)>=80000?"У предмета максимальный уровень. Выбери другой.":"");
  }catch(e){busy=false;inventory=[];phase="error";render(e.message);go.textContent="Повторить загрузку"}
 }
 function pickSource(){
  if(!inventory.length){if(phase==="error")start();else switchTab("cases");return}
  show("Мои предметы",'<input type="search" id="auFind" placeholder="Поиск по инвентарю" aria-label="Поиск по инвентарю"><div class="sd-tools"><select id="sourceOrder" aria-label="Порядок предметов"><option value="recent">По умолчанию</option><option value="low">Меньше баллов</option><option value="high">Больше баллов</option></select><button id="sourceFav" aria-pressed="false">♥ Избранное</button></div><div id="auCount"></div><div class="au-grid" id="auList"></div><button id="sourceMore" hidden>Показать ещё</button>');
  let limit=40;
  function draw(){
   const fav=$("sourceFav").getAttribute("aria-pressed")==="true",order=$("sourceOrder").value;
   const list=inventory.filter(x=>(!fav||x.is_favorite)&&name(x).toLowerCase().includes($("auFind").value.toLowerCase().trim()));
   if(order!=="recent")list.sort((a,b)=>(score(a)-score(b))*(order==="low"?1:-1));
   $("sourceMore").hidden=list.length<=limit;
   $("auCount").textContent="Найдено "+list.length+" из "+inventory.length;
   $("auList").innerHTML=list.slice(0,limit).map((x,i)=>'<button data-src="'+i+'">'+card(x,x.is_favorite?"♥ ИЗБРАННОЕ":x.item_type==="case"?"КЕЙС":"СКИН")+'</button>').join("");
   body.querySelectorAll("[data-src]").forEach(b=>b.onclick=()=>{
    source=list[b.dataset.src];target=null;resetPreset();close();render(score(source)>=80000?"Это максимальный уровень. Выбери другой предмет.":"");
   });
  }
  $("auFind").oninput=$("sourceOrder").onchange=()=>{limit=40;draw()};
  $("sourceMore").onclick=()=>{limit+=40;draw()};
  $("sourceFav").onclick=()=>{
   const btn=$("sourceFav");
   btn.setAttribute("aria-pressed",String(btn.getAttribute("aria-pressed")!=="true"));
   limit=40;draw();
  };
  draw();
 }
 function pickTarget(){
  if(!source)return pickSource();
  show("Выбрать цель","");
  body.append($("auFilters").content.cloneNode(true));
  const list=$("auList"),count=$("auCount"),more=$("auMore"),isCase=source.item_type==="case";
  let page=0;
  if(isCase)$("auFiltersMore").hidden=true;
  async function fetchPage(reset){
   const rev=++version;
   if(reset){page=0;list.replaceChildren()}
   more.hidden=true;count.textContent="Загружаем цели…";
   const min=Math.max(score(source)+1,Math.round(Number($("upgradeMinPrice").value)*100));
   const max=Math.round(Number($("upgradeMaxPrice").value||100000)*100);
   if(max<min){count.textContent="Верхняя граница должна быть выше баллов исходного предмета.";return}
   const q=$("auQuery").value.trim();
   const params=new URLSearchParams({q,page,limit:40,demo_min:min,demo_max:max,sort:$("auOrder").value,
    wear:$("upgradeWear").value,rarity:$("upgradeRarity").value,stattrak:+$("upgradeStatTrak").checked,souvenir:+$("upgradeSouvenir").checked});
   try{
    const d=await query(isCase?"/api/cs2/catalog?kind=cases&limit=160":"/api/cs2/skins?"+params);
    if(rev!==version||!dlg.open)return;
    const items=(d.items||[]).filter(x=>score(x)>=min&&score(x)<=max&&(!isCase||name(x).toLowerCase().includes(q.toLowerCase())));
    for(const x of items){
     const b=document.createElement("button");
     b.innerHTML=card(x,fmt(odds(source,x)/100)+"% · ×"+fmt(score(x)/score(source)));
     b.onclick=()=>{target=x;resetPreset();close();render()};
     list.append(b);
    }
    page++;more.hidden=!d.has_more||isCase;more.textContent="Показать ещё";
    count.textContent=list.childElementCount?"Показано "+list.childElementCount+" из "+(isCase?items.length:d.total??items.length):"Подходящих целей нет. Измени фильтры или исходный предмет.";
   }catch(e){if(rev===version){count.textContent=e.message;more.hidden=false;more.textContent="Повторить"}}
  }
  more.onclick=()=>fetchPage(false);
  body.querySelectorAll("input,select").forEach(el=>el.oninput=()=>{
   version++;clearTimeout(timer);list.replaceChildren();more.hidden=true;count.textContent="Ищем…";timer=setTimeout(()=>fetchPage(true),220);
  });
  click("auReset",()=>{clearTimeout(timer);pickTarget()});
  fetchPage(true);
 }
 async function preset(mode,value,btn){
  if(!source)return pickSource();
  if(!Number.isFinite(value)||(mode==="chance"?value<0.1||value>=75:value<1.01||value>500)){
   $("auWarning").textContent=mode==="chance"?"Укажи шанс от 0,1 до 74,99%.":"Укажи множитель от 1,01 до 500.";return;
  }
  close();busy=true;target=null;resetPreset();btn?.classList.add("chosen");render("Подбираем ближайшую цель…");
  try{
   const d=await query("/api/upgrades/suggest",{source_inventory_id:source.id,item_type:"skin",mode,value});
   target=d.item;busy=false;
   render("Запрос "+(mode==="chance"?fmt(value)+"%":"×"+fmt(value))+" · найдено ×"+fmt(score(target)/score(source))+" с шансом "+fmt(odds(source,target)/100)+"%.");
  }catch(e){busy=false;resetPreset();render(e.message)}
 }
 document.querySelectorAll("[data-factor],[data-odds]").forEach(b=>b.onclick=()=>preset(b.dataset.factor?"multiplier":"chance",Number(b.dataset.factor||b.dataset.odds),b));
 click("auCustom",()=>{
  if(!source)return pickSource();
  show("Свой подбор",'<div class="au-fields"><select id="auType" aria-label="Тип"><option value="multiplier">Множитель</option><option value="chance">Шанс, %</option></select><input id="auValue" inputmode="decimal" aria-label="Значение" value="2"></div><p class="au-copy" id="auWarning">Подберём ближайший доступный вариант.</p><button class="au-main" id="auApply">Подобрать</button>');
  click("auApply",()=>preset($("auType").value,Number($("auValue").value.replace(",",".")),$("auCustom")));
 });
 async function history(){
  show("История попыток",'<p class="au-copy">Загружаем историю…</p>');
  const rev=version;
  try{
   const d=await query("/api/upgrades/history");
   if(rev!==version)return;
   body.innerHTML=d.items.map(x=>'<div class="au-event"><b class="'+(x.success?"au-win":"au-loss")+'">'+(x.success?"Успех":"Неудача")+' · '+fmt(x.chance_percent)+'%</b><span>'+esc(x.source_name)+' → '+esc(x.target_name)+'</span><small class="au-meta">'+new Date(x.created_at).toLocaleString("ru-RU")+' · Выпало '+fmt(x.roll_percent)+'%</small></div>').join("")||'<p class="au-copy">Здесь будут последние 50 попыток.</p>';
  }catch(e){if(rev===version)body.textContent=e.message}
 }
 click("auHistory",history);
 click("auHelp",()=>show("Как работает апгрейд",'<p class="au-copy">У каждого предмета есть баллы редкости. Цель должна стоить больше баллов. Шанс равен 75% × баллы предмета / баллы цели. Например, при 50 и 120 баллах шанс равен 31,25%.</p><p class="au-copy">Зелёный сектор означает успех. Сервер выбирает число от 0 до 99,99%. Если оно меньше шанса, ты получаешь цель. В обоих случаях исходный предмет расходуется.</p><p class="au-copy">Цены в ₽ справочные, ≈ означает оценку. Все предметы виртуальные. Денег и вывода в Steam нет.</p>'));
 function confirmAttempt(){
  show("Подтверди апгрейд",'<div class="au-event"><b>'+esc(name(source))+' → '+esc(name(target))+'</b><span class="au-win">Шанс '+fmt(odds(source,target)/100)+'%</span></div><p class="au-copy">Исходный предмет исчезнет из инвентаря. При успехе ты получишь выбранную цель, при неудаче — ничего.'+(source.is_favorite?' Этот предмет в избранном.':'')+'</p><button class="au-main" id="auConfirm">Подтвердить</button><button id="auCancel" style="width:100%;margin-top:8px">Отмена</button>');
  click("auCancel",close);click("auConfirm",attempt);
 }
 async function attempt(){
  if(busy||!dlg.open)return;
  close();busy=true;phase="spinning";render("Получаем результат…");
  go.textContent="Апгрейд…";
  const pointer=$("auNeedle");
  try{
   const d=await query("/api/upgrades/attempt",{source_inventory_id:source.id,target_id:target.id,item_type:source.item_type,expected_bps:odds(source,target)});
   if(typeof d.success!=="boolean"||!Number.isFinite(d.roll_percent))throw Error("Проверь историю попыток.");
   const angle=d.roll_percent*3.6;
   if(!$("auFast").checked&&!matchMedia("(prefers-reduced-motion: reduce)").matches&&pointer.animate&&!$("upgradeView").hidden){
    status("Зелёный сектор — успех");
    const anim=pointer.animate([{transform:"rotate(0deg)"},{transform:"rotate("+(1440+angle)+"deg)"}],{duration:3200,easing:"cubic-bezier(.15,.72,.16,1)"});
    await anim.finished.catch(()=>{});
   }
   pointer.style.transform="rotate("+angle+"deg)";
   $("auCaption").textContent=d.success?"УСПЕХ":"НЕУДАЧА";
   $("auRatio").textContent="Выпало "+fmt(d.roll_percent)+"%";
   status(d.success?name(target)+" добавлен в инвентарь.":"Предмет использован. Цель не получена.");
   if(!$("inventoryView").hidden)void showInventory();
   if(!$("profileView").hidden)void loadProfile();
   try{if(!$("upgradeView").hidden&&tg?.isVersionAtLeast?.("6.1"))tg.HapticFeedback?.notificationOccurred(d.success?"success":"warning")}catch{}
  }catch(e){
   status((e.name==="AbortError"||e instanceof TypeError?"Связь прервалась.":e.message)+" Проверь историю и инвентарь перед новой попыткой.");
  }finally{
   phase="result";busy=false;go.disabled=false;go.textContent="Новый выбор";
   $("auControls").hidden=true;
  }
 }
 click("auSource",pickSource);click("auTarget",pickTarget);
 go.onclick=()=>{
  if(busy)return;
  if(phase==="result"||phase==="error"){source=null;start(null);return}
  if(!source||score(source)>=80000)return pickSource();
  if(!target)return pickTarget();
  confirmAttempt();
 };
 return {start};
})();
function upgradeInventoryItem(id){if(!id)return;switchTab("upgrade",id)}
