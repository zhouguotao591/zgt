"""Loopback synthetic fixture for the actual pattern editor and backtest UI."""
import copy,json,re,tempfile
from datetime import datetime,timedelta,timezone
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlsplit,parse_qs
from pc28.config import DEFAULT
from pc28.service import Service
from pc28.custom_strategy import save
from pc28.history_backtest import prepare,execute,metadata,result_page
from pc28.follow_strategy import defaults
WEB=Path(__file__).resolve().parent.parent/'web'
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def send(self,data,kind='application/json'):
  raw=(json.dumps(data,ensure_ascii=False) if kind=='application/json' else data).encode();self.send_response(200);self.send_header('Content-Type',kind+'; charset=utf-8');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
 def do_GET(self):
  u=urlsplit(self.path);q={k:v[0] for k,v in parse_qs(u.query).items()};s=self.server.service
  if u.path=='/':
   section=re.search(r'<section id="history-backtest".*?</section>',WEB.joinpath('index.html').read_text(encoding='utf8'),re.S)[0]
   self.send('<!doctype html><meta charset="utf-8"><title>形态策略合成数据验证</title><link rel="stylesheet" href="/style.css"><link rel="stylesheet" href="/portal.css"><script src="/fixture.js" defer></script><script src="/rsi.js" defer></script><script src="/income-chart.js" defer></script><script src="/editor.js" defer></script><script src="/history-backtest.js" defer></script><main><h1>形态策略合成数据验证</h1><button id="strategy-add-pattern-alert">新增20期形态预警策略</button><button data-tab="history-backtest">历史回测</button><button id="refresh">刷新</button><p id="toast"></p><div id="strategy-catalog"></div>'+section+'</main>','text/html');return
  if u.path=='/fixture.js':
   self.send("const esc=x=>String(x??'').replace(/[&<>\"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;'}[c])),num=x=>Number(x??0).toLocaleString(),pct=x=>x==null?'—':(x*100).toFixed(2)+'%',cash=num,beijingTime=x=>x?new Date(x).toLocaleString('sv-SE',{timeZone:'Asia/Shanghai'}):'—',toast=x=>document.getElementById('toast').textContent=x;async function api(p,b){const r=await fetch(p,b===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)});const d=await r.json();if(!r.ok)throw Error(d.error);return d;}function table(id,cols,rows){document.getElementById(id).innerHTML='<table><thead><tr>'+cols.map(c=>'<th>'+esc(c[0])+'</th>').join('')+'</tr></thead><tbody>'+rows.map(r=>'<tr>'+cols.map(c=>'<td>'+(typeof c[1]==='function'?c[1](r):esc(r[c[1]]))+'</td>').join('')+'</tr>').join('')+'</tbody></table>';}window.pc28Strategies={refresh:async()=>{const d=await api('/api/history-backtests');document.getElementById('strategy-catalog').replaceChildren(...d.strategies.filter(s=>s.kind==='pattern_alert').map(s=>{const b=document.createElement('button');b.textContent=s.name+' · 历史回测';b.onclick=()=>window.pc28OpenBacktest(s.id);return b;}));}};",'text/javascript');return
  if u.path=='/editor.js':
   text=WEB.joinpath('strategies.js').read_text(encoding='utf8');begin=text.index('(()=>{');end=text.index('})();',begin)+5;self.send(text[begin:end],'text/javascript');return
  if u.path=='/api/strategy-defaults':self.send(defaults(s.cfg,'pattern_alert'));return
  if u.path=='/api/history-backtests':self.send(metadata(s));return
  if u.path=='/api/history-backtest-task':self.send(self.server.task);return
  if u.path=='/api/history-backtest-result':self.send(result_page(s.db,q['id'],q.get('page',1),q.get('page_size',20),q.get('interval','1h')));return
  if u.path.lstrip('/') in ('rsi.js','income-chart.js','history-backtest.js','style.css','portal.css'):
   self.send((WEB/u.path.lstrip('/')).read_text(encoding='utf8'),'text/javascript' if u.path.endswith('.js') else 'text/css');return
  self.send_error(404)
 def do_POST(self):
  s=self.server.service;body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
  try:
   if self.path=='/api/strategy-save':self.send(save(s,body));return
   if self.path=='/api/task':
    result=execute(s,prepare(s,body['args']));self.server.task={'status':'done','result':result};self.send({'task_id':'fixture'});return
   self.send_error(404)
  except Exception as e:self.send({'error':str(e)})
if __name__=='__main__':
 with tempfile.TemporaryDirectory() as folder:
  root=Path(folder);cfg=copy.deepcopy(DEFAULT);cfg['collector']['enabled']=False;cfg['collector']['maintenance_guard_enabled']=False;(root/'config.json').write_text(json.dumps(cfg));s=Service(root);now=datetime.now(timezone.utc)-timedelta(seconds=60)
  for i in range(300):
   total=16 if i//20%2 else 7;at=(now-timedelta(seconds=(299-i)*210)).isoformat();a=total//3
   with s.db.tx() as c:c.execute('INSERT INTO draws(id,source_time,draw_utc,numbers,a,b,c,total,size,parity,first_seen,source,raw_hash,verification) VALUES(?,?,?,\'null\',?,?,?,?,?,?,?,?,?,\'crosschecked_abc\')',(100+i,at,at,a,a,total-2*a,total,'大' if total>=14 else '小','单' if total%2 else '双',at,'fixture','fixture'))
  server=ThreadingHTTPServer(('127.0.0.1',19031),Handler);server.service=s;server.serve_forever()
