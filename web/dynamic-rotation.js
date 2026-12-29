'use strict';
(()=>{
  if(window.pc28DynamicRotationReady)return;
  const section=document.getElementById('admin-dynamic-rotation');
  if(!section)return;
  const el=id=>document.getElementById('dynamic-rotation-'+id);
  const endpoint='/api/admin/dynamic-rotation';
  let busy=false, report=null, timer=null;
  let comparison=null, patternReport=null;
  const patternNames={base:'发布版',fixed:'固定形态',ai:'AI（至少6例）',ai_conservative:'AI（至少12例）'};
  const filterNames={base:'发布版',selected:'训练入选',entry:'只过滤进场',exit:'只提前退出',
    both:'进出场联动',switch:'联动与切换',mixed:'分维度组合',retrospective:'全区间事后对照',
    anchor_a:'原方案 A · 10期切换',anchor_b:'原方案 B · 1小时过滤',
    refined:'扩池训练入选',historical:'扩池事后最优'};
  const cycleNames={base:'发布版',strict:'双周期确认',weight10:'4小时±10分',weight25:'4小时±25分',
    fallback10:'±10分·缺期回退',fallback25:'±25分·缺期回退'};
  const parameters={period:'K线期数',lookback:'支撑压力窗口',fast:'EMA快线',middle:'EMA中线',slow:'EMA慢线',
    rsi_period:'RSI周期',entry_mode:'进场模式',hour_filter:'小时趋势条件',rsi_min:'RSI下限',rsi_max:'RSI上限',
    exit_rsi:'退出RSI',stop_atr:'ATR退出倍数',entry_score:'进场评分',exit_score:'出场评分',
    margin:'轮换领先分数',confirm:'确认根数',min_hold:'最短持有根数',max_hold:'最长持有根数',cooldown:'冷却根数',
    exit_overbought:'超买回落退出',momentum_weight:'动能权重',edge_window:'近期收益窗口',
    edge_weight:'近期收益权重',edge_entry:'近期收益进场下限',edge_exit:'近期收益退出下限',exit_hourly_weak:'小时趋势转弱退出'};
  const modes={breakout:'突破',pullback:'回踩',reversal:'底部反转',mixed:'组合形态',trend:'趋势',up:'上行',not_down:'非下行',off:'关闭',
    recent:'近期优先',balanced:'均衡',stable:'稳定优先',medium:'中期优先',long:'长期优先',strict:'严格',relaxed:'宽松',
    fast:'短期优先',recent_500:'500期优先',persistent:'持续正收益',adaptive:'适应动能变化',short:'短期正收益',
    roi:'收益率',net:'净收益',both:'收益率及净收益',shadow:'影子策略',held:'本次持有期',
    consistency:'多周期一致性',hit_weighted:'命中率加权',acceleration:'近期动能增强',conservative:'样本量置信修正',
    long_confirmed:'中长期确认',high_hit:'较高命中率',reference:'沿用原参考规则',positive:'参考规则近期收益为正'};
  const policyLabels={step:'评估间隔（期）',ranking:'历史评分权重',quality:'候选资格',trial_blocks:'影子验证轮数',
    trial_min:'验证最低笔数',trial_win:'验证最低命中率',trial_margin:'验证收益率领先门槛',
    rank_margin:'切换评分差',hold_blocks:'最短保持轮数',pause_window:'暂停观察期数',pause_roi:'暂停收益率阈值',
    promotion:'候选切换指标',recheck:'验证结束重新核验候选资格',pause_source:'暂停收益数据来源',cooldown:'暂停后冷却轮数',pool_limit:'候选池上限',
    trial_patience:'样本不足最长延长轮数',trial_net:'验证最低净收益U',loss_limit:'本轮止损U',take_profit:'本轮止盈U',max_active_blocks:'最长保持轮数',
    short:'短期观察期数',long:'长期观察期数',weight:'短期评分权重',metric:'规则评分指标',min_orders:'最少观察笔数',
    min_roi:'规则最低收益率',require_long:'要求长期正收益',margin:'规则切换分差',hold:'最短保持轮数',confirm:'切换确认轮数',leaf_count:'可切换规则组数',
    fallback:'无信号时处理方式',fill_idle:'原参考规则补位',risk_weight:'历史回撤惩罚权重',
    portfolio_stop:'模拟组合回撤暂停额（U）',risk_cooldown:'回撤暂停轮数'};
  function fmt(value){return typeof value==='number'?num(value):value===null?'关闭':typeof value==='boolean'?(value?'开启':'关闭'):(modes[value]||value);}
  function pctValue(value){return value==null?'—':(value*100).toFixed(2)+'%';}
  function drawChart(){
    if(!report||!report.equity.length||section.offsetWidth===0)return;
    const canvas=el('chart'), w=canvas.clientWidth, h=320, ratio=window.devicePixelRatio||1;
    if(!w)return;
    canvas.width=w*ratio;canvas.height=h*ratio;
    const ctx=canvas.getContext('2d');ctx.scale(ratio,ratio);
    const data=report.equity, all=data.flatMap(p=>[p.dynamic,p.fixed]);
    const max=Math.max(0,...all), min=Math.min(0,...all), span=Math.max(1,max-min);
    const pad={left:76,right:24,top:14,bottom:38};
    const x=i=>pad.left+(w-pad.left-pad.right)*i/Math.max(1,data.length-1);
    const y=v=>pad.top+(h-pad.top-pad.bottom)*(max-v)/span;
    ctx.font='11px sans-serif';ctx.fillStyle='#66758a';ctx.strokeStyle='#dbe4ee';
    for(let i=0;i<=4;i++){
      const value=max-span*i/4, yy=y(value);
      ctx.beginPath();ctx.moveTo(pad.left,yy);ctx.lineTo(w-pad.right,yy);ctx.stroke();
      ctx.fillText(num(Math.round(value)),4,yy+4);
    }
    for(const [key,color] of [['dynamic','#1664c5'],['fixed','#c06821']]){
      ctx.strokeStyle=color;ctx.lineWidth=2;ctx.beginPath();
      data.forEach((p,i)=>{if(i)ctx.lineTo(x(i),y(p[key]));else ctx.moveTo(x(i),y(p[key]));});ctx.stroke();
    }
    ctx.fillStyle='#66758a';ctx.fillText(data[0].draw,pad.left,h-12);
    ctx.textAlign='right';ctx.fillText(data.at(-1).draw,w-pad.right,h-12);
  }
  function render(r){
    report=r;el('result').hidden=false;
    const search=r.policy_search?.locked_search||r.policy_search;
    el('scope').textContent='已核验 '+num(r.source_draws)+' 期 · 候选 '+num(r.candidates)+' 组'+(search?' · 选参规则 '+num(search.tested)+' 组':'')+' · 截至 '+r.cutoff+' 期 · 固定每笔 '+r.stake+' U';
    el('validation').textContent=r.policy_search?
      (r.recent_target_met?'近期三个选参窗口达到收益与命中率对照目标':'近期三个选参窗口尚未全部达到对照目标')+
      (r.reference_policies?' · '+(r.improved_previous?'三个窗口均超过上轮动态版本':'部分窗口尚未超过上轮动态版本'):'')+
      ' · 规则锁定截止 '+r.policy_search.fit_cutoff+' 期 · '+(r.forward?'锁定后新增 '+num(r.forward.draws)+' 期':'等待锁定后的新开奖'):
      '滚动研究结果';
    const rows=[];
    for(const [key,window] of Object.entries(r.windows)){
      const versions=[['动态参数',window.dynamic],['固定参数',window.fixed]];
      if(window.previous_dynamic)versions.splice(1,0,['上轮动态',window.previous_dynamic]);
      for(const [name,metric] of versions){
        rows.push({range:key+'期（实际'+num(window.draws)+'期）',name,...metric});
      }
    }
    const versions=[['动态参数',r.overall.dynamic],['固定参数',r.overall.fixed]];
    if(r.overall.previous_dynamic)versions.splice(1,0,['上轮动态',r.overall.previous_dynamic]);
    for(const [name,metric] of versions){
      rows.push({range:'全验证区间 '+num(r.overall.draws)+'期',name,...metric});
    }
    table('dynamic-rotation-table',[['区间','range'],['方法','name'],['模拟笔数','orders'],['命中','wins'],
      ['命中率',x=>pctValue(x.win_rate)],['净收益U',x=>cash(x.net)],['投入收益率',x=>pctValue(x.roi)],['最大回撤U',x=>num(x.max_drawdown)]],rows);
    if(r.forward){
      table('dynamic-rotation-forward',[['规则锁定后','name'],['模拟笔数','orders'],['命中率',x=>pctValue(x.win_rate)],
        ['净收益U',x=>cash(x.net)],['最大回撤U',x=>num(x.max_drawdown)]],
        [{name:'动态参数',...r.forward.dynamic},{name:'固定参数',...r.forward.fixed}]);
    }else{
      el('forward').textContent='';
    }
    table('dynamic-rotation-bases',[['策略','name'],['模拟笔数','orders'],['命中率',x=>pctValue(x.win_rate)],
      ['净收益U',x=>cash(x.net)],['最大回撤U',x=>num(x.max_drawdown)]],
      Object.entries(r.overall.six_baselines).map(([name,v])=>({name,...v})));
    el('current').replaceChildren();
    const guard=r.portfolio_rule;
    el('portfolio').textContent=guard?('组合回撤控制 · 每 '+guard.step+' 期评估 · 回撤阈值 '+num(guard.threshold)+' U · '+(guard.mode==='reduce'?'降低至单维度':'暂停组合')+' · 冷却 '+guard.cooldown+' 轮'):'组合使用各维度独立风控规则';
    for(const [axis,models] of Object.entries(r.current)){
      const box=document.createElement('article');box.className='sc-card';
      const title=document.createElement('h4');title.textContent=axis;box.append(title);
      if(r.policies?.[axis]){
        const details=document.createElement('details');const title=document.createElement('summary');
        title.textContent='当前自动选参与切换规则';details.append(title);
        const dl=document.createElement('dl'),policy=r.policies[axis];
        const values=policy.type==='regime'?{...policy.rule,leaf_count:policy.leaves.length}:policy;
        for(const [key,value] of Object.entries(values)){
          const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=policyLabels[key]||key;
          dd.textContent=fmt(value);dl.append(dt,dd);
        }
        details.append(dl);box.append(details);
      }
      for(const [label,model] of [['当前动态',models.active],['待验证候选',models.candidate],['固定对照',models.fixed]]){
        const details=document.createElement('details');const summary=document.createElement('summary');
        summary.textContent=label+(model?' · 参数组 '+(model.id+1):' · 暂无');details.append(summary);
        if(model){
          const dl=document.createElement('dl');
          for(const [key,value] of Object.entries(model.params)){const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=parameters[key]||key;dd.textContent=fmt(value);dl.append(dt,dd);}
          details.append(dl);details.open=label==='当前动态';
        }
        box.append(details);
      }
      el('current').append(box);
    }
    table('dynamic-rotation-log',[['截止期号','cutoff'],['下一期','next_draw'],['维度','axis'],
      ['当前参数',x=>x.active==null?'暂停':x.active+1],['候选参数',x=>x.candidate==null?'—':x.candidate+1],['原因','reason']],
      r.adjustments.slice(-30).reverse());
    el('note').textContent=r.note;
    drawChart();
  }
  function renderStability(r){
    el('stability').hidden=!r;
    if(!r)return;
    el('stability-note').textContent='截止 '+r.cutoff+' 期 · 候选 '+num(r.candidates)+' 组 · 稳定性规则 '+num(r.policy_search.tested)+' 组 · '+(r.improved_previous?'达到近期及长期综合目标':'尚未同时达到近期及长期综合目标');
    const rows=[];
    for(const [window,value] of Object.entries(r.windows)){
      for(const [name,metric] of [['稳定性候选',value.dynamic],['对照动态版',value.previous_dynamic]]){
        rows.push({scope:window==='overall'?'全验证区间':window+'期',name,...metric});
      }
    }
    table('dynamic-rotation-stability-table',[['区间','scope'],['方案','name'],['笔数','orders'],['命中率',x=>pctValue(x.win_rate)],
      ['净收益U',x=>cash(x.net)],['最大回撤U',x=>num(x.max_drawdown)]],rows);
  }
  function renderComparison(data){
    el('comparison').hidden=!data;
    if(!data)return;
    const range=el('range');
    if(comparison?.created!==data.created){
      comparison=data;
      range.replaceChildren();
      for(const [key,info] of Object.entries(data.ranges)){
        const label=key==='overall'?'长期':key==='forward'?'发布版锁定后':'最近'+key+'期';
        range.add(new Option(label+' · '+num(info.draws)+'期',key));
      }
      range.value='overall';
    }
    const label=item=>item.modes.map(m=>cycleNames[m]).join(' / ');
    const best=data.combinations[data.selected];
    const scope=data.ranges[range.value];
    el('dual-note').textContent='固定每笔100U · 截至 '+data.cutoff+' 期 · '+Object.keys(data.combinations).length+
      '组组合，顺序为大小 / 单双。筛选截止 '+data.fit_cutoff+' 期，留出最近10000期对照。筛选结果 '+label(best)+
      '。发布版锁定于 '+data.release_cutoff+' 期。所选区间4小时指标就绪 '+num(scope.ready)+' / '+num(scope.draws)+
      ' 期。缺期回退方案在4小时指标不足时沿用原信号，其余双周期方案暂停。';
    const rows=[];
    const view=el('view').value;
    if(view==='independent'){
      for(const [key,mode] of Object.entries(data.independent||{})){
        for(const [strategy,metric] of Object.entries(mode[range.value])){
          rows.push({name:key==='base'?'固定20期对照':cycleNames[key],strategy,...metric});
        }
      }
    }else{
      for(const [key,item] of Object.entries(data.combinations)){
        const metric=item.windows[range.value];
        const name=label(item)+(key===data.selected?'（筛选结果）':item.qualified===false?'（筛选笔数不足）':'');
        if(view==='portfolio')rows.push({name,...metric});
        else if(key===data.selected||item.modes[0]===item.modes[1]){
          for(const [strategy,value] of Object.entries(metric.strategies)){
            rows.push({name,strategy,...value});
          }
        }
      }
    }
    const columns=[['方案','name']];
    if(view!=='portfolio')columns.push(['策略','strategy']);
    table('dynamic-rotation-dual-table',[...columns,['模拟笔数','orders'],['命中率',x=>pctValue(x.win_rate)],
      ['净收益U',x=>cash(x.net)],['投入回报率',x=>pctValue(x.roi)],['最大回撤U',x=>num(x.max_drawdown)]],rows);
  }
  el('range').onchange=el('view').onchange=()=>renderComparison(comparison);
  function renderPatterns(data){
    el('pattern-panel').hidden=!data;
    if(!data)return;
    const range=el('pattern-range'), view=el('pattern-view').value;
    if(patternReport?.created!==data.created){
      patternReport=data;
      range.replaceChildren();
      for(const [key,info] of Object.entries(data.ranges)){
        const title=key==='overall'?'长期':key==='forward'?'发布版锁定后':'最近'+key+'期';
        range.add(new Option(title+' · '+num(info.draws)+'期',key));
      }
      range.value='overall';
      const records=Object.entries(data.events).flatMap(([mode,events])=>
        events.map(event=>({...event,mode:patternNames[mode]}))).sort((a,b)=>b.draw-a.draw);
      table('dynamic-rotation-pattern-log',[['期号','draw'],['方案','mode'],['策略','strategy'],['动作','action'],
        ['形态或原因','reason'],['周期',r=>r.interval==='1h'?'1小时':r.interval?'20期':'—'],
        ['评分',r=>r.score??'—'],['历史样本',r=>r.samples||'—'],['持有上限（期）',r=>r.duration??'—']],records);
    }
    const name=key=>data.combinations[key].modes.map(m=>patternNames[m]).join(' / ');
    el('pattern-note').textContent='固定每笔100U · 截至 '+data.cutoff+' 期 · 大小 / 单双分别选择。'+
      '训练截止 '+data.fit_cutoff+' 期，留出最近10000期对照。训练入选 '+name(data.selected)+
      '，验证后建议保留 '+name(data.recommended)+'。AI 按过去10000期内已结算的同类形态选择5、10或20期持有上限。';
    const rows=[];
    const showFilters=view==='filters' && data.filters;
    el('filter-note').hidden=el('filter-rules').hidden=!showFilters;
    if(showFilters){
      const f=data.filters;
      const extra=f.refinement;
      el('filter-note').textContent='基础回放 '+num(f.tested)+' 组。'+(extra?'围绕原方案 A、B 扩展 '+num(extra.pool)+
        ' 组分维度参数，交叉回放 '+num(extra.tested)+' 组，其中 '+num(extra.training_pairs)+' 组参与训练筛选。':'')+
        '训练只用截止期之前的数据。事后最优使用全部区间排名，需用新增开奖验证。样本不足时沿用原信号。';
      const rules=[];
      for(const [key,item] of Object.entries(f.results)){
        rows.push({name:filterNames[key],...item.windows[range.value]});
        item.rules.forEach((rule,i)=>rules.push({name:filterNames[key],axis:i?'单双':'大小',...rule}));
      }
      table('dynamic-rotation-filter-table',[['方案','name'],['维度','axis'],
        ['周期',r=>r.interval||'发布版'],['样本来源',r=>r.source==='release'?'发布版订单':r.source?'影子收益':'—'],
        ['历史窗口',r=>r.history??'—'],['观察期',r=>r.horizon||'逐笔'],['最少样本',r=>r.minimum??'—'],
        ['进场下限',r=>r.entry??'关闭'],['退出下限',r=>r.exit??'关闭'],['连续转弱',r=>r.persistence>1?r.persistence:'—'],
        ['切换分差',r=>r.margin||'关闭'],['确认根数',r=>r.margin?r.confirm:'—'],
        ['止损U',r=>r.stop_loss||'关闭'],['持有上限（期）',r=>r.max_hold||'关闭']],rules);
    }else if(view==='independent'){
      for(const [mode,windows] of Object.entries(data.independent)){
        for(const [strategy,metric] of Object.entries(windows[range.value])){
          rows.push({name:patternNames[mode],strategy,...metric});
        }
      }
    }else{
      for(const [key,item] of Object.entries(data.combinations)){
        const label=name(key)+(key===data.selected?'（训练入选）':item.qualified?'':'（训练笔数不足）');
        const metric=item.windows[range.value];
        if(view==='portfolio')rows.push({name:label,...metric});
        else for(const [strategy,value] of Object.entries(metric.strategies)){
          rows.push({name:label,strategy,...value});
        }
      }
    }
    const columns=[['方案','name']];
    if(view==='strategies'||view==='independent')columns.push(['策略','strategy']);
    table('dynamic-rotation-pattern-table',[...columns,['模拟笔数','orders'],['命中率',x=>pctValue(x.win_rate)],
      ['净收益U',x=>cash(x.net)],['投入回报率',x=>pctValue(x.roi)],['最大回撤U',x=>num(x.max_drawdown)]],rows);
  }
  el('pattern-range').onchange=el('pattern-view').onchange=()=>renderPatterns(patternReport);
  const watchStart=el('start'), watchFocus=el('watch-focus'), watchMode=el('watch-mode');
  const startKey='pc28.dynamicRotation.start';
  let start=localStorage.getItem(startKey)||beijingTime(Date.now()).slice(0,10)+'T00:00';
  let watchInterval='1h', watchId=0, lastWatch=null;
  watchStart.value=start;
  const amount=v=>v==null?'—':(v>0?'+':'')+num(v)+' U';
  const periodName=k=>k==='1h'?'1小时':'5期';
  function renderWatch(data){
    el('watch-data').hidden=false;
    el('watch-status').textContent='起点 '+beijingTime(data.start)+' · 首期 '+data.first+' · 截至 '+data.last+
      ' 期 '+beijingTime(data.latest)+' · '+(data.pause||'下一期 '+data.next+' · '+beijingTime(data.planned));
    const metrics=data.overall;
    el('watch-rule').textContent=(data.mode==='best'?'扩池最优组合 · 3524114 期锁定。大小用 1 小时形态过滤，单双用 5 期形态过滤和切换。':'发布版 · 3520039 期锁定。按动态选参和组合风控回放。')+
      ' 每笔 100U，起点只重置收益，保留之前的策略状态。';
    const summary=[['大小 · 下一期',data.axes[0].join('、')||'暂不进场'],
      ['单双 · 下一期',data.axes[1].join('、')||'暂不进场'],['组合净收益',amount(metrics.net)]];
    el('watch-summary').innerHTML=summary.map(([label,value])=>'<div><small>'+esc(label)+'</small><strong>'+
      esc(value)+'</strong></div>').join('');
    const row=(label,value)=>'<span class="watch-row"><span>'+esc(label)+'</span><b>'+esc(value)+'</b></span>';
    el('watch-cards').innerHTML=data.cards.map(card=>{
      const l=card.levels;
      const tone=['推荐进场','模拟持有'].includes(card.status)?'active':['暂停','退出'].includes(card.status)?'off':'';
      const info=(card.entry!=null?row(card.exit_amount==null?'模拟进场':'上次进场',amount(card.entry)):'')+
        (card.exit_amount!=null?row('最近退出',amount(card.exit_amount)):'')+
        (l?row('突破参考 ≥',amount(l.breakout))+row('支撑失守 <',amount(l.support)):'')+
        (l?.risk_level!=null&&card.weak!=null?row('转弱回撤参考 ≤',amount(l.risk_level)):'');
      return '<button type="button" data-watch-name="'+esc(card.name)+'" aria-pressed="'+(data.focus===card.name)+'">'+
        '<span class="watch-title"><b>'+esc(card.name)+'</b><span class="watch-status '+tone+'">'+esc(card.status)+'</span></span>'+
        row('当前净收益',amount(card.current))+
        (l?row(periodName(card.interval)+'已收盘',amount(l.closed)):'')+
        '<span class="watch-info">'+esc(card.pattern)+' · '+esc(card.reason)+'</span>'+info+
        (data.mode==='best'?row('评分 / 进场下限', (card.score==null?'样本不足':num(card.score))+' / '+card.entry_score)+
        row('退出门槛', '低于 '+card.exit_score+' 分且转弱或连续两根'):'')+'</button>';
    }).join('');
    const selected=data.cards.find(c=>c.name===data.focus);
    el('watch-caption').textContent=selected?'单策略独立模拟 · 进出标记来自 AI 组合选择':
      '组合实际模拟 '+num(metrics.orders)+' 笔 · 命中率 '+pctValue(metrics.win_rate)+' · 最大回撤 '+num(metrics.max_drawdown)+' U';
    const thresholds=[];
    if(selected?.levels&&selected.entry==null){
      thresholds.push({name:'突破',value:selected.levels.breakout},{name:'支撑',value:selected.levels.support,exit:true});
    }else if(selected?.entry!=null){
      thresholds.push({name:'进场',value:selected.entry});
      if(selected.exit_amount!=null)thresholds.push({name:'退出',value:selected.exit_amount,exit:true});
      else if(selected.levels)thresholds.push({name:'支撑',value:selected.levels.support,exit:true});
    }
    const chart=el('watch-chart');
    chart.innerHTML=window.pc28IncomeChart(data.candles,data.interval,'暂无收益记录',false,true,{markers:data.markers,thresholds});
    const scroll=chart.querySelector('.hb-k-scroll');
    if(scroll)requestAnimationFrame(()=>{scroll.scrollLeft=scroll.scrollWidth;});
  }
  async function updateWatch(force=false){
    if(!force&&el('watch').dataset.loading==='1')return;
    const current=++watchId;
    el('watch').dataset.loading='1';
    try{
      const query=new URLSearchParams({watch:'1',start,interval:watchInterval,focus:watchFocus.value,mode:watchMode.value});
      const data=await api(endpoint+'?'+query);
      if(current!==watchId)return;
      const key=[data.start,data.last,data.planned,data.pause,data.interval,data.focus,data.mode].join('|');
      if(key!==lastWatch||force){
        renderWatch(data);
        lastWatch=key;
      }
      localStorage.setItem(startKey,start);
    }catch(error){
      if(current===watchId){
        el('watch-status').textContent=error.message;
        el('watch-data').hidden=true;
        lastWatch=null;
      }
    }finally{
      if(current===watchId)el('watch').dataset.loading='0';
    }
  }
  el('apply-start').onclick=()=>{
    if(!watchStart.value){watchStart.focus();return;}
    start=watchStart.value;
    updateWatch(true);
  };
  el('refresh-watch').onclick=()=>updateWatch(true);
  watchFocus.onchange=()=>updateWatch(true);
  watchMode.onchange=()=>{watchFocus.value='portfolio';updateWatch(true);};
  el('watch-cards').onclick=event=>{
    const card=event.target.closest('[data-watch-name]');
    if(card){
      watchFocus.value=card.dataset.watchName;
      watchInterval=['大','小','大小跟随'].includes(watchFocus.value)?'1h':'5p';
      updateWatch(true);
    }
  };
  el('watch-chart').onclick=event=>{
    const button=event.target.closest('[data-k-interval]');
    if(button){watchInterval=button.dataset.kInterval;updateWatch(true);}
  };
  async function refresh(){
    if(busy)return;busy=true;
    try{
      const data=await api(endpoint);
      el('auto').checked=data.auto;
      el('run').disabled=data.state.status==='running';
      el('release').hidden=!data.release_profile;
      el('release').disabled=data.state.status==='running';
      el('release-note').hidden=!data.release_profile;
      if(data.release_profile)el('release-note').textContent='已发布锁定规则 · '+num(data.release_profile.candidates)+' 组候选 · 选参截止 '+data.release_profile.fit_cutoff+' 期 · 独立模拟验证中';
      const running=data.state.status==='running';
      el('dual').hidden=!data.release_profile;
      el('dual').disabled=running;
      el('patterns').hidden=!data.release_profile;
      el('patterns').disabled=running;
      el('progress').hidden=!running;
      el('progress').value=data.state.total?Math.round(data.state.completed/data.state.total*100):0;
      el('status').textContent=running?(data.state.phase==='refine_size'?'正在细化大小参数 ':
        data.state.phase==='refine_parity'?'正在细化单双参数 ':
        data.state.phase==='refine_pairs'?'正在回放扩展组合 ':
        data.state.phase==='filter'?'正在测试形态进出场规则 ':
        data.state.phase==='filter_pairs'?'正在组合大小与单双规则 ':
        data.state.phase==='patterns'?'正在识别K线形态和回放策略 ':
        data.state.phase==='dual'?'正在生成双周期策略轨迹 ':
        data.state.phase==='dual_replay'?'正在回放双周期选参规则 ':data.state.phase==='refinements'?'正在细化领先规则 ':
        data.state.phase==='policies'?'正在评估自动选参与切换规则 ':'正在生成候选模拟轨迹 ')+data.state.completed+'/'+data.state.total:
        data.state.status==='error'?'研究失败：'+data.state.error:
        data.report?'最近研究 '+beijingTime(data.report.created)+' · '+(data.report.validation_status==='candidate'?'达到研究验证门槛':'继续独立模拟验证'):'尚未运行研究';
      if(data.report&&data.report.created!==report?.created)render(data.report);
      renderStability(data.stability_research);
      if(data.dual_cycle?.created!==comparison?.created)renderComparison(data.dual_cycle);
      if(data.patterns?.created!==patternReport?.created)renderPatterns(data.patterns);
    }catch(error){el('status').textContent=error.message;}
    finally{busy=false;}
  }
  el('run').onclick=async()=>{el('run').disabled=true;try{await api(endpoint,{action:'run'});await refresh();}catch(error){el('status').textContent=error.message;el('run').disabled=false;}};
  el('release').onclick=async()=>{el('release').disabled=true;try{await api(endpoint,{action:'published'});await refresh();}catch(error){el('status').textContent=error.message;el('release').disabled=false;}};
  for(const action of ['dual','patterns']){
    el(action).onclick=async()=>{
      el(action).disabled=true;
      try{await api(endpoint,{action});await refresh();}
      catch(error){el('status').textContent=error.message;el(action).disabled=false;}
    };
  }
  el('auto').onchange=async()=>{try{await api(endpoint,{action:'auto',enabled:el('auto').checked});await refresh();}catch(error){el('status').textContent=error.message;el('auto').checked=!el('auto').checked;}};
  document.querySelector('[data-tab="admin-dynamic-rotation"]').addEventListener('click',()=>{
    refresh();requestAnimationFrame(drawChart);
    updateWatch();
    if(!section.dataset.watchTimer)section.dataset.watchTimer=setInterval(()=>{
      if(section.classList.contains('active'))updateWatch();
    },15000);
    if(!timer)timer=setInterval(()=>{if(section.classList.contains('active'))refresh();},3000);
  });
  window.addEventListener('resize',drawChart);
  window.pc28DynamicRotationReady=true;
})();
