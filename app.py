from flask import Flask, jsonify, request
import requests, os, time, math, threading, statistics
from collections import defaultdict
lock=threading.Lock()
meta={}
history={}
steps={}
series={}
forecast_log={}


def contract_size(s):
 if s not in meta:
  d=get('detail?symbol='+s)
  if isinstance(d,list): d=next(x for x in d if x['symbol']==s)
  meta[s]=float(d['contractSize'])
 return meta[s]
def zones(levels,p,size,side,step):
 groups=defaultdict(float)
 for price,qty in levels:
  k=math.floor(price/step)
  groups[k]+=price*qty*size
 return [{'price':k*step,'low':k*step,'high':(k+1)*step,'usdt':v,'distance':(k*step/p-1)*100} for k,v in sorted(groups.items(),key=lambda x:x[1],reverse=True)[:12]]
app=Flask(__name__)
BASE='https://contract.mexc.com/api/v1/contract/'
def get(path):
 r=requests.get(BASE+path,timeout=10); r.raise_for_status(); j=r.json()
 if not j.get('success'): raise ValueError(str(j))
 return j['data']
@app.get('/healthz')
@app.get('/health')
def health(): return 'OK'
@app.get('/api/tickers')
def tickers():
 try:
  m=float(request.args.get('min',1000000))
  return jsonify(sorted([{'symbol':x['symbol'],'price':x['lastPrice'],'volume':x.get('amount24',0)} for x in get('ticker') if x['symbol'].endswith('_USDT') and float(x.get('amount24',0))>=m],key=lambda x:float(x['volume']),reverse=True))
 except Exception as e: return jsonify(error=str(e)),502
@app.get('/api/price')
def live_price():
 try:
  s=request.args.get('symbol','').upper()
  if not s.endswith('_USDT') or not s.replace('_','').isalnum(): return jsonify(error='Invalid symbol'),400
  t=get('ticker?symbol='+s)
  if isinstance(t,list): t=next(x for x in t if x['symbol']==s)
  p=float(t['lastPrice'])
  if not math.isfinite(p) or p<=0: raise ValueError('Invalid price')
  return jsonify(symbol=s,price=p,time=time.time())
 except Exception as e: return jsonify(error=str(e)),502
@app.get('/api/analyze')
def analyze():
 try:
  s=request.args.get('symbol','MAGMA_USDT').strip().upper().replace('/','_').replace('-','_')
  if not s.endswith('_USDT'): s=s[:-4]+'_USDT' if s.endswith('USDT') else s+'_USDT'
  if not s.replace('_','').isalnum(): raise ValueError('Invalid symbol')
  d=get('depth/'+s+'?limit=100'); t=get('ticker?symbol='+s); t=next(x for x in t if x['symbol']==s) if isinstance(t,list) else t; p=float(t['lastPrice']); size=contract_size(s)
  if p<=0 or size<=0: raise ValueError('Invalid price or contract size')
  bids=sorted([(float(x[0]),float(x[1])) for x in d['bids']],key=lambda x:x[0],reverse=True)
  asks=sorted([(float(x[0]),float(x[1])) for x in d['asks']])
  b=sum(x*y for x,y in bids if x>=p*.99); a=sum(x*y for x,y in asks if x<=p*1.01)
  trades=get('deals/'+s+'?limit=100')
  buy=sum(float(x['p'])*float(x['v']) for x in trades if x['T']==1); sell=sum(float(x['p'])*float(x['v']) for x in trades if x['T']==2)
  imbalance=(b-a)/max(b+a,1e-12); flow=(buy-sell)/max(buy+sell,1e-12)
  score=.25*imbalance+.75*flow
  with lock:
   step=steps.setdefault(s,10**math.floor(math.log10(p*.0025))*max(1,round(p*.0025/10**math.floor(math.log10(p*.0025)))))
  bz=zones(bids,p,size,'bid',step); az=zones(asks,p,size,'ask',step)
  now=time.time()
  with lock:
   prev=history.get(s)
   history[s]=(now,bids,asks)
   if len(history)>300: history.pop(next(iter(history)))
  with lock:
   seq=series.setdefault(s,[])
   if not seq or now-seq[-1]['time']>=8:
    seq.append(dict(time=now,price=p,oi=float(t.get('holdVol') or 0),flow=flow,imbalance=imbalance,bids=bz,asks=az))
   del seq[:-480]
   if len(series)>150: series.pop(next(iter(series)))
   samples=list(seq)
  horizons=[]
  for minutes in (1,3,5,15,30):
   candidates=[x for x in samples if x['time']<=now-minutes*60]
   if candidates:
    x=candidates[-1]
    horizons.append(dict(minutes=minutes,price_change=(p/x['price']-1)*100,oi_change=(float(t.get('holdVol') or 0)/x['oi']-1)*100 if x['oi'] else None))
  forecasts=[]
  chart_candles=[]
  candle_error=None
  try:
   kl=get('kline/'+s+'?interval=Min1&start='+str(int(now)-7200)+'&end='+str(int(now)))
   chart_candles=sorted([int(ts),float(op),float(hi),float(lo),float(cl),float(v)] for ts,op,hi,lo,cl,v in zip(kl['time'],kl['open'],kl['high'],kl['low'],kl['close'],kl.get('vol',[0]*len(kl['time']))) if int(ts)+60<=now)
   candles=sorted((int(ts),float(cl),float(hi),float(lo)) for ts,cl,hi,lo in zip(kl['time'],kl['close'],kl['high'],kl['low']) if int(ts)+60<=now and float(cl)>0)
  except Exception as e:
   candles=[]; candle_error=str(e)
  atr=statistics.mean(max(h-l,abs(h-candles[i-1][1]),abs(l-candles[i-1][1])) for i,(_,cl,h,l) in enumerate(candles[-15:],start=len(candles)-15) if i>0) if len(candles)>=15 else None
  for minutes in (1,3,5,15,30,60):
   window=candles[-(minutes+1):]
   if len(window)<minutes+1 or now-window[-1][0]>180 or any(b[0]-a[0]!=60 for a,b in zip(window,window[1:])):
    forecasts.append(dict(minutes=minutes,direction=None,strength=None))
    continue
   returns=[math.log(b[1]/a[1]) for a,b in zip(window,window[1:])]
   vol=max(statistics.pstdev(returns),.0005)
   momentum=math.tanh(sum(returns)/(vol*math.sqrt(minutes)))
   signal=.65*momentum+.25*flow+.1*imbalance
   forecasts.append(dict(minutes=minutes,direction='LONG' if signal>.15 else 'SHORT' if signal<-.15 else 'NEUTRAL',strength=round(abs(signal)*100)))
  spread=(asks[0][0]-bids[0][0])/p*100 if asks and bids else None
  for side,zz,idx in [('bid',bz,1),('ask',az,2)]:
   for z in zz:
    old=sum(x*y*size for x,y in prev[idx] if z['low']<=x<z['high']) if prev and now-prev[0]<120 else None
    z['change']=z['usdt']-old if old is not None else None
  large=sorted([{'price':float(x['p']),'usdt':float(x['p'])*float(x['v'])*size,'side':'BUY' if x['T']==1 else 'SELL','time':x.get('t')} for x in trades],key=lambda x:x['usdt'],reverse=True)[:10]
  direction='LONG' if score>.15 else 'SHORT' if score<-.15 else 'NEUTRAL'
  support=sorted([z for z in bz if z['high']<p],key=lambda z:z['high'],reverse=True)
  resistance=sorted([z for z in az if z['low']>p],key=lambda z:z['low'])
  plan=None
  if support and resistance and direction!='NEUTRAL' and atr is not None:
   z=support[0] if direction=='LONG' else resistance[0]
   target=resistance[0]['low'] if direction=='LONG' else support[0]['high']
   lo,hi=(z['high'],z['high']*1.001) if direction=='LONG' else (z['low']*.999,z['low'])
   stop=z['low']*.998 if direction=='LONG' else z['high']*1.002
   stop=min(stop,lo-atr) if direction=='LONG' else max(stop,hi+atr)
   entry=hi if direction=='LONG' else lo
   risk=abs(entry-stop)+entry*.001
   reward=(target-entry if direction=='LONG' else entry-target)-entry*.001
   rr=reward/risk if risk>0 else 0
   aligned=(imbalance>.15 and flow>.15) if direction=='LONG' else (imbalance<-.15 and flow<-.15)
   current_risk=abs(p-stop)+p*.001
   current_reward=(target-p if direction=='LONG' else p-target)-p*.001
   current_rr=current_reward/current_risk if current_risk>0 and (stop<p<target if direction=='LONG' else target<p<stop) else None
   plan=dict(current_rr=current_rr,direction=direction,low=lo,high=hi,sl=stop,tp=target,rr=rr,aligned=aligned,near=lo<=p<=hi,condition='Удержание зоны покупок и преобладание реальных покупок' if direction=='LONG' else 'Отбой от зоны продаж и преобладание реальных продаж')
  regime='Недостаточно свечей'
  sweep='Не обнаружен'
  efficiency=None
  if len(candles)>=22 and all(y[0]-x[0]==60 for x,y in zip(candles[-22:],candles[-21:])):
   w=candles[-21:]
   travel=sum(abs(y[1]-x[1]) for x,y in zip(w,w[1:]))
   efficiency=abs(w[-1][1]-w[0][1])/travel if travel else 0
   regime=('Восходящий тренд' if w[-1][1]>w[0][1] else 'Нисходящий тренд') if efficiency>.45 else 'Флэт / шум'
   prior=w[:-1]
   if w[-1][3]<min(x[3] for x in prior) and w[-1][1]>min(x[3] for x in prior): sweep='Прокол минимума с возвратом'
   elif w[-1][2]>max(x[2] for x in prior) and w[-1][1]<max(x[2] for x in prior): sweep='Прокол максимума с возвратом'
  blockers=[]
  if not plan: blockers.append('Нет торгового сценария')
  else:
   if not plan['near']: blockers.append('Цена вне диапазона')
   if not plan['aligned']: blockers.append('Стакан и сделки не согласованы')
   if plan['current_rr'] is None or plan['current_rr']<3: blockers.append('Текущий RR ниже 3 или недопустим')
  if spread is None or spread>.15: blockers.append('Широкий или неизвестный спред')
  if efficiency is None: blockers.append('Недостаточно истории')
  if not blockers: blockers.append('Модель не прошла независимую проверку')
  # Evaluate previously issued forecasts only at their scheduled closed candle.
  with lock:
   journal=forecast_log.setdefault(s,[])
   closes={ts+60:cl for ts,cl,_,_ in candles}
   for rec in journal:
    if rec['result'] is None and rec['due'] in closes:
     change=(closes[rec['due']]/rec['entry']-1)*(1 if rec['direction']=='LONG' else -1)
     rec['result']=change
   if candles and now-(candles[-1][0]+60)<90:
    stamp=candles[-1][0]+60
    for fc in forecasts:
     if fc['direction'] in ('LONG','SHORT') and not any(x['stamp']==stamp and x['minutes']==fc['minutes'] for x in journal):
      journal.append(dict(stamp=stamp,minutes=fc['minutes'],due=stamp+fc['minutes']*60,entry=p,direction=fc['direction'],result=None))
   del journal[:-1500]
   if len(forecast_log)>100: forecast_log.pop(next(iter(forecast_log)))
   validation=[]
   for m in (1,3,5,15,30,60):
    done=[x['result'] for x in journal if x['minutes']==m and x['result'] is not None]
    validation.append(dict(minutes=m,count=len(done),accuracy=sum(x>0 for x in done)/len(done)*100 if done else None,net_move=statistics.mean(x-.001 for x in done)*100 if done else None))
  oi_delta=next((x['oi_change'] for x in horizons if x['minutes']==5),None)
  funding=t.get('fundingRate')
  scenarios=[]
  if atr and atr>0:
   for side in ('LONG','SHORT'):
    sign=1 if side=='LONG' else -1
    entry=p
    distance=max(atr,p*.0015)
    stop=entry-sign*distance
    target=entry+sign*(3*distance+entry*.004)
    if min(stop,target)>0:
     scenarios.append(dict(direction=side,low=entry-distance*.15,high=entry+distance*.15,sl=stop,tp=target,rr=3,conditional=True))
  institutional=dict(validation=validation,oi_delta=oi_delta,regime=regime,sweep=sweep,efficiency=efficiency,blockers=blockers,atr_pct=atr/p*100 if atr else None)
  return jsonify(scenarios=scenarios,institutional=institutional,heat_history=[dict(time=x['time'],bids=x['bids'],asks=x['asks']) for x in samples[-180:]],candles=chart_candles,atr=atr,candle_error=candle_error,forecasts=forecasts,horizons=horizons,samples=len(samples),spread=spread,history=[dict(time=x['time'],price=x['price'],flow=x['flow']) for x in samples],plan=plan,symbol=s,price=p,bid_zones=bz,ask_zones=az,large_trades=large,contract_size=size,oi=t.get('holdVol'),funding=t.get('fundingRate'),bids=sorted(bids,key=lambda x:x[0]*x[1],reverse=True)[:8],asks=sorted(asks,key=lambda x:x[0]*x[1],reverse=True)[:8],imbalance=imbalance,flow=flow,direction='LONG' if score>0 else 'SHORT' if score<0 else 'NEUTRAL',strength=abs(score),confirmed=False,time=time.time())
 except Exception as e: return jsonify(error=str(e)),502
@app.after_request
def no_cache(response):
 response.headers['Cache-Control']='no-store'
 return response
@app.get('/')
def home():
 return """<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>MEXC Whale Liquidity Hunter</title><style>body{background:#0b1220;color:#e2e8f0;font:16px system-ui;margin:20px}main{max-width:900px;margin:auto}section{background:#162235;border-radius:14px;padding:18px;margin:12px 0}input,button,select{background:#26354a;color:white;border:1px solid #53647b;padding:12px;border-radius:8px;max-width:100%}button{background:#155e75}pre{white-space:pre-wrap} section{overflow-wrap:anywhere} *{box-sizing:border-box} .bar{height:8px;background:#38bdf8;border-radius:4px}</style><main><h1>MEXC WHALE LIQUIDITY HUNTER</h1><p>V1.7 · X1000 Research · Карта ликвидности · Публичные данные · Исследовательский режим</p><section>Оборот от (0 — все USDT-фьючерсы) <input id="min" type="number" value="0"><button onclick="load()">Обновить список</button><p id="status"></p><select id="list" onchange="sym.value=this.value;run()"></select><p><input id="sym" value="MAGMA" placeholder="BTC, SOL, BTW, MAGMA..." onkeydown="if(event.key===\'Enter\')run()"><button onclick="run()">Анализ</button></p></section><section id="out">Загрузка...</section><p>Уровни стакана — видимые заявки, не карта ликвидаций. Объемы зон в USDT с учетом размера контракта. Изменение зоны не доказывает манипуляцию. Направление — эвристика, не подтвержденный сигнал. Реальные сделки не открываются.</p></main><script>const el=x=>document.getElementById(x);function normalize(v){v=v.trim().toUpperCase().replace(/[\\/\\-]/g,'_');return v.endsWith('_USDT')?v:v.endsWith('USDT')?v.slice(0,-4)+'_USDT':v+'_USDT'}async function load(){try{let r=await fetch('/api/tickers?min='+encodeURIComponent(el('min').value)),j=await r.json();if(j.error)throw Error(j.error);let list=el('list'),current=normalize(el('sym').value);list.replaceChildren(new Option('Выбрать токен',''),...j.map(x=>new Option(x.symbol+' | '+Number(x.volume).toLocaleString(),x.symbol)));list.value=current;el('status').textContent='Найдено: '+j.length}catch(e){el('status').textContent=e.message}}let scenarioSide='AUTO',chartRange=60,chartOffset=0,chartSymbol='',chartLayers={zones:true,plan:true,volume:true,ema:true,heat:true,trades:true};function drawChart(o,j){if(chartSymbol!==j.symbol){chartOffset=0;chartSymbol=j.symbol}let wrap=document.createElement('div');wrap.style.cssText='background:#090f1b;border:1px solid #26354a;border-radius:12px;padding:8px';o.append(wrap);let title=document.createElement('h3');title.textContent='WHALE VISION X · '+j.symbol;wrap.append(title);let live=document.createElement('div');live.style.cssText='font-size:32px;font-weight:900;color:#facc15;font-variant-numeric:tabular-nums';live.textContent=''+j.price+' USDT';wrap.append(live);let status=document.createElement('small');status.textContent='Последняя цена MEXC · ожидание обновления';wrap.append(status);let controls=document.createElement('div');wrap.append(controls);let cv=document.createElement('canvas');cv.style.cssText='width:100%;height:440px;display:block;touch-action:none;cursor:crosshair';wrap.append(cv);let info=document.createElement('small');wrap.append(info);let data=[],geom=null,selected=null,pointerY=null,drag=null;const all=j.candles||[];const fmt=x=>Number(x).toPrecision(6);function paint(){let w=Math.max(240,cv.clientWidth),h=440,dpr=window.devicePixelRatio||1;cv.width=w*dpr;cv.height=h*dpr;let g=cv.getContext('2d');g.scale(dpr,dpr);g.fillStyle='#090f1b';g.fillRect(0,0,w,h);let end=Math.max(1,all.length-chartOffset);data=all.slice(Math.max(0,end-chartRange),end);if(!data.length){g.fillStyle='#94a3b8';g.fillText('Нет свечей MEXC',10,25);return}let axisWidth=w<400?82:112,profileWidth=w<400?24:48,right=w-axisWidth-profileWidth-8,top=24,bottom=chartLayers.volume?335:405,dx=(right-24)/data.length;let q=(scenarioSide==='AUTO'?j.plan:null)||(j.scenarios||[]).find(x=>x.direction===(scenarioSide==='SHORT'?'SHORT':'LONG'));let levels=[{p:j.price,label:'LAST',color:'#facc15'}];if(chartLayers.plan&&q)levels.push({p:q.tp,label:q.conditional?'TP*':'TP',color:'#22c997'},{p:q.sl,label:q.conditional?'SL*':'SL',color:'#ef6464'},{p:q.low,label:'ENTRY',color:'#60a5fa'},{p:q.high,label:'ENTRY',color:'#60a5fa'});let vals=data.flatMap(v=>[v[2],v[3]]);if(chartLayers.plan&&q&&chartOffset===0)vals.push(q.tp,q.sl,q.low,q.high);let lo=Math.min(...vals),hi=Math.max(...vals),pad=Math.max((hi-lo)*.12,j.price*.0001);if(chartOffset===0){lo=Math.min(lo,j.price);hi=Math.max(hi,j.price)}lo-=pad;hi+=pad;let y=p=>top+(hi-p)/(hi-lo)*(bottom-top);geom={dx,right,y,lo,hi,top,bottom};g.font='10px system-ui';for(let i=0;i<=6;i++){let p=lo+(hi-lo)*i/6,yy=y(p);g.strokeStyle='#1e293b';g.beginPath();g.moveTo(8,yy);g.lineTo(right,yy);g.stroke();g.fillStyle='#94a3b8';if(!levels.some(l=>Math.abs(y(l.p)-yy)<20))g.fillText(fmt(p),right+profileWidth+12,yy+3)}g.save();g.beginPath();g.rect(8,top,right-8,bottom-top);g.clip();if(chartLayers.heat){let hist=(j.heat_history||[]).filter(s=>s.time>=data[0][0]&&s.time<=data[data.length-1][0]+60);let max=Math.max(1,...hist.flatMap(s=>s.bids.concat(s.asks).map(z=>z.usdt)));for(let s of hist){let i=data.findIndex(v=>v[0]<=s.time&&s.time<v[0]+60);if(i<0)continue;for(let [zs,color] of [[s.bids,'#22c997'],[s.asks,'#ef6464']])for(let z of zs){g.globalAlpha=.45*Math.sqrt(z.usdt/max);g.fillStyle=color;g.fillRect(8+i*dx,y(z.high),Math.max(1,dx),Math.max(2,y(z.low)-y(z.high)))}}g.globalAlpha=1}if(chartLayers.zones){let zones=[...j.bid_zones.map(z=>({...z,color:'#22c997'})),...j.ask_zones.map(z=>({...z,color:'#ef6464'}))];let max=Math.max(1,...zones.map(z=>z.usdt));for(let z of zones){g.globalAlpha=.08+.25*z.usdt/max;g.fillStyle=z.color;g.fillRect(8,y(z.high),right-8,Math.max(2,y(z.low)-y(z.high)));g.globalAlpha=1;g.fillStyle=z.color;}}if(chartLayers.plan&&q){g.fillStyle='rgba(96,165,250,.15)';g.fillRect(8,y(q.high),right-8,Math.max(2,y(q.low)-y(q.high)))}data.forEach((v,i)=>{let x=8+(i+.5)*dx;g.strokeStyle=g.fillStyle=v[4]>=v[1]?'#22c997':'#ef6464';g.beginPath();g.moveTo(x,y(v[2]));g.lineTo(x,y(v[3]));g.stroke();g.fillRect(x-dx*.32,Math.min(y(v[1]),y(v[4])),Math.max(1,dx*.64),Math.max(1,Math.abs(y(v[1])-y(v[4]))))});if(chartLayers.trades){let max=Math.max(1,...(j.large_trades||[]).map(t=>t.usdt));for(let t of (j.large_trades||[])){let ts=Number(t.time);if(ts>1e12)ts/=1000;let i=data.findIndex(v=>v[0]<=ts&&ts<v[0]+60);if(i<0)continue;g.beginPath();g.fillStyle=t.side==='BUY'?'#22c997':'#ef6464';g.globalAlpha=.65;g.arc(8+(i+.5)*dx,y(t.price),3+9*Math.sqrt(t.usdt/max),0,Math.PI*2);g.fill();g.globalAlpha=1}}if(chartLayers.ema){for(let [n,color] of [[9,'#fbbf24'],[21,'#a78bfa']]){let ema=all[0][4];let map=new Map();for(let v of all){ema+=(v[4]-ema)*2/(n+1);map.set(v[0],ema)}g.strokeStyle=color;g.lineWidth=1.4;g.beginPath();data.forEach((v,i)=>{let x=8+(i+.5)*dx,yy=y(map.get(v[0]));if(i)g.lineTo(x,yy);else g.moveTo(x,yy)});g.stroke();g.lineWidth=1}}for(let l of levels){if(l.p<lo||l.p>hi)continue;let yy=y(l.p);g.strokeStyle=l.color;g.lineWidth=l.label==='LAST'?3:1;g.setLineDash(l.label==='LAST'?[]:[4,3]);g.beginPath();g.moveTo(8,yy);g.lineTo(right,yy);g.stroke();g.lineWidth=1;g.setLineDash([])}g.restore();if(chartLayers.zones){let zs=[...j.bid_zones.map(z=>({...z,color:'#22c997'})),...j.ask_zones.map(z=>({...z,color:'#ef6464'}))],max=Math.max(1,...zs.map(z=>z.usdt));g.save();g.beginPath();g.rect(right+4,top,profileWidth,bottom-top);g.clip();for(let z of zs){g.fillStyle=z.color;let bw=profileWidth*z.usdt/max;g.fillRect(right+4+profileWidth-bw,y(z.high),bw,Math.max(2,y(z.low)-y(z.high)))}g.restore()}let labels=levels.filter(l=>l.p>=lo&&l.p<=hi).map(l=>({...l,yy:y(l.p),pos:y(l.p)})).sort((a,b)=>a.yy-b.yy);for(let i=0;i<labels.length;i++)labels[i].pos=Math.max(top+9,labels[i].yy,i?labels[i-1].pos+19:top+9);for(let i=labels.length-1;i>=0;i--)labels[i].pos=Math.min(labels[i].pos,i===labels.length-1?bottom-9:labels[i+1].pos-19);for(let l of labels){let ax=right+profileWidth+9;g.strokeStyle=l.color;g.beginPath();g.moveTo(right,l.yy);g.lineTo(ax-2,l.pos);g.stroke();g.fillStyle=l.label==='LAST'?'#facc15':'#090f1b';g.fillRect(ax,l.pos-9,w-ax,18);g.fillStyle=l.label==='LAST'?'#111827':l.color;g.font=l.label==='LAST'?'bold 11px system-ui':'10px system-ui';g.fillText((l.label==='LAST'?'':l.label+' ')+fmt(l.p),ax+2,l.pos+3);g.font='10px system-ui'}if(chartLayers.volume){let max=Math.max(1,...data.map(v=>v[5]||0));g.fillStyle='#94a3b8';g.fillText('Объем, контракты',8,350);data.forEach((v,i)=>{let hh=55*(v[5]||0)/max;g.fillStyle=v[4]>=v[1]?'#167e68':'#a94450';g.fillRect(8+i*dx,410-hh,Math.max(1,dx*.7),hh)})}g.fillStyle='#94a3b8';for(let i of [0,Math.floor(data.length/2),data.length-1])g.fillText(new Date(data[i][0]*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'}),Math.min(right-30,8+i*dx),430);if(selected!==null&&data[selected]){let v=data[selected],x=8+(selected+.5)*dx;g.strokeStyle='#94a3b8';g.setLineDash([3,3]);g.beginPath();g.moveTo(x,top);g.lineTo(x,410);let py=Math.max(top,Math.min(bottom,pointerY===null?y(v[4]):pointerY));g.moveTo(8,py);g.lineTo(right,py);g.stroke();g.setLineDash([]);g.fillStyle='#334155';g.fillRect(right,py-9,w-right,18);g.fillStyle='#ffffff';g.fillText(fmt(hi-(py-top)/(bottom-top)*(hi-lo)),right+3,py+3);g.fillStyle='#334155';g.fillRect(Math.max(0,Math.min(right-75,x-37)),h-19,75,18);g.fillStyle='#ffffff';g.fillText(new Date(v[0]*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'}),Math.max(3,Math.min(right-72,x-34)),h-6);info.textContent=new Date(v[0]*1000).toLocaleString()+' | O '+fmt(v[1])+' H '+fmt(v[2])+' L '+fmt(v[3])+' C '+fmt(v[4])+' | V '+(v[5]||0)}else info.textContent='EMA 9 / 21 · свечи 1 мин · тепловая карта только накопленных снимков · круги: крупные недавние сделки · уровни вне масштаба скрыты'}function btn(label,fn){let b=document.createElement('button');b.textContent=label;b.style.cssText='padding:7px;margin:2px;font-size:12px';b.onclick=()=>{selected=null;fn();paint()};controls.append(b)}for(let n of [15,30,60,120])btn(n+'м',()=>{chartRange=n;chartOffset=0});btn('‹',()=>chartOffset=Math.min(Math.max(0,all.length-chartRange),chartOffset+Math.max(1,Math.floor(chartRange/3))));btn('›',()=>chartOffset=Math.max(0,chartOffset-Math.max(1,Math.floor(chartRange/3))));for(let [k,l] of [['heat','История зон'],['trades','Крупные сделки'],['zones','Ликвидность'],['plan','TP/SL'],['ema','EMA'],['volume','Объем']])btn(l,()=>chartLayers[k]=!chartLayers[k]);btn('На весь экран',()=>{if(wrap.requestFullscreen)wrap.requestFullscreen().catch(()=>{});else{wrap.style.position=wrap.style.position==='fixed'?'':'fixed';wrap.style.inset='0';wrap.style.zIndex='999';wrap.style.overflow='auto';paint()}});btn('Сейчас',()=>{chartOffset=0});btn('AUTO TP/SL',()=>scenarioSide='AUTO');btn('LONG TP/SL',()=>scenarioSide='LONG');btn('SHORT TP/SL',()=>scenarioSide='SHORT');let mode='cursor';btn('Двигать / указатель',()=>{mode=mode==='cursor'?'pan':'cursor';cv.style.cursor=mode==='pan'?'grab':'crosshair';info.textContent=mode==='pan'?'Режим перемещения':'Режим указателя'});function point(e){if(!geom)return;let r=cv.getBoundingClientRect();selected=Math.max(0,Math.min(data.length-1,Math.floor((e.clientX-r.left-8)/geom.dx)));pointerY=e.clientY-r.top;paint()}cv.onpointerdown=e=>{cv.setPointerCapture(e.pointerId);drag={x:e.clientX,offset:chartOffset};point(e)};cv.onpointermove=e=>{if(!geom)return;if(drag&&mode==='pan'){chartOffset=Math.max(0,Math.min(Math.max(0,all.length-chartRange),drag.offset+Math.round((e.clientX-drag.x)/geom.dx)));selected=null;paint()}else point(e)};cv.onpointerup=cv.onpointercancel=()=>{drag=null};cv.onwheel=e=>{e.preventDefault();chartRange=Math.max(10,Math.min(120,chartRange+(e.deltaY>0?5:-5)));chartOffset=Math.min(chartOffset,Math.max(0,all.length-chartRange));selected=null;paint()};paint();activeQuote={symbol:j.symbol,apply:q=>{j.price=q.price;live.textContent=q.price+' USDT';status.textContent='MEXC · '+new Date(q.time*1000).toLocaleTimeString();paint()},fail:()=>{status.textContent='Цена не обновлена · проверьте соединение'}}} let activeQuote=null,quoteBusy=false;async function refreshQuote(){if(!activeQuote||quoteBusy)return;quoteBusy=true;let target=activeQuote;try{let r=await fetch('/api/price?symbol='+encodeURIComponent(target.symbol),{cache:'no-store',signal:AbortSignal.timeout(5000)});let q=await r.json();if(!r.ok||q.error)throw Error('quote');if(activeQuote===target)target.apply(q)}catch(e){if(activeQuote===target)target.fail()}finally{quoteBusy=false}} let busy=false,pending=false,requested='';async function run(){let symbol=normalize(el('sym').value);if(busy){if(symbol!==requested){pending=true;activeQuote=null;el('out').textContent='Загрузка '+symbol+'…'}return}busy=true;requested=symbol;if(activeQuote&&activeQuote.symbol!==symbol){activeQuote=null;el('out').textContent='Загрузка '+symbol+'…'}try{let j=await(await fetch('/api/analyze?symbol='+encodeURIComponent(symbol),{cache:'no-store'})).json();if(normalize(el('sym').value)!==symbol){pending=true;return}if(j.error)throw Error(j.error);let o=el('out');o.replaceChildren();let add=(tag,v)=>{let e=document.createElement(tag);e.textContent=v;o.append(e)};add('h2',j.symbol);drawChart(o,j);add('h3','Institutional Intelligence');let ins=j.institutional;add('p','Режим: '+ins.regime);add('p','Структура: '+ins.sweep);add('p','ATR: '+(ins.atr_pct===null?'—':ins.atr_pct.toFixed(3)+'%'));add('p','Вход не подтвержден: '+ins.blockers.join('; '));add('h3','Проверка прошлых прогнозов');for(let v of ins.validation){add('p',v.minutes+' мин | проверено: '+v.count+' | направление: '+(v.accuracy===null?'—':v.accuracy.toFixed(1)+'%')+' | среднее движение после условных 0.1%: '+(v.net_move===null?'—':v.net_move.toFixed(3)+'%'))}add('small','Наблюдение при запросах; журнал в памяти, не доходность сделок. Веса пока фиксированы.');add('h3','Прогноз по горизонтам');for(let f of j.forecasts){let row=document.createElement('div');row.style.cssText='display:grid;grid-template-columns:65px minmax(30px,1fr) 100px;align-items:center;gap:8px;margin:14px 0;font-size:13px';let label=document.createElement('span');label.textContent=f.minutes===60?'1 час':f.minutes+' мин';let track=document.createElement('div');track.style.cssText='height:12px;background:#334155;border-radius:8px;overflow:hidden';let bar=document.createElement('div');bar.style.cssText='height:100%;border-radius:8px;background:'+(f.direction==='LONG'?'#22c997':f.direction==='SHORT'?'#ef6464':'#94a3b8');bar.style.width=(f.strength||0)+'%';track.append(bar);let val=document.createElement('span');val.textContent=f.direction?f.direction+' '+f.strength+'/100':'Сбор данных';val.style.color=f.direction==='LONG'?'#22c997':f.direction==='SHORT'?'#ef6464':'#94a3b8';row.append(label,track,val);o.append(row)}add('small','Оценка направления по закрытым свечам и текущему потоку сделок. Не вероятность успеха.');if(j.candle_error)add('p','Исторические свечи недоступны: '+j.candle_error);add('h3','Условные сценарии ATR · не сигналы');for(let x of j.scenarios||[]){let n=v=>Number(v).toPrecision(7);add('p',x.direction+' | ENTRY '+n(x.low)+' – '+n(x.high)+' | TP '+n(x.tp)+' | SL '+n(x.sl))}add('small','TP*/SL* на графике — условные уровни по ATR, не подтвержденный вход.');add('h3','Торговый сценарий · тестовый');let q=j.plan;if(q){let n=x=>Number(x).toPrecision(7);add('h2',q.direction+' · сценарий, не команда');add('p','Диапазон входа: '+n(q.low)+' – '+n(q.high));add('p','TP: '+n(q.tp)+' | SL: '+n(q.sl));add('p','Прибыль/риск после условной комиссии: '+q.rr.toFixed(2));add('p','Прибыль/риск по текущей цене: '+(q.current_rr===null?'вход недопустим':q.current_rr.toFixed(2)));add('p','Условие: '+q.condition);add('p','ВХОД НЕ ПОДТВЕРЖДЕН: '+[q.rr<3?'RR ниже 3':null,!q.aligned?'потоки противоречат':null,!q.near?'цена вне диапазона':null,'разворот не проверен'].filter(Boolean).join('; '));}else{add('p','Нет обоснованного сценария: нейтральный рынок или недостаточно данных')}add('p','Дисбаланс стакана: '+(j.imbalance*100).toFixed(1)+'% | Поток сделок: '+(j.flow*100).toFixed(1)+'%');add('p','OI: '+j.oi+' | Funding: '+j.funding);add('h3','Динамика рынка');add('p','Спред: '+(j.spread===null?'нет данных':j.spread.toFixed(3)+'%')+' | Снимков: '+j.samples);for(let h of j.horizons){add('p',h.minutes+' мин: цена '+h.price_change.toFixed(2)+'% | OI '+(h.oi_change===null?'—':h.oi_change.toFixed(2)+'%'))}if(!j.horizons.length)add('p','Накопление истории: минимум 1 минута');add('p','История в памяти сервера, сбрасывается при перезапуске.');let fmt=n=>Number(n).toLocaleString('ru-RU',{maximumFractionDigits:2});let px=n=>Number(n).toPrecision(7);let max=Math.max(...j.ask_zones.concat(j.bid_zones).map(x=>x.usdt),1);for(let [name,arr,color] of [['Зоны продаж',j.ask_zones,'#ef6464'],['Зоны покупок',j.bid_zones,'#22c997']]){add('h3',name);for(let x of arr.sort((a,b)=>b.price-a.price)){add('p',px(x.low)+' – '+px(x.high)+' | '+fmt(x.usdt)+' USDT | '+x.distance.toFixed(2)+'%');let b=document.createElement('div');b.className='bar';b.style.background=color;b.style.width=(100*x.usdt/max)+'%';o.append(b);add('small',x.change===null?'Первый снимок':'Изменение с предыдущего снимка: '+fmt(x.change)+' USDT')}}add('h3','Крупнейшие недавние сделки');for(let x of j.large_trades){add('p',x.side+' | '+px(x.price)+' | '+fmt(x.usdt)+' USDT')}add('p','Обновлено: '+new Date(j.time*1000).toLocaleString())}catch(e){el('out').textContent='Ошибка данных: '+e.message}finally{busy=false;if(pending){pending=false;run()}}}load();run();setInterval(run,10000);setInterval(refreshQuote,1000);setInterval(load,60000)</script></html>"""
if __name__=='__main__': app.run(host='0.0.0.0',port=int(os.getenv('PORT','10000')))
