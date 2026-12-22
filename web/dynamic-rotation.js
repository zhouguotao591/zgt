'use strict';
(()=>{
  if(window.pc28DynamicRotationReady)return;
  const section=document.getElementById('admin-dynamic-rotation');
  if(!section)return;
  const el=id=>document.getElementById('dynamic-rotation-'+id);
  const endpoint='/api/admin/dynamic-rotation';
  let busy=false, report=null, timer=null;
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
      el('progress').hidden=!running;
      el('progress').value=data.state.total?Math.round(data.state.completed/data.state.total*100):0;
      el('status').textContent=running?(data.state.phase==='refinements'?'正在细化领先规则 ':
        data.state.phase==='policies'?'正在评估自动选参与切换规则 ':'正在生成候选模拟轨迹 ')+data.state.completed+'/'+data.state.total:
        data.state.status==='error'?'研究失败：'+data.state.error:
        data.report?'最近研究 '+beijingTime(data.report.created)+' · '+(data.report.validation_status==='candidate'?'达到研究验证门槛':'继续独立模拟验证'):'尚未运行研究';
      if(data.report&&data.report.created!==report?.created)render(data.report);
      renderStability(data.stability_research);
    }catch(error){el('status').textContent=error.message;}
    finally{busy=false;}
  }
  el('run').onclick=async()=>{el('run').disabled=true;try{await api(endpoint,{action:'run'});await refresh();}catch(error){el('status').textContent=error.message;el('run').disabled=false;}};
  el('release').onclick=async()=>{el('release').disabled=true;try{await api(endpoint,{action:'published'});await refresh();}catch(error){el('status').textContent=error.message;el('release').disabled=false;}};
  el('auto').onchange=async()=>{try{await api(endpoint,{action:'auto',enabled:el('auto').checked});await refresh();}catch(error){el('status').textContent=error.message;el('auto').checked=!el('auto').checked;}};
  document.querySelector('[data-tab="admin-dynamic-rotation"]').addEventListener('click',()=>{
    refresh();requestAnimationFrame(drawChart);
    if(!timer)timer=setInterval(()=>{if(section.classList.contains('active'))refresh();},3000);
  });
  window.addEventListener('resize',drawChart);
  window.pc28DynamicRotationReady=true;
})();
