'use strict';
const $ = id => document.getElementById(id);
const make = (tag, text, cls) => { const e = document.createElement(tag); if(text !== undefined) e.textContent = text; if(cls) e.className = cls; return e; };
const num = value => Number(value || 0).toLocaleString();
const percent = value => Number.isFinite(value) ? `${(value * 100).toFixed(2)}%` : '—';
const bits = value => { const n = Number(value || 0); return n >= 8e6 ? `${(n/8e6).toFixed(2)} MB` : n >= 8000 ? `${(n/8000).toFixed(1)} kB` : `${num(n)} bits`; };
const pretty = value => String(value || 'unknown').replaceAll('_', ' ');
const badge = value => make('span', pretty(value), `badge ${String(value || 'unknown').replace(/[^a-z_]/g, '')}`);
const cell = (row, text, note) => { const td = make('td'); td.append(text instanceof Node ? text : make('span', text)); if(note !== undefined) td.append(make('small', note)); row.append(td); return td; };
const empty = (body, columns, message) => { if(body.children.length) return; const row = make('tr', undefined, 'empty'); const td = make('td', message); td.colSpan = columns; row.append(td); body.append(row); };
const states = ['candidate','prepared','available','reserved','consumed','uncertain','expired'];
let snapshot, focus = '';
const rates = new Map();
let rateBoot;
function recordRates(data) {
  if(rateBoot !== data.manager.boot){rates.clear();rateBoot=data.manager.boot;}
  Object.entries(data.manager.generation.links).forEach(([id,g])=>{const history=rates.get(id)||[]; history.push([data.server_time,Number(g.generated_bits||0)]); while(history.length>60)history.shift(); rates.set(id,history);});
}
function rateText(id){const h=rates.get(id)||[];if(h.length<2)return 'Rate pending'; const first=h[0],last=h[h.length-1];const rate=Math.max(0,last[1]-first[1])/Math.max(.001,last[0]-first[0]);return rate>=1000?`${(rate/1000).toFixed(1)} kbit/s`:`${Math.round(rate)} bit/s`;}

const activeNodes = data => Object.entries(data.nodes).filter(([id]) => !focus || id === focus);
function svg(tag, attrs, text) { const e = document.createElementNS('http://www.w3.org/2000/svg', tag); Object.entries(attrs || {}).forEach(([k,v]) => e.setAttribute(k, v)); if(text !== undefined) e.textContent = text; return e; }
function setFocus(id) { focus = focus === id ? '' : id; $('focus').value = focus; if(snapshot) render(snapshot); }
function topology(data) {
  const root = $('topology'); root.replaceChildren(); const ids = data.topology.nodes; const points = {};
  ids.forEach((id, i) => { const angle = (i / ids.length) * 2 * Math.PI - Math.PI/2; points[id] = ids.length === 2 ? {x:220+i*320,y:145} : {x:380+Math.cos(angle)*260,y:145+Math.sin(angle)*96}; });
  const latest = data.manager.relay?.last;
  data.topology.links.forEach(link => { const a = points[link.tx], b = points[link.rx], control = data.manager.desired_links[link.id] || {}; if(!a || !b) return;
    root.append(svg('line', {x1:a.x, y1:a.y, x2:b.x, y2:b.y, class:`map-link ${latest?.links.includes(link.id) ? 'relay-route' : ''} ${control.mode !== 'running' ? 'paused' : ''}`}));
    root.append(svg('text', {x:(a.x+b.x)/2,y:(a.y+b.y)/2-10,class:'map-link-label'}, link.id));
  });
  ids.forEach(id => { const p = points[id], report = data.nodes[id]; const g = svg('g', {class:'map-node',tabindex:0,role:'button','aria-label':`Focus node ${id}, ${report.health}`});
    g.append(svg('circle',{cx:p.x,cy:p.y,r:34,class:`node-circle ${report.health} ${id===focus?'focused':''}`}));
    g.append(svg('text',{x:p.x,y:p.y+6,class:'node-label'},id));
    g.append(svg('text',{x:p.x,y:p.y+56,class:'node-sub'},pretty(report.health)));
    g.addEventListener('click',()=>setFocus(id)); g.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();setFocus(id);}}); root.append(g);
  });
}
function renderRelay(data) {
  const body = $('relay-content'); body.replaceChildren(); const last = data.manager.relay?.last;
  if(!last) { body.append(make('p','No relay transaction yet.','muted')); return; }
  body.append(badge(last.state),make('div',last.nodes.join(' → '),'route'));
  body.append(make('div',`${last.master} → ${last.slave}`,'detail'));
  body.append(make('div',`${num(last.number)} endpoint key${last.number===1?'':'s'} · ${last.links.length} hops`,'detail'));
  body.append(make('div',Object.entries(last.blocks_per_link).map(([k,v])=>`${k}: ${v} blocks`).join(' · '),'detail'));
  body.append(make('div',`Transaction ${last.tx}`,'detail'));
}
function renderLinks(data) {
  const body = $('links-body'); body.replaceChildren();
  data.topology.links.filter(l=>!focus||l.tx===focus||l.rx===focus).forEach(link=>{const row=make('tr'); const control=data.manager.desired_links[link.id]||{}, gen=data.manager.generation.links[link.id]||{};
    const reports=[data.nodes[link.tx],data.nodes[link.rx]], endpoints=reports.map(r=>r.snapshot?.links[link.id]);
    if(reports.some(r=>r.health!=='online')) row.classList.add('old-data');
    cell(row,link.id,`${link.tx} ↔ ${link.rx}`); cell(row,badge(control.blocked?'agreement_pending':control.mode),`v${control.version||'—'} · endpoints ${reports.map(r=>r.snapshot?.link_control[link.id]?.version||'—').join(' / ')}`);
    cell(row,badge(gen.state||'manual'),gen.last_round?.state?`Last round: ${pretty(gen.last_round.state)}`:'');
    const p=control.parameters||{}; cell(row,`Loss ${percent(p.loss_probability)}`,`${pretty(p.noise_model)} · ${percent(p.noise_probability)}`);
    const observed=endpoints.find(e=>e&&Number.isFinite(e.detected_bits)&&Number.isFinite(e.raw_bits)&&e.raw_bits>0)||{};
    const q=endpoints.find(e=>e&&Number.isFinite(e.estimated_qber)); cell(row,observed.raw_bits?`${num(observed.detected_bits)} / ${num(observed.raw_bits)}`:'—',`QBER ${q?percent(q.estimated_qber):'—'}${endpoints.some(e=>e?.reason)?' · '+endpoints.find(e=>e?.reason).reason:''}`);
    const reconciliation=endpoints.find(e=>e&&Number.isFinite(e.reconciliation_leak_bits));
    if(reconciliation)row.title=`Reconciliation disclosure: ${reconciliation.reconciliation_leak_bits} bits; retained entropy budget: ${reconciliation.entropy_budget_bits ?? '—'} bits; corrected errors: ${endpoints.find(e=>e&&Number.isFinite(e.corrected_bits))?.corrected_bits ?? '—'}`;
    cell(row,num(gen.completed),`${rateText(link.id)} · ${num(gen.failed)} failed · ${num(gen.attempts)} attempts`); body.append(row);
  }); empty(body,6,'No links in this view.');
}
function renderNodes(data) {
  const body=$('nodes-body'); body.replaceChildren();
  activeNodes(data).forEach(([id,r])=>{const row=make('tr'), s=r.snapshot; if(r.health!=='online')row.classList.add('old-data');
    cell(row,id); cell(row,badge(r.health),r.age_seconds===null?'No report received':`${r.age_seconds.toFixed(1)}s since receipt`);
    cell(row,s?(s.proxy_alive?'Running':'Not running'):'—'); cell(row,r.boot?r.boot.slice(0,10):'—',`Sequence ${num(r.seq)}`);
    cell(row,`${num(r.restarts)} / ${num(r.sequence_gaps)}`); const tls=s?.transport||{}; cell(row,tls.group||'Awaiting evidence',tls.version?`${tls.version} · ${tls.peer_signature||'—'}`:''); body.append(row);
  });
}
function poolView(data) {
  return data.topology.links.map(link=>{
    const endpoints=[link.tx,link.rx].map(id=>({id,report:data.nodes[id],pool:data.nodes[id]?.snapshot?.km.kma[link.id]}));
    const counts=endpoints.map(e=>e.pool?Object.fromEntries(states.map(state=>[state,{count:Number(e.pool[state]?.count||0),bits:Number(e.pool[state]?.bits||0)}])):null);
    const complete=counts.every(Boolean);
    const differs=complete&&states.some(state=>counts[0][state].count!==counts[1][state].count||counts[0][state].bits!==counts[1][state].bits);
    const used=counts.map(c=>c?states.filter(state=>!['consumed','expired'].includes(state)).reduce((sum,state)=>sum+c[state].bits,0):null);
    return {link,endpoints,counts,complete,differs,used,available:complete?Math.min(...counts.map(c=>c.available.bits)):0};
  });
}
function linkHistory(view) {
  const streams=view.endpoints.map(e=>(e.report?.history||[]).filter(p=>Number.isFinite(p.links?.[view.link.id])));
  if(streams.some(s=>!s.length))return [];
  const times=[...new Set(streams.flatMap(s=>s.map(p=>p.time)))].sort((a,b)=>a-b);
  const positions=[-1,-1], result=[];
  times.forEach(time=>{streams.forEach((s,i)=>{while(positions[i]+1<s.length&&s[positions[i]+1].time<=time)positions[i]++;});
    if(positions.every(i=>i>=0))result.push({time,available_bits:Math.min(...streams.map((s,i)=>s[positions[i]].links[view.link.id]))});
  });return result.slice(-120);
}
function renderPools(data) {
  const body=$('pools-body'); body.replaceChildren();
  const views=poolView(data).filter(v=>!focus||v.link.tx===focus||v.link.rx===focus);
  views.forEach(view=>{const row=make('tr'),{link,endpoints,counts,complete,differs,used}=view;
    if(endpoints.some(e=>e.report?.health!=='online'))row.classList.add('old-data');
    const label=cell(row,link.id,`${link.tx} ↔ ${link.rx}`);
    if(!complete||differs){const flag=badge(complete?'stale':'unknown');flag.textContent=complete?'Reports differ':'Awaiting peer';label.append(flag);}
    const text=used[0]!==null&&used[0]===used[1]?bits(used[0]):endpoints.map((e,i)=>`${e.id}: ${used[i]===null?'—':bits(used[i])}`).join(' / ');
    const td=cell(row,text,`of ${bits(data.capacity_bits)} per endpoint`);
    const bar=make('progress',undefined,'pool-bar');bar.max=data.capacity_bits;bar.value=Math.max(0,...used.filter(v=>v!==null));bar.setAttribute('aria-label',`${link.id} maximum occupied endpoint capacity`);td.append(bar);
    states.forEach(state=>{const values=counts.map(c=>c?c[state].count:null);cell(row,values[0]!==null&&values[0]===values[1]?num(values[0]):endpoints.map((e,i)=>`${e.id}: ${values[i]===null?'—':num(values[i])}`).join(' / '));});
    body.append(row);
  });empty(body,9,'No links in this view.');
  const root=$('history'),legend=$('history-legend');root.replaceChildren();legend.replaceChildren();
  const entries=views.map(v=>({view:v,history:linkHistory(v)}));const max=Math.max(256,...entries.flatMap(e=>e.history.map(p=>p.available_bits)));
  root.append(svg('line',{x1:0,y1:125,x2:1000,y2:125,class:'history-axis'}));
  entries.forEach(({view,history},index)=>{if(!history.length)return;const points=history.map((p,i)=>`${(i/Math.max(1,history.length-1))*1000},${125-(p.available_bits/max)*110}`).join(' ');
    root.append(svg('polyline',{points,class:`history-line series${index%4}`}));legend.append(make('span',`${view.link.id} · ${bits(history[history.length-1].available_bits)} · ${view.endpoints.map(e=>e.report?.health||'unknown').join(' / ')}`));
  });
}
function renderSAE(data) {
  const body=$('sae-body'), events=$('events'); body.replaceChildren(); events.replaceChildren(); const recent=[];
  activeNodes(data).forEach(([id,r])=>{const s=r.snapshot; if(!s)return; const grants=Object.entries(s.km.ksa.grants||{}).map(([k,v])=>`${num(v)} ${k}`).join(' · ')||'No grants';
    const counts=Object.entries(s.sae_requests.counts||{});
    (counts.length?counts:[['—',{}]]).forEach(([op,c])=>{const row=make('tr'); if(r.health!=='online')row.classList.add('old-data'); cell(row,id);cell(row,op);cell(row,num(c.requests));cell(row,num(c.successes));cell(row,num(c.keys));cell(row,grants);body.append(row);});
    recent.push(...(s.sae_requests.recent||[]).map(e=>({...e,node:id,health:r.health})));
  }); empty(body,6,'Waiting for KSA telemetry.');
  recent.sort((a,b)=>b.time-a.time).slice(0,20).forEach(e=>{const item=make('div',undefined,'event'); const details=make('div',`${e.node} · ${e.caller} · ${e.operation}`); details.append(make('small',`${new Date(e.time*1000).toLocaleTimeString()} · ${num(e.keys)} keys · ${pretty(e.health)}`)); item.append(details,badge(e.status===200?'complete':`HTTP ${e.status}`));events.append(item);});
  if(!recent.length) events.append(make('p','No SAE requests reported yet.','muted'));
}
function renderRecovery(data) {
  const r = data.manager.recovery;
  const stamp = value => Number.isFinite(value) && value > 0 ? new Date(value * 1000).toLocaleString() : 'Not yet completed';
  ['quarantined','failures','sweeps'].forEach(key => { $('recovery-'+key).textContent = r ? num(r[key]) : '—'; });
  $('recovery-retired').textContent = r ? num(r.retired_grants) : '—';
  $('recovery-last').textContent = stamp(r?.last_sweep);
  $('recovery-success').textContent = stamp(r?.last_success);
  $('recovery-failure-note').textContent = r?.last_sweep ? `${num(r.last_sweep_failures)} in last sweep` : 'Awaiting first sweep';
  $('recovery-skipped').textContent = r?.last_sweep ? `${num(r.skipped_links)} busy links skipped in last sweep` : 'Awaiting first sweep';
  const delayed = r?.last_sweep && data.server_time-r.last_sweep > 120;
  const state = r ? (delayed ? 'delayed' : r.state || 'waiting') : 'unknown';
  $('recovery-state').className = `badge ${state.replace(/[^a-z_]/g, '')}`;
  $('recovery-state').textContent = r ? pretty(state) : 'Recovery unavailable';
}
function render(data) {
  const nodes=Object.values(data.nodes), online=nodes.filter(r=>r.health==='online').length;
  $('metric-nodes').textContent=`${online} / ${nodes.length}`; $('metric-node-note').textContent=`${nodes.filter(r=>r.health==='stale').length} stale · ${nodes.filter(r=>r.health==='offline').length} offline · ${nodes.filter(r=>r.health==='unknown').length} unknown`;
  $('metric-keys').textContent=bits(poolView(data).reduce((sum,view)=>sum+view.available,0));
  $('metric-rounds').textContent=num(Object.values(data.manager.generation.links).reduce((sum,g)=>sum+Number(g.completed||0),0));
  $('metric-sae').textContent=num(nodes.reduce((sum,r)=>sum+Object.entries(r.snapshot?.sae_requests.counts||{}).filter(([op])=>op!=='status').reduce((n,[,v])=>n+Number(v.keys||0),0),0));
  $('manager-id').textContent=data.manager.id; const selector=$('focus');
  if(selector.options.length!==data.topology.nodes.length+1){selector.replaceChildren(new Option('All nodes',''),...data.topology.nodes.map(id=>new Option(id,id)));selector.value=focus;}
  topology(data);renderRelay(data);renderRecovery(data);renderLinks(data);renderNodes(data);renderPools(data);renderSAE(data);
}
async function refresh() {
  try { const response=await fetch('/api/snapshot',{cache:'no-store'});if(!response.ok)throw new Error('Controller snapshot unavailable'); snapshot=await response.json();recordRates(snapshot);render(snapshot);
    $('connection').replaceWith(Object.assign(badge('online'),{id:'connection',textContent:'Live controller'}));$('connection').setAttribute('role','status');
    $('updated').textContent=`Updated ${new Date(snapshot.server_time*1000).toLocaleTimeString()}`;$('error').hidden=true;
  } catch(error) { $('connection').className='badge offline';$('connection').textContent='Disconnected';$('error').hidden=false;$('error').textContent='Controller connection lost. Displayed data is frozen; it does not indicate current node health.'; }
  setTimeout(refresh,1000);
}
$('focus').addEventListener('change',e=>{focus=e.target.value;if(snapshot)render(snapshot);});
refresh();
