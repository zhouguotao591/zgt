'use strict';
// Wilder RSI: seed with N changes, then smooth every subsequent close.
window.pc28RSI = function(bars, period=14) {
 if(!Number.isInteger(period)||period<2||period>200)throw Error('RSI周期须为2—200的整数');
 const values=Array(bars.length).fill(null);let count=0,gain=0,loss=0,previous=null;
 for(let i=0;i<bars.length;i++){
  const close=bars[i]?.close;
  if(typeof close!=='number'||!Number.isFinite(close)){previous=null;count=0;gain=loss=0;continue;}
  if(previous===null){previous=close;continue;}
  const delta=close-previous;previous=close;const up=Math.max(delta,0),down=Math.max(-delta,0);
  if(count<period){gain+=up;loss+=down;count++;if(count<period)continue;gain/=period;loss/=period;}
  else{gain=(gain*(period-1)+up)/period;loss=(loss*(period-1)+down)/period;}
  values[i]=gain===0&&loss===0?50:loss===0?100:gain===0?0:100-100/(1+gain/loss);
 }
 return values;
};
window.pc28RSIPlot = function(values,x,left,right,top=390,bottom=500){
 const y=v=>bottom-v/100*(bottom-top);let parts=[],points=[];
 const flush=()=>{if(points.length)parts.push(`<polyline points="${points.join(' ')}" fill="none" stroke="#7854bd" stroke-width="1.8" vector-effect="non-scaling-stroke"/>`);points=[];};
 values.forEach((v,i)=>{if(v==null){flush();return;}points.push(x(i)+','+y(v));});flush();
 return `<rect x="${left}" y="${top}" width="${right-left}" height="${bottom-top}" fill="#faf8ff"/>`+[30,50,70].map(v=>`<line x1="${left}" x2="${right}" y1="${y(v)}" y2="${y(v)}" stroke="${v===50?'#a9a1b7':'#d7cdea'}" stroke-dasharray="4 4"/><text x="${left-8}" y="${y(v)+4}" text-anchor="end" font-size="11" fill="#706280">${v}</text>`).join('')+parts.join('');
};

window.pc28EMA=function(bars,period=20){if(!Number.isInteger(period)||period<2||period>200)throw Error('EMA周期须为2—200整数');let sum=0,n=0,e=null;return bars.map(b=>{const c=b?.close;if(typeof c!=='number'||!Number.isFinite(c)){sum=n=0;e=null;return null;}if(n<period){sum+=c;n++;if(n<period)return null;e=sum/period;}else e+=2/(period+1)*(c-e);return e;});};
