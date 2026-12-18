'use strict';
const $=s=>document.querySelector(s), root=$('#root'), nav=$('#nav'), sheet=$('#sheet');
const tg=window.Telegram?.WebApp;
const esc=s=>String(s??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const paths=[
'M3 10L12 3L21 10V21H15V14H9V21H3Z',
'M4 7H20L16 3M20 17H4L8 21',
'M21 7H4V20H21ZM4 7V5L17 2V7M21 12H15V16H21',
'M3 21V12H7V21ZM10 21V4H14V21ZM17 21V9H21V21Z',
'M3 7H7M11 7H21M3 17H13M17 17H21M7 5H11V9H7ZM13 15H17V19H13Z',
'M20 10A8 8 0 1 0 19 17M20 4V10H14',
'M5 19L19 5M6 5H19V18','M19 5L5 19M5 6V19H18',
'M15 5L8 12L15 19','M9 5L16 12L9 19',
'M2 12Q12 -3 22 12Q12 27 2 12ZM9 12A3 3 0 1 0 15 12A3 3 0 1 0 9 12',
'M2 6L7 18L12 9L17 18L22 6'];
const icon=i=>`<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[i]}"/></svg>`;
const logo=`<span class="logo">${icon(11)}</span>`;
const tabs=['Главная','Операции','Планы','Аналитика','Настройки'];
const colors=['#29aa86','#7284ea','#eab252','#df8078','#7cb6d8','#a77bcc'];
const btn=(a,t,c='link')=>`<button type="button" class="${c}" data-a="${a}">${t}</button>`;
const title=(t,b='')=>`<div class="title"><h2>${t}</h2>${b}</div>`;
const empty=t=>`<div class="empty">${t}</div>`;
const opts=(arr,v)=>arr.map(([k,n])=>`<option value="${esc(k)}" ${String(k)===String(v)?'selected':''}>${esc(n)}</option>`).join('');
let d,page=0,hidden=false,filters={},hist,epoch=0,busy=false,timer;
const cat=id=>esc(d.categories.find(c=>c.id==id)?.name||'Без категории');
const cats=t=>d.categories.filter(c=>!t||t===c.type).map(c=>[c.id,c.name]);
const currencies=()=>d.currencies.map(c=>[c,c]);
const money=(n,c=d.currency)=>n==null?'—':(n/100).toLocaleString('ru-RU',{minimumFractionDigits:2,maximumFractionDigits:2})+' '+c;
const totals=()=>d.converted||d;
const entryCurrency=()=>d.converted?d.base:d.currency;
function exchangeNote(){
 const fx=d.converted;
 if(!fx)return '';
 const unavailable=fx.missing.length?' · Нет курса: '+fx.missing.join(', ')+'; неполные итоги не показаны.':'';
 return '<p class="note">'+esc('Оценка по текущему курсу. Исходные суммы не меняются.'+unavailable)+'</p>'+
   (fx.rates.length?'<p class="note">'+esc('ExchangeRate-API · '+fx.rates.join(' · '))+'</p>':'');
}
function toast(t){
 const el=$('#toast');el.textContent=t;el.hidden=false;clearTimeout(timer);timer=setTimeout(()=>el.hidden=true,3500);
}
async function api(body){
 const r=await fetch('/api/mini',{method:'POST',headers:{Authorization:'tma '+tg.initData,'Content-Type':'application/json'},body:JSON.stringify(body)});
 if(!r.ok)throw Error((await r.json()).error||'Обновите приложение');
 return body.action==='export'?r.blob():r.json();
}
function rows(items){
 return items.length?`<div class="list">${items.map(x=>`<button class="row" data-a="tx:${x.id}">
 <span class="avatar" style="--tone:${colors[(x.category_id||0)%6]}">${icon(x.type==='income'?7:6)}</span>
 <span class="name"><b>${esc(x.description)}</b><small>${x.created_at.slice(5,10).split('-').reverse().join('.')} · ${cat(x.category_id)}</small></span>
 <span class="sum ${x.type}">${x.type==='income'?'+':'−'}${money(x.cents,x.currency)}${x.equivalent!=null&&x.currency!==d.currency?`<small>≈ ${money(x.equivalent)}</small>`:''}</span></button>`).join('')}</div>`:empty('Операций за этот период нет');
}
function donut(){
 const shown=totals();
 if(shown.amounts.expense==null)return empty('График недоступен без курса');
 const entries=Object.entries(shown.groups).filter(([,n])=>n>0).sort((a,b)=>b[1]-a[1]);
 if(!entries.length)return empty('Здесь появятся расходы по категориям');
 if(entries.length>6)entries.push(['other',entries.splice(5).reduce((s,e)=>s+e[1],0)]);
 let end=0;
 const legend=(id,n,i)=>{
  const label=`<i class="dot" style="background:${colors[i]}"></i><span class="ellipsis">${id==='other'?'Остальные':cat(id)}</span><b>${money(n,'')}</b>`;
  return Number(id)?btn('group:'+id,label,''):`<span class="legend-item">${label}</span>`;
 };
 const parts=entries.map(([id,n],i)=>{
  const start=end;end+=100*n/shown.amounts.expense;
  return `${colors[i]} ${start}% ${end}%`;
 });
 return `<div class="box donut"><div class="ring" style="background:conic-gradient(${parts.join(',')})"><div><strong>${Math.round(entries[0][1]*100/shown.amounts.expense)}%</strong><small>топ расходов</small></div></div><div class="legend">${entries.map(([id,n],i)=>legend(id,n,i)).join('')}</div></div>`;
}
const addButtons=()=>`<div class="actions">${btn('expense',icon(6)+'Расход','primary')}${btn('income',icon(7)+'Доход','secondary')}</div>`;
function hero(){
 return `<section class="hero"><svg class="weave" viewBox="0 0 220 170" fill="none" stroke="#90d5a5">${Array.from({length:21},(_,i)=>`<path d="M0 ${i*5-15}C120 ${i*2-60} 80 ${i*7+145} 245 ${i*4+52}"/>`).join('')}</svg>
 <div class="inline hint">Баланс сейчас ${btn('eye',icon(10)+'<span class="sr">Скрыть или показать баланс</span>','eye')}</div>
 <div class="amount">${hidden?'••••':money(d.converted?d.converted.balance:(d.balances[d.currency]||0),'')}<span>${d.currency}</span></div>${addButtons()}</section>`;
}
function month(){
 const label=new Date(d.month+'-01T12:00').toLocaleString('ru',{month:'long',year:'numeric'});
 return `<div class="month">${btn('prev',icon(8)+'<span class="sr">Назад</span>','')}${btn('month',page===1&&filters.all?'Всё время':label,'')}<button data-a="next" aria-label="Вперёд" ${d.month>=d.today.slice(0,7)?'disabled':''}>${icon(9)}</button></div>`;
}
function analytics(){
 const {amounts:a,daily}=totals();
 if(a.expense==null)return title('Расходы по дням')+empty('График недоступен без курса');
 const values=Array.from({length:new Date(...d.month.split('-').map(Number),0).getDate()},(_,i)=>daily[d.month+'-'+String(i+1).padStart(2,'0')]?.expense||0);
 return title('Расходы по дням')+`<div class="box"><b id="day">За месяц · ${money(a.expense)}</b><p class="note">Нажмите на столбец, чтобы открыть расходы за день.</p><div class="chart">${values.map((v,i)=>`<button data-a="day:${i+1}" aria-label="${i+1} число, ${money(v)}" ${v?'':'disabled'} style="height:${v*100/Math.max(1,...values)}%"></button>`).join('')}</div><small class="between"><span>1</span>15<span>${values.length}</span></small>
 <p class="note">Расходы за весь прошлый месяц · ${money(a.previous_expense)}<br>Доходы · ${money(a.previous_income)}</p></div>`;
}
function summary(){
 const shown=totals(),a=shown.amounts;
 const net=a.income==null||a.expense==null?null:a.income-a.expense;
 const top=a.expense==null?empty('Рейтинг недоступен без курса'):rows(shown.top);
 return exchangeNote()+month()+`<div class="grid">${['expense','income'].map((k,i)=>`<div class="stat ${k}"><div class="inline">${icon(6+i)}${i?'Доходы':'Расходы'}</div><b>${money(a[k])}</b></div>`).join('')}</div>`+
 `<div class="between net"><span>Итог месяца</span><strong class="${net<0?'warning':'positive'}">${money(net)}</strong></div>`+
 (page?analytics():'')+`<div class="split"><div>${title('Категории',page?'':btn('tab:3','Аналитика'))+donut()}</div><div>${page?title('Крупные расходы')+top:title('Последние',btn('group:0','Все операции'))+rows(d.converted?d.converted.recent:d.recent.items)}</div></div>`;
}

function plans(){
 return month()+title('Бюджеты',btn('budget','＋ Лимит'))+
 '<p class="note">Здесь учитываются только расходы в '+d.currency+'.</p><div class="stack">'+
 (d.budgets.map(b=>{
 const v=d.groups[b.category_id]||0;
 return `<button class="box" data-a="budget:${b.id}"><div class="between"><b>${cat(b.category_id)}</b><small>${money(v,'')} из ${money(b.cents)}</small></div><div class="bar ${v>b.cents?'over':''}"><i style="width:${Math.min(100,v*100/b.cents)}%"></i></div></button>`;
 }).join('')||empty('Добавьте лимит на месяц'))+'</div>'+
 title('Накопления',btn('goal','＋ Цель'))+exchangeNote()+'<div class="list">'+
 (d.goals.map(g=>btn('save:'+g.id,`<b class="name">${esc(g.name)}</b><span class="sum">${money(g.cents,g.currency)}${d.converted&&g.currency!==d.currency?`<small>≈ ${money(d.converted.goals[g.id])}</small>`:''}</span>${icon(9)}`,'row')).join('')||empty('Создайте первую цель'))+'</div>'+
 title('Регулярные операции')+'<p class="note">Подтверждайте списания в чате с ботом.</p><div class="list">'+
 (d.recurring.map(r=>`<div class="row"><span class="name"><b>${esc(r.description)}</b><small>${r.active?esc(r.next_date):'Пауза'} · Ожидают ${r.pending}</small></span>${money(r.cents,r.currency)}</div>`).join('')||empty('Нет расписаний'))+'</div>';
}
function settings(){
 return `<div class="stack">${btn('settings','Валюта и уведомления · '+d.base,'secondary')}${btn('export','Скачать операции в Excel','secondary')}</div>`+
 ['expense','income'].map((k,i)=>title(i?'Категории доходов':'Категории расходов',btn('new:'+k,'＋ Создать'))+'<div class="list">'+cats(k).map(([id,n])=>btn('category:'+id,`<span class="name">${esc(n)}</span>${icon(9)}`,'row')).join('')+'</div>').join('');
}
function historyView(){
 return addButtons()+month()+`<form id="filters" class="filters"><input name="search" value="${esc(filters.search)}" placeholder="Поиск по описанию" maxlength="100">
 <select aria-label="Тип" name="type">${opts([['','Все типы'],['expense','Расход'],['income','Доход']],filters.type)}</select>
 <select aria-label="Категория" name="category_id">${opts([['','Все категории'],...cats()],filters.category_id)}</select>
 <button class="secondary">Найти</button></form><div id="selected"></div><div id="results"></div>`+(d.converted?'<p class="note">В истории суммы показаны в исходных валютах.</p>':'');
}
async function search(more=false){
 const serial=++epoch;
 $('#selected').innerHTML=historyStatus();
 if(!more)$('#results').innerHTML=empty('Загружаем операции…');
 const last=more&&hist.items.at(-1);
 let result;
 try{result=await api({action:'history',month:filters.all?undefined:d.month,currency:d.converted?undefined:d.currency,...filters,after:last?[last.created_at,last.id]:undefined})}
 catch(err){
  if(serial===epoch)$('#results').innerHTML=empty(esc(err.message))+btn('retry','Повторить поиск','secondary full');
  return;
 }
 if(serial!==epoch)return;
 if(last)result.items.unshift(...hist.items);
 hist=result;
 $('#results').innerHTML=rows(hist.items)+(hist.more?btn('more','Показать ещё','secondary full'):'');
}
const back=tg?.isVersionAtLeast?.('6.1')?tg.BackButton:null;
let returnPage=0;
function syncBack(){
 if(!back)return;
 if(sheet.open||page)back.show();else back.hide();
}
sheet.addEventListener('close',syncBack);
back?.onClick(()=>{
 if(busy)return;
 if(sheet.open)return sheet.close();
 click('tab',String(returnPage));
});
function historyStatus(){
 const f=filters;
 const tags=[f.day&&f.day.split('-').reverse().join('.'),f.type&& (f.type==='expense'?'Расходы':'Доходы'),f.category_id?cat(f.category_id):'',esc(f.search)].filter(Boolean);
 return tags.length||f.all?`<div class="between selection"><span>${tags.join(' · ')||'Всё время'}</span>${btn('reset','Сбросить')}</div>`:'';
}
function render(){
 syncBack();

 nav.innerHTML=tabs.map((t,i)=>`<button class="navbtn" data-a="tab:${i}" ${i===page?'aria-current="page"':''}>${icon(i)}${t}</button>`).join('');
 root.innerHTML=`<header>${page?'<h1>'+tabs[page]+'</h1>':'<div class="brand">'+logo+'Money Wealth</div>'}<div class="tools">${btn('currency',d.currency+' ⌄','chip')}${btn('refresh',icon(5)+'<span class="sr">Обновить</span>','round')}</div></header>`+
 [()=>hero()+summary(),historyView,plans,summary,settings][page]();
 if(page===1)search().catch(e=>toast(e.message));
}
async function refresh(month=d?.month,currency=d?.currency,mode=d?.converted?'converted':'native'){
 const serial=++epoch;
 const result=await api({action:'overview',month,currency,mode});
 if(serial!==epoch)return;
 d=result;render();
}
const select=(name,t,arr,v)=>`<label>${t}<select required name="${name}">${opts(arr,v)}</select></label>`;
const input=(name,t,v='',max=40)=>`<label>${t}<input required maxlength="${max}" name="${name}" value="${esc(v)}"></label>`;
const price=(v,c=d.currency)=>`<label>Сумма, ${c}<input class="price" inputmode="decimal" placeholder="0,00" required name="price" value="${v?(v/100).toFixed(2).replace('.',','):''}"></label>`;
function modal(t,fields,data,remove,submit='Сохранить'){
 sheet.innerHTML=title(t,btn('close','✕','round'))+`<form>${fields}<div class="error" role="alert"></div><button class="primary">${submit}</button></form>`+
 (remove?btn('remove','Удалить','danger'):'');
 sheet.showModal();syncBack();
 let key,previous;
 const form=sheet.querySelector('form');
 sheet.oncancel=e=>{if(busy)e.preventDefault()};
 if(remove)sheet.querySelector('[data-a=remove]').onclick=()=>modal('Подтвердите удаление','<p>Восстановить запись будет нельзя.</p>',{...data,action:remove},null,'Удалить');
 form.onsubmit=async e=>{
  e.preventDefault();if(busy)return;
  const body={...data,...Object.fromEntries(new FormData(form))};
  try{
   if(typeof data==='function'){sheet.close();await data(body);return}
   if(body.price!==undefined){
    const m=/^(\d{1,12})(?:[.,](\d{1,2}))?$/.exec(body.price.trim());
    if(!m||!(body.cents=Number(m[1]+(m[2]||'').padEnd(2,'0'))))throw Error('Введите положительную сумму, например 12,50');
    delete body.price;
   }
   if(body.category_id)body.category_id=Number(body.category_id);
   const payload=JSON.stringify(body);
   if(previous!==payload){key=crypto.randomUUID();previous=payload}
   busy=true;form.querySelector('button.primary').disabled=true;
   await api({...body,request_id:key});
   sheet.close();toast('Готово');
   if(body.action==='removeCategory')filters={};
   if(body.action==='add')filters={};
   await refresh(body.action==='add'?d.today.slice(0,7):d.month,body.action==='settings'?body.currency:d.currency);
  }catch(err){
   if(sheet.open)sheet.querySelector('.error').textContent=err.message;
   else toast('Обновите данные · '+err.message);
  }finally{busy=false;form.querySelector('button.primary').disabled=false}
 };
}
async function click(a,id){
 if(busy||a==='remove')return;
 const find=arr=>arr.find(x=>x.id==id);
 if(a==='close')return sheet.close();
 if(a==='refresh')return refresh();
 if(a==='reset'){filters={};return render()}
 if(a==='day'||a==='group'||a==='tab'){
  returnPage=a==='tab'?0:page;
  ++epoch;filters={};
  if(a==='day')filters={type:'expense',day:d.month+'-'+id.padStart(2,'0')};
  if(a==='group'&&Number(id))filters={category_id:Number(id),type:'expense'};
  page=a==='tab'?Number(id):1;
  render();window.scrollTo(0,0);return;
 }
 if(a==='retry')return search();
 if(a==='more')return search(true);
 if(a==='eye'){hidden=!hidden;return render()}
 if(a==='prev'||a==='next'){
  const date=new Date(d.month+'-01T00:00Z');date.setUTCMonth(date.getUTCMonth()+(a==='prev'?-1:1));
  delete filters.day;filters.all=false;return refresh(date.toISOString().slice(0,7));
 }
 if(a==='month')return modal('Период',`<input type="month" name="month" required min="2000-01" max="${d.today.slice(0,7)}" value="${d.month}">${page===1?select('scope','Показать',[['month','За месяц'],['all','За всё время']],'month'):''}`,v=>{delete filters.day;filters.all=v.scope==='all';return refresh(v.month)},null,'Применить');
 if(a==='currency')return modal('Валюта просмотра',(hidden?'':'<div class="list">'+Object.entries(d.balances).map(([k,v])=>`<div class="row between"><b>${esc(k)}</b><span>${esc(money(v,''))}</span></div>`).join('')+'</div>')+select('currency','Валюта итогов',currencies(),d.currency)+select('mode','Что показывать',[['converted','Все валюты по курсу'],['native','Только операции в выбранной валюте']],'converted'),v=>refresh(d.month,v.currency,v.mode),null,'Показать');
 if(['expense','income','tx','repeat'].includes(a)){
  const x=['tx','repeat'].includes(a)?find(page===1?hist.items:page===3?totals().top:(d.converted?d.converted.recent:d.recent.items)):null;
  const type=x?.type||a;
  const editing=a==='tx';
  const currency=x?.currency||entryCurrency();
  const heading=type==='income'?'Доход':'Расход';
  const extra=editing?btn('repeat:'+x.id,'Повторить сегодня','secondary full'):'';
  return modal((a==='repeat'?'Новая операция · ':'')+heading,extra+price(x?.cents,currency)+input('description','Описание',x?.description,100)+select('category_id','Категория',cats(type),x?.category_id),
   {action:editing?'edit':'add',id:editing?x.id:undefined,version:editing?x.version:undefined,type,currency},editing&&'delete',editing?'Сохранить':'Добавить');
 }
 if(a==='budget'){
  const b=find(d.budgets);
  return modal('Лимит на месяц',price(b?.cents)+(b?cat(b.category_id):select('category_id','Категория',cats('expense'))),{action:'limit',currency:d.currency,id:b?.id,category_id:b?.category_id},b&&'unlimit');
 }
 if(a==='goal')return modal('Новая цель',input('name','Название')+select('currency','Валюта',currencies(),entryCurrency()),{action:'goal'});
 if(a==='save'){
  const g=find(d.goals);
  return modal(esc(g.name),select('mode','Действие',[['add','Пополнить'],['take','Снять']])+price(null,g.currency),{action:'save',id:g.id});
 }
 if(a==='settings')return modal('Настройки',select('currency','Основная валюта',currencies(),d.base)+select('digest','Сводка',[['off','Отключена'],['daily','Ежедневно'],['weekly','Еженедельно']],d.digest),{action:'settings'});
 if(a==='category'||a==='new'){
  const c=find(d.categories);
  return modal('Категория',input('name','Название',c?.name),{action:c?'rename':'newCategory',type:c?.type||id,id:c?.id},c&&'removeCategory');
 }
 if(a==='export'){
  const link=document.createElement('a');link.href=URL.createObjectURL(await api({action:'export'}));link.download='Money-Wealth.xlsx';link.click();setTimeout(()=>URL.revokeObjectURL(link.href),30000);
 }
}
document.addEventListener('click',e=>{
 const b=e.target.closest('[data-a]');
 if(b)click(...b.dataset.a.split(':')).catch(err=>toast(err.message));
});
function filter(e){
 if(e.target.id!=='filters')return;
 e.preventDefault();const f=Object.fromEntries(new FormData(e.target));
 filters={...f,day:filters.day,all:filters.all,category_id:Number(f.category_id)};
 search().catch(err=>toast(err.message));
}
root.onsubmit=filter;
root.onchange=e=>{if(e.target.tagName==='SELECT')e.target.form.requestSubmit()};
function theme(){document.documentElement.dataset.theme=tg?.colorScheme||'light'}
theme();tg?.onEvent?.('themeChanged',theme);tg?.ready();tg?.expand();
async function start(){
 try{
  if(!tg?.initData)throw Error('Откройте приложение через /menu или команду /app в чате Telegram.');
  await refresh();
 }catch(e){
  root.innerHTML=`<div class="center">${logo}<h1>Money Wealth</h1><p>${esc(e.message)}</p></div>`;
  if(tg?.initData){$('.center').insertAdjacentHTML('beforeend','<button class="primary">Повторить</button>');$('.center button').onclick=start}
 }
}
start();
