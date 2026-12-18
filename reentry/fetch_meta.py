import json,urllib.request,concurrent.futures as cf,os
from obspy import read_inventory, UTCDateTime
idx=json.load(open('data/sz15/meta/s3_index.json'))
B='https://scedc-pds.s3.us-west-2.amazonaws.com/'
os.makedirs('data/sz15/meta/xml',exist_ok=True)
def get(k):
    p='data/sz15/meta/xml/'+k.split('/')[-1]
    if not os.path.exists(p): open(p,'wb').write(urllib.request.urlopen(B+k,timeout=60).read())
    return p
with cf.ThreadPoolExecutor(16) as ex: paths=list(ex.map(get,[k for k,_ in idx['xml']]))
t=UTCDateTime('2024-04-02T08:46:00')
wave={k.split('/')[-1]:int(s) for k,s in idx['wave']}
PREF=("HHZ","BHZ","EHZ","SHZ","HNZ")
rows=[]
for p in paths:
    try: inv=read_inventory(p)
    except Exception as e: continue
    for net in inv:
        for sta in net:
            if not (32.5<=sta.latitude<=37.5 and -121.5<=sta.longitude<=-114): continue
            chans={}
            for ch in sta:
                if ch.start_date<=t and (ch.end_date is None or ch.end_date>=t):
                    chans.setdefault(ch.code,ch)
            for code in PREF:
                if code in chans:
                    ch=chans[code]; loc=ch.location_code
                    fn=f"{net.code}{sta.code:_<5}{code}{loc:_<3}2024093.ms"
                    if fn in wave:
                        rows.append(dict(id=f"{net.code}.{sta.code}.{loc}.{code}",net=net.code,station=sta.code,lat=ch.latitude,lon=ch.longitude,elev=ch.elevation,chan=code,file=fn,size=wave[fn]))
                        break
json.dump(rows,open('data/sz15/meta/channels.json','w'),indent=1)
import collections
print(len(rows), collections.Counter(r['chan'] for r in rows), sum(r['size'] for r in rows)/1e9,'GB')
