'use strict';
/* From 21 hand points to what the hand means. No picture is used here, so it can be tested alone.
   Mouse: hand moves = pointer, thumb+index = left button (hold = drag), thumb+middle = right click, two fingers up = scroll, fist = rest.
   Globe: thumb+index = hold and drag, two fingers up = zoom, both hands pinched = pull apart to zoom. */
(root=>{
const D=(a,b)=>Math.hypot(a[0]-b[0],a[1]-b[1],a[2]-b[2]);
function read(lm,w,h){const P=i=>[lm[i].x*w,lm[i].y*h,lm[i].z*w],o=P(0),size=D(o,P(9))||1,out=(t,p)=>D(P(t),o)>D(P(p),o)*1.12;
 return{x:1-((lm[5].x+lm[9].x)/4+lm[8].x/2),y:(lm[5].y+lm[9].y)/4+lm[8].y/2,kx:1-(lm[5].x+lm[9].x)/2,ky:(lm[5].y+lm[9].y)/2,pinch:D(P(4),P(8))/size,right:D(P(4),P(12))/size,reach:D(P(8),o)/size,reachM:D(P(12),o)/size,
  index:out(8,6),middle:out(12,10),ring:out(16,14),little:out(20,18)}}
/* One Euro filter: steady when slow, quick when fast */
class Euro{constructor(c=1.1,b=9){this.c=c;this.b=b;this.v=null;this.d=0}
 next(x,dt){if(this.v===null){this.v=x;return x}const al=f=>1/(1+1/(2*Math.PI*f*dt)),d=(x-this.v)/dt;this.d+=(d-this.d)*al(1.5);this.v+=(x-this.v)*al(this.c+this.b*Math.abs(this.d));return this.v}}
const clamp=x=>Math.min(1,Math.max(0,x)),CLOSE=.3,OPEN=.45;
/* A pointing finger, an open hand and a loose hand all move the pointer. Only a clear pinch presses. */
class Hand{
 constructor(){this.reset()}
 reset(){this.fx=new Euro;this.fy=new Euro;this.down=false;this.r=false;this.two=0;this.p=0;this.q=0;this.y0=null;this.freeze=0;this.closing=0;this.from=null;this.at=null;this.moved=false;this.pos={x:.5,y:.5};this.old=[]}
 back(t){/* where the pointer was just before the fingers began to close */let p=this.pos;for(const q of this.old)if(q.t<=t-.16)p=q;return{x:p.x,y:p.y}}
 step(g,t,dt){
  const o={right:false,roll:0,sign:'move'},K=[g.kx??g.x,g.ky??g.y];
  const fist=!g.index&&!g.middle&&!g.ring&&!g.little&&g.pinch>CLOSE||g.reach<1.02,mid=g.middle||g.reachM>1.4;
  const nx=this.fx.next(clamp((g.x-.18)/.64),dt),ny=this.fy.next(clamp((g.y-.15)/.6),dt);
  this.p=!this.r&&g.pinch<CLOSE&&g.reach>1.15&&g.pinch<=g.right?this.p+1:0;
  if(!this.down&&(this.p>1||this.p&&g.pinch<.2)){this.down=true;if(!this.closing)this.pos=this.back(t);this.at={...this.pos};this.from=K;this.moved=false}
  else if(this.down&&g.pinch>OPEN){this.down=false;this.freeze=t+.15}
  this.q=!this.down&&g.right<CLOSE&&mid&&g.reachM>1.15&&g.pinch>CLOSE+.06?this.q+1:0;
  if(!this.r&&this.q>1){this.r=true;o.right=true;if(!this.closing)this.pos=this.back(t);this.freeze=t+.3}
  else if(this.r&&g.right>OPEN)this.r=false;
  const two=!this.down&&!this.r&&g.index&&g.middle&&!g.ring&&!g.little&&g.pinch>OPEN;this.two=two?this.two+1:0;
  const near=!this.down&&!this.r&&(g.pinch<OPEN&&g.reach>1.1||g.right<OPEN&&mid);
  if(this.two>=3){if(this.y0===null)this.y0=K[1];const d=this.y0-K[1];o.roll=Math.abs(d)<.025?0:(d-Math.sign(d)*.025);o.sign='scroll';this.closing=0}
  else{this.y0=null;
   if(this.down){o.sign='hold';const dx=K[0]-this.from[0],dy=K[1]-this.from[1];if(!this.moved&&Math.hypot(dx,dy)>.022)this.moved=true;
    if(this.moved){const e=1-Math.exp(-dt*16);this.pos={x:this.pos.x+(clamp(this.at.x+dx/.64)-this.pos.x)*e,y:this.pos.y+(clamp(this.at.y+dy/.6)-this.pos.y)*e}}}
   else if(fist)o.sign='rest';
   else if(near&&(!this.closing||t-this.closing<.5)){if(!this.closing){this.closing=t;this.pos=this.back(t)}}/* about to press: keep still, but never for long */
   else if(this.r||t<this.freeze||this.two){}
   else this.pos={x:nx,y:ny};
   if(!near&&!this.down)this.closing=0}
  this.old.push({t,x:this.pos.x,y:this.pos.y});while(this.old.length>1&&this.old[0].t<t-.6)this.old.shift();
  o.down=this.down;o.x=this.pos.x;o.y=this.pos.y;return o}}
/* For the globe: a fist, or thumb and finger together, takes hold of it. Two fingers up zoom. An open hand lets go. */
class Globe{constructor(){this.reset()}reset(){this.held=false;this.last=null;this.two=0;this.y0=null}
 step(gs,t,dt){const o={dx:0,dy:0,zoom:0,sign:'open'},g=gs[0],n=[g.index,g.middle,g.ring,g.little].filter(Boolean).length;
  const two=g.index&&g.middle&&!g.ring&&!g.little&&g.pinch>.4;this.two=two?this.two+1:0;
  this.held=!two&&(n===0||n===1&&!g.index||g.pinch<(this.held?.5:.33)||this.held&&n<2);
  if(this.held){const p=[g.kx,g.ky];if(this.last){const x=(p[0]-this.last[0])*.7,y=(p[1]-this.last[1])*.7;this.last=[this.last[0]+x,this.last[1]+y];if(Math.hypot(x,y)<.35){o.dx=x*2;o.dy=y*1.8}}else this.last=p;o.sign='drag'}
  else this.last=null;
  if(this.two>=2){if(this.y0===null)this.y0=g.ky;const d=this.y0-g.ky;o.zoom=Math.abs(d)<.02?0:Math.max(-2,Math.min(2,(d-Math.sign(d)*.02)*11))*dt;o.sign='zoom'}else this.y0=null;
  return o}}
root.JarvisHands={read,Hand,Globe};if(typeof module!=='undefined')module.exports=root.JarvisHands;
})(typeof window!=='undefined'?window:globalThis);
