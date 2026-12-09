"""Fill missing draw IDs from the existing work history source; require full Keno."""
import json
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit, urlencode
from pc28.config import load
from pc28.db import DB
from pc28.collector import fetch
from pc28.ingest import archive_response, work_records
from pc28.model import utcnow

root = Path(__file__).resolve().parents[1]
cfg = load(root)
db = DB(root / cfg['database'])
config = cfg['collector']
gaps = db.gaps(100000)
targets = {i for g in gaps for i in range(g['first_missing'], g['last_missing'] + 1)}
report = {'created': utcnow(), 'before_gaps': gaps, 'inserted': 0, 'conflicts': 0, 'missing_raw': [], 'pages': []}
parts = urlsplit(config['work_fallback_url'])
base = urlunsplit((parts.scheme, parts.netloc, '/bff/market/history', '', ''))
try:
 for page in range(1, 101):
  if not targets: break
  url = base + '?' + urlencode({'page': page, 'pageSize': 200})
  body = fetch(url, {**config, 'proxy': config.get('work_fallback_proxy', '')})
  proof = archive_response(root, body)
  items = json.loads(body)['items']
  if not items: break
  ids = [int(d['drawNbr']) for d in items]
  if ids != sorted(set(ids), reverse=True): raise ValueError('History IDs are not unique descending')
  if report['pages'] and max(ids) >= report['pages'][-1]['first']: raise ValueError('History pagination did not advance')
  records = []
  for item in items:
   if int(item['drawNbr']) not in targets: continue
   if item.get('kenoNbrs') is None:
    report['missing_raw'].append(int(item['drawNbr']))
    continue
   records.extend(work_records(json.dumps({'data': item}).encode(), config))
  result = db.import_records(sorted(records, key=lambda r: r['id']), url)
  report['inserted'] += result['inserted']
  report['conflicts'] += result['conflicts']
  targets -= {r['id'] for r in db.query('SELECT id FROM draws WHERE id BETWEEN ? AND ?', (min(ids), max(ids)))}
  report['pages'].append({'page': page, 'first': min(ids), 'last': max(ids), **result, **proof})
  print(json.dumps({'page': page, 'range': [min(ids), max(ids)], **result, 'remaining': len(targets)}), flush=True)
  if min(ids) <= min(targets, default=min(ids)): break
except Exception as exc:
 report['error'] = str(exc)
finally:
 report['after_gaps'] = db.gaps(100000)
 report['remaining'] = sum(g['count'] for g in report['after_gaps'])
 path = root / 'data/exports/history-work-fill-latest.json'
 path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
 db.log_job('history_work_fill', 'ok' if not report['remaining'] and not report['conflicts'] else 'incomplete', report)
 print(json.dumps({'inserted': report['inserted'], 'remaining': report['remaining'], 'conflicts': report['conflicts'], 'error': report.get('error'), 'report': str(path)}), flush=True)
