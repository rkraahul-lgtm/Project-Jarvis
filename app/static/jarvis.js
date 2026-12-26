'use strict';
const $=i=>document.getElementById(i),q=s=>[...document.querySelectorAll(s)];
const J=async(u,b,m)=>{const r=await fetch(u,b||m?{method:m||'POST',headers:{'Content-Type':'application/json','X-Skydive':'1'},body:JSON.stringify(b||{})}:{});return r.json()};
let S={},G={},you='',askId='',cfg={},state='idle',talking=false,level=0,mic=0,view=null,gready=false,infoT=0;
const him=t=>{if(!t)return;$('him').textContent=t;if(you){const l=document.createElement('li');l.textContent=you;l.title=you+' : '+t;const u=$('tasks');if(u.querySelector('.dim'))u.textContent='';u.prepend(l);while(u.children.length>6)u.lastChild.remove();you=''}};
const heard=t=>{you=t;$('you').textContent=t?'“'+t+'”':''};
const info=(t,ms=9000)=>{$('info').textContent=t||'';clearTimeout(infoT);if(t)infoT=setTimeout(()=>$('info').textContent='',ms)};
const send=async t=>{heard(t);info('');try{const r=await J('/api/jarvis/tell',{text:t});if(!r.ok){info(r.error||'That did not work.',15000);}}catch{info('Jarvis is not running. Start him again.',60000)}};

/* ---- events from the engine */
const es=new EventSource('/api/events'),on=(n,f)=>es.addEventListener(n,e=>{try{f(JSON.parse(e.data))}catch(x){console.error(n,x)}});
on('notice',d=>{let m=String(d.message||'');if(m.startsWith('You said: '))heard(m.slice(10));else if(m.startsWith('Jarvis: '))him(m.slice(8));else info(m,d.kind==='warn'||d.kind==='error'?14000:6000)});
on('jarvis.say',d=>him(d.text));on('jarvis.heard',d=>heard(d.text));on('assistant.say',d=>him(d.text));on('voice.transcript',d=>heard(d.text));
on('voice.error',d=>info(d.message,14000));on('voice.ignored',d=>info(d.reason));on('task.finished',d=>him(d.message||d.summary));
on('confirm.request',d=>{askId=d.id;$('ask').hidden=false;$('him').textContent='Shall I go ahead? '+(d.description||d.raw||'')});
on('confirm.resolved',()=>{askId='';$('ask').hidden=true});
on('task.phase',d=>{state=d.phase});on('settings.changed',()=>load());
on('jarvis.globe',d=>{d.open?openGlobe(d):closeGlobe()});on('jarvis.globemove',d=>gready&&$('globe').contentWindow.postMessage({type:'jarvis:hand',dx:d.dx,dy:d.dy,zoom:d.zoom},'http://127.0.0.1:47861'));
on('jarvis.hand',d=>setHand(d));
on('jarvis.click',()=>info('Click',900));on('jarvis.timer',d=>him(d.text));
es.onerror=()=>info('Waiting for Jarvis…',4000);

/* ---- the globe */
function openGlobe(d){view=d.view;pilot=d.pilot||null;const f=$('globe');f.hidden=false;document.body.classList.add('globe');$('gclose').hidden=false;if(f.src!==d.url){gready=false;f.src=d.url;info('The globe is loading. The first time takes a little longer.',12000)}else if(gready)post()}
function closeGlobe(){document.body.classList.remove('pilot');pilot=null;const f=$('globe');f.hidden=true;f.removeAttribute('src');gready=false;document.body.classList.remove('globe');$('gclose').hidden=true}
let pilot=null,sent=0;const gp=m=>$('globe').contentWindow.postMessage(m,'http://127.0.0.1:47861'),told=ok=>{if(!pilot)return;const p=pilot;pilot=null;document.body.classList.toggle('pilot',!!ok);if(!ok)J('/api/jarvis/pilot',{found:false,flight:p.id||''})};
const post=()=>{document.body.classList.remove('pilot');gp({type:'jarvis:cockpit',on:false});sent=Date.now();const v=pilot?.id?{...view,follow:{kind:'aircraft',id:pilot.id,cockpit:true}}:view;gp({type:'gev:view',id:sent,view:v});if(pilot&&!pilot.id)gp({type:'jarvis:cockpit',on:true})};
addEventListener('message',e=>{if(e.source===$('globe').contentWindow&&e.origin==='http://127.0.0.1:47861'){if(e.data?.type==='gev:ready'){gready=true;if(view)post();light()}else if(e.data?.type==='jarvis:cockpit')told(e.data.ok);else if(e.data?.type==='gev:view-applied'){if(pilot?.id&&e.data.id===sent)told(e.data.ok);else if(!e.data.ok)info('Part of that view could not be shown.')}}
 else if(e.origin===location.origin&&e.data?.type==='jarvis:camera')camera(e.data);
 else if(e.origin===location.origin&&e.data?.type==='jarvis:points')points(e.data.hands);
 else if(e.origin===location.origin&&e.data?.type==='jarvis:hand'&&gready)$('globe').contentWindow.postMessage(e.data,'http://127.0.0.1:47861')});
const SIGN={mouse:{none:'Camera on. Show me your hand.',move:'Camera on. Your hand moves the mouse. Pinch to click.',hold:'Camera on. Holding.',scroll:'Camera on. Raise or lower two fingers to scroll.',rest:'Camera on. Resting.'},
 globe:{none:'I cannot see your hand. Hold it up, nearer the camera.',open:'I see your hand. Close your fist and move it.',drag:'Camera on. Turning the globe.',zoom:'Camera on. Zooming.'}};
let hand='off',odd=0;const hs=(t,on)=>{$('hstate').textContent=t;$('hstate').classList.toggle('on',!!on)};
/* the camera page is loaded in a corner nobody sees; removing it switches the camera off */
const light=()=>gready&&$('globe').contentWindow.postMessage({type:'jarvis:light',on:hand==='globe'},'http://127.0.0.1:47861');
function setHand(d){if(d.mode===hand&&$('camhold').firstChild)return;hand=d.mode;light();q('[data-s]').forEach(b=>b.classList.toggle('on',hand!=='off'&&b.dataset.s==='hand_'+hand));$('camhold').textContent='';
 $('hdraw').hidden=hand==='off';if(hand==='off'){hs('The camera is off.');return}hs('Starting the camera…');const f=document.createElement('iframe');f.allow='camera';f.title='Hand control';f.src='hands.html'+(hand==='globe'?'?globe=1':'');$('camhold').append(f)}
/* only the bones of the hand are drawn, never the picture */
const B=[[0,1,2,3,4],[0,5,6,7,8],[5,9,13,17],[9,10,11,12],[13,14,15,16],[0,17,18,19,20]];
function points(hs){const c=$('hdraw'),k=c.getContext('2d'),w=c.width,h=c.height;k.clearRect(0,0,w,h);k.lineWidth=3;k.lineJoin='round';for(const p of hs){k.strokeStyle='#3fd2ff';for(const l of B){k.beginPath();l.forEach((i,n)=>k[n?'lineTo':'moveTo'](p[i][0]*w,p[i][1]*h));k.stroke()}k.fillStyle='#ffb84d';for(const i of [4,8,12]){k.beginPath();k.arc(p[i][0]*w,p[i][1]*h,4.5,0,7);k.fill()}}}
function camera(m){if(hand==='off')return;if(m.state==='error'){info(m.text,15000);J('/api/jarvis/handmode',{mode:'off'});return}if(m.state==='load'){hs('Camera on. Warming up the hand reader. This can take ten seconds.',1);return}hs(m.state==='on'?SIGN[hand].none:SIGN[hand][m.text]||SIGN[hand].none,1)}
addEventListener('pagehide',()=>{if(hand!=='off')fetch('/api/jarvis/handmode',{method:'POST',keepalive:true,headers:{'Content-Type':'application/json','X-Skydive':'1'},body:'{"mode":"off"}'})});

/* ---- what is on the screen */
const hh=n=>String(n).padStart(2,'0');
/* the only two things he cannot do without; shown on the main screen, never as a window that opens by itself */
function need(){const k=S.brain!=='local'&&!S.gemini_key,n=!S.allowed?'a':k?'k':'';$('need').hidden=!n;$('ear').hidden=!!n;if(!n)return;$('needt').textContent=n==='a'?'Before I can listen and work, sir, I need your permission to see the screen and use the mouse and keyboard. You will be asked only once.':'I also need your Gemini key, sir, before I can listen.';$('needb').textContent=n==='a'?'Allow':'Add the key';$('needb').onclick=n==='a'?async()=>{await J('/api/permissions',{screen:true,mouse:true,keyboard:true});S.allowed=true;need()}:openSet}
function ear(){const e=$('ear'),bad=!!S.listen_error&&!S.listening&&!S.wake;e.className=S.wake||S.listening&&!S.paused?'on':bad?'bad':'';e.textContent=S.starting?'Connecting to Gemini…':S.paused?'Listening is paused. Press Continue.':S.listening?(S.brain==='local'?'I am listening (this laptop)':'I am listening. Just speak.'):S.wake?'Say “Hey Jarvis”':bad?'I cannot hear you: '+S.listen_error:'I am not listening. Press Listen.'}
function tick(){const d=new Date(),h=d.getHours();$('clock').textContent=hh(h)+':'+hh(d.getMinutes());$('date').textContent=d.toLocaleDateString('en-GB',{weekday:'long',day:'numeric',month:'long',year:'numeric'});$('hello').textContent='Good '+(h<12?'morning':h<17?'afternoon':'evening')+', '+(S.call_me||'sir');
 const u=$('desk'),row=(a,c)=>{const l=document.createElement('li');l.textContent=a;l.title=a;if(c)l.className=c;u.append(l)};u.textContent='';const w=S.weather;if(w)row(`${w.place}: ${w.low}° to ${w.high}°`+(w.rain?`, rain ${w.rain}%`:''));
 const t=(S.timers||[]).filter(x=>x.at*1000>Date.now()).slice(0,3);for(const x of t){const s=Math.round(x.at-Date.now()/1000);row((s>3600?Math.floor(s/3600)+':'+hh(Math.floor(s%3600/60)):Math.floor(s/60))+':'+hh(s%60)+'  '+(x.text||'Timer'))}
 for(const n of S.notes||[])row('Note: '+n);if(!u.children.length)row('Say “remind me in 20 minutes to call Mohan”, or “note that…”.','dim')}
async function poll(){try{S=await J('/api/jarvis/status');odd=S.hand!==hand?odd+1:0;if(odd>1){odd=0;setHand({mode:S.hand})}talking=S.talking;$('bat').textContent=S.battery==null?'Not known':S.battery+'%'+(S.charging?', charging':'');$('batb').style.width=(S.battery||0)+'%';$('mem').textContent=S.memory==null?'Not known':S.memory+'%';$('memb').style.width=(S.memory||0)+'%';
 $('brain').textContent=S.brain==='local'?'This laptop':'Gemini Live';$('vname').textContent={fish:'Fish',deep:'Deep',windows:'Windows'}[S.voice_used]||(cfg.voice_engine==='gemini'?'Gemini':S.fish_key&&cfg.fish_voice&&cfg.voice_engine==='auto'?'Fish':'Deep');
 $('sky').textContent=S.weather?S.weather.place+', '+S.weather.now+'°, '+S.weather.sky:S.city?'':'Set your city in Settings for the weather';ear();$('mic').textContent=S.paused?'Continue':S.listening?'Listening':'Listen';$('mic').classList.toggle('on',S.listening&&!S.paused);
 need();tick()}catch{}setTimeout(poll,talking?500:1200)}
setInterval(async()=>{if(!talking&&!S.listening){level*=.7;mic*=.7;return}if(document.hidden)return;try{const r=await J('/api/jarvis/level');level=r.level;mic=r.mic}catch{}},110);
setInterval(tick,1000);

/* ---- buttons */
$('tell').onsubmit=e=>{e.preventDefault();const t=$('text').value.trim();if(t){$('text').value='';send(t)}};
$('mic').onclick=async()=>{const r=await J('/api/jarvis/listen',{on:!S.listening||S.paused});if(!r.ok){info(r.error,15000);}};
$('stop').onclick=()=>J('/api/stop',{reason:'Stop button'});$('yes').onclick=()=>askId&&J('/api/confirm/'+askId,{approve:true});$('no').onclick=()=>askId&&J('/api/confirm/'+askId,{approve:false});
$('brain').onclick=()=>J('/api/jarvis/skill',{action:S.brain==='local'?'use_gemini':'use_local'});
q('[data-t]').forEach(b=>b.onclick=()=>send(b.dataset.t));q('[data-s]').forEach(b=>b.onclick=async()=>{const r=await J('/api/jarvis/skill',{action:b.dataset.s});if(!r.ok)info(r.error,14000)});
$('gclose').onclick=()=>J('/api/jarvis/skill',{action:'close_globe'});

/* ---- settings */
const patch=p=>J('/api/settings',{patch:p});
async function load(){const s=await J('/api/state');cfg=s.settings||{};$('ve').value=cfg.voice_engine==='fish'?'auto':cfg.voice_engine||'auto';$('speak').checked=!!cfg.live_speak;$('cm').value=cfg.call_me||'';$('city').value=cfg.city||'';$('las').checked=!!cfg.auto_listen;$('wakeon').checked=cfg.wake_on!==false;$('wake').checked=!!cfg.voice?.require_wake;$('memt').value=cfg.memory_text||'';$('lp').value=cfg.local_provider||'lmstudio'}
async function openSet(){await load();S=await J('/api/jarvis/status');$('allow').textContent=S.allowed?'Allowed':'Allow';$('allow').disabled=S.allowed;$('gk').textContent=S.gemini_key?'A key is saved.':'No key is saved yet.';$('gk').className=S.gemini_key?'ok':'';$('fk').textContent=S.fish_key?'A Fish key is saved.':'No Fish key yet. Until then he uses the Deep voice.';$('fk').className=S.fish_key?'ok':'';if(!$('set').open)$('set').showModal();fish();models();accounts()}
async function fish(){const f=$('fv');f.innerHTML='<option value="">None chosen</option>';if(!S.fish_key)return;const r=await J('/api/jarvis/fish');if(!r.ok){$('fk').textContent=r.error;return}for(const v of r.voices)f.add(new Option(v.name,v.id));f.value=cfg.fish_voice||'';if(!r.voices.length)$('fk').textContent='The key works, but there is no voice in your Fish account yet.'}
async function models(){const p=$('lp').value,m=$('lm');m.innerHTML='<option value="">The one that is loaded</option>';const r=await J('/api/providers/'+p+'/models');for(const x of r.models||[]){const id=x.id||x;m.add(new Option(id,id))}m.value=cfg.local_model||'';$('lms').textContent=r.error?'Start '+$('lp').selectedOptions[0].text+' and load a model.':''}
async function accounts(){const r=await J('/api/providers'),b=$('prov');b.textContent='';for(const p of r.providers||[]){if(['demo','gemini','lmstudio','ollama'].includes(p.id))continue;const st=p.status||{},d=document.createElement('div');d.className='pv';const n=document.createElement('span');n.textContent=p.name+(st.label?' : '+st.label:'');d.append(n);
 const add=(t,f)=>{const x=document.createElement('button');x.type='button';x.textContent=t;x.onclick=f;d.append(x)};
 if(String(p.kind).startsWith('oauth'))add('Sign in',async()=>{const z=await J('/api/providers/'+p.id+'/login',{});info(z.message||z.error||'')});else add('Key',async()=>{const k=document.createElement('input');k.type='password';k.placeholder='Paste the key, then Enter';k.onkeydown=async e=>{if(e.key==='Enter'){e.preventDefault();const z=await J('/api/providers/'+p.id+'/key',{key:k.value});k.value='';if(z.ok)accounts();else n.textContent=z.error}};n.replaceChildren(k);k.focus()});
 add(cfg.provider===p.id?'In use':'Use',async()=>{const me=cfg.provider===p.id;await J('/api/providers/'+(me?'gemini':p.id)+'/select',{});if(!me)await J('/api/liveworker',{on:true});await load();accounts()});b.append(d)}}
$('gear').onclick=openSet;$('allow').onclick=async()=>{await J('/api/permissions',{screen:true,mouse:true,keyboard:true});openSet()};
$('gsave').onclick=async()=>{const r=await J('/api/startkey',{key:$('gkey').value});$('gkey').value='';if(r.ok)await openSet();$('gk').textContent=r.message||r.error};
$('gget').onclick=()=>open('https://aistudio.google.com/apikey');$('fget').onclick=()=>open('https://fish.audio/app/');
$('fsave').onclick=async()=>{const r=await J('/api/jarvis/fishkey',{key:$('fkey').value});$('fkey').value='';if(!r.ok){$('fk').textContent=r.error;return}openSet()};
$('ve').onchange=()=>patch({voice_engine:$('ve').value});$('fv').onchange=()=>patch({fish_voice:$('fv').value,fish_voice_name:$('fv').selectedOptions[0].text});$('speak').onchange=()=>J('/api/livespeak',{on:$('speak').checked});$('hear').onclick=()=>J('/api/jarvis/hear',{});
const local=async()=>{await patch({local_provider:$('lp').value,local_model:$('lm').value});if(S.brain==='local')J('/api/jarvis/brain',{to:'local'})};$('lp').onchange=async()=>{cfg.local_model='';$('lm').value='';await local();models()};$('lm').onchange=local;
$('cm').onchange=()=>patch({call_me:$('cm').value.trim()||'sir'});$('city').onchange=()=>patch({city:$('city').value.trim()});$('wakeon').onchange=()=>patch({wake_on:$('wakeon').checked});$('las').onchange=()=>patch({auto_listen:$('las').checked});$('wake').onchange=()=>patch({voice:{require_wake:$('wake').checked}});$('msave').onclick=()=>patch({memory_text:$('memt').value});
$('quit').onclick=()=>{J('/api/jarvis/quit',{});$('set').close();him('Goodbye, '+(S.call_me||'sir')+'. You can close this window.')};
$('sheet').addEventListener('keydown',e=>{if(e.key==='Enter'&&e.target.tagName==='INPUT')e.preventDefault()});

/* ---- the core */
const C=$('core'),x=C.getContext('2d'),calm=matchMedia('(prefers-reduced-motion:reduce)').matches;let W,H,D,T=0,t0=0;const v={x:0,y:0,r:0,a:0,c:[63,210,255]};
const size=()=>{D=Math.min(devicePixelRatio||1,1.5);W=innerWidth;H=innerHeight;C.width=W*D;C.height=H*D};addEventListener('resize',size);size();v.x=W/2;v.y=H*.4;
const mix=(a,b,k)=>a+(b-a)*k;
let skip=0;function frame(n){if(hand!=='off'&&++skip%3){requestAnimationFrame(frame);return}const dt=Math.min(.05,(n-t0)/1000);t0=n;const g=document.body.classList.contains('globe'),busy=['thinking','acting','starting'].includes(state)||/^(Working|Thinking|Making)/.test(S.label||''),e=1-Math.exp(-dt*6);T+=dt*(calm?.2:busy?3.2:S.listening?1.6:1);
 const a=talking?level:S.listening?.12+mic*2:.05;v.a=mix(v.a,Math.min(1,a),Math.min(1,dt*18));v.r=mix(v.r,g?44:Math.min(W*.19,H*.255),e);v.x=mix(v.x,W/2,e);v.y=mix(v.y,g?70:H*.385,e);
 const c=askId?[255,184,77]:[63,210,255];for(let i=0;i<3;i++)v.c[i]=mix(v.c[i],c[i],e);draw(g);requestAnimationFrame(frame)}
function draw(small){x.setTransform(D,0,0,D,0,0);x.clearRect(0,0,W,H);const r=v.r,X=v.x,Y=v.y,c=v.c.map(Math.round).join(),A=(q,s,l,w,o,k)=>{x.strokeStyle=`rgba(${k||c},${o})`;x.lineWidth=w*r/190;x.beginPath();x.arc(X,Y,q*r,s,s+l);x.stroke()};
 let gr=x.createRadialGradient(X,Y,0,X,Y,r*1.55);gr.addColorStop(0,`rgba(${c},${.34+v.a*.4})`);gr.addColorStop(.45,`rgba(${c},.10)`);gr.addColorStop(1,`rgba(${c},0)`);x.fillStyle=gr;x.beginPath();x.arc(X,Y,r*1.55,0,7);x.fill();
 if(small){x.fillStyle='rgba(2,10,18,.72)';x.beginPath();x.arc(X,Y,r*1.06,0,7);x.fill()}
 const ticks=(q,l,n,w,o,s)=>{x.strokeStyle=`rgba(${c},${o})`;x.lineWidth=w;x.beginPath();for(let i=0;i<n;i++){const t=s+i*2*Math.PI/n,L=i%5?l:l*1.9;x.moveTo(X+Math.cos(t)*q*r,Y+Math.sin(t)*q*r);x.lineTo(X+Math.cos(t)*(q-L)*r,Y+Math.sin(t)*(q-L)*r)}x.stroke()};
 ticks(1,.035,120,1.2,.75,T*.05);for(let i=0;i<3;i++)A(.9,-T*.22+i*2.094,1.5,9,.72);for(let i=0;i<8;i++)A(.825,T*.4+i*.785,.46,2,.9,'255,184,77');for(let i=0;i<4;i++)A(.74,-T*.75+i*1.571,.85,5,.85,'150,236,255');
 x.strokeStyle=`rgba(${c},.85)`;x.lineWidth=1.6;x.beginPath();for(let i=0;i<96;i++){const t=i*Math.PI/48,l=.03+v.a*.17*Math.abs(Math.sin(i*1.9+T*6)*Math.sin(i*.53-T*2.4));x.moveTo(X+Math.cos(t)*r*.6,Y+Math.sin(t)*r*.6);x.lineTo(X+Math.cos(t)*r*(.6+l),Y+Math.sin(t)*r*(.6+l))}x.stroke();
 for(let i=0;i<10;i++)A(.49,T*.16+i*.6283,.44,12,.5);A(.4,-T*1.1,5.4,1.6,.95,'233,251,255');
 const k=(.2+v.a*.07)*r;gr=x.createRadialGradient(X,Y,0,X,Y,k*1.5);gr.addColorStop(0,'#f6feff');gr.addColorStop(.5,`rgba(${c},.95)`);gr.addColorStop(1,`rgba(${c},0)`);x.fillStyle=gr;x.beginPath();x.arc(X,Y,k*1.5,0,7);x.fill()}
requestAnimationFrame(t=>{t0=t;frame(t)});
load().then(poll);
