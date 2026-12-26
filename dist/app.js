'use strict';
const $ = (q,base=document)=>base.querySelector(q);
const $$ = (q,base=document)=>[...base.querySelectorAll(q)];
const esc = value=>String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const icon = name=>'<svg aria-hidden="true"><use href="assets/icons.svg#'+name+'"/></svg>';
$$('[data-i]').forEach(i=>i.outerHTML=icon(i.dataset.i));
const server=document.documentElement.dataset.mode==='server';
const sheet=$('#sheet'), content=$('#content'), composer=$('#composer');
$('#mobileNav').append($('.bottom').cloneNode(true));
const defaults=[{name:'Aditi',points:83},{name:'Vikram',points:80},{name:'Gowtham',points:76,me:true},{name:'Neha',points:73},{name:'Ravi',points:70}];
const seedChat=[{name:'Aditi',text:'What a six!'},{name:'Vikram',text:'27 off 16. This is close.'},{name:'Gowtham',text:'I’m picking 6–10 next over.',me:true}];
const palette=['#deb2ff','#80d3ff','#dff70d','#ffaec4','#7bf0e8','#ffce70'];
const buckets=['0-5','6-10','11+'];
const local={
  get(key,defaultValue){try{return JSON.parse(localStorage.getItem('kb-'+key))??defaultValue}catch{return defaultValue}},
  set(key,value){try{localStorage.setItem('kb-'+key,JSON.stringify(value))}catch{}}
};
let session=server?local.get('session',null):{user:{name:'Gowtham',id:0}};
let leaders=server?[]:structuredClone(defaults), chat=server?[]:local.get('chat',seedChat);
let balls=[],fixture=[], current=0, selected='6-10',picks={}, screen='',running=server,timer,notifyTimer,rateTimer;
let ws,backoff=400,disconnected=false,disconnectAt=0,noticeTimeout,seq=0,loading=false;
// Pause online actions until the match stream confirms replay is complete.
let offline=server,lastSavedAt=0,saveTimer,reconnectTimer,offlineDB;
const OFFLINE_DB='krikbuzz-offline',OFFLINE_STORE='scorecard',OFFLINE_KEY='demo-latest';
function openOfflineDB(){
  if(!server||!('indexedDB' in window))return Promise.resolve(null);
  if(offlineDB)return offlineDB;
  offlineDB=new Promise(resolve=>{
    try{
      const req=indexedDB.open(OFFLINE_DB,1);
      req.onupgradeneeded=()=>{
        const db=req.result;
        if(!db.objectStoreNames.contains(OFFLINE_STORE))db.createObjectStore(OFFLINE_STORE);
      };
      req.onsuccess=()=>resolve(req.result);
      req.onerror=()=>resolve(null);
    }catch{resolve(null)}
  });
  return offlineDB;
}
async function loadOfflineSnapshot(){
  const db=await openOfflineDB();if(!db)return null;
  return new Promise(resolve=>{
    try{
      const tx=db.transaction(OFFLINE_STORE,'readonly');
      const req=tx.objectStore(OFFLINE_STORE).get(OFFLINE_KEY);
      req.onsuccess=()=>resolve(req.result||null);
      req.onerror=()=>resolve(null);
    }catch{resolve(null)}
  });
}
async function saveOfflineSnapshot(){
  if(!server||!balls.length)return;
  const b=last();if(!b)return;
  const updatedAt=typeof b.createdAt==='number'?b.createdAt:Date.now();
  const snapshot={matchId:'demo',cycle:b.cycle,seq,balls:balls.map(x=>({
    seq:x.seq,cycle:x.cycle,position:x.position,over:x.over,ball:x.ball,label:x.label,
    legal:x.legal,legalBalls:x.legalBalls,extra:x.extra,runs:x.runs,wicket:x.wicket,
    total:x.total,wickets:x.wickets,batter:x.batter,bowler:x.bowler,
    commentary:x.commentary,createdAt:x.createdAt
  })),updatedAt};
  lastSavedAt=updatedAt;
  const db=await openOfflineDB();if(!db)return;
  try{
    const tx=db.transaction(OFFLINE_STORE,'readwrite');
    tx.objectStore(OFFLINE_STORE).put(snapshot,OFFLINE_KEY);
  }catch{}
}
function scheduleSave(){
  if(!server)return;
  clearTimeout(saveTimer);
  saveTimer=setTimeout(saveOfflineSnapshot,150);
}
function formatUpdatedTime(ms){
  if(!ms)return '';
  const d=new Date(ms),now=new Date();
  const sameDay=d.toDateString()===now.toDateString();
  const time=d.toLocaleTimeString([],{hour:'numeric',minute:'2-digit',second:'2-digit'});
  return sameDay?time:d.toLocaleDateString([],{month:'short',day:'numeric'})+', '+time;
}
function offlineBannerText(){
  const updated=last()?.createdAt||lastSavedAt;
  return updated&&balls.length
    ?'Offline · Saved scorecard · Updated '+formatUpdatedTime(updated)
    :'Offline · No saved scorecard yet';
}
function syncOfflineControls(){
  if(!server)return;
  const disabled=offline;
  $$('#chatForm input,#chatForm button,#fullChatForm input,#fullChatForm button,#askForm input,#askForm button,[data-question],#simulate,#account button[type="submit"],#account .solid').forEach(el=>{
    el.disabled=disabled;
  });
}
function setOffline(value){
  if(!server)return;
  offline=!!value;
  document.documentElement.classList.toggle('is-offline',offline);
  $('#liveText').textContent=offline?'OFFLINE':'LIVE DEMO';
  $('#play').title=offline?'View saved scorecard':'Open live scorecard';
  $('#play').setAttribute('aria-label',$('#play').title);
  // The opening image includes a painted LIVE label. Use real text while offline.
  if(offline){
    $('#hero').classList.remove('opening');
    connection(offlineBannerText());
    if(!balls.length){
      $('#need').textContent='No saved scorecard yet';
      $('#feed').innerHTML='<p class="muted">Reconnect to load deliveries.</p>';
    }
  }
  if(last())renderScore();else renderPicks();
  syncOfflineControls();
}
function lostFeed(){
  if(disconnected)return;
  disconnectAt=seq;disconnected=true;
  setOffline(true);
}
const last=()=>balls.at(-1);
const nextOver=()=>(last()?.over||0)+1;
const numberOfOvers=b=>Math.floor(b/6)+'.'+b%6;
const isMe=a=>server?!!session&&a.userId===session.user.id:a.me;
const getTone=a=>palette[Math.max(0,defaults.findIndex(d=>d.name===a.name))]||palette[0];
const avatar=a=>'<span class="avatar" style="--tone:'+getTone(a)+'">'+esc(Array.from(a.name)[0]?.toUpperCase())+'</span>';
function notify(text,duration=3500){
  const el=sheet.open?$('#notice'):$('#toast');
  $('#notice').hidden=$('#toast').hidden=true;
  el.hidden=false;el.textContent=text;clearTimeout(notifyTimer);notifyTimer=setTimeout(()=>el.hidden=true,duration);
}
function connection(text,temporary=false){
  clearTimeout(noticeTimeout);
  const el=$('#connection');el.classList.toggle('example',!server&&text==='Back online · 2 missed balls restored');el.hidden=!text;$('span',el).textContent=text;
  if(temporary)noticeTimeout=setTimeout(()=>el.hidden=true,7500);
}
async function api(path,data,signal){
  if(server&&offline&&path!=='matches')throw Error('You are offline. Reconnect to continue.');
  const r=await fetch('/api/'+path,{signal,method:data?'POST':'GET',headers:{'Content-Type':'application/json',...(session?.token?{Authorization:'Bearer '+session.token}:{})},body:data?JSON.stringify(data):undefined});
  const payload=await r.json();
  if(!r.ok){
    if(r.status===401&&session){session=null;local.set('session',null);updateProfile()}
    throw Error(payload.detail||'Could not complete the request.');
  }
  return payload;
}
const matchAPI=(path,data)=>api('matches/demo/'+path,data);
function updateProfile(){
  const name=session?.user.name;
  const initials=name?(server?name.split(/\s+/).map(n=>Array.from(n)[0]).slice(0,2).join('').toUpperCase():'GR'):null;
  for(const el of $$('.profile')) el.innerHTML=initials?esc(initials):icon('UserRound');
}
function ballRow(b){
  const n=b.extra?(b.extra==='wide'?'Wd':'Nb'):b.wicket?'W':b.runs;
  return '<div class="ball"><strong>'+esc(b.label)+'</strong><span class="badge '+(b.wicket?'out':b.runs>=4?'hit':'')+'">'+n+'</span><span class="desc" title="'+esc(b.commentary)+'">'+esc(b.commentary)+'</span></div>';
}
function renderScore(){
  const b=last();if(!b)return;
  const need=183-b.total, left=120-b.legalBalls;
  const title=need<=0?'India win by '+(10-b.wickets)+' wickets':left===0?'Innings complete':'India need '+need+' from '+left+' balls';
  const stat=b.total+'/'+b.wickets,overs='('+numberOfOvers(b.legalBalls)+')';
  $('#runs').textContent=stat;$('#overs').textContent=overs;$('#need').textContent=title;
  $('#crr').textContent=(6*b.total/(b.legalBalls||1)).toFixed(2);
  $('#rrr').textContent=left?(need*6/left).toFixed(2):'—';
  $('#miniScore').textContent='IND '+stat+' '+overs;
  $('#hero').classList.toggle('opening',b.legalBalls===104&&b.total===156&&b.wickets===4&&$('#liveText').textContent==='LIVE DEMO');
  $('#score').setAttribute('aria-label','Open scorecard. India '+stat+' '+overs+'. '+title);
  $('#feed').innerHTML=balls.slice(-2).reverse().map(ballRow).join('');
  renderPicks();
  if(screen==='scorecard')scorecard();
}
function renderPicks(){
  const syncing=offline&&!disconnected;
  const over=nextOver(),pick=picks[over],finished=over>20,locked=finished||!!pick||loading||offline;
  for(const panel of $$('.prediction')){
    const find=q=>$(q,panel);
    find('h1').textContent=finished?'Final over':'Predict over '+over;
    find('.tag').textContent=syncing?'Syncing':offline?'Offline':finished?'Closed':pick?'Saved':'Next over';
    find('.prompt').innerHTML=finished?'All predictions for this chase are closed.':'How many runs will India score<span class="desktop"> in the next over</span>?';
    $$('[data-bucket]',panel).forEach(el=>{
      el.setAttribute('aria-pressed',el.dataset.bucket===(pick?.bucket||selected));el.disabled=locked;
    });
    find('.submit').disabled=locked;
    find('.submit span').textContent=syncing?'Connecting…':offline?'Offline · paused':finished?'Picks closed':pick?'Prediction saved':loading?'Saving…':'Submit prediction';
    find('p:last-child').textContent=syncing?'Waiting for the match feed.':offline?'Viewing saved scorecard offline. Reconnect to predict.':finished?'The next demo chase starts automatically.':pick?'Your pick is in. Watch the next over.':'One pick per fan. Locks when the over starts.';
  }
  if(screen==='predictions')renderHistory();
}
function rankRows(n){
  return leaders.slice(0,n).map((a,i)=>'<div class="rank '+(isMe(a)?'mine':'')+'"><em>'+(i+1)+'</em>'+avatar(a)+'<span class="person">'+esc(a.name)+(isMe(a)?' (You)':'')+'</span><span class="points">'+a.points+' pts</span></div>').join('')||'<p class="muted">No scores yet.</p>';
}
function renderRanks(){
  $('#leaders').innerHTML=rankRows(4);
  if(screen!=='ranks')return;
  const i=leaders.findIndex(isMe);
  content.innerHTML=(i>=0?'<div class="block center">Your rank<div class="display"><span class="lime big">#'+(i+1)+'</span> &nbsp; '+leaders[i].points+' pts</div></div>':'<p>Make a prediction to join the leaderboard.</p>')+'<div class="block">'+rankRows(leaders.length)+'</div><div class="history"></div>';
  renderHistory();
}
function renderHistory(){
  const list=$('.history',content);if(!list)return;
  const entries=Object.entries(picks).reverse().slice(0,screen==='ranks'?1:20);
  list.innerHTML=entries.map(([o,p])=>'<div class="block spread"><div><b>Over '+o+' · '+esc(p.bucket)+' runs</b><br><small>'+(p.points!=null?'Actual runs: '+p.runs:+o<=last().over?'Locked':'Submitted')+'</small></div><span class="lime">'+(p.points!=null?'+'+p.points+' pts':'✓')+'</span></div>').join('')||'<p class="muted">No predictions yet.</p>';
}
function renderChat(){
  function message(a){
    return '<div class="msg '+(isMe(a)?'mine':'')+'" style="--tone:'+getTone(a)+'">'+avatar(a)+'<div class="copy"><b>'+esc(a.name)+'</b><div class="text">'+esc(a.text)+'</div></div></div>';
  }
  const root=$('#thread');root.innerHTML=chat.slice(-30).map(message).join('')||'<p class="muted">Be the first to chat.</p>';root.scrollTop=root.scrollHeight;
  if(screen==='chat'){
    content.innerHTML=chat.map(message).join('')||'<p class="muted">Be the first to chat.</p>';content.scrollTop=content.scrollHeight;
  }
}
function scorecard(){
  const b=last();if(!b)return;
  const expanded=new Set($$('details[open]',content).map(d=>d.dataset.id));
  const pos=content.scrollTop, map=new Map();
  for(const a of balls){
    if(!map.has(a.batter))map.set(a.batter,{r:0,b:0,w:false});
    const t=map.get(a.batter);t.r+=a.extra?0:a.runs;t.b+=Number(a.legal);t.w=a.wicket;
  }
  const extras=balls.reduce((sum,x)=>sum+(x.extra?x.runs:0),0);
  content.innerHTML='<div class="block"><div class="spread"><b>Australia · 20 overs</b><b>182/6</b></div><div class="spread lime"><b>India · '+numberOfOvers(b.legalBalls)+' overs</b><b>'+b.total+'/'+b.wickets+'</b></div></div><div class="block"><div class="spread"><b>Batting</b><small>Runs (balls)</small></div>'+Array.from(map,([name,t])=>'<div class="spread"><span>'+esc(name)+(t.w?'':' *')+'</span><b>'+t.r+' ('+t.b+')</b></div>').join('')+'<div class="spread"><span>Extras</span><b>'+extras+'</b></div></div><h3 class="display">Ball by ball</h3>'+
  Array.from(new Set(balls.map(a=>a.over))).reverse().map(o=>{
    const selection=balls.filter(x=>x.over===o);
    return '<details data-id="'+o+'" '+(expanded.has(String(o))||!content.innerHTML&&o===b.over?'open':'')+'><summary>Over '+o+' · '+selection.reduce((n,x)=>n+x.runs,0)+' runs</summary><div>'+selection.map(ballRow).join('')+'</div></details>';
  }).join('');content.scrollTop=pos;
}
function localStep(){
  current++;
  if(current>=fixture.length){current=0;picks={};selected='6-10';notify('A new chase has started.')}
  balls=fixture.slice(0,current+1);
  const b=last(),p=picks[b.over];
  if(b.legal&&b.ball===6&&p){
    p.runs=balls.filter(x=>x.over===b.over).reduce((sum,x)=>sum+x.runs,0);
    const diff=Math.abs((p.runs<6?0:p.runs<=10?1:2)-buckets.indexOf(p.bucket));
    p.points=[10,3,0][diff];leaders.find(x=>x.me).points+=p.points;leaders.sort((a,b)=>b.points-a.points);
    notify('Over '+b.over+' · '+p.runs+' runs · +'+p.points+' points');renderRanks();
  }
  renderScore();
}
function setPlay(value){
  if(server)return;
  clearInterval(timer);running=value;
  if(running && $("#connection").classList.contains("example"))connection("");
  if(running)timer=setInterval(localStep,2900);
  $('#liveText').textContent=value?'LIVE DEMO':'PAUSED';
  $('#play').title=running?'Pause demo':'Play demo';
  $('#play').setAttribute('aria-label',$('#play').title);renderScore();
}
async function submitPick(){
  if(server&&offline){notify('You are offline. Reconnect to predict.');return}
  if(server&&!session){openScreen('profile');notify('Sign in to predict.');return}
  const over=nextOver(),bucket=selected;
  if(over>20||picks[over]||loading)return;
  loading=true;renderPicks();
  try{
    if(server)await matchAPI('predictions',{innings:2,over,bucket});
    picks[over]={bucket};
    if(!running&&!server)setPlay(true);
    notify('Over '+over+' · '+bucket+' runs saved');
  }catch(e){notify(e.message)}finally{loading=false;renderPicks()}
}
function answer(q){
  const b=last(),recent=balls.slice(-2);
  if(/will (win|lose)|predict|tomorrow|weather|who wins|winner/i.test(q))return 'I can’t tell from the match data.';
  if(/miss|last two|last 2|recent|recap/i.test(q))return 'India scored '+recent.reduce((n,x)=>n+x.runs,0)+' runs in the last '+recent.length+' balls.';
  if(/top scorer|highest|most runs|leading/i.test(q)){
    const scores={};balls.forEach(a=>scores[a.batter]=(scores[a.batter]||0)+(a.extra?0:a.runs));
    const top=Object.entries(scores).sort((a,b)=>b[1]-a[1])[0];return top[0]+' leads India with '+top[1]+' runs.';
  }
  if(/wicket/i.test(q))return 'India have lost '+b.wickets+' wickets.';
  if(/need|target|chase|required|left/i.test(q))return $('#need').textContent+'. Target 183.';
  if(/run rate|crr/i.test(q))return 'India’s run rate is '+$('#crr').textContent+'.';
  if(/score|how many runs/i.test(q))return 'India are '+b.total+'/'+b.wickets+' after '+numberOfOvers(b.legalBalls)+' overs. Australia finished on 182/6.';
  return 'I can’t tell from the match data.';
}
const form=(kind,placeholder)=>'<form class="entry" id="'+kind+'Form"><input name="text" aria-label="'+placeholder+'" placeholder="'+placeholder+'" maxlength="300" autocomplete="off" required>'+(kind==='ask'&&('SpeechRecognition' in window||'webkitSpeechRecognition' in window)?'<button type="button" id="mic" aria-label="Ask by voice">'+icon('Mic')+'</button>':'')+'<button aria-label="Send">'+icon('Send')+'</button></form>';
function bubble(text,mine=false,refs=[]){
  const node=document.createElement('div');node.className='bubble'+(mine?' mine':'');
  node.innerHTML=(mine?'':icon('Sparkle')+' ')+esc(text)+(refs.length?'<div class="actions">'+refs.map(b=>'<button class="action" data-ref="'+b.seq+'">'+esc(b.label)+' · '+(b.wicket?'W':b.runs)+'</button>').join('')+'</div>':'');
  content.append(node);content.scrollTop=content.scrollHeight;return node;
}
async function ask(question){
  if(server&&offline){notify('You are offline. Reconnect to ask the match.');return}
  const submit=$('#askForm button:last-child');
  if(!submit||submit.disabled||!question.trim())return;
  const refs=balls.slice(-2);submit.disabled=true;
  bubble(question,true);const waiting=bubble('Checking the scorecard…');
  try{
    const data=server?await matchAPI('ask',{question}):{answer:answer(question)};
    if(!waiting.isConnected)return;
    waiting.remove();
    bubble(data.answer,false,data.refs?balls.filter(x=>data.refs.includes(x.seq)):/miss|recent|last two|recap/i.test(question)?refs:[]);
  }catch(e){if(waiting.isConnected)waiting.textContent=e.message}finally{submit.disabled=offline}
}
let chatTimes=[];
async function say(f){
  if(server&&offline){notify('You are offline. Reconnect to chat.');return}
  const input=f.elements.text,btn=$('button',f),text=input.value.trim();if(!text)return;
  if(server&&!session){openScreen('profile');notify('Sign in to join fan chat.');return}
  const time=Date.now();chatTimes=chatTimes.filter(t=>time-t<10000);
  if(chatTimes.length>=5){notify('Send again in '+Math.ceil((chatTimes[0]+10000-time)/1000)+' seconds');return}
  chatTimes.push(time);input.disabled=true;if(btn)btn.disabled=true;
  try {
    if(server){const msg=await matchAPI('chat',{text});receiveChat(msg)}
    else{
      if(/\b(fuck|shit|idiot|moron|bitch|stupid|asshole|loser|kill)\b/i.test(text))throw Error('Please keep the chat respectful.');
      chat.push({name:'Gowtham',text,me:true});chat=chat.slice(-100);local.set('chat',chat);renderChat();
    }
    input.value='';
  }catch(e){notify(e.message)}finally{input.disabled=offline;if(btn)btn.disabled=offline;if(f.isConnected&&!offline)input.focus()}
}
function receiveChat(msg){
  if(chat.some(a=>a.id===msg.id))return;
  chat.push(msg);chat=chat.slice(-100);renderChat();
}
function profile(){
  if(!server){
    content.innerHTML='<div class="block"><div class="display">Gowtham Royal</div><p>Interactive demo · This browser only</p></div><p>Tap LIVE DEMO on the scoreboard to play or pause the chase. Submitting a prediction starts playback. This preview uses recorded balls and scorecard-based replies.</p><div class="actions"><button class="solid" id="toggle">'+(running?'Pause replay':'Play replay')+'</button><button class="action" id="restart">Restart at 17.2</button></div><button class="action" data-open="scorecard">Open scorecard</button>';return;
  }
  if(session){
    content.innerHTML='<div class="block"><div class="display">'+esc(session.user.name)+'</div><p>'+esc(session.user.role)+'</p></div><button class="action" id="logout">Sign out</button>';
    if(session.user.role==='admin')content.innerHTML+='<button class="action" id="simulate">Simulate one delivery</button>';
    syncOfflineControls();
  }else account(false);
}
function account(signup){
  content.innerHTML='<form class="account" id="account" data-signup="'+signup+'">'+(signup?'<label>Name<input name="name" maxlength="40" autocomplete="name" required></label>':'')+'<label>Email<input name="email" type="email" autocomplete="email" required></label><label>Password<input name="password" type="password" autocomplete="'+(signup?'new':'current')+'-password" minlength="8" maxlength="128" required></label><button class="solid">'+(signup?'Create account':'Sign in')+'</button><button type="button" class="action" data-signup="'+(!signup)+'">'+(signup?'Already registered? Sign in':'Create fan account')+'</button></form>';
  syncOfflineControls();
}
function syncNav(active){
  $$('header nav button, .bottom button, #mobileNav button').forEach(el=>{
    const isCurrent=el.dataset.open===active;
    el.classList.toggle('current',isCurrent);
    if(isCurrent)el.setAttribute('aria-current','page');
    else el.removeAttribute('aria-current');
  });
}
function openScreen(id){
  if(id!=='home'&&id!=='profile'&&!last()){notify('Waiting for match data.');return}
  $('#notice').hidden=true;screen=id==='home'?'':id;
  syncNav(id);
  if(!screen){sheet.close();return}
  const [label,symbol]={profile:['My account','UserRound'],ranks:['Leaderboard','Trophy'],ask:['Ask the match','Sparkle'],chat:['Fan chat','MessageSquareMore'],scorecard:['Scorecard','ClipboardList'],predictions:['Predictions','Goal']}[id];
  $('#sheetTitle').textContent=label;$('#sheetIcon').innerHTML=icon(symbol);$('#sheetIcon').style.color=id==='ask'?'var(--lilac)':'var(--lime)';
  $('#miniScore').textContent=last()?'IND '+last().total+'/'+last().wickets+' ('+numberOfOvers(last().legalBalls)+')':'IND vs AUS';
  content.innerHTML=composer.innerHTML='';
  if(!sheet.open)sheet.showModal();
  if(id==='profile')profile();
  if(id==='ranks')renderRanks();
  if(id==='scorecard')scorecard();
  if(id==='predictions'){
    const clone=$('#prediction').cloneNode(true);
    $$('[id]',clone).forEach(el=>el.removeAttribute('id'));clone.removeAttribute('id');content.append(clone);
    content.insertAdjacentHTML('beforeend','<p>Correct pick +10 pts · Adjacent range +3 pts</p><h3 class="display">Your picks</h3><div class="history"></div>');
    renderPicks();
  }
  if(id==='chat'){composer.innerHTML=form('fullChat','Message the fans');renderChat()}
  if(id==='ask'){
    composer.innerHTML=form('ask','Ask a question');
    const questions=['What did I miss?','Who is the top scorer?','How many runs do India need?','Who will win?'];
    content.innerHTML='<div class="actions">'+questions.map(q=>'<button class="action" data-question="'+q+'">'+q+'</button>').join('')+'</div>';
    if(!server){bubble(questions[0],true);bubble(answer(questions[0]),false,balls.slice(-2))}
  }
  if(id!=='chat'&&id!=='ask')content.scrollTop=0;
  syncOfflineControls();
}
function speech(){
  if(server&&offline){notify('You are offline. Reconnect to ask by voice.');return}
  const Engine=window.SpeechRecognition||window.webkitSpeechRecognition;
  if(!Engine){notify('Voice input is not available in this browser.');return}
  const voice=new Engine();voice.lang='en-IN';voice.onstart=()=>notify('Listening…');
  voice.onerror=()=>notify('Could not hear you. Check microphone access or type your question.');
  voice.onresult=e=>{const input=$('#askForm input');if(input){input.value=e.results[0][0].transcript;input.focus()}};
  voice.start();
}
sheet.addEventListener('close',()=>{screen='';content.innerHTML=composer.innerHTML='';syncNav('home')});
sheet.addEventListener('click',e=>{
  if(e.target!==sheet)return;
  const r=sheet.getBoundingClientRect();
  if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)openScreen('home');
});
document.addEventListener('click',async e=>{
  const el=e.target.closest('button');if(!el)return;
  const d=el.dataset;
  if(d.open)return openScreen(d.open);
  if(d.bucket){selected=d.bucket;renderPicks();return}
  if(d.question)return ask(d.question);
  if(d.ref){
    const b=balls.find(x=>x.seq===Number(d.ref));if(b)bubble(b.label+' · '+b.bowler+' to '+b.batter+'. '+b.commentary);
    else notify('That ball is from a previous chase.');return;
  }
  if(el.classList.contains('submit'))return submitPick();
  if(d.signup)return account(d.signup==='true');
  if(el.id==='mic')return speech();
  if(el.id==='logout'){
    try{await api('auth/logout',{})}catch(e){notify(e.message)}
    session=null;local.set('session',null);picks={};updateProfile();renderPicks();renderChat();renderRanks();profile();
  }
  if(el.id==='simulate'){
    if(server&&offline){notify('You are offline. Reconnect to simulate deliveries.');return}
    try{await matchAPI('simulate',{});notify('Delivery added.')}catch(e){notify(e.message)}
  }
  if(el.id==='toggle'||el.id==='play'){
    if(server)return openScreen('scorecard');
    setPlay(!running);openScreen('home');notify(running?'Replay started · A ball every 2.9 seconds':'Replay paused · Select PAUSED to resume');
  }
  if(el.id==='restart'){resetDemo();openScreen('home');notify('Replay reset to 17.2 overs.')}
});
document.addEventListener('submit',async e=>{
  e.preventDefault();const f=e.target;
  if(f.id==='account'){
    if(server&&offline){notify('You are offline. Reconnect to sign in.');return}
    const btn=$('button',f);btn.disabled=true;
    try{
      session=await api('auth/'+(f.dataset.signup==='true'?'signup':'login'),Object.fromEntries(new FormData(f)));
      local.set('session',session);updateProfile();await loadExtras();openScreen('home');notify('Signed in as '+session.user.name);
    }catch(e){notify(e.message)}finally{btn.disabled=offline}
  }else if(f.id==='askForm'){
    const q=f.elements.text.value;f.elements.text.value='';await ask(q);
  }else await say(f);
});
function resetDemo(){
  clearInterval(timer);running=false;current=fixture.findIndex(b=>b.legalBalls===104);balls=fixture.slice(0,current+1);
  picks={};leaders=structuredClone(defaults);selected='6-10';
  $('#liveText').textContent='LIVE DEMO';$('#play').title='Play demo';$('#play').setAttribute('aria-label','Play demo');
  connection('Back online · 2 missed balls restored');renderScore();renderRanks();renderChat();
}
async function loadExtras(){
  const [rank,thread,history]=await Promise.all([matchAPI('leaderboard'),matchAPI('chat'),session?matchAPI('predictions'):null]);
  leaders=rank.leaderboard;chat=thread.messages;picks=history?.predictions||{};
  renderPicks();renderRanks();renderChat();
}
function onBall(b){
  if(b.seq<=seq)return;
  if(seq&&b.seq!==seq+1){if(ws)ws.close();return}
  if(b.position===0||b.cycle!==last()?.cycle){balls=[];picks={};selected='6-10'}
  seq=b.seq;balls.push(b);renderScore();scheduleSave();
}
function connect(){
  if(!navigator.onLine){lostFeed();return}
  if(ws&&(ws.readyState===0||ws.readyState===1))return;
  clearTimeout(reconnectTimer);
  const url=new URL('/ws',location.href);url.protocol=location.protocol==='https:'?'wss:':'ws:';
  url.search=new URLSearchParams({matchId:'demo',since:seq,ui:'1'});
  const socket=new WebSocket(url);
  ws=socket;
  // A connection can hang even when the browser reports a network.
  let timeout;
  function waitForReady(){
    clearTimeout(timeout);
    timeout=setTimeout(()=>{if(ws===socket){lostFeed();socket.close()}},12000);
  }
  waitForReady();
  socket.onmessage=e=>{
    if(ws!==socket||!navigator.onLine||socket.readyState!==WebSocket.OPEN)return;
    const msg=JSON.parse(e.data);
    if(msg.type==='ball'){
      if(offline)waitForReady();
      onBall(msg);
    }
    if(msg.type==='chat')receiveChat(msg);
    if(msg.type==='commentary'){
      const ball=balls.find(x=>x.seq===msg.seq);
      if(ball){ball.commentary=msg.text;renderScore();scheduleSave()}
    }
    if(msg.type==='ready'){
      clearTimeout(timeout);
      backoff=400;
      const recovered=disconnected,missed=seq-disconnectAt;
      disconnected=false;
      setOffline(false);
      connection(recovered?'Back online · '+missed+' missed '+(missed===1?'ball':'balls')+' restored':'',true);
      clearTimeout(saveTimer);saveOfflineSnapshot();
      loadExtras().catch(err=>{if(!offline)notify(err.message)});
    }
    if(msg.type==='standings'){
      leaders=msg.leaderboard;
      if(session&&msg.scored[session.user.id]){
        const score=msg.scored[session.user.id];picks[score.over]=score;
        notify('Over '+score.over+' · '+score.runs+' runs · +'+score.points+' pts');
      }
      renderRanks();renderHistory();
    }
  };
  socket.onclose=()=>{
    clearTimeout(timeout);
    if(ws!==socket)return;
    ws=null;
    lostFeed();
    if(!navigator.onLine)return;
    reconnectTimer=setTimeout(connect,backoff);backoff=Math.min(backoff*2,8000);
  };
}
async function init(){
  updateProfile();
  if(server){
    if('serviceWorker' in navigator){
      navigator.serviceWorker.register('/sw.js',{scope:'/'}).catch(()=>{});
    }
    $('#hero').classList.remove('opening');
    $('#liveText').textContent='SYNCING';
    $('#overs').textContent='';
    for(const id of ['runs','crr','rrr'])$('#'+id).textContent='—';
    $('#need').textContent='Connecting to the match…';
    syncOfflineControls();renderPicks();
    const saved=await loadOfflineSnapshot();
    if(saved&&Array.isArray(saved.balls)&&saved.balls.length){
      balls=saved.balls;seq=saved.seq||balls.at(-1).seq;lastSavedAt=saved.updatedAt||Date.now();
      renderScore();
    }
    // Never call a saved score live until the server finishes replaying the gap.
    if(navigator.onLine){
      connection('Connecting to the match…');
      try{
        const state=(await api('matches',undefined,AbortSignal.timeout?.(5000))).matches[0].latest;
        if(!balls.length||state.seq<seq||state.cycle>last()?.cycle){
          // Keep the saved card readable until the first replacement ball arrives.
          seq=state.seq-state.position-1;
        }
      }catch{lostFeed()}
    }
    addEventListener('offline',()=>{
      clearTimeout(reconnectTimer);
      lostFeed();
      if(ws)ws.close();
    });
    addEventListener('online',()=>{
      backoff=400;
      connect();
    });
    connect();
  }else{
    try{
      const response=await fetch('match.json');fixture=(await response.json()).map((b,i)=>({...b,seq:i+1}));resetDemo();
      addEventListener('storage',e=>{if(e.key==='kb-chat'){chat=local.get('chat',seedChat);renderChat()}});
      addEventListener('offline',()=>connection('Offline · Showing the saved demo'));
      addEventListener('online',()=>connection('Back online',true));
    }catch{connection('Could not load the demo. Refresh to try again.')}
  }
}
init();

// A separate, read-only scoreboard. Never write provider data to demo state or IndexedDB.
if (server && $('#scoresPanel')) {
  const panel = $('#scoresPanel'), list = $('#scoresList'), statusLine = $('#scoresStatus');
  const refreshButton = $('#refreshScores'), filters = $$('[data-list]', panel);
  const clock = new Intl.DateTimeFormat('en-IN', {
    hour:'numeric', minute:'2-digit', second:'2-digit', hour12:true, timeZone:'Asia/Kolkata'
  });
  const startTime = new Intl.DateTimeFormat('en-IN', {
    day:'numeric', month:'short', hour:'numeric', minute:'2-digit', hour12:true, timeZone:'Asia/Kolkata'
  });
  const labels = {live:'Live', upcoming:'Upcoming', finished:'Final'};
  let snapshot = null, active = 'live', message = '', timer, pending;
  let selectedMatch = null, cardRequest;
  const maxAge = 10 * 60 * 1000;
  const lastCards = new Map();
  // Ask before making a cross-origin request. This choice lasts for this panel only.
  let useWidget = false;
  const backup = document.createElement('button');
  backup.type = 'button';
  backup.id = 'directScores';
  backup.hidden = true;
  backup.textContent = 'Load directly from SportScore';
  statusLine.after(backup);
  backup.addEventListener('click', () => {
    // If only the player figures failed, keep the full list and retry just this fixture.
    if (selectedMatch && snapshot && !snapshot.stale && !message) {
      backup.hidden = true;
      updateMatch(false, true);
      return;
    }
    useWidget = true;
    refreshScores();
  });

  async function widget(path, signal) {
    const response = await fetch('https://sportscore.com/api/widget/'+path+'&src=krikbuzz-live', {
      signal, credentials:'omit', referrerPolicy:'no-referrer', redirect:'error'
    });
    if (!response.ok) throw new Error('Score feed unavailable');
    const data = await response.json();
    if (data?.sport !== 'cricket') throw new Error('Invalid sport');
    return data;
  }

  function field(value, limit = 120) {
    if (!['number','string'].includes(typeof value)) return '';
    const text = String(value).trim().slice(0, limit);
    return text === '-' || text === '—' ? '' : text;
  }

  function widgetRow(raw, now) {
    const status = field(raw?.status).toLowerCase(), detail = field(raw?.status_text);
    const time = field(raw?.time);
    if (!/(?:Z|[+-]\d\d:\d\d)$/i.test(time)) return;
    const start = Date.parse(time), home = field(raw?.home), away = field(raw?.away);
    if (!Object.hasOwn(labels, status) || !home || !away || !Number.isFinite(start)) return;
    const cancelled = /^(cancelled|canceled|abandoned|match abandoned|no result)$/i.test(detail);
    if (status === 'upcoming' && (start <= now || cancelled || /^(postponed|abnormal)$/i.test(detail))) return;
    const home_score = status === 'upcoming' ? '' : field(raw.home_score, 48);
    const away_score = status === 'upcoming' ? '' : field(raw.away_score, 48);
    if (status === 'finished' && (start > now || (!home_score && !away_score && !cancelled))) return;
    const link = /^\/cricket\/match\/([a-z0-9][a-z0-9-]{0,179})\/?$/.exec(field(raw.url, 210));
    return {status, detail, home, away, home_score, away_score, slug:link?.[1] || '',
      time:new Date(start).toISOString(), competition:field(raw.competition) || 'Cricket'};
  }

  async function widgetScores(signal) {
    const data = await widget('matches/?sport=cricket&limit=50', signal);
    if (!Array.isArray(data.matches)) throw new Error('Invalid matches');
    const now = Date.now(), seen = new Set();
    const groups = {live:[], upcoming:[], finished:[], direct:true, partial:true, checked_at:new Date(now).toISOString()};
    for (const raw of data.matches.slice(0,50)) {
      const row = widgetRow(raw, now);
      if (!row || seen.has(fixtureKey(row))) continue;
      seen.add(fixtureKey(row));
      groups[row.status].push(row);
    }
    groups.upcoming.sort((a,b) => Date.parse(a.time)-Date.parse(b.time));
    groups.finished.sort((a,b) => Date.parse(b.time)-Date.parse(a.time));
    return groups;
  }

  async function widgetCard(row, signal) {
    const data = await widget('match/?sport=cricket&slug='+encodeURIComponent(row.slug), signal);
    const raw = data.match, match = widgetRow(raw, Date.now());
    if (!match || fixtureKey(match) !== fixtureKey(row) || match.status !== row.status) return null;
    const overs = {};
    for (const side of ['home','away']) {
      const key = side+'_score', prev = row[key], next = match[key];
      if (prev !== next && prev) {
        if (row.status !== 'live' || ![prev,next].every(s => /^\d+\/\d+$/.test(s))) return null;
        const newer = next.split('/').map(Number);
        if (prev.split('/').some((v,i) => Number(v)>newer[i])) return null;
      }
      const value = field(raw.cricket?.[side]?.overs, 10);
      if (/^\d{1,4}(?:\.[0-5])?$/.test(value)) overs[side] = value;
    }
    const rows = (items, n) => Array.isArray(items) ? items.slice(0,n).filter(x => x && typeof x==='object') : [];
    const players = items => rows(items,16).filter(p => field(p.name)).map(p => {
      const player = {name:field(p.name), dismissal:field(p.dismissal)};
      for (const k of ['runs','balls','fours','sixes','sr','overs','maidens','wickets','econ']) player[k] = field(p[k],12);
      return player;
    });
    const innings = rows(raw.scorecard?.innings,6).map(i => ({
      number:field(i.inning,3), extras:field(i.extras,6), batting:players(i.batting), bowling:players(i.bowling)
    })).filter(i => i.batting.length || i.bowling.length);
    return {home_score:match.home_score, away_score:match.away_score, detail:match.detail, overs, innings};
  }
  const back = document.createElement('button');
  back.id = 'backToScores';
  back.setAttribute('aria-label', 'Back to cricket scores');
  back.innerHTML = icon('ArrowLeft');
  back.hidden = true;
  $('.scoresHead', panel).prepend(back);

  // A pair of teams can play multiple times. Track the exact fixture across list refreshes.
  const fixtureKey = m => JSON.stringify([Date.parse(m.time), m.home, m.away]);
  const sameScore = (a,b) => a.home_score === b.home_score && a.away_score === b.away_score;
  function savedFigures(key, row) {
    const saved = lastCards.get(key);
    if (!saved) return null;
    if (Date.now() - saved.at >= maxAge || saved.status !== row.status || !sameScore(saved.card, row)) {
      lastCards.delete(key);
      return null;
    }
    return saved;
  }

  function rememberFigures(key, status, card) {
    if (!card?.innings.length) return;
    lastCards.delete(key);
    lastCards.set(key, {status, card, at:Date.now()});
    if (lastCards.size > 12) lastCards.delete(lastCards.keys().next().value);
  }

  function findMatch(key) {
    if (!snapshot) return;
    for (const group of Object.keys(labels)) {
      const match = snapshot[group].find(m => fixtureKey(m) === key);
      if (match) return match;
    }
  }

  function setDetailMode(open) {
    back.hidden = !open;
    $('.scoresTabs', panel).hidden = open;
    panel.classList.toggle('showingMatch', open);
    $('#scoresTitle').textContent = open ? 'Match details' : 'Cricket scores';
    list.setAttribute('aria-label', open ? 'Match scorecard' : 'Cricket matches');
  }

  function leaveMatch() {
    if (!selectedMatch) return;
    const {key, scroll} = selectedMatch;
    cancelCard();
    selectedMatch = null;
    setDetailMode(false);
    showScores();
    list.scrollTop = scroll;
    const button = $$('[data-fixture]', list).find(el => el.dataset.fixture === key);
    (button || $('[aria-pressed="true"]', panel)).focus({preventScroll:true});
  }
  back.addEventListener('click', leaveMatch);
  panel.addEventListener('cancel', event => {
    if (selectedMatch) {
      event.preventDefault();
      leaveMatch();
    }
  });
  list.addEventListener('click', event => {
    const button = event.target.closest('[data-fixture]');
    if (!button || selectedMatch) return;
    const key = button.dataset.fixture, row = findMatch(key);
    if (!row) return;
    selectedMatch = {key, row, scroll:list.scrollTop, card:null};
    setDetailMode(true);
    showScores();
    list.scrollTop = 0;
    back.focus({preventScroll:true});
  });

  function overStats(score, overs) {
    if (!overs) return '';
    const [full, part = 0] = overs.split('.').map(Number);
    const balls = full*6 + part;
    const runs = /^(\d+)\/\d+$/.exec(score);
    const rate = balls && runs ? ' · RR '+(Number(runs[1])*6/balls).toFixed(2) : '';
    return '<small>'+esc(overs)+' ov'+rate+'</small>';
  }

  function matchCard(match, old, expanded = false) {
    const badge = old && match.status === 'live' ? 'Last known' : labels[match.status];
    const hot = !old && match.status === 'live';
    const sides = ['home','away'].map(side => {
      const score = match.status === 'upcoming' ? '' : '<b>'+esc(match[side+'_score'] || '—')+'</b>';
      const overs = expanded && selectedMatch.card?.overs?.[side];
      const stats = overStats(match[side+'_score'], overs);
      return '<span class="scoreSide"><span>'+esc(match[side])+stats+'</span>'+score+'</span>';
    }).join('');
    const detail = match.detail && !/^(finished|live|not started|upcoming|final)$/i.test(match.detail)
      ? ' · '+esc(match.detail.replace(/\((home|away)\)$/i, (_, side) => '· '+match[side.toLowerCase()])) : '';
    const content = '<span class="scoreMeta"><span>'+esc(match.competition)+'</span>'+
      '<strong class="'+(hot?'isLive':'')+'">'+badge+'</strong>'+(expanded?'':icon('ChevronRight'))+
      '</span>'+sides+'<span class="scoreInfo">'+startTime.format(new Date(match.time))+' IST'+detail+'</span>';
    if (expanded) return '<article class="matchSummary">'+content+'</article>';
    return '<button type="button" class="openFixture" data-fixture="'+esc(fixtureKey(match))+'">'+content+'</button>';
  }

  function figures(title, players, columns) {
    if (!players.length) return '';
    const head = Object.keys(columns).map(label => '<th scope="col">'+label+'</th>').join('');
    const body = players.map(player => {
      const note = player.dismissal
        ? '<tr class="dismissal"><td colspan="6">'+esc(player.dismissal)+'</td></tr>' : '';
      const stats = Object.values(columns).map(field => '<td>'+esc(player[field] || '—')+'</td>').join('');
      return '<tr'+(note?' class="withNote"':'')+'><th scope="row">'+esc(player.name)+'</th>'+stats+'</tr>'+note;
    }).join('');
    return '<table class="playerFigures"><thead><tr><th scope="col">'+title+'</th>'+head+
      '</tr></thead><tbody>'+body+'</tbody></table>';
  }

  function renderMatch(old, note = '') {
    const {row, card} = selectedMatch;
    const position = list.scrollTop;
    let detail = '';
    if (row.status === 'upcoming') {
      const date = new Date(row.time).toLocaleDateString('en-IN', {
        weekday:'long', year:'numeric', month:'long', day:'numeric', timeZone:'Asia/Kolkata'
      });
      detail = '<h3>Scheduled start</h3><p class="cardNote">'+esc(date)+' · '+
        new Date(row.time).toLocaleTimeString('en-IN', {hour:'numeric', minute:'2-digit', timeZone:'Asia/Kolkata'})+' IST</p>';
    } else if (card?.innings.length) {
      detail = card.innings.map((inning, i) => {
        const extras = inning.extras ? '<p class="cardExtras">Extras <b>'+esc(inning.extras)+'</b></p>' : '';
        return '<section class="realInnings"><h3>Innings '+esc(inning.number || i+1)+'</h3>'+
          figures('Batting', inning.batting, {R:'runs', B:'balls', '4s':'fours', '6s':'sixes', SR:'sr'})+extras+
          figures('Bowling', inning.bowling, {O:'overs', M:'maidens', R:'runs', W:'wickets', Econ:'econ'})+'</section>';
      }).join('');
    } else if (!note) {
      note = 'Player figures are unavailable for this match.';
    }
    list.innerHTML = matchCard(row, old, true)+(note?'<p class="cardNote" role="status">'+esc(note)+'</p>':'')+detail;
    list.scrollTop = position;
  }

  function cancelCard() {
    cardRequest?.abort();
    cardRequest = null;
  }

  async function updateMatch(old, direct = false) {
    cancelCard();
    const selection = selectedMatch, row = findMatch(selection.key);
    const saved = savedFigures(selection.key, row || selection.row);
    const previous = saved ? 'Last known player figures · '+clock.format(new Date(saved.at))+' IST.' : '';
    const updating = selection.card && row && row.status === selection.row.status;
    selection.card = saved?.card || null;
    if (!row) return renderMatch(true, 'Match missing from the latest list. '+previous);
    selection.row = row;
    if (row.status === 'upcoming') return renderMatch(old);
    if (old || !row.slug) {
      return renderMatch(old, previous || (old ? 'Player figures are delayed.' : ''));
    }
    function unavailable(note) {
      if (!snapshot.direct && !pending && navigator.onLine) backup.hidden = false;
      renderMatch(false, previous || note);
    }
    // Keep the previous table in place during refresh so readers keep their scroll position.
    if (!updating) renderMatch(false, previous || 'Loading scorecard…');
    const request = cardRequest = new AbortController();
    const timeout = setTimeout(() => request.abort(), 12000);
    try {
      let data;
      if (direct || snapshot.direct) {
        data = {card:await widgetCard(row, request.signal)};
      } else {
        const query = new URLSearchParams({slug:row.slug, start:row.time});
        const result = await fetch('/api/cricket/scorecard?'+query, {cache:'no-store', signal:request.signal});
        if (!result.ok) throw new Error('Scorecard unavailable');
        data = await result.json();
      }
      if (cardRequest !== request || selectedMatch !== selection) return;
      if (!data.card || (saved && !data.card.innings.length && sameScore(data.card, row))) {
        return unavailable('Player figures are unavailable for this match.');
      }
      selection.card = data.card;
      // Keep the list and this scorecard on the same score when the detail feed leads.
      const {home_score, away_score, detail} = data.card;
      Object.assign(row, {home_score, away_score, detail:detail || row.detail});
      rememberFigures(selection.key, row.status, data.card);
      if (!data.card.innings.length) return unavailable('Player figures are unavailable for this match.');
      renderMatch(false);
    } catch {
      if (cardRequest === request && selectedMatch === selection) {
        unavailable('Could not refresh player figures. Tap Refresh to retry.');
      }
    } finally {
      clearTimeout(timeout);
      if (cardRequest === request) cardRequest = null;
    }
  }

  function showScores() {
    const old = Boolean(message || snapshot?.stale);
    if (old && snapshot && Date.now()-Date.parse(snapshot.checked_at) >= maxAge) {
      snapshot = null;
      selectedMatch = null;
      cancelCard();
      setDetailMode(false);
      message ||= 'Saved scores expired. Tap Refresh to retry.';
    }
    const checked = snapshot ? clock.format(new Date(snapshot.checked_at))+' IST' : '';
    statusLine.classList.toggle('warning', old || Boolean(snapshot?.partial));
    backup.hidden = useWidget || Boolean(pending) || !old || !navigator.onLine;
    if (!snapshot) {
      statusLine.textContent = message || 'Checking for matches…';
      list.replaceChildren();
      return;
    }
    const note = message || (old ? 'Scores delayed.' : snapshot.direct ? 'SportScore · Limited list.' :
      snapshot.partial ? 'Some matches unavailable.' : '');
    statusLine.textContent = (note ? note+' ' : '')+(old?'Last update ':'Checked ')+checked;
    if (selectedMatch) {
      updateMatch(old);
      return;
    }
    let rows = snapshot[active];
    let intro = '';
    if (!rows.length) {
      const empty = {live:'No matches live right now.', upcoming:'No upcoming fixtures listed.',
        finished:'No recent results listed.'};
      const unavailable = old || snapshot.partial;
      intro = '<p class="scoreEmpty">'+(unavailable ? 'No matches available in this view.' : empty[active])+'</p>';
      if (active === 'live') {
        const future = snapshot.upcoming.length > 0;
        rows = (future ? snapshot.upcoming : snapshot.finished).slice(0, 3);
        if (rows.length) intro += '<h3>'+(future?'Next up':'Latest results')+'</h3>';
      }
    }
    const focusKey = document.activeElement?.dataset.fixture;
    list.innerHTML = intro+rows.map(row => matchCard(row, old)).join('');
    if (focusKey) {
      $$('[data-fixture]', list).find(el => el.dataset.fixture === focusKey)?.focus({preventScroll:true});
    }
  }

  function pauseScores() {
    clearTimeout(timer);
    cancelCard();
    pending?.abort();
    pending = null;
  }

  async function refreshScores() {
    pauseScores();
    if (!panel.open || document.hidden) return;
    refreshButton.disabled = !navigator.onLine;
    if (!navigator.onLine) {
      message = 'Offline. Live scores paused.';
      showScores();
      return;
    }
    refreshButton.disabled = true;
    backup.hidden = true;
    const request = pending = new AbortController();
    const timeout = setTimeout(() => request.abort(), 17000);
    statusLine.textContent = snapshot ? 'Checking for updates…' : 'Checking for matches…';
    try {
      let data;
      if (useWidget) {
        data = await widgetScores(request.signal);
      } else {
        const response = await fetch('/api/cricket/scores', {cache:'no-store', signal:request.signal});
        if (!response.ok) throw new Error('Scores unavailable');
        data = await response.json();
      }
      if (pending !== request) return;
      // A delayed server snapshot can predate a successful direct refresh.
      if (data.stale && snapshot && Date.parse(data.checked_at) < Date.parse(snapshot.checked_at)) {
        snapshot.stale = true;
      } else {
        snapshot = data;
      }
      message = '';
    } catch {
      if (pending !== request) return;
      if (useWidget) {
        useWidget = false;
        message = 'SportScore unavailable. Tap Refresh to retry through the server.';
      } else {
        message = 'Scores unavailable. Retrying in a minute.';
      }
    } finally {
      clearTimeout(timeout);
      if (pending === request) {
        pending = null;
        refreshButton.disabled = false;
        showScores();
        timer = setTimeout(refreshScores, 60000);
      }
    }
  }

  function selectScores(filter) {
    active = filter;
    filters.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.list === active)));
    list.scrollTop = 0;
    showScores();
  }
  filters.forEach(button => button.addEventListener('click', () => selectScores(button.dataset.list)));
  $$('[data-scores]').forEach(button => {
    button.hidden = false;
    button.addEventListener('click', () => {
      panel.showModal();
      selectScores('live');
      refreshScores();
    });
  });
  $('#closeScores').addEventListener('click', () => panel.close());
  panel.addEventListener('close', () => {
    pauseScores();
    useWidget = false;
    backup.hidden = true;
    selectedMatch = null;
    setDetailMode(false);
    // Keep a short-lived fallback in this page but require a new click for direct requests.
    if (snapshot) snapshot.stale = true;
    message = '';
    list.replaceChildren();
  });
  refreshButton.addEventListener('click', refreshScores);
  document.addEventListener('visibilitychange', refreshScores);
  window.addEventListener('online', refreshScores);
  window.addEventListener('offline', refreshScores);
}
