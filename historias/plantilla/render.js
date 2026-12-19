// Uso: node render.js spec.json salida.jpg
// spec: {tipo:'partido'|'formacion'|'previa', ...}
const {chromium} = require('playwright');
const fs = require('fs'); const path = require('path');
const D = __dirname;
const spec = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const out = process.argv[3];
const img = f => f.startsWith('esc/site:') ? 'data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==" data-site="'+f.slice(9) : 'file://' + path.join(D, f);
const esc = s => String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;');

const CSS = `
@font-face{font-family:P;font-weight:600;src:url(${img('poppins-600.woff2')})}
@font-face{font-family:P;font-weight:700;src:url(${img('poppins-700.woff2')})}
@font-face{font-family:P;font-weight:800;src:url(${img('poppins-800.woff2')})}
*{margin:0;padding:0;box-sizing:border-box}
body{width:1080px;height:1920px;font-family:P;color:#fff;overflow:hidden;
 background:radial-gradient(ellipse at 50% 30%,#3a0d10 0%,#160607 55%,#0b0b0b 100%);position:relative}
.top{position:absolute;top:150px;left:0;right:0;text-align:center}
.top img{height:78px}
.pill{display:inline-block;background:#d7262e;color:#fff;font-weight:800;font-size:40px;letter-spacing:3px;
 padding:12px 38px;border-radius:60px;text-transform:uppercase}
.pill.vivo::before{content:'';display:inline-block;width:22px;height:22px;border-radius:50%;background:#fff;margin-right:16px;vertical-align:3px}
.comp{font-weight:700;font-size:38px;letter-spacing:2px;text-transform:uppercase;color:#ffd9da;margin-top:26px}
.mid{position:absolute;left:0;right:0;text-align:center}
.score{display:flex;align-items:center;justify-content:center;gap:30px}
.team{width:330px;text-align:center}
.team img{width:230px;height:230px;object-fit:contain;filter:drop-shadow(0 10px 30px rgba(0,0,0,.6))}
.team .n{font-weight:800;font-size:44px;text-transform:uppercase;margin-top:22px;line-height:1.05}
.goles{font-weight:800;font-size:190px;line-height:1;min-width:300px;letter-spacing:-4px}
.goles span{color:#d7262e;margin:0 14px}
.min{font-weight:700;font-size:44px;color:#ffd9da;margin-top:10px}
.line{width:160px;height:8px;background:#d7262e;margin:56px auto 46px;border-radius:4px}
.titulo{font-weight:800;font-size:92px;line-height:1.02;text-transform:uppercase;padding:0 70px}
.bajada{font-weight:600;font-size:44px;line-height:1.3;padding:0 90px;margin-top:34px;color:#eee}
.goleador{font-weight:700;font-size:50px;margin-top:24px}
.foot{position:absolute;bottom:200px;left:0;right:0;text-align:center;font-weight:700;font-size:34px;color:#ffb3b6;letter-spacing:1px}
.xi{margin:40px auto 0;width:860px;text-align:left}
.xi div{font-weight:700;font-size:42px;line-height:1.4;border-bottom:2px solid rgba(255,255,255,.12)}
.xi div b{display:inline-block;width:70px;color:#d7262e}
.dt{font-weight:600;font-size:40px;margin-top:26px;color:#ffd9da}
.match{display:flex;align-items:center;justify-content:center;gap:24px;margin:0 60px;padding:34px 20px;
 background:rgba(255,255,255,.06);border-radius:36px;border:2px solid rgba(215,38,46,.5)}
.match img{width:150px;height:150px;object-fit:contain}
.match .c{width:420px}
.match .vs{font-weight:800;font-size:54px;line-height:1.1;margin:6px 0}
.match .h{font-weight:800;font-size:56px;color:#fff;background:#d7262e;border-radius:20px;padding:4px 20px;display:inline-block;margin-top:10px}
.match .t{font-weight:700;font-size:30px;color:#ffd9da;text-transform:uppercase;letter-spacing:1px;line-height:1.25}
`;

function team(t){return `<div class="team"><img src="${img('esc/'+t.escudo)}"><div class="n">${esc(t.nombre)}</div></div>`}

let body = `<div class="top"><img src="${img('ahora-noticias_horizontal_blanco.svg')}"><div style="height:46px"></div>
 <span class="pill ${spec.vivo?'vivo':''}">${esc(spec.pill)}</span><div class="comp">${esc(spec.comp||'')}</div></div>`;

if (spec.tipo === 'partido') {
  body += `<div class="mid" style="top:620px"><div class="score">${team(spec.local)}
   <div><div class="goles">${spec.gl}<span>-</span>${spec.gv}</div>${spec.min?`<div class="min">${esc(spec.min)}</div>`:''}</div>
   ${team(spec.visitante)}</div>
   <div class="line"></div><div class="titulo">${esc(spec.titulo)}</div>
   ${spec.goleador?`<div class="goleador">⚽ ${esc(spec.goleador)}</div>`:''}
   ${spec.bajada?`<div class="bajada">${esc(spec.bajada)}</div>`:''}</div>`;
} else if (spec.tipo === 'formacion') {
  body += `<div class="mid" style="top:500px"><div class="team" style="width:auto"><img src="${img('esc/'+spec.equipo.escudo)}" style="width:170px;height:170px"><div class="n">${esc(spec.equipo.nombre)}</div></div>
   <div class="xi">${spec.xi.map((n,i)=>`<div><b>${i+1}</b>${esc(n)}</div>`).join('')}</div>
   <div class="dt">DT: ${esc(spec.dt)}</div></div>`;
} else if (spec.tipo === 'previa') {
  body += `<div class="mid" style="top:470px"><div class="titulo" style="font-size:80px">${esc(spec.titulo)}</div><div class="line" style="margin:34px auto"></div>
   ${spec.partidos.map(p=>`<div class="match" style="margin-bottom:40px"><img src="${img('esc/'+p.local.escudo)}">
     <div class="c"><div class="t">${esc(p.comp)}</div><div class="vs">${esc(p.local.corto)} vs ${esc(p.visitante.corto)}</div><div class="h">${esc(p.hora)}</div><div class="t" style="margin-top:12px;font-size:28px">${esc(p.lugar)}</div></div>
     <img src="${img('esc/'+p.visitante.escudo)}"></div>`).join('')}
   ${spec.bajada?`<div class="bajada" style="margin-top:20px">${esc(spec.bajada)}</div>`:''}</div>`;
}
if (spec.foot !== '') body += `<div class="foot">${esc(spec.foot || 'SEGUÍ EL MINUTO A MINUTO EN NUESTRAS HISTORIAS')}</div>`;

(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({viewport:{width:1080,height:1920}, deviceScaleFactor:1});
  const tmp = path.join(D, '_tmp.html');
  fs.writeFileSync(tmp, `<!doctype html><html><head><meta charset="utf-8"><style>${CSS}</style></head><body>${body}</body></html>`);
  await p.goto('file://'+tmp); await p.evaluate(()=>document.fonts.ready); await p.waitForTimeout(300);
  await p.screenshot({path: out, type:'jpeg', quality:90});
  const ov = await p.evaluate(()=>[...document.querySelectorAll('img[data-site]')].map(i=>{const r=i.getBoundingClientRect();return {src:i.dataset.site,x:r.x,y:r.y,w:r.width,h:r.height}}));
  fs.writeFileSync(out.replace(/\.jpg$/,'.json'), JSON.stringify(ov));
  await b.close();
})();
