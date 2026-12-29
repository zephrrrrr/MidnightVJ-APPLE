/* =========================================================================
   VIDEO OUT: Spout (Windows), Syphon (Mac) and NDI (both)
   Browsers can't publish video to other apps, so the finished picture is copied back from the
   graphics card (in the background, never waiting) and handed by a background thread to the helper that the launcher
   starts on this computer (videoout.cs on Windows, server.py on the Mac), one port above the app.
   The output window sends when it is open, otherwise the control window does.
   ========================================================================= */
const VOUT=(()=>{
  const KEY='midnightvj.vout', RATE=60, KINDS=['spout','syphon','ndi'];
  const LABEL={spout:'Spout',syphon:'Syphon',ndi:'NDI'};
  const local=/^(localhost|127\.0\.0\.1)$/.test(location.hostname), base='http://'+location.hostname+':'+((+location.port||80)+1);
  let set=read(), stat=null, seen=false, next=0, busy=0, link=null, prog=null, T0=null, T1=null, readers=[], free=[], asked=0;
  const sec=()=>performance.now()/1000;
  function read(){ let o={}; try{ o=JSON.parse(localStorage.getItem(KEY))||{}; }catch(e){} return {spout:!!o.spout,syphon:!!o.syphon,ndi:!!o.ndi,flip:!!o.flip}; }
  addEventListener('storage',e=>{ if(e.key===KEY){ set=read(); resizeSoon(); draw(); } });
  /* background thread with the connection to the helper, so sending never holds up the show */
  const WORKER=`let ws=null,url='',last=0; const wait=[];
function open(){ last=Date.now(); ws=new WebSocket(url); ws.binaryType='arraybuffer'; ws.onmessage=()=>{ wait.shift(); postMessage({ack:1}); }; ws.onclose=()=>{ ws=null; for(const _ of wait.splice(0)) postMessage({ack:1}); }; }
onmessage=e=>{ const m=e.data; if(m.url){ url=m.url; open(); return; }
  const up=ws&&ws.readyState===1; if(up){ ws.send(m.n+','+m.w+','+m.h); ws.send(m.px); wait.push(1); } else if(!ws&&Date.now()-last>1000) open();
  postMessage({px:m.px,ack:up?0:1},[m.px.buffer]); };`;
  function connect(){
    link=new Worker(URL.createObjectURL(new Blob([WORKER],{type:'text/javascript'})));
    link.onmessage=e=>{ const m=e.data; if(m.ack) busy--; if(m.px&&m.px.length===W*H*4&&free.length<4) free.push(m.px); };
    link.postMessage({url:base.replace('http','ws')+'/frames'});
  }
  const on=()=>local&&(set.spout||set.syphon||set.ndi);
  /* the window that is on the projector sends; while the output is swapping frames only the visible one does */
  function mine(){
    if(!OUTPUT) return !outLinked();
    if(parent===window) return true;
    try{ return parent.outIsCur?parent.outIsCur(window):true; }catch(e){ return true; }
  }
  const FS=`#version 300 es
precision highp float; uniform sampler2D uT; out vec4 o;
void main(){ ivec2 s=textureSize(uT,0), p=ivec2(gl_FragCoord.xy); o=vec4(texelFetch(uT,ivec2(p.x,s.y-1-p.y),0).bgr,1.); }`;
  function setup(){
    if(!prog||!gl.isProgram(prog.p)){ prog=makeProgram(FS,'VIDEO OUT'); readers=[]; T0=T1=null; }
    if(T1&&T1.w===W&&T1.h===H) return;
    freeTarget(T0); freeTarget(T1); readers.forEach(r=>{ gl.deleteBuffer(r.buf); if(r.fence) gl.deleteSync(r.fence); });
    T0=makeTarget(W,H,gl.CLAMP_TO_EDGE,false); T1=makeTarget(W,H,gl.CLAMP_TO_EDGE,false); readers=[0,1,2].map(()=>makeReader(W,H)); free=[];
  }
  /* end of every frame, while the finished picture is still in the canvas */
  function step(){
    if(!on()||!mine()) return;
    for(const r of readers) if(r.fence){ const px=free.pop()||new Uint8Array(r.w*r.h*4); const got=pollRead(r,px); if(got) send(px,r.w,r.h,r.n); else if(px.length===W*H*4) free.push(px); }
    const t=sec(); if(t<next-.25/RATE) return;                 // at most 60 pictures a second, whatever the screen runs at
    setup();
    const r=readers.find(r=>!r.fence); if(!r||busy>2) return;     // still busy with earlier pictures: try again next frame, never wait
    next=Math.max(next+1/RATE,t-.5/RATE);
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER,null); gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER,T0.fb);
    gl.blitFramebuffer(0,0,W,H,0,0,W,H,gl.COLOR_BUFFER_BIT,gl.NEAREST);
    gl.useProgram(prog.p); gl.bindFramebuffer(gl.FRAMEBUFFER,T1.fb); gl.viewport(0,0,W,H); tex(prog,'uT',0,T0.t); gl.drawArrays(gl.TRIANGLES,0,3);
    r.n=Math.round((performance.timeOrigin+performance.now())*10); startRead(r,null);
    gl.bindFramebuffer(gl.FRAMEBUFFER,null);
  }
  function send(px,w,h,n){
    if(!link) connect();
    busy++; link.postMessage({px,w,h,n},[px.buffer]);
  }
  /* ---- controls (control window only) ---- */
  async function ask(change){
    const id=++asked, old=stat;
    try{ const q=KINDS.map(k=>k+'='+(set[k]?1:0)).join('&')+'&flip='+(set.flip?1:0);
      const s=await(await fetch(base+(change?'/set?'+q:'/status'),{method:change?'POST':'GET'})).json();
      if(id!==asked) return; stat=s; seen=true;
      if(!change&&KINDS.some(k=>s[k]&&s[k].on!==set[k])) return ask(true);      // the helper was restarted: tell it again
    }catch(e){ if(id===asked) stat=null; }
    if(JSON.stringify(old)!==JSON.stringify(stat)) draw();
  }
  function toggle(k,v){ set[k]=v; try{ localStorage.setItem(KEY,JSON.stringify(set)); }catch(e){} resizeSoon(); ask(true); draw(); }
  function line(k){
    const s=stat&&stat[k]; if(!set[k]) return '';
    if(!stat) return 'Waiting for the helper…';
    if(!s) return '';
    if(!s.available) return k==='ndi'?'NDI isn’t on this computer yet. Install the free NDI Tools from ndi.video/tools, then restart Midnight VJ.':(s.error||LABEL[k]+' isn’t available on this computer.');
    if(s.error) return s.error;
    if(!s.open) return 'Starting…';
    return `Sending “Midnight VJ” · ${stat.w}×${stat.h} · ${stat.fps} fps`+(s.viewers>=0?` · ${s.viewers} watching`:'');
  }
  function draw(){
    const el=document.getElementById('voBody'), btn=document.getElementById('voBtn'); if(!el) return;
    btn.classList.toggle('on',on());
    if(!local){ el.innerHTML='<p class="hint">Spout, Syphon and NDI need the downloaded version of Midnight VJ, started with its launcher. A website can’t send video to other apps.</p>'; return; }
    const have=stat?KINDS.filter(k=>stat[k]):KINDS.filter(k=>/Mac/.test(navigator.platform)?k!=='spout':k!=='syphon');
    el.innerHTML=have.map(k=>`<label class="ck"><input type="checkbox" data-vo="${k}"${set[k]?' checked':''}> <b>${LABEL[k]}</b> ${k==='ndi'?'to other computers on the network, and apps on this one':'to other apps on this computer'}</label><p class="hint" data-l="${k}"></p>`).join('')
      +(have.includes('syphon')&&set.syphon?`<label class="ck"><input type="checkbox" data-vo="flip"${set.flip?' checked':''}> Turn the Syphon picture upside down (if the other app shows it the wrong way up)</label>`:'')
      +(stat?'':`<p class="hint">${seen?'The helper stopped. ':'The helper isn’t running. '}Close Midnight VJ and start it again with its launcher.</p>`);
    for(const p of el.querySelectorAll('[data-l]')){ p.textContent=line(p.dataset.l); p.style.display=p.textContent?'':'none'; }
    for(const i of el.querySelectorAll('[data-vo]')) i.onchange=()=>toggle(i.dataset.vo,i.checked);
  }
  function init(){
    if(OUTPUT) return;
    const h=document.createElement('div'); h.innerHTML='<h3 id="voHead">VIDEO OUT</h3><p class="hint">Sends the finished picture (what the projector shows) to other apps, such as Resolume, MadMapper or OBS. Look for the source named <b>Midnight VJ</b>. Keep the output window, or this window if there’s no output window, open and not minimized.</p><div id="voBody"></div>';
    const st=document.getElementById('settings'); st.prepend(h);
    const b=document.createElement('button'); b.className='btn'; b.id='voBtn'; b.textContent='Video out'; b.title='Send the picture to other apps: Spout, Syphon and NDI';
    b.onclick=()=>{ if(!st.classList.contains('open')) document.getElementById('setBtn').click(); st.scrollTop=0; };
    document.getElementById('outBtn').after(b); draw();
    if(local){ ask(on()); setInterval(()=>{ if(on()||st.classList.contains('open')) ask(false); },1000); }
  }
  return {init,step,on,get status(){return stat;},toggle};
})();
