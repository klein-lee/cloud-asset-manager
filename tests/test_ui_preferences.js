const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const nodes={},listeners={};
const document={querySelector:s=>nodes[s]??(nodes[s]={clientWidth:1200,innerHTML:'',scrollLeft:0,querySelector:()=>null}),addEventListener:(type,fn)=>listeners[type]=fn,body:{classList:{add(){},remove(){}}}};
const storage=()=>{const data={};return {getItem:k=>data[k]??null,setItem:(k,v)=>data[k]=v}};
const ctx=vm.createContext({document,console,localStorage:storage(),sessionStorage:storage()});
const run=s=>vm.runInContext(s,ctx);
run(`
 const $=s=>document.querySelector(s),esc=v=>String(v);
 let currentUser={id:'1',role:'admin'},SERVER=false;
 const viewNames={assets:'云服务器',overview:'总览',inventory:'全部云资源',settings:'设置',manual:'机房资产'};
 const isAdmin=()=>currentUser.role==='admin',canView=v=>isAdmin()||v==='overview',firstView=()=>isAdmin()?'inventory':'overview';
 const state={accounts:[{id:'ac1',name:'account1'}],assets:[{region:'cn-east-3',project:'dev'}]};
 const statusText={ACTIVE:'运行中'},INV_STATUS={UNKNOWN:'未知'},MANUAL_STATUS=INV_STATUS;
 const invState={};
 const rows=[{account:'account1',service:'OBS',resource_type:'buckets',region:'cn-east-3',status:'UNKNOWN'}];
 const invSubsets=()=>rows,accountScoped=()=>rows.filter(r=>!invState.account||r.account===invState.account),productKey=r=>r.service;
 let view='inventory',cols=[],filters={},page=1,perPage=8,sortAsc=true,settingsTab='users';
 const availableColumns={name:'名称',services:'部署服务',project:'项目',status:'状态',public_ip:'公网IP',actions:'操作'};
 const tableRender=()=>{},closePanel=()=>{},toast=()=>{},panel=()=>{},btn=()=>{};
`);
run(fs.readFileSync('frontend/ui-preferences.js','utf8'));
run('restoreUI()');
assert.deepEqual(JSON.parse(run('JSON.stringify(cols)')).slice(-3),['project','services','actions']);
run(`view='assets';filters={query:'prod',account:'ac1',region:'cn-east-3',project:'dev',status:'ACTIVE'};page=2;perPage=15;sortAsc=false;
 savePagePreference();columnDraft={cols:[...cols],widths:{name:480,services:390}};
 moveColumn('services',-1);toggleColumn('public_ip',true);toggleColumn('status',false);applyColumns();`);
const layout=run("readUI('layout')");
assert.ok(layout.cols.includes('public_ip'));
assert.ok(!layout.cols.includes('status'));
assert.ok(layout.cols.indexOf('services')<layout.cols.indexOf('project'));
assert.equal(layout.widths.name,480);
run("view='overview';cols=[];columnWidths={};filters={};page=1;restoreUI()");
assert.equal(run('view'),'assets');assert.equal(run('page'),1);assert.equal(run('perPage'),15);assert.equal(run('sortAsc'),false);
assert.equal(run('filters.query'),'prod');assert.equal(run('filters.account'),'ac1');
assert.equal(run('effectiveColumnWidths().name'),480);
assert.deepEqual(JSON.parse(run('JSON.stringify(cols)')),JSON.parse(JSON.stringify(layout.cols)));
run("columnDraft={cols:[...cols],widths:{...columnWidths}};resetColumns();applyColumns();restoreUI()");
assert.equal(run('Object.keys(columnWidths).length'),0);
assert.deepEqual(JSON.parse(run('JSON.stringify(cols)')).slice(-3),['project','services','actions']);
run("view='inventory';Object.assign(invState,{product:'OBS',account:'account1',query:'bucket',page:2,size:20});savePagePreference();restoreUI()");
assert.equal(run('view'),'inventory');assert.equal(run('invState.product'),'OBS');assert.equal(run('invState.query'),'bucket');assert.equal(run('invState.size'),20);assert.equal(run('invState.page'),1);
run("currentUser={id:'2',role:'viewer'};writeUI('route',{view:'assets'});restoreUI()");
assert.equal(run('view'),'overview');assert.equal(run('filters.query'),'');assert.equal(run('columnWidths.name'),undefined);
run("currentUser={id:'1',role:'admin'};writeUI('layout',{cols:['actions','name','services','services','bogus'],widths:{name:8,services:9999,project:'bad'}});restoreUI()");
assert.equal(run("cols.join(',')"),'name,services,actions');assert.equal(run('columnWidths.name'),120);assert.equal(run('columnWidths.services'),1400);assert.equal(run('columnWidths.project'),undefined);
console.log('UI preferences: ordering, visibility, widths, reset, route, pagination, filters and permission isolation passed.');

// Simulated server transport exercises the same front-end save queue and
// initialization used by self-hosted sessions, including refresh and retries.
(async()=>{
 const remote={};
 let calls=0,fail=false,release=null;
 ctx.setTimeout=setTimeout;ctx.clearTimeout=clearTimeout;ctx.AbortSignal=AbortSignal;
 ctx.fetch=async (url,opts)=>{
  assert.equal(url,'/api/auth/preferences');calls++;
  const {user_id,...batch}=JSON.parse(opts.body);
  if(fail)throw Error('offline');
  if(release)await release.promise;
  remote[user_id]={...remote[user_id],...batch};
  return {ok:true};
 };
 run("SERVER=true;currentUser={id:'server1',role:'admin'};initializePreferences({});restoreUI()");
 run("view='assets';filters.query='alpha';page=2;savePagePreference();columnWidths={name:400};saveColumnPreference()");
 await run('flushPreferences()');
 assert.equal(remote.server1.layout.widths.name,400);
 assert.equal(remote.server1.route.assetFilters.query,'alpha');assert.equal(remote.server1.route.assetPage,1);assert.equal(run('page'),2);
 const sent=calls;
 run("page=4;savePagePreference();saveColumnPreference()");
 await run('flushPreferences()');
 assert.equal(calls,sent,'flipping pages and unchanged background renders should not generate writes');
 run("view='inventory';restoreInventoryPreferences(view);Object.assign(invState,{query:'bucket',product:'OBS',size:20});savePagePreference();view='manual';restoreInventoryPreferences(view);invState.query='machine';savePagePreference()");
 await run('flushPreferences()');
 assert.equal(remote.server1.route.inventoryViews.inventory.query,'bucket');
 assert.equal(remote.server1.route.inventoryViews.manual.query,'machine');
 // New browser storage (no local settings or session data) gets everything from the backend.
 ctx.localStorage=storage();ctx.sessionStorage=storage();ctx.savedRemote=remote.server1;
 run("initializePreferences(savedRemote);restoreUI()");
 assert.equal(run('view'),'manual');assert.equal(run('invState.page'),1);
 assert.equal(run('invState.query'),'machine');
 assert.equal(run('columnWidths.name'),400);
 run("view='inventory';restoreInventoryPreferences(view)");
 assert.equal(run('invState.query'),'bucket');
 assert.equal(run('invState.product'),'OBS');
 run("view='assets'");assert.equal(run('filters.query'),'alpha');
 // Rapid changes while an earlier write is in flight: serialize and save the last change.
 let done;release={promise:new Promise(r=>done=r)};
 run("filters.query='first';savePagePreference();filters.query='latest';savePagePreference()");
 const completing=run('flushPreferences()');
 release=null;done();await completing;
 assert.equal(remote.server1.route.assetFilters.query,'latest');
 // Failed send remains pending across a refresh, then retries from local outbox.
 fail=true;
 run("columnWidths={name:530};saveColumnPreference()");
 assert.equal(await run('flushPreferences()'),false);
 assert.equal(run("readLocalUI('pending').layout.widths.name"),530);
 fail=false;ctx.savedRemote=remote.server1;
 run("initializePreferences(savedRemote);restoreUI()");
 assert.equal(run('columnWidths.name'),530);
 await run('flushPreferences()');
 assert.equal(remote.server1.layout.widths.name,530);
 assert.deepEqual(JSON.parse(run("JSON.stringify(readLocalUI('pending'))")), {});
 // Legacy local-only preference migrates if the server has no profile.
 run("currentUser={id:'legacy',role:'admin'};writeLocalUI('layout',{cols:['name','services','actions'],widths:{services:450}});initializePreferences({});restoreUI()");
 assert.equal(run('columnWidths.services'),450);await run('flushPreferences()');
 assert.equal(remote.legacy.layout.widths.services,450);
 // Restricted user cannot restore an old forbidden menu.
 run("currentUser={id:'limited',role:'viewer'};initializePreferences({route:{view:'assets',assetFilters:{query:'restricted'}}});restoreUI();savePagePreference()");
 assert.equal(run('view'),'overview');assert.equal(run('filters.query'),'');
 await run('flushPreferences()');
 assert.equal(remote.limited.route.view,'overview');
 assert.equal(remote.server1.layout.widths.name,530);
 run('stopPreferenceSession()');
 console.log('Server UI preferences: cross-browser restoration, separate menu filters, write deduplication, rapid updates, retry, legacy migration and user isolation passed.');
})().catch(e=>{console.error(e);process.exitCode=1});
