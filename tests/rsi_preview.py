"""Loopback-only synthetic UI fixture; never reads accounts or sends orders."""
import json,math
from pathlib import Path
from datetime import datetime,timedelta,timezone
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer

ROOT=Path(__file__).resolve().parent.parent/'web'
end=datetime.now(timezone.utc).replace(minute=0,second=0,microsecond=0)
bars=[];close=0
for i in range(120):
 start=close;close+=round(100*math.sin(i/4)+40*math.cos(i/11)) if i<110 else 0
 bars.append(dict(time=(end-timedelta(hours=119-i)).isoformat(),open=start,high=max(start,close)+5,low=min(start,close)-5,close=close,orders=int(i<110),draws=int(i<110),net=close-start,complete=i<119))
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def do_GET(self):
  path=self.path.split('?')[0];content_type='text/html; charset=utf-8'
  if path=='/':
   data='''<!doctype html><html lang="zh"><meta charset="utf-8"><title>RSI synthetic preview</title><link rel="stylesheet" href="/portal.css"><style>body{font:14px sans-serif;margin:20px}.muted{color:#61758c}</style><script src="/rsi.js" defer></script><script src="/income-chart.js" defer></script><script src="/fixture.js" defer></script><h1>RSI模拟数据验证</h1><a href="/member">会员图表验证</a><div id="chart"></div></html>'''
  elif path=='/member':data=ROOT.joinpath('member-center.html').read_text(encoding='utf8').replace('data-authenticated="0"','data-authenticated="1"')
  elif path=='/fixture.js':
   content_type='text/javascript; charset=utf-8'
   data="const esc=x=>String(x).replace(/[&<>\"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;'}[c]));const num=x=>Number(x).toFixed(2),cash=num,beijingTime=x=>new Date(x).toISOString().replace('T',' ').slice(0,19);document.getElementById('chart').innerHTML=window.pc28IncomeChart("+json.dumps(bars)+",'1h','暂无数据');"
  elif path.startswith('/api/'):
   content_type='application/json'
   if 'session' in path:obj={'token':'fixture','user':{'id':1,'username':'rsi_fixture','role':'member'}}
   elif 'profit-candles' in path:obj={'candles':bars,'has_data':True,'as_of':end.isoformat()}
   else:obj={'total':{'settled':110,'pending':0,'net':close,'pending_amount':0},'principal':100000,'settled_funds':100000+close,'roi':close/100000,'periods':[],'accounts':[],'as_of':end.isoformat()}
   data=json.dumps(obj)
  elif path.lstrip('/') in ('rsi.js','income-chart.js','portal.css','style.css','tools.css','member-auth.css','member-center.css','member-center.js'):
   data=(ROOT/path.lstrip('/')).read_text(encoding='utf8');content_type='text/javascript; charset=utf-8' if path.endswith('.js') else 'text/css; charset=utf-8'
  else:self.send_error(404);return
  raw=data.encode();self.send_response(200);self.send_header('Content-Type',content_type);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
if __name__=='__main__':ThreadingHTTPServer(('127.0.0.1',19029),Handler).serve_forever()
