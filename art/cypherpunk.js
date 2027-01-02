// Cypherpunk banknote
const L=require('./lib');const {T,M,E,fit}=L;const C=921.5,CY=300;
const OR='#ff8a1e',HOT='#ff3d6e',INK='#120a1c',PAPER='#fff3df',DK='#1b0f26';
function circuits(){const r=L.rng(2009),G=10,W=Math.ceil(1843/G),H=Math.ceil(784/G),occ=new Uint8Array((W+1)*(H+1));const D=[[1,0],[1,1],[0,1],[-1,1],[-1,0],[-1,-1],[0,-1],[1,-1]];
 const id=(x,y)=>y*(W+1)+x,ok=(x,y)=>x>=0&&y>=0&&x<=W&&y<=H&&!occ[id(x,y)];const out=[];
 function walk(x,y,dir,max){let p=[[x,y]];occ[id(x,y)]=1;let d=dir,run=0;for(let i=0;i<max;i++){
   const want=Math.atan2((y*G-CY),(x*G-C));let opts=[d];if(run>3){const q=[d,(d+1)%8,(d+7)%8];q.sort((a,b)=>{const s=k=>Math.cos(Math.atan2(D[k][1],D[k][0])-want)+(k===d?.12:0)+r()*.28;return s(b)-s(a)});opts=q}
   let mv=false;for(const k of opts){const nx=x+D[k][0],ny=y+D[k][1];if(nx<0||ny<0||nx>W||ny>H){p.push([nx,ny]);return {p,edge:1}}
     if(!ok(nx,ny))continue;if(D[k][0]&&D[k][1]&&!ok(x+D[k][0],y)&&!ok(x,y+D[k][1]))continue;
     run=k===d?run+1:0;d=k;x=nx;y=ny;occ[id(x,y)]=1;p.push([x,y]);mv=true;break}
   if(!mv)break;if(p.length>14&&r()<.012)break}return {p}}
 for(const [x,y,w,h] of [[44,44,425,130],[50,196,312,440],[1467,44,332,594],[1330,76,137,40]])for(let i=Math.floor(x/G);i<=(x+w)/G;i++)for(let j=Math.floor(y/G);j<=(y+h)/G;j++)occ[id(i,j)]=1;
 const seeds=[];for(let i=0;i<150;i++){const a=i/150*2*Math.PI;seeds.push([a,262])}for(let i=0;i<260;i++)seeds.push([r()*2*Math.PI,330+r()*640]);
 for(const [a,rad] of seeds){const x=Math.round((C+rad*Math.cos(a))/G),y=Math.round((CY+rad*Math.sin(a))/G);if(!ok(x,y))continue;const k=((Math.round(a/(Math.PI/4))%8)+8)%8;const w=walk(x,y,k,110);if(w.p.length>5)out.push(w)}
 let d='',v='';const thick=['',''];out.forEach((w,i)=>{const s=w.p.map((q,j)=>(j?'L':'M')+q[0]*G+' '+q[1]*G).join('');thick[i%4?0:1]+=s;const z=w.p[w.p.length-1],a=w.p[0];if(!w.edge)v+=`<circle cx="${z[0]*G}" cy="${z[1]*G}" r="4"/>`;v+=`<circle cx="${a[0]*G}" cy="${a[1]*G}" r="2.6"/>`});
 return `<g fill="none" stroke="url(#tr)" stroke-linejoin="round"><path d="${thick[0]}" stroke-width="1.7"/><path d="${thick[1]}" stroke-width="3.2"/></g><g fill="${INK}" stroke="url(#tr)" stroke-width="1.8">${v}</g>`}
const ch=(x,y,w,h,c)=>`M${x+c} ${y}H${x+w}V${y+h-c}L${x+w-c} ${y+h}H${x}V${y+c}Z`;
const plate=(x,y,w,h,c=14,f=PAPER)=>`<path d="${ch(x-7,y-7,w+14,h+14,c+3)}" fill="${INK}" stroke="${OR}" stroke-width="2"/><path d="${ch(x,y,w,h,c)}" fill="${f}"/>`;
// our own B: cut from straight strokes, with the two bars top and bottom
const bsign=(x,y,s,f)=>`<path transform="translate(${x} ${y}) scale(${s})" fill-rule="evenodd" fill="${f}" d="M-30 -42H-16V-56H-5V-42H5V-56H16V-42H20L34 -28V-9L26 0L36 10V28L21 42H16V56H5V42H-5V56H-16V42H-30V29H-22V-29H-30ZM-6 -28V-7H13L18 -12V-23L13 -28ZM-6 7V28H14L20 22V13L14 7Z"/>`;
const hex=(x,y,r)=>'M'+[0,1,2,3,4,5].map(i=>(x+r*Math.cos(i*Math.PI/3+Math.PI/6)).toFixed(1)+' '+(y+r*Math.sin(i*Math.PI/3+Math.PI/6)).toFixed(1)).join('L')+'Z';
function template(fig='colour.png'){
 const defs=`<radialGradient id="bg" gradientUnits="userSpaceOnUse" cx="${C}" cy="${CY}" r="980"><stop offset="0" stop-color="#5a1f3a"/><stop offset=".3" stop-color="#34143a"/><stop offset=".65" stop-color="#1c0d2a"/><stop offset="1" stop-color="#110919"/></radialGradient>
 <radialGradient id="sun" gradientUnits="userSpaceOnUse" cx="${C}" cy="${CY}" r="330"><stop offset="0" stop-color="#ffb43c"/><stop offset=".62" stop-color="#ff7a1a"/><stop offset=".78" stop-color="#ff4d4d" stop-opacity=".75"/><stop offset="1" stop-color="#ff2f7a" stop-opacity="0"/></radialGradient>
 <radialGradient id="tr" gradientUnits="userSpaceOnUse" cx="${C}" cy="${CY}" r="930"><stop offset=".25" stop-color="#ffb648"/><stop offset=".5" stop-color="#ff7a1f"/><stop offset=".8" stop-color="#e0406a"/><stop offset="1" stop-color="#9a3a86"/></radialGradient>
 <linearGradient id="tt" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ffd58a"/><stop offset=".5" stop-color="#ff9a2e"/><stop offset="1" stop-color="#ff5a2a"/></linearGradient>
 <path id="mic" d="M30 32H1813V752H30V32"/>`;
 let b=`<rect width="1843" height="784" fill="url(#bg)"/>`+circuits();
 b+=`<circle cx="${C}" cy="${CY}" r="330" fill="url(#sun)"/>`;
 b+=L.ring(C,CY,226,306,18,10,'#fff0c8',1,'opacity=".8"')+L.ring(C,CY,300,326,48,4,'#ffcf7a',1.1,'opacity=".9"')+L.ring(C,CY,328,334,96,2,'#ffb04a',1.2)+L.ring(C,CY,120,236,12,8,'#fff3d0',1,'opacity=".5"');
 b+=`<image href="${L.img(fig)}" x="${C-437}" y="3" width="880" height="677"/>`;
 // bottom deck
 b+=`<path d="M0 784V664L24 640H470L494 656H1349L1373 640H1819L1843 664V784Z" fill="${INK}" stroke="${OR}" stroke-width="2.5"/>`;
 b+=`<path d="M30 640V30H1813V640" fill="none" stroke="${INK}" stroke-width="15" opacity=".9"/>`;
 const mic=(L.HEAD+'  ///  '+L.HASH+'  ///  ').repeat(6);
 b+=`<path id="m2" d="M34 636V34H1809V636" fill="none"/><text font-family="STM" font-size="11" fill="#ffb04a" letter-spacing=".6"><textPath href="#m2">${mic.slice(0,436)}</textPath></text>`;
 b+=`<path d="M16 644V16H1827V644M44 640V44H1799V640" fill="none" stroke="${OR}" stroke-width="2"/>`;
 // wordmark
 b+=`<path d="${hex(118,115,56)}" fill="url(#tt)"/><path d="${hex(118,115,49)}" fill="none" stroke="${INK}" stroke-width="2"/>${bsign(117,115,.66,INK)}`;
 b+=T(188,118,'BITCOIN',62,'Chakra','url(#tt)','letter-spacing="1"')+fit(190,154,'GIFT NOTE · SERIES 2027',24,262,'ChakraM','#ffe2b8');
 // left: load
 b+=plate(58,208,296,296)+T(62,553,'LOAD',46,'Chakra',OR,'letter-spacing="6"')+T(64,584,'Scan to add coins or',23,'ChakraM',PAPER)+T(64,614,'check the balance',23,'ChakraM',PAPER);
 // right: amount, spend
 b+=plate(1481,66,298,58)+T(1494,109,'$',40,'Chakra',DK)+T(1458,104,'AMOUNT',22,'ChakraM','#ffe2b8',E+' letter-spacing="3"')+T(1481,171,'PRIVATE KEY · KEEP SECRET',21,'Chakra',OR);
 b+=plate(1475,194,310,310);
 b+=T(1479,553,'SPEND',46,'Chakra',OR,'letter-spacing="6"')+T(1481,584,'Scan to take the coins',23,'ChakraM',PAPER);
 b+=plate(64,672,838,50)+plate(941,672,838,50,14,'#ffc76a');
 b+=T(64,755,'ADDRESS · ANYONE MAY SEE THIS',22,'ChakraM','#ffe2b8');
 b+=T(941,755,'PRIVATE KEY · KEEP IT SECRET UNTIL YOU SPEND',22,'Chakra',OR);
 return {defs,b}}
module.exports={template};
