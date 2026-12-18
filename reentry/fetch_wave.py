import json,urllib.request,concurrent.futures as cf,os,io
from obspy import read, UTCDateTime, Stream
B='https://scedc-pds.s3.us-west-2.amazonaws.com/continuous_waveforms/2024/2024_093/'
rows=json.load(open('data/sz15/meta/channels.json'))
t0,t1=UTCDateTime('2024-04-02T08:25:00'),UTCDateTime('2024-04-02T09:40:00')
os.makedirs('data/sz15/raw',exist_ok=True)
def get(r):
    out=f"data/sz15/raw/{r['id']}.mseed"
    if os.path.exists(out): return 'cached'
    for a in range(4):
        try:
            b=urllib.request.urlopen(B+r['file'],timeout=180).read(); break
        except Exception as e: err=e
    else: return f'fail {err}'
    st=read(io.BytesIO(b),starttime=t0,endtime=t1)
    if not len(st): return 'empty'
    st.write(out,format='MSEED'); return 'ok'
with cf.ThreadPoolExecutor(24) as ex:
    res=list(ex.map(get,rows))
import collections; print(collections.Counter(r.split()[0] for r in res))
