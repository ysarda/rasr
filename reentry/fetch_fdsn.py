import json, os
from obspy import UTCDateTime
from obspy.clients.fdsn import Client
cl = Client("https://service.scedc.caltech.edu")
t0, t1 = UTCDateTime("2024-04-02T08:25:00"), UTCDateTime("2024-04-02T09:40:00")
inv = cl.get_stations(network="CI", minlatitude=32.5, maxlatitude=37.5, minlongitude=-121.5, maxlongitude=-114,
                      starttime=t0, endtime=t1, channel="HHZ,BHZ,EHZ,SHZ,HNZ", level="channel")
rows = json.load(open("data/sz15/meta/channels.json")); have = {r["station"] for r in rows}
PREF = ("HHZ", "BHZ", "EHZ", "SHZ", "HNZ"); new = []
for net in inv:
    for sta in net:
        if sta.code in have: continue
        chans = {}
        for ch in sta: chans.setdefault(ch.code, ch)
        for c in PREF:
            if c in chans:
                ch = chans[c]
                new.append(dict(id=f"{net.code}.{sta.code}.{ch.location_code}.{c}", net=net.code, station=sta.code,
                                lat=ch.latitude, lon=ch.longitude, elev=ch.elevation, chan=c, file="fdsn", loc=ch.location_code))
                break
print("new stations", len(new))
ok = []
for r in new:
    out = f"data/sz15/raw/{r['id']}.mseed"
    if not os.path.exists(out):
        try:
            st = cl.get_waveforms("CI", r["station"], r["loc"] or "--", r["chan"], t0, t1)
            if len(st): st.write(out, format="MSEED")
        except Exception as e:
            continue
    if os.path.exists(out): ok.append(r)
json.dump(rows + ok, open("data/sz15/meta/channels.json", "w"), indent=1)
print("downloaded", len(ok), "total", len(rows) + len(ok))
