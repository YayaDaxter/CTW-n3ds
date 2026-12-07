"""acmp.py - compare the sound of the original (oracle OUT/audio.raw, 48 kHz) with the port's dump
(sdmc:/3ds/ctw/audio.raw from the emu build, 32728 Hz): RMS per side, peak frequency and spectral centroid per
window of game frames.  Usage: acmp.py ORACLE.raw PORT.raw FROM TO STEP [SHIFT]  (port frame = oracle frame + SHIFT)"""
import sys, numpy as np
o=np.fromfile(sys.argv[1],dtype='<i2').reshape(-1,2).astype(np.float64)
p=np.fromfile(sys.argv[2],dtype='<i2').reshape(-1,2).astype(np.float64)
f0,f1,step=int(sys.argv[3]),int(sys.argv[4]),int(sys.argv[5])
shift=int(sys.argv[6]) if len(sys.argv)>6 else 0     # port frame = oracle frame + shift
OS,PS=48000/59.8261,547.0
def seg(a,spf,f,n):
    x=a[int(f*spf):int((f+n)*spf)]
    return x
def desc(x,rate):
    if len(x)<256: return '      -'
    m=x.mean(axis=1); rms=np.sqrt((x**2).mean(axis=0))
    w=np.abs(np.fft.rfft(m*np.hanning(len(m)))); fr=np.fft.rfftfreq(len(m),1/rate)
    cent=(w*fr).sum()/max(w.sum(),1e-9); pk=fr[w.argmax()]
    return f'L{rms[0]:6.0f} R{rms[1]:6.0f} pk{pk:6.0f} c{cent:6.0f}'
print('oracle frames',len(o)/OS,'port frames',len(p)/PS)
for f in range(f0,f1,step):
    print(f'{f:6d} | {desc(seg(o,OS,f,step),48000)} | {desc(seg(p,PS,f+shift,step),32728)}')
