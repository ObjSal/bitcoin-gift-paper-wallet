// Terminal
const L=require('./lib');const {T,M,E,fit}=L;const C=924;
const BG='#050d08',G1='#1f5a34',G2='#3aa85c',G3='#8ff0a0',AU='#ffc23c',LT='#eaffe6',DK='#04140a';
const px=(rows,x,y,s,f)=>{let d='';rows.forEach((r,j)=>[...r].forEach((c,i)=>{if(c==='#')d+=`M${x+i*s} ${y+j*s}h${s}v${s}h-${s}z`}));return `<path d="${d}" fill="${f}" shape-rendering="crispEdges"/>`};
const B=['..#.#...','..#.#...','#######.','.##..###','.##...##','.##..##.','.#####..','.##..##.','.##...##','.##...##','.##..###','#######.','..#.#...','..#.#...'];
function dump(){const out=[];for(let i=0;i<L.block.length;i+=16){const r=L.block.subarray(i,i+16);out.push([i.toString(16).padStart(8,'0'),[...r].map(x=>x.toString(16).padStart(2,'0')),[...r].map(x=>x>31&&x<127?String.fromCharCode(x):'.').join('')])}return out}
function template(fig='pixels.png'){
 const defs=`<pattern id="scan" width="4" height="4" patternUnits="userSpaceOnUse"><rect width="4" height="1.4" fill="#000" opacity=".32"/></pattern><radialGradient id="gl" gradientUnits="userSpaceOnUse" cx="${C}" cy="330" r="820"><stop offset="0" stop-color="#14502c"/><stop offset=".45" stop-color="#0a2a17"/><stop offset="1" stop-color="${BG}"/></radialGradient>`;
 let b=`<rect width="1843" height="784" fill="url(#gl)"/>`;
 // the first block, as a computer shows it, behind everything
 const d=dump(),h0=L.block.indexOf(L.HEAD);d.forEach((r,i)=>{const y=184+i*25.6;
  r[1].forEach((h,k)=>{const at=i*16+k,hd=at>=h0&&at<h0+L.HEAD.length;b+=T(k<8?372+k*29:1223+(k-8)*29,y,h,25,'VT',hd?AU:G2,hd?'':'opacity=".75"')});});
 b+=`<image href="${L.img(fig)}" x="${C-437}" y="-7" width="880" height="677" style="image-rendering:pixelated"/>`;
 b+=`<rect width="1843" height="784" fill="url(#scan)"/>`;
 const bar=(x,y,w,h,f)=>`<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${f}"/>`;
 b+=bar(0,0,1843,38,G3)+T(18,28,'satoshi@genesis: ~/gift',28,'VT',DK)+T(C,28,'BLOCK 0 · 2009-01-03 18:15:05',28,'VT',DK,M)+T(1825,28,'[-][o][x]',28,'VT',DK,E);
 b+=px(B,46,60,7,AU)+T(118,120,'BITCOIN',58,'SilkB',AU,'letter-spacing="-3"')+T(120,154,'gift note / series 2027',29,'VT',G3);
 b+=bar(0,650,1843,134,BG)+bar(0,650,1843,3,G3);
 // amount
 b+=bar(1499,62,300,58,LT)+T(1512,105,'$',44,'SilkB',DK)+T(1484,104,'AMOUNT',34,'VT',G3,E);
 b+=bar(38,178,312,312,LT)+bar(1493,178,312,312,LT)+T(1799,158,'# private key, keep secret',29,'VT',AU,E);
 for(const x of [44,1499])b+=px(['####','#...','#...','#...'],x-14,170,5,AU)+px(['####','...#','...#','...#'],x+294,170,5,AU)+px(['#...','#...','#...','####'],x-14,478,5,AU)+px(['...#','...#','...#','####'],x+294,478,5,AU);
 b+=T(40,538,'LOAD',46,'SilkB',G3)+T(44,574,'scan to add coins',29,'VT',LT)+T(44,606,'or check the balance',29,'VT',LT)+T(1495,538,'SPEND',46,'SilkB',AU,'letter-spacing="-4"')+T(1499,574,'scan to take the coins',29,'VT',LT);
 b+=T(44,694,'$ address',32,'VT',G3)+T(380,752,'$ private-key',32,'VT',AU)+bar(232,664,850,42,LT)+bar(963,722,836,42,'#ffe7a6');
 b+=T(946,752,'# keep it secret until you spend',30,'VT',AU,E)+T(1106,694,'# anyone may see this',30,'VT',G3);
 return {defs,b}}
module.exports={template};
