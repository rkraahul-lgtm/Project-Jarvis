'use strict';
/* Runs inside the Jarvis window and is never shown. The picture stays in this page: it is not shown, not saved and not sent. */
const globe=new URLSearchParams(location.search).has('globe'),{read,Hand,Globe}=window.JarvisHands,brain=globe?new Globe:new Hand;
const tell=(state,text)=>parent.postMessage({type:'jarvis:camera',state,text},location.origin);
let stop=false,stream=null,last=0,seenT=0,sign='',pressed=false,on=false;
const post=b=>fetch('/api/jarvis/hand',{method:'POST',headers:{'Content-Type':'application/json','X-Skydive':'1'},body:JSON.stringify(b)}).catch(()=>{});
const note=t=>fetch('/api/jarvis/note',{method:'POST',headers:{'Content-Type':'application/json','X-Skydive':'1'},body:JSON.stringify({text:t})}).catch(()=>{});
let lum=0,N={f:0,h:0,ms:0,t:performance.now()};const count=(h,ms)=>{N.f++;N.h+=h?1:0;N.ms+=ms;const d=performance.now()-N.t;if(d>5000){note(`looks ${(N.f/d*1000).toFixed(1)}/s, hand seen in ${Math.round(N.h/N.f*100)}%, ${Math.round(N.ms/N.f)} ms each, light ${lum}, sign ${sign}`);slow=globe&&N.ms/N.f>85;N={f:0,h:0,ms:0,t:performance.now()}}};let slow=false,moved=false;
const say=s=>{if(s!==sign){sign=s;tell('sign',s)}};
const R=new Worker('hand-reader.js');let wait=null;R.onmessage=e=>{const w=wait;wait=null;if(w)e.data.error?w[1](new Error(e.data.error)):w[0](e.data)};R.onerror=e=>{const w=wait;wait=null;if(w)w[1](new Error(e.message||'reader'))};
let broken='';R.addEventListener('error',e=>broken=e.message||'the reader file did not load');
const ask=(m,t,ms=25000)=>new Promise((a,b)=>{if(broken)return b(new Error(broken));const k=setTimeout(()=>{wait=null;b(new Error('no answer'))},ms),d=f=>x=>{clearTimeout(k);f(x)};wait=[d(a),d(b)];R.postMessage(m,t||[])});
async function one(frame){const a=await ask({frame},[frame]),got=a.hands;lum=a.lum;count(got.length,a.ms);window.lastMs=a.ms;
 parent.postMessage({type:'jarvis:points',hands:got.map(l=>l.map(p=>[1-p.x,p.y]))},location.origin);
 const t=performance.now()/1000,dt=Math.min(.2,Math.max(.008,t-(last||t-.033)));last=t;
 if(!on){on=true;tell('on','')}
 if(!got||!got.length){if(t-seenT>(globe?.8:.35)){brain.reset();if(pressed){pressed=false;await post({down:false})}}say('none');return}
 seenT=t;const g=got.map(l=>read(l,480,360));window.jarvisHand=g[0];
 if(globe){const o=brain.step(g,t,dt);say(o.sign);if(o.dx||o.dy||o.zoom)parent.postMessage({type:'jarvis:hand',dx:o.dx,dy:o.dy,zoom:o.zoom},location.origin)}
 else{const o=brain.step(g[0],t,dt);say(o.sign);pressed=o.down;await post({x:o.x,y:o.y,down:o.down,right:o.right,scroll:o.roll*dt*60})}}
const pause=ms=>new Promise(r=>setTimeout(r,ms));
async function go(){try{stream=await navigator.mediaDevices.getUserMedia({video:{width:640,height:480,frameRate:30},audio:false})}catch(e){note('camera: '+e.name);tell('error',e.name==='NotAllowedError'?'The camera is not allowed. Click the camera sign near the top of the window and allow it.':e.name==='NotReadableError'?'Another app is using the camera.':'No camera was found.');return}
 tell('load','');note('camera on');const tr=stream.getVideoTracks()[0];tr.onended=()=>tell('error','The camera stopped.');
 let used='';try{used=(await ask({start:true,hands:1},[],60000)).ready}catch(e){note('reader did not start: '+e.message);tell('error','The hand reader could not start.');console.error(e);return}
 note('reader ready, '+used);let bad=0;const safe=async f=>{if(slow&&!moved&&used==='GPU'){moved=true;try{used=(await ask({start:true,hands:1,cpu:true},[],60000)).ready;note('graphics chip is busy, reader moved to '+used)}catch(e){note('move failed: '+e.message)}}const a=performance.now();try{await one(f);bad=0}catch(e){console.error(e);if(++bad>10){stop=true;tell('error','The hand reader stopped. Turn hand control on again.')}}const took=performance.now()-a;if(took>60)await pause(12)};
 if(window.MediaStreamTrackProcessor){/* reads the camera directly, also when the window is minimised */
  const rd=new MediaStreamTrackProcessor({track:tr,maxBufferSize:1}).readable.getReader();
  while(!stop){const{value,done}=await rd.read();if(done)break;await safe(value)}}
 else{const V=document.createElement('video');V.muted=true;V.playsInline=true;V.srcObject=stream;await V.play();while(!stop){await safe(await createImageBitmap(V));await pause(8)}}}
const end=()=>{stop=true;if(stream)stream.getTracks().forEach(t=>t.stop());if(pressed)fetch('/api/jarvis/hand',{method:'POST',keepalive:true,headers:{'Content-Type':'application/json','X-Skydive':'1'},body:'{"down":false}'}).catch(()=>{})};addEventListener('pagehide',end);
go();
