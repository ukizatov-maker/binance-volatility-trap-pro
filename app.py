import os,time,threading,statistics,concurrent.futures
from flask import Flask,jsonify,render_template_string
import requests,re
ban_until=1798678136.091
api_lock=threading.Lock()
app=Flask(__name__)
BASE='https://contract.mexc.com'
state={'rows':[],'journal':[],'status':'Запуск','done':0,'total':0,'errors':0,'updated':0,'diagnostics':[],'volatile':[]}
seen=set()
ban_until=0
def get(path,**params):
 global ban_until
 with api_lock:
  if time.time()<ban_until:raise RuntimeError('MEXC rate limit pause')
  time.sleep(.22)
  r=requests.get(BASE+path,params=params,timeout=10)
  if r.status_code in (418,429):ban_until=time.time()+300
  r.raise_for_status()
  j=r.json()
  if not j.get('success'):raise RuntimeError(str(j)[:200])
  return j['data']
def candles(s):
 now=int(time.time())
 d=get('/api/v1/contract/kline/'+s,interval='Min5',start=now-30600,end=now)
 return [[int(t)*1000,o,h,l,c,v,(int(t)+300)*1000-1] for t,o,h,l,c,v in zip(d['time'],d['open'],d['high'],d['low'],d['close'],d['vol'])]
def scan(s):
 k=candles(s)
 k=[x for x in k if x[6]<time.time()*1000][-100:]
 if len(k)<30:return []
 h=[float(x[2]) for x in k];l=[float(x[3]) for x in k];c=[float(x[4]) for x in k]
 p=c[-1]; atr=statistics.mean(max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1])) for i in range(len(c)-14,len(c)))
 out=[]
 width100=(max(h)-min(l))/min(l)*100
 if width100>=3:
  state['volatile'].append(dict(symbol=s,width=round(width100,2),price=p))
 for n in (21,100):
  if len(c)<n:continue
  hi=max(h[-n:]);lo=min(l[-n:]);width=(hi-lo)/lo*100
  if width<3:continue
  trend=abs(c[-1]-c[-n])/max(sum(abs(c[i]-c[i-1]) for i in range(len(c)-n+1,len(c))),1e-12)
  tol=min(atr*1.1,(hi-lo)*.20)
  levels=[]
  for side,arr in [('LONG',l),('SHORT',h)]:
   pivots=[arr[i] for i in range(len(c)-n+1,len(c)-1) if (arr[i]<=min(arr[i-1],arr[i+1]) if side=='LONG' else arr[i]>=max(arr[i-1],arr[i+1]))]
   for level in pivots:
    if (side=='LONG' and level<=lo+(hi-lo)*.4) or (side=='SHORT' and level>=hi-(hi-lo)*.4):levels.append((side,level,arr))
  for side,level,arr in levels:
   touches=[]
   for i in range(len(c)-n+1,len(c)-1):
    if abs(arr[i]-level)<=tol and (not touches or i-touches[-1]>=3 and any(abs(v-level)>max(tol*1.5,(hi-lo)*.12) for v in c[touches[-1]+1:i])):
     touches.append(i)
   if len(touches)<3:continue
   confirmed=(c[-1]>c[-2] and l[-1]<=level+tol) if side=='LONG' else (c[-1]<c[-2] and h[-1]>=level-tol)
   stop=level-atr*.5 if side=='LONG' else level+atr*.5
   target=hi-tol if side=='LONG' else lo+tol
   risk=abs(p-stop)+p*.0015;reward=abs(target-p)-p*.0015
   confirmed=confirmed and (p>stop if side=='LONG' else p<stop) and reward/risk>=2 and trend<=.4 and abs(p-level)<=(hi-lo)*.25
   out.append(dict(symbol=s,side=side,price=p,level=level,stop=stop,target=target,rr=round(reward/risk,2),width=round(width,2),touches=len(touches),atr=round(atr/p*100,2),confirmed=confirmed,window=n,stamp=k[-1][6],score=min(99,40+len(touches)*8+int(width)+int(confirmed)*10)))
 return [max([x for x in out if x['side']==side],key=lambda x:(x['confirmed'],x['score'])) for side in ('LONG','SHORT') if any(x['side']==side for x in out)]
def loop():
 while True:
  start=time.time()
  state['status']='Подключение к MEXC'
  print('SCAN CONNECT',flush=True)
  try:
   info=get('/api/v1/contract/detail')
   active={x['symbol'] for x in info if x.get('state')==0 and x.get('quoteCoin')=='USDT'}
   syms=[x['symbol'] for x in get('/api/v1/contract/ticker') if x['symbol'] in active and float(x.get('amount24',0))>=5000000]
   state.update(status='Сканирование',done=0,total=len(syms),errors=0,diagnostics=[],volatile=[])
   print('SCAN symbols',len(syms),flush=True)
   rows=[]
   with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
    for f in concurrent.futures.as_completed([pool.submit(scan,s) for s in syms]):
     try:rows.extend(f.result())
     except Exception as e:
      state['errors']+=1
      if len(state['diagnostics'])<10:state['diagnostics'].append(str(e))
      print('CANDLE ERROR',str(e),flush=True)
     state['done']+=1
     state['rows']=sorted(rows,key=lambda x:(x['confirmed'],x['score']),reverse=True)
   rows.sort(key=lambda x:x['score'],reverse=True)
   for x in rows:
    key=(x['symbol'],x['side'],x['stamp'])
    if x['confirmed'] and key not in seen:
     seen.add(key);state['journal'].insert(0,x)
   state['journal']=state['journal'][:500]
   if len(seen)>10000:seen.clear()
   print('SCAN END',len(rows),'volatile',len(state['volatile']),'errors',state['errors'],flush=True)
   state.update(rows=rows,updated=time.time(),status='Готово' if not state['errors'] else 'Частичные данные')
  except Exception as e:
   state.update(status='Ошибка MEXC: '+str(e),rows=[],diagnostics=[str(e)])
   print('MEXC ERROR',str(e),flush=True)
  time.sleep(max(1,30-(time.time()-start),min(300,ban_until-time.time())))
@app.route('/healthz')
def health():return 'ok'
@app.route('/api')
def api():return jsonify(state)
@app.route('/')
def home():return render_template_string("""<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>VOLATILITY TRAP PRO</title><style>body{background:#10151c;color:#e7edf4;font:15px system-ui;margin:18px}h1{font-size:23px;color:#f3ba2f}article{background:#1b2530;border:1px solid #344454;border-radius:12px;padding:15px;margin:10px 0}a{color:#f3ba2f}small{color:#aab9ca}button{background:#273646;color:white;padding:10px;border:0;border-radius:8px;margin:4px}</style><h1>MEXC VOLATILITY TRAP PRO V2.1</h1><p>5m · ≥3% · ≥3 отскока · x3 · ручная торговля</p><p id="status"></p><small>Цены закрытых свечей, не тиковые. Оценка не вероятность. Журнал текущего сеанса; при перезапуске сервера сбрасывается.</small><div><button onclick="mode='ALL';draw()">Все</button><button onclick="mode='LONG';draw()">LONG</button><button onclick="mode='SHORT';draw()">SHORT</button><button onclick="mode='J';draw()">Журнал</button></div><details open><summary>Диагностика и волатильные токены (не сигналы)</summary><pre id="diag" style="white-space:pre-wrap"></pre></details><main id="rows"></main><script>let mode='ALL',data={rows:[],journal:[]};const fmt=x=>Number(x).toPrecision(7);function draw(){document.getElementById('rows').innerHTML=(mode==='J'?data.journal:data.rows.filter(x=>mode==='ALL'||x.side===mode)).map(x=>'<article><b><a target="_blank" rel="noopener" href="https://www.mexc.com/futures/'+x.symbol+'">'+x.symbol+'</a> · <span style="color:'+(x.side==='LONG'?'#44d99a':'#ff7777')+'">'+x.side+'</span> · '+x.score+'/100</b><p>'+(x.confirmed?'Отскок подтвержден свечой':'Наблюдение — не вход')+' · '+x.touches+' касаний · '+x.width+'%</p>Цена: '+fmt(x.price)+'<br>Уровень: '+fmt(x.level)+'<br>SL: '+fmt(x.stop)+' · TP: '+fmt(x.target)+'<br>R/R: '+x.rr+' · ATR: '+x.atr+'%<br>Окно: '+x.window+' свечей</article>').join('')||'<p>Нет подходящих сигналов.</p>'}async function tick(){try{data=await(await fetch('/api',{cache:'no-store'})).json();document.getElementById('status').textContent=data.status+' · '+data.done+'/'+data.total+' · ошибок '+data.errors+' · '+(data.updated?new Date(data.updated*1000).toLocaleString('ru',{timeZone:'Europe/Minsk'}):'нет данных')+(Date.now()/1000-data.updated>90?' · данные устарели':'');document.getElementById('diag').textContent=(data.diagnostics||[]).join('\\n')+'\\n'+(data.volatile||[]).sort((a,b)=>b.width-a.width).slice(0,40).map(x=>x.symbol+' · '+x.width+'% · '+fmt(x.price)).join('\\n');draw()}catch(e){document.getElementById('status').textContent='Нет связи с сервером'}}tick();setInterval(tick,3000)</script></html>""")
worker_lock=threading.Lock()
worker=None
def ensure_worker():
 global worker
 with worker_lock:
  if worker is None or not worker.is_alive():
   print('SCANNER WORKER START',flush=True)
   worker=threading.Thread(target=loop,daemon=True)
   worker.start()
@app.before_request
def start_on_request():
 ensure_worker()
ensure_worker()
if __name__=='__main__':app.run(host='0.0.0.0',port=int(os.getenv('PORT','10000')))
