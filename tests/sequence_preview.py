"""Synthetic loopback UI fixture for the real sequence research panel."""
import copy,json,tempfile
from pathlib import Path
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pc28.config import DEFAULT
from pc28.db import DB
from pc28.sequence_research import Research

WEB=Path(__file__).resolve().parent.parent/'web'
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def send(self,data,kind='application/json'):
  raw=(json.dumps(data,ensure_ascii=False) if kind=='application/json' else data).encode();self.send_response(200);self.send_header('Content-Type',kind+'; charset=utf-8');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
 def do_GET(self):
  from urllib.parse import urlsplit,parse_qs
  url=urlsplit(self.path)
  if url.path=='/':
   html=WEB.joinpath('ai-admin-section.html').read_text(encoding='utf8').replace('class="tab"','class="tab active"')
   self.send('<!doctype html><meta charset="utf-8"><title>序列研究合成数据验证</title><link rel="stylesheet" href="/portal.css"><link rel="stylesheet" href="/style.css"><script src="/fixture.js" defer></script><script src="/ai-admin.js" defer></script><main><h1>合成数据验证</h1><button data-tab="admin-ai">AI概率研究</button>'+html+'</main>','text/html');return
  if url.path=='/fixture.js':
   self.send("const esc=x=>String(x??'').replace(/[&<>\"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;'}[c])),num=x=>Number(x??0).toLocaleString(),beijingTime=x=>x?new Date(x).toLocaleString('sv-SE',{timeZone:'Asia/Shanghai'}):'—',toast=alert;async function api(p,b){const r=await fetch(p,b===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)});const d=await r.json();if(!r.ok)throw Error(d.error);return d;}function table(id,cols,rows){document.getElementById(id).innerHTML='<table><thead><tr>'+cols.map(c=>'<th>'+esc(c[0])+'</th>').join('')+'</tr></thead><tbody>'+rows.map(r=>'<tr>'+cols.map(c=>'<td>'+(typeof c[1]==='function'?c[1](r):esc(r[c[1]]))+'</td>').join('')+'</tr>').join('')+'</tbody></table>';}", 'text/javascript');return
  if url.path=='/api/admin/ai-research':
   try:self.send(self.server.research.page({k:v[0] for k,v in parse_qs(url.query).items()}))
   except Exception as e:self.send_error(400,str(e))
   return
  if url.path=='/api/admin/ai':self.send({'training':{'status':'idle'},'report':None,'public':{'cards':[]}});return
  if url.path.lstrip('/') in ('ai-admin.js','portal.css','style.css'):
   self.send((WEB/url.path.lstrip('/')).read_text(encoding='utf8'),'text/javascript' if url.path.endswith('.js') else 'text/css');return
  self.send_error(404)
 def do_POST(self):
  if self.path!='/api/admin/ai-research':self.send_error(404);return
  try:self.send(self.server.research.request(json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
  except Exception as e:self.send_error(400,str(e))

if __name__=='__main__':
 with tempfile.TemporaryDirectory() as folder:
  db=DB(Path(folder)/'fixture.sqlite3');now=datetime.now(timezone.utc)
  with db.tx() as c:
   for i in range(900):
    at=(now-timedelta(seconds=(899-i)*210+5)).isoformat();total=[16,7,16,8,7,16,7][i%7];a=total//3;b=a;d=total-a-b
    c.execute('INSERT INTO draws(id,source_time,draw_utc,numbers,a,b,c,total,size,parity,first_seen,source,raw_hash) VALUES(?,?,?,\'null\',?,?,?,?,?,?,?,?,?)',(100+i,at,at,a,b,d,total,'大' if total>=14 else '小','单' if total%2 else '双',at,'fixture','fixture'))
  server=ThreadingHTTPServer(('127.0.0.1',19030),Handler);server.research=Research(SimpleNamespace(db=db,cfg=copy.deepcopy(DEFAULT)));server.serve_forever()
