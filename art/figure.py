# the three drawing styles, from the light maps of the original figure
import cv2,numpy as np,os
os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)),'build'))
from scipy import ndimage as ni
H,W=1354,1760
def up(n):return cv2.resize(cv2.imread(n).astype(np.float32)/255,(W,H),interpolation=cv2.INTER_CUBIC).clip(0,1)
a,i=up('light0.png'),up('light1.png');G=lambda z,s:cv2.GaussianBlur(z.astype(np.float32),(0,0),s)
d,rl,k=a[:,:,2],a[:,:,1],a[:,:,0];al=i[:,:,0];key=i[:,:,1];void=(i[:,:,2]>.8).astype(np.float32);string=((i[:,:,2]>.2)&(i[:,:,2]<.75)).astype(np.float32)
FIG=os.environ.get('FIGURE','turned');GOLD=FIG!='keyhole'
gold=key*0
if GOLD:gold=key;key=key*0
dist=ni.distance_transform_edt(key<.5);glow=np.exp(-dist/75)*.75+np.exp(-dist/18)*.35
if GOLD:glow=glow*0
solid=al>.5
def edges():
    e=np.zeros((H,W),np.float32)
    for m,w in ((solid,7),(void>.5,5),(string>.5,3))+(((gold>.5,5),) if GOLD else ()):
        p=np.pad(m,20,mode='edge');o=ni.distance_transform_edt(~p)[20:-20,20:-20];n=ni.distance_transform_edt(p)[20:-20,20:-20]
        e=np.maximum(e,np.clip(w-np.maximum(o,n),0,1))
    return e
E_=edges();d=np.clip(d,0,1)**1.55*1.02
# deep creases become ink
s=G(d,3);crease=np.clip((G(s,14)-s-.045)*9,0,1)*solid*(1-void)*(1-gold)
gt=G(a[:,:,2],1.2)                                                   # tone of the gold
# the cuts between the planes of the mask
cuts=np.clip((np.hypot(ni.sobel(G(a[:,:,2],1.5),0),ni.sobel(G(a[:,:,2],1.5),1))-.05)*9,0,1)*ni.binary_erosion(gold>.5,iterations=9) if FIG=='cut' else gold*0
step=lambda x,t,w=.012:np.clip((x-t)/w+.5,0,1)
def mix(c,col,m):return c*(1-m[...,None])+np.array(col[::-1],np.float32)*m[...,None]
yy,xx=np.mgrid[0:H,0:W].astype(np.float32)
dots=(np.cos((xx+yy)*np.pi/7)*np.cos((xx-yy)*np.pi/7)*.5)          # a fine halftone between the tones
# 1: ink and flat colour
t=G(d,2.2)+dots*.055
c=np.zeros((H,W,3),np.float32);c=mix(c,(24,16,52),np.ones((H,W)))
CLOTH=((.13,(38,30,86)),(.27,(58,52,128)),(.44,(88,88,176)),(.62,(128,138,214)),(.80,(184,198,244)))
if FIG.startswith('turned'):CLOTH=((.10,(12,36,84)),(.24,(26,60,120)),(.42,(52,92,156)),(.62,(88,130,188)),(.84,(140,178,222)))
for th,col in CLOTH:c=mix(c,col,step(t,th,.03))
r_=G(rl,1.5)+dots*.05;c=mix(c,(255,96,60),step(r_,.17,.03));c=mix(c,(255,164,72),step(r_,.34,.03))
k_=G(k,1.5)+dots*.05;c=mix(c,(214,72,60),step(k_,.14,.03)*.9);c=mix(c,(255,138,40),step(k_,.30,.03));c=mix(c,(255,214,128),step(k_,.62,.03))
c=mix(c,(14,8,26),np.clip(crease*.85,0,1)*(k_<.3))
v=np.zeros((H,W,3),np.float32);v=mix(v,(12,6,20),np.ones((H,W)));g=G(glow,1)+dots*.05
for th,col in ((.16,(52,16,36)),(.30,(112,34,36)),(.48,(190,70,30)),(.70,(255,138,36))):v=mix(v,col,step(g,th,.03))
v=mix(v,(255,240,196),key)
c=c*(1-void[...,None])+v*void[...,None];
if GOLD:
    m=np.zeros((H,W,3),np.float32);m=mix(m,(92,42,20),np.ones((H,W)));z=gt+dots*.07
    for th,col in ((.15,(150,78,22)),(.30,(206,122,28)),(.48,(244,168,44)),(.66,(255,206,92)),(.84,(255,240,178))):m=mix(m,col,step(z,th,.05))
    m=mix(m,(255,244,196),cuts*.55);c=c*(1-gold[...,None])+m*gold[...,None]
c=mix(c,(14,8,26),E_*(1-key))
A=np.clip(al+G(E_,.6),0,1)
cv2.imwrite('colour.png',np.dstack([c,A*255]).clip(0,255).astype(np.uint8))
# 2: engraving
S=2;big=lambda z:cv2.resize(z.astype(np.float32),None,fx=S,fy=S)
t=np.interp(G(d,2),[.03,.15,.45,.85],[.08,.36,.70,.97]);t=np.maximum(t,np.interp(rl,[.1,.5],[0,.9]));t=t*(1-.8*crease)
t=np.where(gold>.5,np.interp(gt,[.1,.35,.6,.85],[.22,.5,.78,.96]),t)
t=np.where(void>.5,np.interp(glow,[.05,.25,.6,.9],[0,.25,.75,1]),t);tb,vb=big(t),big(void)>.5
X,Y=np.meshgrid(np.arange(W*S,dtype=np.float32),np.arange(H*S,dtype=np.float32))
n=big(G(d,16))*260*S                                                 # lines bend with the form
gb=big(gold)>.5;n=np.where(gb,0,n)
p1=np.where(gb,Y-.35*np.abs(X-874*S),Y*.92+X*.30+n*.55);kx,ky=[q.mean()*S for q in np.nonzero((gold if GOLD else key)>.5)[::-1]]
p1=np.where(vb,np.hypot(X-kx,Y-ky),p1);p2=X*.85-Y*.45+n*.4
scr=lambda p,per:np.abs(((p/per)%1)-.5)*2
dk=1-tb;ink=(scr(p1,10.5*S)<np.clip(dk*1.12,0,1))&(dk>.05)|((scr(p2,10.5*S)<np.clip((dk-.5)*1.5,0,1))&~vb)|(dk>.95)
ink=cv2.resize(ink.astype(np.float32),(W,H),interpolation=cv2.INTER_AREA);ink=np.maximum(np.maximum(ink*(1-key),E_*(1-key)),np.clip(cuts*1.3,0,1))
warm=np.clip(void*glow*1.3+k*1.6*(1-void),0,1);warm=np.maximum(G(warm,2),gold*.62)
pa=np.ones((H,W,3),np.float32)*np.array([0xdf,0xee,0xf4]);pa=pa*(1-warm[...,None])+np.array([0x38,0x94,0xf2])*warm[...,None]
pa=mix(pa,(255,246,214),key)
inkc=np.ones((H,W,3))*np.array([0x33,0x30,0x0c])
cv2.imwrite('engraved.png',np.dstack([pa*(1-ink[...,None])+inkc*ink[...,None],A*255]).clip(0,255).astype(np.uint8))
# 3: pixels
B=14;h,w=H//B,W//B;ar=lambda z:cv2.resize(z.astype(np.float32),(w,h),interpolation=cv2.INTER_AREA)
bay=np.array([[0,8,2,10],[12,4,14,6],[3,11,1,9],[15,7,13,5]])/16+1/32;D=np.tile(bay,(h//4+1,w//4+1))[:h,:w]-.5
gr=np.array([(0x12,0x18,0x04),(0x28,0x46,0x0a),(0x40,0x80,0x1c),(0x62,0xbe,0x3a),(0x9a,0xf0,0x86)]);au=np.array([(0x08,0x10,0x06),(0x12,0x34,0x5a),(0x18,0x68,0xa8),(0x28,0xa4,0xee),(0x8c,0xe6,0xff)])
gpx=np.clip(np.round(np.interp(ar(gt),[.1,.3,.5,.7,.9],[1,1.8,2.7,3.4,4])+D*.6),1,4).astype(int)
q=np.clip(np.round(np.interp(ar(d*(1-.6*crease)),[.08,.25,.5,.8],[0,1.3,2.7,4])+D*.8),0,4).astype(int);px=gr[q]
go=np.where(ar(void)>.5,np.interp(ar(glow),[.12,.3,.6,.85],[0,1.1,2.2,3]),np.interp(ar(k*1.3),[.26,.45,.8],[0,2.4,4]))
gq=np.clip(np.round(go+D*.5),0,4).astype(int);us=(ar(void)>.5)|(gq>1);px=np.where(us[...,None],au[gq],px)
px=np.where((ar(gold)>.5)[...,None],au[gpx],px)
px[ar(key)>.45]=(0xc8,0xf8,0xff);on=ar(al)>.5
rim=on&~ni.binary_erosion(np.pad(on,1,mode='edge'))[1:-1,1:-1];px[rim]=(0x9a,0xf0,0x86)
cv2.imwrite('pixels.png',cv2.resize(np.dstack([px,on*255]).astype(np.uint8),None,fx=B,fy=B,interpolation=cv2.INTER_NEAREST))
