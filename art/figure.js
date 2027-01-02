// Original hooded figure: modelled as a solid, lit, and written out as light maps.
// light0: R the light from the upper left, G the light from behind, B the light from the keyhole.
// light1: R the outline, G the keyhole, B the darkness in the hood and the strings.
const {chromium}=require('playwright');const fs=require('fs');
const FS=`#version 300 es
precision highp float;out vec4 o;uniform vec2 res;uniform int pass,ns,gold;
mat2 rot(float a){float c=cos(a),s=sin(a);return mat2(c,-s,s,c);}
float smin(float a,float b,float k){float h=max(k-abs(a-b),0.)/k;return min(a,b)-h*h*k/4.;}
float smax(float a,float b,float k){return -smin(-a,-b,k);}
float ell(vec3 p,vec3 r){float k0=length(p/r),k1=length(p/(r*r));return k0*(k0-1.)/k1;}
float cap(vec3 p,vec3 a,vec3 b,float r){vec3 pa=p-a,ba=b-a;return length(pa-ba*clamp(dot(pa,ba)/dot(ba,ba),0.,1.))-r;}
float ridge(float x){x=abs(fract(x)-.5)*2.;return x*x*(3.-2.*x);}
float keyh(vec2 p){p.y-=.13;float c=length(p)-.17;vec2 q=p+vec2(0.,.30);q.x=abs(q.x);float w=.075+.10*clamp((-.02-q.y)/.38+.45,0.,1.);float t=max(q.x-w,abs(q.y)-.27);return min(c,t);}
bool nostr=false;
vec3 toHead(vec3 p){p.y-=.06;if(gold==1){p.yz*=rot(.06);return p;}p.xz*=rot(-.36);p.yz*=rot(.10);p.xy*=rot(.05);return p;}
vec3 toBody(vec3 p){if(gold!=1)p.xz*=rot(-.20);return p;}
// a mask cut from flat planes, like a gem: no smooth metal
float pl(vec3 p,vec3 n,float d){return dot(p,normalize(n))-d;}
float mask(vec3 p){p-=vec3(0.,-.06,.22);p.x=abs(p.x);p*=1.02;
 float m=pl(p,vec3(.42,.05,.90),.505);          // both sides of the ridge in the middle
 m=max(m,pl(p,vec3(.30,.62,.80),.60));         // brow
 m=max(m,pl(p,vec3(.10,.95,.38),.765));        // forehead
 m=max(m,pl(p,vec3(.80,.34,.42),.590));        // temple
 m=max(m,pl(p,vec3(.90,-.08,.30),.535));       // side
 m=max(m,pl(p,vec3(.66,-.42,.66),.560));       // cheek
 m=max(m,pl(p,vec3(.20,-.52,.86),.600));       // mouth
 m=max(m,pl(p,vec3(.62,-.86,.20),.690));       // jaw
 m=max(m,pl(p,vec3(.0,-.95,.45),.760));        // chin
 return max(m,-p.z-.3);}
float crease(float x){x=fract(x);float u=x<.7?x/.7:(1.-x)/.3;return u*u*(3.-2.*u);}   // one soft side, one steep side
float cone(vec3 p,float r1,float r2,float h){vec2 q=vec2(length(p.xz*vec2(.92,1.1)),p.y);float b=(r1-r2)/h,a=sqrt(1.-b*b),k=dot(q,vec2(-b,a));if(k<0.)return length(q)-r1;if(k>a*h)return length(q-vec2(0.,h))-r2;return dot(q,vec2(a,b))-r1;}
// x: distance, y: material (1 cloth, 2 rim, 3 string, 4 tip, 6 inside)
// a smooth face, wide above and narrow at the chin
float face(vec3 p){p-=vec3(0.,-.04,.16);float t=smoothstep(-.9,.55,p.y);p.x/=mix(.66,1.,t);p.z/=mix(.86,1.,t);return ell(p,vec3(.68,.93,.72))*.72;}
const vec2 COIN=vec2(.58,-1.84);
float bx(vec2 p,vec2 c,vec2 h){vec2 d=abs(p-c)-h;return max(d.x,d.y);}
// our own B, cut from straight strokes
float bsign(vec2 p){float d=min(bx(p,vec2(-.055,0.),vec2(.022,.13)),min(bx(p,vec2(.0,.115),vec2(.075,.02)),min(bx(p,vec2(.005,0.),vec2(.08,.02)),bx(p,vec2(.005,-.115),vec2(.085,.02)))));
 d=min(d,min(bx(p,vec2(.075,.058),vec2(.02,.05)),bx(p,vec2(.09,-.058),vec2(.02,.05))));
 return min(d,min(min(bx(p,vec2(-.03,.155),vec2(.013,.03)),bx(p,vec2(.03,.155),vec2(.013,.03))),min(bx(p,vec2(-.03,-.155),vec2(.013,.03)),bx(p,vec2(.03,-.155),vec2(.013,.03)))));}
vec2 map(vec3 w){vec3 h=toHead(w),b=toBody(w);
 float a=ell(h-vec3(0.,.04,-.06),vec3(.93,1.16,1.02));
 a=smin(a,ell(h-vec3(.02,.80,-.50),vec3(.44,.62,.66)),.60);
 // the hood falls from the head to the shoulders in one piece
 float dr=cone(b-vec3(0.,-1.62,-.10),1.02,.70,1.25);
 float back=smoothstep(.45,-.25,h.z);
 a-=.050*crease(h.y*1.15-h.z*.95+.20*sin(h.z*3.+1.))*back*smoothstep(1.25,.5,h.y)+.022*crease(h.y*2.3+h.z*1.2)*back;
 float u=length(vec2(b.x*.92+.10*sin(b.y*3.),b.y+.25));                  // hanging folds under the chin
 dr-=.085*crease(u*2.15+.10*sin(b.x*2.6+1.)-.15)*smoothstep(-.1,.5,b.z)*smoothstep(-.75,-1.05,b.y)+.045*crease(atan(b.x,b.z)*1.5+b.y*.8)*smoothstep(.45,-.1,b.z);
 a=smin(a,dr,.34);
 vec2 q=h.xy-vec2(0.,-.08);float ny=q.y/1.00;float wid=.67*(1.-.30*smoothstep(-.1,1.1,ny)*ny);
 float op=(length(vec2(q.x/wid,ny))-1.)*.6;
 float cav=min(ell(h-vec3(0.,0.,-.06),vec3(.80,1.04,.92)),max(op,-h.z));
 float hood=smax(a,-cav,.05);
 float lip=h.z>.0?length(vec2(a*.85,op-.05))-(.080+.006*sin(q.y*7.+q.x*4.)):1.;
 vec3 t=b-vec3(0.,-2.80,-.05);
 float bo=ell(t,vec3(1.66,1.25,.84));
 bo=smin(bo,cap(b,vec3(-1.45,-2.18,-.08),vec3(1.45,-2.18,-.08),.44),.60);
 bo=smin(bo,cap(b,vec3(-1.72,-2.30,-.05),vec3(-2.05,-3.8,.05),.46),.35);
 bo=smin(bo,cap(b,vec3(1.72,-2.30,-.05),vec3(2.05,-3.8,.05),.46),.35);
 float sx=abs(b.x);
 bo-=.10*crease(sx*1.7+b.y*.95+.14*sin(b.y*3.+b.x*2.))*smoothstep(.20,.9,sx)+.03*crease(sx*.8-b.y*1.5+.2*sin(b.x*3.))*smoothstep(1.8,.6,sx)*smoothstep(.15,.5,sx);
 bo+=.030*exp(-pow(b.x/.03,2.))*step(0.,b.z);
 float cl=smin(hood,bo,.10);
 float coin=9.;if(gold==3&&b.z>0.){float R=length(b.xy-COIN);coin=max(cl-.05,R-.235);coin=min(coin,max(cl-.075,abs(R-.217)-.016));}
 vec2 m=vec2(cl,1.);if(coin<m.x)m=vec2(coin,5.);if(lip<m.x)m=vec2(smin(lip,cl,.03),2.);
 float s1=min(cap(b,vec3(-.29,-1.50,1.03),vec3(-.36,-1.80,1.07),.034),cap(b,vec3(-.36,-1.80,1.07),vec3(-.38,-2.62,.90),.034));
 float s2=min(cap(b,vec3(.25,-1.50,1.03),vec3(.31,-1.80,1.07),.034),cap(b,vec3(.31,-1.80,1.07),vec3(.33,-2.40,1.0),.034));
 float st=nostr?9.:min(s1,s2);if(st<m.x)m=vec2(st,3.);
 float tp=min(cap(b,vec3(-.38,-2.62,.90),vec3(-.385,-2.80,.88),.052),cap(b,vec3(.33,-2.40,1.0),vec3(.335,-2.58,.98),.052));
 if(!nostr&&tp<m.x)m=vec2(tp,4.);
 float ins=ell(h-vec3(0.,-.02,-.14),vec3(.79,1.03,.84));if(ins<m.x)m=vec2(ins,6.);
 if(gold>0){m=ins<=m.x?vec2(max(ins,ell(h-vec3(0.,-.02,-.32),vec3(.79,1.03,.60))),6.):m;float g=gold==1?mask(h):face(h);if(g<m.x)m=vec2(g,5.);}
 return m;}
vec3 nor(vec3 p){vec2 e=vec2(.0035,0.);return normalize(vec3(map(p+e.xyy).x-map(p-e.xyy).x,map(p+e.yxy).x-map(p-e.yxy).x,map(p+e.yyx).x-map(p-e.yyx).x));}
float shade(vec3 p,vec3 l,float mx){nostr=true;float r=1.,t=.06;for(int i=0;i<40;i++){float d=map(p+l*t).x;r=min(r,9.*d/t);t+=clamp(d,.03,.2);if(r<.01||t>mx)break;}nostr=false;return clamp(r,0.,1.);}
void main(){vec3 acc=vec3(0.);float A=0.;vec3 id=vec3(0.);
 for(int s=0;s<ns;s++){vec2 j=vec2(float(s%2),float(s/2))*.5-.25;if(ns==1)j=vec2(0.);
 vec2 uv=(gl_FragCoord.xy+j-vec2(874.*res.x/1760.,res.y-522.*res.x/1760.))/(338.*res.x/1760.);
 vec3 ro=vec3(0.,0.,9.),rd=normalize(vec3(uv/9.,-1.));
 float t=6.;vec2 m;bool hit=false;for(int i=0;i<170;i++){m=map(ro+rd*t);if(m.x<.0012){hit=true;break;}t+=m.x*.55;if(t>12.)break;}
 if(!hit)continue;A+=1./float(ns);vec3 p=ro+rd*t,n=nor(p);
 vec3 L1=normalize(vec3(-.62,.62,.62));
 float d=max(dot(n,L1),0.)*shade(p+n*.02,L1,3.);float ao=clamp(map(p+n*.12).x/.12,0.,1.)*.6+.4*clamp(map(p+n*.3).x/.3,0.,1.);
 float fr=pow(1.-max(dot(n,-rd),0.),2.6);float rl=fr*smoothstep(-.2,.6,max(n.x,0.)+max(n.y,0.)*.6+.15)*ao;
 vec3 kp=vec3(.28,.0,1.15);vec3 kd=kp-p;float k=(gold==0?1.:0.)*max(dot(n,normalize(kd)),0.)/(.35+2.2*dot(kd,kd));
 float dif=.16*ao+.10*ao*max(n.y,0.)+.84*d;
 if(m.y==5.){rl=0.;float e=max(dot(n,normalize(vec3(-.55,.50,.67))),0.);dif=clamp(.14+.95*e*e,0.,1.);
  if(gold>1){vec3 q=reflect(rd,n);float a=atan(q.x,q.z);   // polished: it mirrors a bright window, and the dark hood
   dif=.30+.34*e+.50*smoothstep(.16,.10,abs(a+.95))*smoothstep(-.75,.0,q.y)+.16*smoothstep(.5,.3,abs(a+.55))-.26*smoothstep(.25,.75,a)+.30*smoothstep(.14,.07,abs(a-1.55));dif*=mix(.45,1.,smoothstep(0.,.35,n.z))*mix(.7,1.,ao);dif=clamp(dif,.04,1.);
   vec3 cb=toBody(p);if(cb.y<-1.35)dif=bsign((cb.xy-COIN)*1.0)<0.?.10:clamp(.42+.5*e,0.,1.);}}
 if(m.y==6.){dif=0.;rl=0.;k=0.;vec3 q=toHead(p);float e=gold>0?1.:keyh(q.xy*vec2(1.05,1.)+vec2(0.,.04));
   if(pass==1){id+=(1./float(ns))*vec3(1.,e<0.?1.:0.,0.);}
 }else if(pass==1)id+=(1./float(ns))*vec3(m.y==5.?0.:m.y==4.?.6:m.y==3.?.4:.0,m.y==5.?1.:0.,0.);
 acc+=(1./float(ns))*vec3(dif,rl,k);
 if(pass==2){id+=(1./float(ns))*(n*.5+.5);}}
 if(pass==1){o=vec4(id,1.);o.b=A;o.r=id.r;return;}o=pass==0?vec4(acc/max(A,.001),A):vec4(id/max(A,.001),A);if(pass==0)o.a=1.;if(pass==0&&A==0.)o=vec4(0.,0.,0.,1.);if(pass>0)o.a=1.;
 if(pass==3)o=vec4(vec3(A),1.);}`;
(async()=>{const b=await chromium.launch({args:['--use-gl=angle','--use-angle=swiftshader','--enable-unsafe-swiftshader']});
const S=+(process.env.SCALE||.75),W=1760*S,H=1354*S,NS=S<1?1:4;await Promise.all([0,1].map(async k=>{const p=await b.newPage();const u=await p.evaluate(([FS,k,W,H,NS,GOLD])=>{const c=document.createElement('canvas');c.width=W;c.height=H;const g=c.getContext('webgl2',{preserveDrawingBuffer:true,alpha:false});const mk=(t,s)=>{const x=g.createShader(t);g.shaderSource(x,s);g.compileShader(x);if(!g.getShaderParameter(x,g.COMPILE_STATUS))throw Error(g.getShaderInfoLog(x));return x};
const P=g.createProgram();g.attachShader(P,mk(g.VERTEX_SHADER,`#version 300 es
in vec2 a;void main(){gl_Position=vec4(a,0.,1.);}`));g.attachShader(P,mk(g.FRAGMENT_SHADER,FS));g.linkProgram(P);g.useProgram(P);g.bindBuffer(g.ARRAY_BUFFER,g.createBuffer());g.bufferData(g.ARRAY_BUFFER,new Float32Array([-1,-1,3,-1,-1,3]),g.STATIC_DRAW);g.enableVertexAttribArray(0);g.vertexAttribPointer(0,2,g.FLOAT,false,0,0);g.uniform2f(g.getUniformLocation(P,'res'),W,H);g.uniform1i(g.getUniformLocation(P,'ns'),NS);g.uniform1i(g.getUniformLocation(P,'gold'),GOLD);g.uniform1i(g.getUniformLocation(P,'pass'),k);
g.enable(g.SCISSOR_TEST);for(let y=0;y<H;y+=64){g.scissor(0,y,W,64);g.drawArrays(g.TRIANGLES,0,3);g.finish()}return c.toDataURL()},[FS,k,W,H,NS,Math.max(0,['keyhole','cut','turned','turned-coin'].indexOf(process.env.FIGURE||'turned'))]);fs.writeFileSync(`${__dirname}/build/light${k}.png`,Buffer.from(u.split(',')[1],'base64'))}));
await b.close()})()
