from flask import Flask, jsonify, request
import requests, os, time, math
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
@app.get('/api/analyze')
def analyze():
 try:
  s=request.args.get('symbol','SOL_USDT').upper().replace('/','_')
  if not s.replace('_','').isalnum(): raise ValueError('Invalid symbol')
  d=get('depth/'+s+'?limit=100'); t=get('ticker/'+s); p=float(t['lastPrice'])
  bids=sorted([(float(x[0]),float(x[1])) for x in d['bids']],key=lambda x:x[0],reverse=True)
  asks=sorted([(float(x[0]),float(x[1])) for x in d['asks']])
  b=sum(x*y for x,y in bids if x>=p*.99); a=sum(x*y for x,y in asks if x<=p*1.01)
  trades=get('deals/'+s+'?limit=100')
  buy=sum(float(x['p'])*float(x['v']) for x in trades if x['T']==1); sell=sum(float(x['p'])*float(x['v']) for x in trades if x['T']==2)
  imbalance=(b-a)/max(b+a,1e-12); flow=(buy-sell)/max(buy+sell,1e-12)
  score=(imbalance+flow)/2
  return jsonify(symbol=s,price=p,oi=t.get('holdVol'),funding=t.get('fundingRate'),bids=sorted(bids,key=lambda x:x[0]*x[1],reverse=True)[:8],asks=sorted(asks,key=lambda x:x[0]*x[1],reverse=True)[:8],imbalance=imbalance,flow=flow,direction='LONG' if score>0 else 'SHORT' if score<0 else 'NEUTRAL',strength=abs(score),confirmed=False,time=time.time())
 except Exception as e: return jsonify(error=str(e)),502
@app.get('/')
def home():
 return """<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>MEXC Whale Liquidity Hunter</title><style>body{background:#0b1220;color:#e2e8f0;font:16px system-ui;margin:20px}main{max-width:900px;margin:auto}section{background:#162235;border-radius:14px;padding:18px;margin:12px 0}input,button,select{background:#26354a;color:white;border:1px solid #53647b;padding:12px;border-radius:8px;max-width:100%}button{background:#155e75}pre{white-space:pre-wrap} .bar{height:8px;background:#38bdf8;border-radius:4px}</style><main><h1>MEXC WHALE LIQUIDITY HUNTER</h1><p>V0.1 · Публичные данные · Исследовательский режим</p><section>Оборот от <input id="min" type="number" value="1000000"><button onclick="load()">Обновить список</button><p id="status"></p><select id="list" onchange="sym.value=this.value;run()"></select><p><input id="sym" value="SOL_USDT"><button onclick="run()">Анализ</button></p></section><section id="out">Загрузка...</section><p>Уровни стакана — видимые заявки, не карта ликвидаций. Объемы в контрактах. Направление — эвристика, не подтвержденный сигнал. Реальные сделки не открываются.</p></main><script>const el=x=>document.getElementById(x);async function load(){try{let r=await fetch('/api/tickers?min='+encodeURIComponent(el('min').value)),j=await r.json();if(j.error)throw Error(j.error);el('list').replaceChildren(...j.map(x=>new Option(x.symbol+' | '+Number(x.volume).toLocaleString(),x.symbol)));el('status').textContent='Найдено: '+j.length}catch(e){el('status').textContent=e.message}}let busy=false;async function run(){if(busy)return;busy=true;try{let j=await(await fetch('/api/analyze?symbol='+encodeURIComponent(el('sym').value))).json();if(j.error)throw Error(j.error);let o=el('out');o.replaceChildren();let add=(tag,v)=>{let e=document.createElement(tag);e.textContent=v;o.append(e)};add('h2',j.symbol+' | '+j.price);add('h3','Уклон: '+j.direction+' · подтверждения нет');add('p','Дисбаланс стакана: '+(j.imbalance*100).toFixed(1)+'% | Поток сделок: '+(j.flow*100).toFixed(1)+'%');add('p','OI: '+j.oi+' | Funding: '+j.funding);for(let [name,arr] of [['Продажи',j.asks],['Покупки',j.bids]]){add('h3',name);let max=Math.max(...arr.map(x=>x[0]*x[1]),1);for(let x of arr){add('p',x[0]+' | '+x[1]+' контрактов');let b=document.createElement('div');b.className='bar';b.style.width=(100*x[0]*x[1]/max)+'%';o.append(b)}}add('p','Обновлено: '+new Date(j.time*1000).toLocaleString())}catch(e){el('out').textContent='Ошибка данных: '+e.message}finally{busy=false}}load();run();setInterval(run,15000);setInterval(load,60000)</script></html>"""
if __name__=='__main__': app.run(host='0.0.0.0',port=int(os.getenv('PORT','10000')))
