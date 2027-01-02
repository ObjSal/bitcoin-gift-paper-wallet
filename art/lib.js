const fs=require('fs'),path=require('path'),crypto=require('crypto');
const OUT=path.join(__dirname,'build');
// seeded random, so that a picture can be made again exactly
function rng(s){return()=>{s|=0;s=s+0x6D2B79F5|0;let t=Math.imul(s^s>>>15,1|s);t=t+Math.imul(t^t>>>7,61|t)^t;return((t^t>>>14)>>>0)/4294967296}}
const sha=b=>crypto.createHash('sha256').update(b).digest();
const RAW='0100000000000000000000000000000000000000000000000000000000000000000000003ba3edfd7a7b12b27ac72c3e67768f617fc81bc3888a51323a9fb8aa4b1e5e4a29ab5f49ffff001d1dac2b7c'+'01'+
'01000000010000000000000000000000000000000000000000000000000000000000000000ffffffff4d04ffff001d0104455468652054696d65732030332f4a616e2f32303039204368616e63656c6c6f72206f6e206272696e6b206f66207365636f6e64206261696c6f757420666f722062616e6b73ffffffff0100f2052a01000000434104678afdb0fe5548271967f1a67130b7105cd6a828e03909a67962e0ea1f61deb649f6bc3f4cef38c4f35504e51ec112de5c384df7ba0b8d578a4c702b6bf11d5fac00000000';
const block=Buffer.from(RAW,'hex');
const HASH=Buffer.from(sha(sha(block.subarray(0,80)))).reverse().toString('hex');
if(HASH!=='000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f'||block.length!==285)throw Error('genesis header '+block.length);
if(!sha(sha(block.subarray(81))).equals(block.subarray(36,68)))throw Error('genesis tx');
const HEAD='The Times 03/Jan/2009 Chancellor on brink of second bailout for banks';
const esc=s=>s.replace(/&/g,'&amp;').replace(/</g,'&lt;');
const T=(x,y,s,size,font,fill,o='')=>`<text x="${x}" y="${y}" font-size="${size}" font-family="${font}" fill="${fill}" ${o}>${esc(s)}</text>`;
const M='text-anchor="middle"',E='text-anchor="end"';
const fit=(x,y,s,size,w,font,fill,o='')=>T(x,y,s,size,font,fill,`textLength="${w}" lengthAdjust="spacingAndGlyphs" `+o);
// closed curve from a radius function
function polar(cx,cy,f,n=720,sx=1,sy=1,turns=1){let d='';for(let i=0;i<=n;i++){const a=i/n*2*Math.PI*turns,r=f(a);d+=(i?'L':'M')+(cx+sx*r*Math.cos(a)).toFixed(1)+' '+(cy+sy*r*Math.sin(a)).toFixed(1)}return d+'Z'}
// guilloche ring: k phase-shifted waves between two radii
function ring(cx,cy,r1,r2,lobes,k,col,sw,o='',sx=1,sy=1){let d='';const m=(r1+r2)/2,a=(r2-r1)/2;for(let j=0;j<k;j++)d+=polar(cx,cy,t=>m+a*Math.sin(lobes*t+j/k*2*Math.PI),Math.max(720,lobes*16),sx,sy);return `<path d="${d}" fill="none" stroke="${col}" stroke-width="${sw}" ${o}/>`}
// wavy band along x or y
function band(x1,x2,y,amp,wl,k,col,sw,vert=false){let d='';const L=x2-x1,n=Math.round(L/wl);for(let j=0;j<k;j++){for(let i=0;i<=n*16;i++){const u=i/(n*16),q=y+amp*Math.sin(u*n*2*Math.PI+j/k*2*Math.PI),p=x1+u*L;d+=(i?'L':'M')+(vert?q.toFixed(1)+' '+p.toFixed(1):p.toFixed(1)+' '+q.toFixed(1))}}return `<path d="${d}" fill="none" stroke="${col}" stroke-width="${sw}"/>`}
const img=f=>'data:image/png;base64,'+fs.readFileSync(path.join(module.exports.OUT,f)).toString('base64');
const F={};for(const [n,p,w] of [['Chakra','chakra-petch','700'],['ChakraM','chakra-petch','500'],['STM','share-tech-mono','400'],['VT','vt323','400'],['Silk','silkscreen','400'],['SilkB','silkscreen','700'],['Frak','unifrakturcook','700'],['Cinzel','cinzel','700'],['Play','playfair-display-sc','700'],['JB','jetbrains-mono','500'],['JBB','jetbrains-mono','700'],['Nar','archivo-narrow','600']])F[n]=`@font-face{font-family:${n};src:url(data:font/woff2;base64,${fs.readFileSync(`${__dirname}/node_modules/@fontsource/${p}/files/${p}-latin-${w}-normal.woff2`).toString('base64')})}`;
const svg=(body,defs='')=>`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1843 784" width="1843" height="784"><style>${Object.values(F).join('')}text{white-space:pre;font-variant-ligatures:none}</style><defs>${defs}</defs>${body}</svg>`;
module.exports=Object.assign(module.exports,{OUT,rng,block,HASH,HEAD,T,M,E,fit,polar,ring,band,img,svg});
