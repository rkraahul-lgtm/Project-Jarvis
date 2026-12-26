'use strict';
/* A background thread: camera frame in, 21 points for each hand out. It keeps no picture. */
self.exports={};self.module={exports:self.exports};importScripts('hand/vision.js');
(()=>{const V=self.module.exports;let L=null,last=0,lum=0,n=0;const P=new OffscreenCanvas(16,12).getContext('2d',{willReadFrequently:true});const C=new OffscreenCanvas(480,360),X=C.getContext('2d',{willReadFrequently:true});
onmessage=async e=>{const m=e.data;try{
 if(m.start){const make=d=>V.HandLandmarker.createFromOptions({wasmLoaderPath:'hand/vision_wasm_internal.js',wasmBinaryPath:'hand/vision_wasm_internal.wasm'},{baseOptions:{modelAssetPath:'hand/hand_landmarker.bin',delegate:d},runningMode:'VIDEO',numHands:m.hands,minHandDetectionConfidence:.3,minHandPresenceConfidence:.35,minTrackingConfidence:.35});let used='GPU';
  try{if(m.cpu)throw 0;L=await make('GPU');X.fillStyle='#777';X.fillRect(0,0,480,360);L.detectForVideo(X.getImageData(0,0,480,360),last=1)}catch(x){used='CPU';const old=L;L=await make('CPU');if(old)try{old.close()}catch{}}
  postMessage({ready:used});return}
 X.filter=lum&&lum<95?`brightness(${Math.min(2.4,115/lum).toFixed(2)})`:'none';X.drawImage(m.frame,0,0,480,360);X.filter='none';if(n++%15===0){P.drawImage(m.frame,0,0,16,12);const q=P.getImageData(0,0,16,12).data;let a=0;for(let i=0;i<q.length;i+=4)a+=q[i]+q[i+1]+q[i+2];lum=Math.round(a/576)}m.frame.close();last=Math.max(last+1,Math.round(performance.now()));
 const t=performance.now(),r=L.detectForVideo(X.getImageData(0,0,480,360),last);postMessage({hands:r.landmarks,lum,ms:performance.now()-t})
}catch(x){if(m.frame)try{m.frame.close()}catch{}postMessage({error:String(x&&x.message||x)})}};
})();
