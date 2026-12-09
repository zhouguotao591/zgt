'use strict';
let token = '';
const centerScope = document.body.dataset.centerScope === '1';

async function api(path, body) {
  const endpoint = centerScope ? '/member' + path : path.replace(/^\/api\/(dashboard|orders|order)(?=\?|$)/, '/api/member/$1');
  const response = await fetch(endpoint, body ? {
    method: 'POST',
    headers: {'Content-Type':'application/json','X-PC28-Token':token},
    body: JSON.stringify(body)
  } : {});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(Error(data.error || '读取失败，请重试'), {status:response.status});
  return data;
}

function toast(message) {
  document.getElementById('mc-error').textContent = message;
}

(() => {
  const el = id => document.getElementById(id);
  const signedIn = document.body.dataset.authenticated === '1';
  const statuses = {pending:'待开奖',awaiting_result:'待补开奖',settled:'已记账',void:'已作废'};
  const amount = cents => cents == null ? '—' : (cents/100).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2})+' U';
  const rate = value => value == null ? '—' : (value*100).toFixed(2)+'%';
  const time = value => value ? new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'}).format(new Date(value)) : '—';
  let page=1, pages=1, orderSequence=0, detailSequence=0, sessionSequence=0;
  let view=['home','orders','me'].includes(location.hash.slice(1)) ? location.hash.slice(1) : 'home';
  let retry=()=>verify(true);
  let profitInterval='1h', profitSequence=0;
  let rsiPeriod=14,rsiEnabled=true;

  async function loadProfit() {
    const sequence=++profitSequence;
    el('mc-profit-status').textContent='正在读取盈利 K 线…';
    el('mc-profit-chart').replaceChildren();
    el('mc-rsi-controls')?.remove();
    el('mc-profit-detail').textContent='';
    for(const b of document.querySelectorAll('[data-profit-interval]'))b.setAttribute('aria-pressed',String(b.dataset.profitInterval===profitInterval));
    try {
      const d=await api('/api/profit-candles?interval='+profitInterval);
      if(sequence!==profitSequence)return;
      el('mc-profit-status').textContent=d.has_data?'统计截至 '+time(d.as_of):'暂无已结算盈利数据，结算后将自动生成 K 线。';
      if(!d.has_data)return;
      const rows=d.candles, width=1080, height=320, left=95, right=20, top=20, bottom=44;
      let low=Math.min(...rows.map(r=>r.low)), high=Math.max(...rows.map(r=>r.high));
      const pad=Math.max((high-low)*.1,100);low-=pad;high+=pad;
      const y=v=>top+(high-v)/(high-low)*(height-top-bottom);
      const step=(width-left-right)/rows.length;
      let rsi=window.pc28RSI(rows,rsiPeriod),activeIndex=null;
      const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
      svg.setAttribute('viewBox',`0 0 ${width} ${height}`);
      svg.setAttribute('role','group');svg.setAttribute('aria-label','累计净收益K线图，可聚焦每根K线查看详情');
      function shape(tag,attrs,text) {
        const n=document.createElementNS(svg.namespaceURI,tag);
        for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);
        if(text!=null)n.textContent=text;
        svg.append(n);return n;
      }
      for(let i=0;i<=4;i++) {
        const value=low+(high-low)*i/4, py=y(value);
        shape('line',{x1:left,x2:width-right,y1:py,y2:py,stroke:'#e2eaf2'});
        shape('text',{x:left-8,y:py+4,'text-anchor':'end',fill:'#526881','font-size':12},(value/100).toLocaleString('zh-CN',{maximumFractionDigits:2}));
      }
      rows.forEach((r,i)=>{
        const x=left+(i+.5)*step, color=r.close>r.open?'#cf3948':r.close<r.open?'#168466':'#73859a';
        shape('line',{x1:x,x2:x,y1:y(r.high),y2:y(r.low),stroke:color,'stroke-width':1.5});
        const body=shape('rect',{x:x-step*.32,y:Math.min(y(r.open),y(r.close)),width:step*.64,height:Math.max(1.5,Math.abs(y(r.open)-y(r.close))),fill:color});
        const detail=time(r.time)+' 起 · '+(r.complete?'已结束':'未收盘，实时变化')+' · 开 '+amount(r.open)+' / 高 '+amount(r.high)+' / 低 '+amount(r.low)+' / 收 '+amount(r.close)+' · 本周期净收益 '+amount(r.net)+' · '+r.draws+' 个开奖时点';
        body.setAttribute('tabindex','0');body.setAttribute('role','img');body.setAttribute('aria-label',detail);
        const title=document.createElementNS(svg.namespaceURI,'title');title.textContent=detail;body.append(title);
        for(const event of ['mouseenter','focus','click'])body.addEventListener(event,()=>{activeIndex=i;showRSI(i,detail);});
        if(i%24===0||i===rows.length-1)shape('text',{x,y:height-15,'text-anchor':'middle',fill:'#526881','font-size':11},time(r.time).slice(5,profitInterval==='1d'?10:16));
      });
      el('mc-profit-chart').replaceChildren(svg);
      const rsiLayer=shape('g',{'pointer-events':'none'}),crosshair=shape('g',{'pointer-events':'none'});
      let controls=el('mc-rsi-controls');
      if(!controls){controls=document.createElement('div');controls.id='mc-rsi-controls';el('mc-profit-chart').before(controls);}
      controls.innerHTML=`<label><input type="checkbox" data-mc-rsi ${rsiEnabled?'checked':''}>显示 RSI</label> <label>RSI周期 <input type="number" min="2" max="200" step="1" value="${rsiPeriod}" aria-label="RSI周期" data-mc-rsi-period></label> <button type="button" data-mc-zoom="out">缩小</button> <button type="button" data-mc-zoom="in">放大</button> <button type="button" data-mc-zoom="reset">重置</button><p>RSI基于已加载的收益收盘值，不是开奖预测；无下注时段收益持平，请结合订单量和暂停状态判断。少于周期+1根时显示数据不足。</p>`;
      const formatRSI=v=>v==null?'数据不足':v.toFixed(2),x=i=>left+(i+.5)*step;
      function showRSI(i,detail=''){
        const closed=rows.findLastIndex((r,j)=>j<rows.length-1&&r.complete),last=rows.length-1;
        el('mc-profit-detail').textContent=(detail||time(rows[i].time)+' · 累计净收益 '+amount(rows[i].close))+ (rsiEnabled?` · RSI(${rsiPeriod}) ${formatRSI(rsi[i])} · 当前 ${formatRSI(rsi[last])}${rows[last].complete?'':'（未收盘，实时变化）'} · 上一根收盘 ${closed<0?'数据不足':formatRSI(rsi[closed])}`:'');
        crosshair.innerHTML=activeIndex==null?'':`<line x1="${x(i)}" x2="${x(i)}" y1="20" y2="${rsiEnabled?450:276}" stroke="#8a79a8" stroke-dasharray="3 4"/>`+(rsiEnabled&&rsi[i]!=null?`<circle cx="${x(i)}" cy="${450-rsi[i]*1.1}" r="3" fill="#7854bd"/>`:'');
      }
      function updateRSI(){
        const input=controls.querySelector('[data-mc-rsi-period]'),n=Number(input.value);
        if(!Number.isInteger(n)||n<2||n>200){input.setCustomValidity('RSI周期须为2—200的整数');input.reportValidity();return;}
        input.setCustomValidity('');rsiPeriod=n;rsiEnabled=controls.querySelector('[data-mc-rsi]').checked;rsi=window.pc28RSI(rows,n);
        svg.setAttribute('viewBox',`0 0 ${width} ${rsiEnabled?480:height}`);
        rsiLayer.innerHTML=rsiEnabled?`<text x="${left}" y="326" fill="#706280" font-size="12">RSI(${n}) · 30 / 50 / 70</text>`+window.pc28RSIPlot(rsi,x,left,width-right,340,450):'';showRSI(activeIndex??rows.length-1);
      }
      controls.querySelector('[data-mc-rsi]').onchange=updateRSI;controls.querySelector('[data-mc-rsi-period]').onchange=updateRSI;
      controls.querySelector('[data-mc-rsi-period]').oninput=e=>{e.target.setCustomValidity('');if(e.target.validity.valid&&e.target.value!=='')updateRSI();};
      let zoom=1;controls.querySelectorAll('[data-mc-zoom]').forEach(b=>b.onclick=()=>{zoom=b.dataset.mcZoom==='reset'?1:Math.max(.5,Math.min(5,zoom*(b.dataset.mcZoom==='in'?1.4:1/1.4)));svg.style.width=Math.max(760,el('mc-profit-chart').clientWidth)*zoom+'px';});
      svg.addEventListener('pointermove',e=>{const rect=svg.getBoundingClientRect();activeIndex=Math.max(0,Math.min(rows.length-1,Math.round(((e.clientX-rect.left)*width/rect.width-left)/step-.5)));const r=rows[activeIndex];showRSI(activeIndex,time(r.time)+' · 开 '+amount(r.open)+' / 高 '+amount(r.high)+' / 低 '+amount(r.low)+' / 收 '+amount(r.close)+' · '+r.draws+' 个开奖时点');});
      const reset=()=>{activeIndex=null;showRSI(rows.length-1);};svg.addEventListener('pointerleave',reset);svg.addEventListener('focusout',reset);
      updateRSI();
      const last=rows[rows.length-1];
      showRSI(rows.length-1,'最新周期 '+time(last.time)+' · 累计净收益 '+amount(last.close)+' · 本周期 '+amount(last.net));
    } catch(error) {
      if(sequence!==profitSequence)return;
      el('mc-profit-status').textContent='盈利 K 线读取失败';
      failure(error,loadProfit);
    }
  }

  function node(tag, text, className) {
    const item=document.createElement(tag);
    if (text!=null) item.textContent=text;
    if (className) item.className=className;
    return item;
  }
  function fields(target, values) {
    target.replaceChildren(...values.map(([label,value])=>{
      const item=node('div',null,'mc-value');
      item.append(node('span',label),node('strong',value));
      return item;
    }));
  }
  function clearError() {
    toast('');
    el('mc-retry').hidden=true;
  }
  function expired() {
    el('mc-private').replaceChildren();
    el('mc-user').textContent='';
    location.replace('/member?auth=login'+location.hash);
  }
  function failure(error, again) {
    if (error.status===401) { expired(); return; }
    retry=again;
    toast(error.message);
    el('mc-retry').hidden=false;
  }

  async function verify(load=false) {
    const sequence=++sessionSequence;
    try {
      const session=await api('/api/session');
      if(sequence!==sessionSequence)return;
      if (session.user?.role!=='member') {expired();return;}
      token=session.token;
      el('mc-user').textContent=session.user.username;
      el('mc-identity').textContent='会员 #'+session.user.id+' · '+session.user.username+' · 已启用';
      el('mc-private').hidden=false;
      if(load)await navigate(view);
    } catch(error) {
      if(sequence!==sessionSequence)return;
      el('mc-private').hidden=true;
      failure(error,()=>verify(load));
    }
  }
  async function navigate(next) {
    view=next;
    history.replaceState(null,'','#'+view);
    for (const name of ['home','orders','me']) el('mc-'+name).hidden=name!==view;
    for (const button of document.querySelectorAll('[data-mc-view]')) button.setAttribute('aria-current',button.dataset.mcView===view?'page':'false');
    clearError();
    if(view==='home')await loadDashboard();
    if(view==='orders')await loadOrders();
  }
  async function loadDashboard() {
    loadProfit();
    try {
      const d=await api('/api/dashboard');
      const t=d.total;
      el('mc-updated').textContent='统计截至 '+time(d.as_of);
      fields(el('mc-total'),[['会员本金',amount(d.principal)],['已结算资金',amount(d.settled_funds)],
        ['累计净收益',t.settled?amount(t.net):'暂无结算'],['累计收益率',rate(d.roi)],
        ['已记账 / 待开奖',t.settled+' / '+t.pending+' 笔'],['待结算金额',amount(t.pending_amount)]]);
      el('mc-periods').replaceChildren(...d.periods.map(p=>{
        const button=node('button',null,'mc-period');
        button.type='button';
        button.append(node('span',p.days===1?'今日':'最近 '+p.days+' 天'),
          node('strong',p.settled?amount(p.net):'暂无结算'),
          node('small','期初 '+amount(p.opening)+' · 收益率 '+rate(p.roi)));
        button.onclick=()=>downstream({start:p.start,end:p.end,status:'settled'});
        return button;
      }));
      el('mc-accounts').replaceChildren(...d.accounts.map(a=>{
        const card=node('article',null,'mc-account');
        const button=node('button','查看全部订单','secondary');
        button.type='button';
        button.onclick=()=>downstream({});
        const stats=node('div',null,'mc-metrics');
        fields(stats,[['净收益',a.settled?amount(a.net):'暂无结算'],['已记账',a.settled+' 笔'],['待结算',amount(a.pending_amount)]]);
        card.append(node('h3',a.name),node('p',a.platform_name+' · '+(a.enabled?'已启用':'历史或已停用')),stats);
        if(a.id!=null)card.append(button);
        return card;
      }));
      if(!d.accounts.length) el('mc-accounts').append(node('p','暂无下单账号'));
    } catch(error) { failure(error,loadDashboard); }
  }
  function downstream(filters) {
    el('mc-filters').reset();
    el('mc-start').value=filters.start||'';
    el('mc-end').value=filters.end||'';
    el('mc-status').value=filters.status||'';
    page=1;
    navigate('orders');
  }
  async function loadOrders() {
    const sequence=++orderSequence;
    const query=new URLSearchParams({time:'draw',page,page_size:el('mc-size').value});
    for(const key of ['start','end','status']) query.set(key,el('mc-'+key).value);
    clearError();
    el('mc-order-list').replaceChildren(node('p','正在读取订单…'));
    el('mc-order-summary').replaceChildren();
    el('mc-page').textContent='';
    for(const key of ['first','prev','next','last'])el('mc-'+key).disabled=true;
    try {
      const d=await api('/api/orders?'+query);
      if(sequence!==orderSequence)return;
      page=d.page;pages=d.pages;
      const s=d.summary;
      fields(el('mc-order-summary'),[['订单笔数',s.total],['已结算投入',amount(s.invested)],['返还',amount(s.returned)],
        ['净收益',s.settled?amount(s.net):'暂无结算'],['待开奖',s.pending]]);
      renderOrders(d.rows);
      el('mc-page').textContent='第 '+page+' / '+pages+' 页';
      for(const key of ['first','prev'])el('mc-'+key).disabled=page<=1;
      for(const key of ['next','last'])el('mc-'+key).disabled=page>=pages;
    } catch(error) {
      if(sequence!==orderSequence)return;
      el('mc-order-list').replaceChildren();
      failure(error,loadOrders);
    }
  }
  function renderOrders(rows) {
    const target=el('mc-order-list');
    if(!rows.length){target.replaceChildren(node('p','没有符合条件的订单'));return;}
    const table=node('table'), head=table.createTHead().insertRow(), body=table.createTBody(), cards=node('div',null,'mc-order-cards');
    for(const label of ['期号','开奖号码','金额','净收益','开奖时间（北京时间）'])head.append(node('th',label));
    for(const r of rows) {
      const pending=['pending','awaiting_result'].includes(r.status);
      const numbers=pending?'待开奖':r.a!=null&&r.b!=null&&r.c!=null?`${r.a} + ${r.b} + ${r.c} = ${r.total}`:r.total!=null?String(r.total):'—';
      const pnl=pending?'待结算':amount(r.pnl);
      const row=body.insertRow();
      for(const value of [r.target_draw,numbers,amount(r.stake),pnl])row.append(node('td',value));
      row.append(node('td',time(r.draw_time)));
      const card=node('article',null,'mc-order-card');
      card.append(node('strong','第 '+r.target_draw+' 期'),node('span','开奖号码：'+numbers),
        node('span','金额：'+amount(r.stake)+' · 净收益：'+pnl),
        node('span','开奖时间（北京时间）：'+time(r.draw_time)));
      cards.append(card);
    }
    const wrap=node('div',null,'mc-order-table');
    wrap.append(table);
    target.replaceChildren(wrap,cards);
  }
  async function detail(id) {
    const seq=++detailSequence, dialog=el('mc-detail'), content=el('mc-detail-body');
    content.replaceChildren(node('p','正在读取订单…'));
    if(!dialog.open)dialog.showModal();
    try {
      const r=await api('/api/order?id='+id);
      if(seq!==detailSequence)return;
      const result=r.result ? (r.a==null?'':r.a+' + '+r.b+' + '+r.c+' = '+r.total+' · ')+r.result : '—';
      const grid=node('div',null,'mc-metrics');
      fields(grid,[['订单编号','#'+r.id],['期号',r.target_draw],['下单账号',r.account_name],['机器人',r.bot_name],
        ['开奖时间（北京时间）',time(r.draw_time)],['记账时间（北京时间）',time(r.settled_at)],
        ['开奖',result],['合并下单内容',r.message||r.direction],['推送金额',amount(r.stake)],['状态',statuses[r.status]||'—'],
        ['结算倍数',r.detail_count>1?'各项独立结算':r.odds_factor==null?'—':(r.odds_factor/100).toFixed(Number.isInteger(r.odds_factor)?2:3)+'×'],['返还',amount(r.credit)],['净收益',amount(r.pnl)]]);
      content.replaceChildren(grid);
      if(r.items?.length){const items=node('div');items.append(node('h3','策略及下单类型明细'));for(const item of r.items)items.append(node('p',(item.strategy_name||'历史策略')+' · '+item.direction+' '+amount(item.stake)+' · '+(statuses[item.status]||'—')+' · 净收益 '+amount(item.pnl)));content.append(items);}
      if(navigator.clipboard) {
        const copy=node('button','复制订单编号','secondary');
        copy.type='button';
        copy.onclick=async()=>{
          try { await navigator.clipboard.writeText(String(r.id));copy.textContent='已复制'; }
          catch { copy.textContent='复制失败，可手动选取编号'; }
        };
        content.append(copy);
      }
    } catch(error) {
      if(seq!==detailSequence)return;
      if(error.status===401){expired();return;}
      const button=node('button','重试','secondary');
      button.onclick=()=>detail(id);
      content.replaceChildren(node('p',error.message),button);
    }
  }
  if(!signedIn)return;
  for(const button of document.querySelectorAll('[data-profit-interval]'))button.onclick=()=>{profitInterval=button.dataset.profitInterval;loadProfit();};
  el('mc-login').hidden=true;
  el('mc-retry').onclick=()=>retry();
  for(const button of document.querySelectorAll('[data-mc-view]'))button.onclick=()=>navigate(button.dataset.mcView);
  el('mc-filters').onsubmit=e=>{e.preventDefault();page=1;loadOrders();};
  el('mc-filters').onreset=()=>{
    if(view==='orders')setTimeout(()=>{page=1;loadOrders();},0);
  };
  el('mc-size').onchange=()=>{page=1;loadOrders();};
  for(const key of ['first','prev','next','last'])el('mc-'+key).onclick=()=>{
    page={first:1,prev:page-1,next:page+1,last:pages}[key];loadOrders();
  };
  el('mc-detail').onclose=()=>{detailSequence++;};
  window.addEventListener('pagehide',()=>{el('mc-private').hidden=true;el('mc-user').textContent='';});
  window.addEventListener('pageshow',e=>{if(e.persisted)verify();});
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)verify();});
  setInterval(()=>{if(!document.hidden){verify();if(view==='home')loadDashboard();}},60000);
  verify(true);
})();
