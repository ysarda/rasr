import sys,urllib.request,re,urllib.parse,json
def ls(prefix):
    keys=[];tok=None
    while True:
        q={'list-type':'2','prefix':prefix,'max-keys':'1000'}
        if tok:q['continuation-token']=tok
        x=urllib.request.urlopen('https://scedc-pds.s3.us-west-2.amazonaws.com/?'+urllib.parse.urlencode(q),timeout=60).read().decode()
        keys+=re.findall(r'<Key>([^<]+)</Key><LastModified>[^<]+</LastModified><ETag>[^<]+</ETag><Size>(\d+)',x)
        m=re.search(r'<NextContinuationToken>([^<]+)',x)
        if not m: return keys
        tok=m.group(1)
w=ls('continuous_waveforms/2024/2024_093/')
x=ls('FDSNstationXML/CI/')
json.dump(dict(wave=w,xml=x),open('data/sz15/meta/s3_index.json','w'))
print(len(w),len(x))
ci=[k for k,s in w if k.split('/')[-1].startswith('CI')]
print(len(ci), ci[:5])
