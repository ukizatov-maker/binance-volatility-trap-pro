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
     if rows:state['rows']=sorted(rows,key=lambda x:(x['confirmed'],x['score']),reverse=True)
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
def api():return jsonify(state),200,{'Cache-Control':'no-store'}
@app.route('/')
def home():return render_template_string("""<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>MEXC TRAP PRO</title><style>
*{box-sizing:border-box}body{margin:0;background:#080f19;color:#e8f2ff;font:14px system-ui}main{max-width:1100px;margin:auto;padding:18px}header{border-bottom:1px solid #244153;padding:20px 0}h1{font-size:24px;margin:6px 0;color:#59e4db}small{color:#9aaec2}.grid{display:grid;grid-template-columns:repeat(2,1fr);gap:10px;margin:16px 0}.tile,article,details{background:#111e2c;border:1px solid #244153;border-radius:14px;padding:14px}.num{font-size:28px;font-weight:700;display:block;margin-top:6px}button{border:1px solid #31526a;border-radius:9px;background:#172b3e;color:#d9f0ff;padding:10px;cursor:pointer}button.active{background:#17645e}nav{display:flex;gap:6px;flex-wrap:wrap;margin:14px 0}article{margin:10px 0}a{color:#69d9ff;text-decoration:none}progress{width:100%;accent-color:#4ddacb}table{width:100%;border-collapse:collapse}td,th{text-align:left;padding:8px 3px;border-bottom:1px solid #244153}pre{white-space:pre-wrap;overflow-wrap:anywhere}.long{color:#45e4a2}.short{color:#ff8495}.muted{color:#9aaec2}.warn{color:#ffd078}h2{font-size:17px}input{width:100%;background:#0a1420;color:white;border:1px solid #31526a;padding:10px;border-radius:8px}@media(min-width:700px){.grid{grid-template-columns:repeat(4,1fr)}#rows{display:grid;grid-template-columns:repeat(2,1fr);gap:10px}}
</style><main><header><small>MARKET INTELLIGENCE / MEXC FUTURES</small><h1>VOLATILITY TRAP PRO 3.1</h1><small>5m · амплитуда ≥3% · 3 отскока · ручная торговля · x3</small></header><p id="status" class="warn">Подключение…</p><progress id="progress" max="1" value="0"></progress><div class="grid"><div class="tile">Проверено<span class="num" id="count">—</span></div><div class="tile">Волатильные<span class="num" id="vol">—</span></div><div class="tile long">LONG<span class="num" id="long">—</span></div><div class="tile short">SHORT<span class="num" id="short">—</span></div></div><nav id="nav"><button onclick="choose('ALL',this)" class="active">Все уровни</button><button onclick="choose('LONG',this)">LONG</button><button onclick="choose('SHORT',this)">SHORT</button><button onclick="choose('V',this)">Волатильность</button><button onclick="choose('J',this)">Журнал</button></nav><input id="search" placeholder="Поиск токена" oninput="draw()"><section id="rows">{% for x in snapshot.rows %}<article><b>{{x.symbol}} · {{x.side}}</b><p>{{x.touches}} касаний · {{x.width}}% · {{'Подтверждение' if x.confirmed else 'Наблюдение'}}</p>Цена {{x.price}} · Уровень {{x.level}} · SL {{x.stop}} · TP {{x.target}}</article>{% else %}<article>Сервер: {{snapshot.status}} · {{snapshot.done}}/{{snapshot.total}}. <a href='/'>Обновить</a></article>{% endfor %}</section><details open><summary>Диагностика источника данных</summary><pre id="diag"></pre></details><p class="muted">Котировки закрытых свечей. Журнал в памяти сервера. Оценка не вероятность прибыли. Плечо x3 — расчетное, сделки не открываются.</p></main><script>
let mode='ALL',data={rows:[],journal:[],volatile:[]};const $=x=>document.getElementById(x),fmt=x=>Number(x).toPrecision(7);function choose(m,b){mode=m;document.querySelectorAll('nav button').forEach(x=>x.classList.remove('active'));b.classList.add('active');draw()}function draw(){let q=$('search').value.toUpperCase(),arr=(mode==='V'?data.volatile:mode==='J'?data.journal:data.rows.filter(x=>mode==='ALL'||x.side===mode)).filter(x=>x.symbol.includes(q));$('rows').innerHTML=arr.map(x=>mode==='V'?'<article><b>'+x.symbol+'</b><p>Амплитуда '+x.width+'% · '+fmt(x.price)+'</p><small>Не торговый сигнал</small></article>':'<article><b><a href="https://www.mexc.com/futures/'+x.symbol+'" target="_blank" rel="noopener">'+x.symbol+'</a> · <span class="'+x.side.toLowerCase()+'">'+x.side+'</span></b><p class="'+(x.confirmed?'long':'warn')+'">'+(x.confirmed?'Подтвержденный отскок':'Наблюдение — не вход')+'</p><progress max="100" value="'+x.score+'"></progress><p>'+x.touches+' касаний · диапазон '+x.width+'% · ATR '+x.atr+'%</p><table><tr><td>Цена</td><td>'+fmt(x.price)+'</td></tr><tr><td>Уровень</td><td>'+fmt(x.level)+'</td></tr><tr><td>SL</td><td>'+fmt(x.stop)+'</td></tr><tr><td>TP</td><td>'+fmt(x.target)+'</td></tr><tr><td>R/R</td><td>'+x.rr+'</td></tr></table></article>').join('')||'<article>Нет результатов в этой категории. Проверьте статус источника данных и прогресс.</article>'}async function tick(){try{data=await(await fetch('/api?t='+Date.now(),{cache:'no-store'})).json();$('status').textContent=data.status+' · ошибок '+data.errors+(data.updated?' · '+new Date(data.updated*1000).toLocaleString('ru',{timeZone:'Europe/Minsk'}):' · нет завершенного цикла');$('progress').max=Math.max(1,data.total);$('progress').value=data.done;$('count').textContent=data.done+'/'+data.total;$('vol').textContent=data.volatile.length;$('long').textContent=data.rows.filter(x=>x.side==='LONG').length;$('short').textContent=data.rows.filter(x=>x.side==='SHORT').length;$('diag').textContent=(data.diagnostics||[]).join('\\n')||'Ошибки не зарегистрированы';draw()}catch(e){$('status').textContent='Ошибка связи: '+e.message}}tick();setInterval(tick,3000)</script></html>""",snapshot=state)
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
