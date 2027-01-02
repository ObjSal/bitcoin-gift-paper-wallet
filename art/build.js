// Draws the three bill pictures, without address, key and codes: js/bill_generator.js adds those.
// Then the thumbnails for the generator page, as finished bills with texts that are no address and no key.
//     node build.js [folder for the pictures] [folder with colour.png, engraved.png and pixels.png]
const {chromium}=require('playwright');const fs=require('fs'),path=require('path'),L=require('./lib');
const DIR=path.resolve(process.argv[2]||path.join(__dirname,'..','assets','bills'));
if(process.argv[3])L.OUT=path.resolve(process.argv[3]);
const JS=n=>fs.readFileSync(path.join(__dirname,'..','js',n),'utf8');
const pad=(s,n)=>(s+' '+s).padEnd(n,'x').slice(0,n).replace(/ /g,'x');
(async()=>{fs.mkdirSync(DIR,{recursive:true});const b=await chromium.launch();
await Promise.all(['genesis','cypherpunk','terminal'].map(async n=>{
 const p=await b.newPage({viewport:{width:1843,height:784}});const {defs,b:body}=require('./'+n).template();
 await p.setContent('<body style="margin:0">'+L.svg(body,defs));await p.evaluate(()=>document.fonts.ready);await p.waitForTimeout(200);
 const png=await p.screenshot({path:path.join(DIR,n+'.png')});
 await p.route('http://sample.invalid/',r=>r.fulfill({contentType:'text/html',body:'<canvas></canvas>'}));await p.goto('http://sample.invalid/');for(const f of ['qr_generator.js','bill_generator.js'])await p.addScriptTag({content:JS(f)});
 const [full,small]=await p.evaluate(async([src,n,a,k])=>{const i=new Image();i.src=src;await i.decode();
  const full=BillGenerator.generateBillDataURL(i,a,k,'segwit',false,'mainnet',n);const j=new Image();j.src=full;await j.decode();
  const c=document.createElement('canvas');c.width=640;c.height=272;const x=c.getContext('2d');x.imageSmoothingQuality='high';x.drawImage(j,0,0,640,272);return [full,c.toDataURL('image/jpeg',.86)]},
  ['data:image/png;base64,'+png.toString('base64'),n,pad('bc1qSAMPLE',42),pad('KSAMPLE',52)]);
 fs.writeFileSync(path.join(DIR,n+'-small.jpg'),Buffer.from(small.split(',')[1],'base64'));
 if(process.env.FULL)fs.writeFileSync(path.join(DIR,n+'-sample.png'),Buffer.from(full.split(',')[1],'base64'));
}));await b.close()})()
