import numpy as np, wave
sr=44100; bpm=122; beat=60/bpm; bars=19; dur=bars*4*beat
N=int(dur*sr); L=np.zeros(N); R=np.zeros(N)
t=np.arange(N)/sr
def add(sig,start,pan=0.0,g=1.0):
    i=int(start*sr); j=min(N,i+len(sig)); s=sig[:j-i]*g
    L[i:j]+=s*(1-pan)/1.0 if pan>0 else s; R[i:j]+=s*(1+pan) if pan<0 else s
def env(n,a=0.005,r=0.3):
    e=np.ones(n); ai=int(a*sr); e[:ai]=np.linspace(0,1,ai); e*=np.exp(-np.arange(n)/sr/r); return e
def kick():
    n=int(0.35*sr); tt=np.arange(n)/sr; f=50+90*np.exp(-tt*30); ph=2*np.pi*np.cumsum(f)/sr
    return np.sin(ph)*np.exp(-tt*7)
def clap():
    n=int(0.2*sr); x=np.random.randn(n)*np.exp(-np.arange(n)/sr*25); return np.convolve(x,np.ones(8)/8,'same')
def hat():
    n=int(0.05*sr); x=np.random.randn(n); x=np.diff(np.r_[0,x]); return x*np.exp(-np.arange(n)/sr*80)
def tone(f,n,wave_='saw',det=0.0):
    tt=np.arange(n)/sr; out=0
    for d in (-det,0,det):
        ph=(f*(1+d))*tt
        out=out+(2*(ph%1)-1 if wave_=='saw' else np.sin(2*np.pi*ph))
    return out/3
def lp(x,a=0.15):
    y=np.zeros_like(x); acc=0
    for i in range(len(x)): acc+=a*(x[i]-acc); y[i]=acc
    return y
nf=lambda m:440*2**((m-69)/12)
prog=[(57,[57,60,64]),(53,[53,57,60]),(48,[48,52,55]),(55,[55,59,62])]  # Am F C G
kk=kick(); cl=clap(); hh=hat()
for b in range(bars):
    root,ch=prog[b%4]; t0=b*4*beat
    intro = b<2; outro = b>=bars-1
    for q in range(4):
        if not intro: add(kk,t0+q*beat,g=0.9)
        if q in (1,3) and not intro: add(cl,t0+q*beat,g=0.35)
        add(hh,t0+q*beat+beat/2,pan=0.3,g=0.18)
    # pad
    n=int(4*beat*sr); pad=sum(tone(nf(m+12),n,'saw',0.006) for m in ch)/3
    pad=lp(pad,0.05)*env(n,0.3,6); add(pad,t0,g=0.28)
    # bass offbeat
    if not intro:
        for q in range(4):
            n2=int(beat/2*sr); bs=lp(tone(nf(root-12),n2,'saw',0.0),0.08)*env(n2,0.005,0.15); add(bs,t0+q*beat+beat/2,g=0.5)
    # arp sparkle
    if b>=4:
        notes=[ch[0]+24,ch[1]+24,ch[2]+24,ch[1]+24]
        for k in range(8):
            n3=int(beat/2*sr); s=tone(nf(notes[k%4]),n3,'sine')*env(n3,0.002,0.12)
            add(s,t0+k*beat/2,pan=(0.4 if k%2 else -0.4),g=0.16)
mix=np.stack([L,R],1)
fade=int(2*sr); mix[-fade:]*=np.linspace(1,0,fade)[:,None]; mix[:int(0.5*sr)]*=np.linspace(0,1,int(0.5*sr))[:,None]
mix/=np.max(np.abs(mix))*1.12
w=wave.open('/tmp/mus/glam.wav','wb'); w.setnchannels(2); w.setsampwidth(2); w.setframerate(sr); w.writeframes((mix*32767).astype(np.int16).tobytes()); w.close()
print(dur)
