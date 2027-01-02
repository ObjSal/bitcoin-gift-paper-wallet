// Genesis note
const L=require('./lib');const {T,M,E,fit}=L;const C=921.5,OY=382;
const INK='#0c3033',OR='#e06a0a',PAPER='#f6f0e0',PO='#f0c48c';
function rosette(x,y,r,f=PAPER,ink=INK){return `<circle cx="${x}" cy="${y}" r="${r}" fill="${ink}"/>`+L.ring(x,y,r*.66,r*.95,12,6,f,.9)+L.ring(x,y,r*.5,r*.7,16,4,f,.8)+`<circle cx="${x}" cy="${y}" r="${r*.5}" fill="${ink}" stroke="${f}" stroke-width="1.5"/>`}
// an engraved B with serifs: letter plus two bars
const bs=(x,y,s,f)=>`<g fill="${f}"><text x="${x}" y="${y+s*.36}" font-size="${s}" font-family="Play" text-anchor="middle">B</text>${[-.13,.05].map(d=>`<rect x="${x+d*s-s*.02}" y="${y-s*.49}" width="${s*.075}" height="${s*.17}"/><rect x="${x+d*s-s*.02}" y="${y+s*.32}" width="${s*.075}" height="${s*.17}"/>`).join('')}</g>`;
const oval=(rx,ry,o)=>`<ellipse cx="${C}" cy="${OY}" rx="${rx}" ry="${ry}" ${o}/>`;
const box=(x,y,w,h)=>`<rect x="${x-9}" y="${y-9}" width="${w+18}" height="${h+18}" fill="#fffdf6" stroke="${INK}" stroke-width="3"/><rect x="${x-4}" y="${y-4}" width="${w+8}" height="${h+8}" fill="#fffdf6" stroke="${INK}" stroke-width="1"/>`;
function template(fig='engraved.png'){
 const defs=`<clipPath id="ov">${oval(204,232,'')}</clipPath><clipPath id="in"><rect x="58" y="58" width="1727" height="668"/></clipPath>
 <radialGradient id="wash" gradientUnits="userSpaceOnUse" cx="${C}" cy="${OY}" r="900"><stop offset="0" stop-color="#f7c27a"/><stop offset=".45" stop-color="#f9ddb0"/><stop offset="1" stop-color="${PAPER}"/></radialGradient>
 <radialGradient id="hal" gradientUnits="userSpaceOnUse" cx="${C}" cy="${OY-40}" r="300"><stop offset="0" stop-color="#fff8e8"/><stop offset="1" stop-color="#d9c596"/></radialGradient>
`;
 let b=`<rect width="1843" height="784" fill="${PAPER}"/><rect x="40" y="40" width="1763" height="704" fill="url(#wash)"/>`;
 // tint: wide guilloche over the whole field
 b+=`<g clip-path="url(#in)" opacity=".62">`;for(const [r1,r2,l,k] of [[290,470,30,8],[470,640,42,8],[640,800,54,8],[800,960,66,8]])b+=L.ring(C,OY,r1,r2,l,k,PO,1.1);b+=`</g>`;
 // border: dark band with white waves and the first block's id
 b+=`<path d="M10 10H1833V774H10ZM58 58V726H1785V58Z" fill-rule="evenodd" fill="${INK}"/>`;
 for(const y of [34,750])b+=L.band(70,1773,y,19,62,6,PAPER,.9);for(const x of [34,1809])b+=L.band(70,714,x,19,62,6,PAPER,.9,true);
 b+=`<path d="M4 4H1839V780H4ZM64 64V720H1779V64Z" fill="none" stroke="${INK}" stroke-width="2"/>`;
 for(const y of [34,750])b+=`<rect x="380" y="${y-11}" width="1083" height="22" fill="${INK}"/>`+fit(C,y+6.5,y<99?'0000000000 19d6689c085ae165 831e934ff763ae46 a2a6c172b3f1b60a 8ce26f':'BLOCK 0  ·  3 JANUARY 2009 18:15:05 UTC  ·  NONCE 2083236893  ·  50 BITCOIN',18,1060,'STM',PAPER,M);
 for(const [x,y] of [[48,48],[1795,48],[48,736],[1795,736]])b+=rosette(x,y,46)+bs(x,y,30,PAPER);
 // portrait
 b+=oval(262,290,`fill="${INK}"`)+`<g>`;
 let w='';for(let j=0;j<8;j++)w+=L.polar(C,OY,t=>1+.066*Math.sin(44*t+j/8*2*Math.PI),1600,237,265);
 b+=`</g><path d="${w}" fill="none" stroke="${PAPER}" stroke-width=".9" opacity=".8"/>`;
 b+=oval(258,286,`fill="none" stroke="${PAPER}" stroke-width="1.5"`)+oval(214,242,`fill="${INK}" stroke="${PAPER}" stroke-width="2"`)+oval(204,232,`fill="url(#hal)"`);
 b+=`<g clip-path="url(#ov)">`;let h='';for(let y=96;y<650;y+=6)h+=`M690 ${y}H1152`;b+=`<path d="${h}" stroke="${INK}" stroke-width="1.1" opacity=".55"/>`;
 b+=`<image href="${L.img(fig)}" x="${C-437*.78}" y="112" width="${880*.78}" height="${677*.78}"/></g>`;
 b+=oval(204,232,`fill="none" stroke="${INK}" stroke-width="4"`);
 // titles
 b+=fit(92,124,'BITCOIN',62,390,'Cinzel',INK)+T(92,158,'The Genesis Note',34,'Frak',OR)+T(482,157,'Series 2027',21,'Play',INK,E);
 // headline, left of the portrait
 b+=['Chancellor','on brink of','second bailout','for banks'].map((t,i)=>T(506,312+i*40,t,37,'Frak',INK,M)).join('')+`<path d="M420 268H592M420 448H592" stroke="${INK}" stroke-width="2"/><path d="M420 273H592M420 453H592" stroke="${INK}" stroke-width=".8"/>`+T(506,258,'3 JAN 2009',20,'Play',OR,M)+T(506,478,'written in block 0',19,'Play',INK,M);
 // orange seal, right of the portrait
 b+=`<path d="${L.polar(1336,366,t=>92+5*Math.sin(40*t),1600)}" fill="${OR}"/>`;
 b+=L.ring(1336,366,62,88,20,6,PAPER,1)+`<circle cx="1336" cy="366" r="60" fill="${OR}" stroke="${PAPER}" stroke-width="2"/>`+bs(1336,366,92,PAPER)+['Verify,','don’t trust'].map((t,i)=>T(1336,508+i*40,t,37,'Frak',INK,M)).join('');
 // codes
 b+=box(88,198,300,300)+box(1455,198,300,300);
 b+=fit(87,544,'LOAD',40,150,'Cinzel',INK)+T(88,574,'Scan to add coins',23,'Play',INK)+T(88,604,'or check the balance',23,'Play',INK);
 b+=fit(1454,544,'SPEND',40,178,'Cinzel','#a64400')+T(1455,574,'Scan to take the coins',23,'Play',INK);
 // serial numbers: the key at the top right, the address at the bottom left
 b+=`<rect x="1050" y="84" width="706" height="46" fill="#fffdf6" stroke="${INK}" stroke-width="2"/>`+T(1756,157,'PRIVATE KEY · KEEP IT SECRET UNTIL YOU SPEND',23,'Play','#7a2e00',E);
 b+=`<rect x="92" y="668" width="794" height="44" fill="#fffdf6" stroke="${INK}" stroke-width="2"/>`+T(92,657,'ADDRESS · ANYONE MAY SEE THIS',23,'Play',INK);
 b+=`<rect x="1463" y="646" width="284" height="60" fill="#fffdf6" stroke="${INK}" stroke-width="2"/>`+T(1478,690,'$',40,'Play',INK);
 return {defs,b}}
module.exports={template};
