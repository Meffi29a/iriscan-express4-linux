import struct, json, sys
def load(f):
    d=open(f,'rb').read(); pk=[]; i=0
    while i+12<=len(d):
        bt,bl=struct.unpack_from('<II',d,i)
        if bl<12 or i+bl>len(d): break
        if bt==6:
            caplen=struct.unpack_from('<I',d,i+20)[0]; pk.append(d[i+28:i+28+caplen])
        i+=bl
    return pk
def transactions(f):
    pk=load(f); tx=[]; cur=None
    for n,p in enumerate(pk):
        if len(p)<27 or p[22]!=3: continue
        hl=struct.unpack_from('<H',p,0)[0]
        inn=bool(p[21]&0x80); data=p[hl:]
        if not inn and data[:4]==b'USBC' and len(data)>=31:
            dlen=struct.unpack_from('<I',data,8)[0]
            cur={'frame':n+1,'cdb':data[15:31],'dlen':dlen,'dir':'in' if data[12]&0x80 else 'out','out':b'','in':b'','csw':None}
            tx.append(cur)
        elif cur is not None:
            if inn and data[:4]==b'USBS' and len(data)==13: cur['csw']=data
            elif inn: cur['in']+=data
            elif not inn: cur['out']+=data
    return tx
if __name__=='__main__':
    tx=transactions(sys.argv[1])
    print(len(tx))
