'use strict';
// Account-scoped presentation preferences; never cache cloud credentials or authorization.
const ASSET_DEFAULT_COLUMNS=['name','status','account','region','spec','private_ip','os','project','services','actions'];
const ASSET_DEFAULT_WIDTHS={name:250,status:94,account:145,region:120,spec:128,private_ip:135,public_ip:135,os:240,project:130,services:205,flavor:130,system_disk:118,data_disk:118,gpu:130,id:270,owner:110,environment:105,note:220,last_seen:166,actions:116};
const EMPTY_ASSET_FILTERS={query:'',account:'',region:'',project:'',status:''};
const EMPTY_INV_FILTERS={manualTable:'',query:'',source:'',category:'',service:'',product:'',account:'',region:'',resource_type:'',status:'',page:1,size:10};
let columnWidths={},columnDraft=null,columnResize=null,assetScrollLeft=0;
let preferenceSession=null,inventoryViews={};
function uiKey(kind,id=currentUser?.id){
 return id?'cloud-asset-'+(SERVER?'server':'demo')+'-ui-'+kind+'-v1:'+id:null;
}
function readLocalUI(kind,id=currentUser?.id){
 try{
  const key=uiKey(kind,id);if(!key)return null;
  return JSON.parse(localStorage.getItem(key)||sessionStorage.getItem(key)||'null');
 }catch{return null}
}
function writeLocalUI(kind,value,id=currentUser?.id){
 try{const key=uiKey(kind,id);if(key)localStorage.setItem(key,JSON.stringify(value))}catch{/* Blocked storage: server save still works. */}
}
function stopPreferenceSession(){
 const old=preferenceSession;preferenceSession=null;
 if(old){old.stopped=true;clearTimeout(old.timer)}
}
function normalizeRoute(route){
 if(!route||typeof route!=='object')return null;
 const stored={};
 for(const v of ['inventory','manual']){
  const source=route.inventoryViews?.[v]||(route.view===v?route.inventory:null);
  if(source)stored[v]=inventoryFilterSnapshot(source);
 }
 return {view:Object.hasOwn(viewNames,route.view)||route.view==='denied'?route.view:firstView(),
  settingsTab:route.settingsTab==='sync'?'sync':'users',
  assetFilters:cleanFilters(route.assetFilters,EMPTY_ASSET_FILTERS),
  assetPage:1,assetSize:[8,15,25,50].includes(route.assetSize)?route.assetSize:8,
  sortAsc:route.sortAsc!==false,inventoryViews:stored};
}
function normalizeLayout(layout){
 return layout&&typeof layout==='object'?{cols:validColumns(layout.cols),widths:validWidths(layout.widths)}:null;
}
function initializePreferences(remote={}){
 stopPreferenceSession();
 if(!SERVER||!currentUser)return;
 const userId=currentUser.id;
 const pending=readLocalUI('pending',userId)||{};
 const session={userId,values:{},pending:{},inFlight:null,timer:null,stopped:false,warned:false};
 preferenceSession=session;
 for(const kind of ['layout','route']){
  const normalize=kind==='layout'?normalizeLayout:normalizeRoute;
  const saved=normalize(remote?.[kind]);
  const unsent=normalize(pending[kind]);
  const legacy=!saved?normalize(readLocalUI(kind,userId)):null;
  const value=unsent||saved||legacy;
  if(value)session.values[kind]=value;
  if(value&&JSON.stringify(value)!==JSON.stringify(saved))session.pending[kind]=value;
 }
 writeLocalUI('pending',session.pending,userId);
}
function readUI(kind){
 if(SERVER&&preferenceSession?.userId===currentUser?.id)return preferenceSession.values[kind]||null;
 return readLocalUI(kind);
}
function writeUI(kind,value){
 if(!currentUser)return;
 if(!SERVER){writeLocalUI(kind,value);return}
 const s=preferenceSession;
 if(!s||s.userId!==currentUser.id)return;
 // No writes on periodic rendering if the preference is unchanged.
 if(JSON.stringify(s.values[kind])===JSON.stringify(value))return;
 s.values[kind]=value;s.pending[kind]=value;
 writeLocalUI('pending',s.pending,s.userId);
 void flushPreferences();
}
function flushPreferences(){
 const s=preferenceSession;
 if(!SERVER||!s||s.stopped||s.userId!==currentUser?.id)return Promise.resolve(true);
 if(s.inFlight)return s.inFlight;
 clearTimeout(s.timer);s.timer=null;
 if(!Object.keys(s.pending).length)return Promise.resolve(true);
 s.inFlight=(async()=>{
  try{
   while(!s.stopped&&s.userId===currentUser?.id&&Object.keys(s.pending).length){
    const batch={...s.pending};
    // Send immediately; keepalive allows a normal refresh to finish short writes.
    // A local pending outbox survives interrupted requests and is replayed on login.
    const r=await fetch('/api/auth/preferences',{method:'PUT',headers:{'X-Asset-Request':'1','Content-Type':'application/json'},
      body:JSON.stringify({user_id:s.userId,...batch}),keepalive:true,signal:AbortSignal.timeout(8000)});
    if(!r.ok)throw Error('preferences HTTP '+r.status);
    if(s.stopped||s.userId!==currentUser?.id)return false;
    for(const kind of Object.keys(batch)){
     if(JSON.stringify(s.pending[kind])===JSON.stringify(batch[kind]))delete s.pending[kind];
    }
    writeLocalUI('pending',s.pending,s.userId);
    s.warned=false;
   }
   return true;
  }catch(e){
   if(!s.stopped&&s.userId===currentUser?.id){
    if(!s.warned){s.warned=true;toast('界面设置暂未同步到服务器，将自动重试')}
    s.timer=setTimeout(()=>{if(preferenceSession===s)void flushPreferences()},5000);
   }
   return false;
  }
 })().finally(()=>{s.inFlight=null});
 return s.inFlight;
}
function minColumnWidth(key){return key==='name'?120:key==='actions'?108:70}
function boundedColumnWidth(key,value){
 return Math.max(minColumnWidth(key),Math.min(1400,Math.round(value)));
}
function validColumns(value){
 const list=Array.isArray(value)?value:ASSET_DEFAULT_COLUMNS;
 return ['name',...new Set(list.filter(k=>typeof k==='string'&&Object.hasOwn(ASSET_DEFAULT_WIDTHS,k)&&!['name','actions'].includes(k))),'actions'];
}
function validWidths(value){
 const result={};
 if(value&&typeof value==='object')for(const key of Object.keys(ASSET_DEFAULT_WIDTHS)){
  if(Number.isFinite(value[key]))result[key]=boundedColumnWidth(key,value[key]);
 }
 return result;
}
function cleanFilters(value,defaults){
 const result={...defaults};
 for(const key of Object.keys(defaults))if(typeof defaults[key]==='string'&&typeof value?.[key]==='string')result[key]=value[key].slice(0,1000);
 return result;
}
// Keep page size, but treat page number as transient browsing state.
function inventoryFilterSnapshot(value){
 return {...cleanFilters(value,EMPTY_INV_FILTERS),page:1,
  size:[10,20,50,100].includes(value?.size)?value.size:10};
}
function restoreInventoryPreferences(v){
 Object.assign(invState,inventoryFilterSnapshot(inventoryViews[v]));
 if(!['inventory','manual'].includes(v)||!canView(v))return;
 if(v==='manual'){Object.assign(invState,{source:'',category:'',service:'',product:'',account:'',region:'',resource_type:'',status:''});return}
 const rows=invSubsets();
 const accounts=v==='inventory'?state.accounts.map(a=>a.name):rows.map(r=>r.account);
 if(invState.account&&!accounts.includes(invState.account))invState.account='';
 const scoped=accountScoped();
 if(invState.product&&!scoped.some(r=>productKey(r)===invState.product))Object.assign(invState,{product:'',region:'',resource_type:'',page:1});
 const selected=invState.product?scoped.filter(r=>productKey(r)===invState.product):scoped;
 for(const key of ['region','resource_type','service','category','status','source']){
  const values=key==='status'?Object.keys(v==='manual'?MANUAL_STATUS:(typeof INV_FILTER_STATUS==='undefined'?INV_STATUS:INV_FILTER_STATUS)):selected.map(r=>r[key]);
  if(invState[key]&&!(key==='source'&&invState[key]==='cloud')&&!values.includes(invState[key]))invState[key]='';
 }
}
function restoreUI(){
 const layout=readUI('layout'),route=normalizeRoute(readUI('route'));
 cols=validColumns(layout?.cols);columnWidths=validWidths(layout?.widths);
 columnDraft=null;columnResize=null;assetScrollLeft=0;
 view=route&&Object.hasOwn(viewNames,route.view)&&canView(route.view)?route.view:firstView();
 filters=canView('assets')?cleanFilters(route?.assetFilters,EMPTY_ASSET_FILTERS):{...EMPTY_ASSET_FILTERS};
 page=1;perPage=[8,15,25,50].includes(route?.assetSize)?route.assetSize:8;
 sortAsc=route?.sortAsc!==false;
 inventoryViews={};
 for(const v of ['inventory','manual'])if(canView(v)&&route?.inventoryViews?.[v])inventoryViews[v]=inventoryFilterSnapshot(route.inventoryViews[v]);
 restoreInventoryPreferences(view);
 settingsTab=isAdmin()&&route?.settingsTab==='sync'?'sync':'users';
 for(const key of ['account','region','project','status']){
  const allowed=key==='account'?state.accounts.map(a=>a.id):key==='status'?Object.keys(statusText):state.assets.map(a=>a[key]);
  if(filters[key]&&!allowed.includes(filters[key]))filters[key]='';
 }
}
function savePagePreference(){
 if(!currentUser)return;
 if(['inventory','manual'].includes(view)&&canView(view))inventoryViews[view]=inventoryFilterSnapshot(invState);
 const route={view,settingsTab,assetFilters:cleanFilters(filters,EMPTY_ASSET_FILTERS),assetPage:1,assetSize:perPage,sortAsc,inventoryViews:{...inventoryViews}};
 writeUI('route',route);
}
function saveColumnPreference(){writeUI('layout',{cols:[...cols],widths:{...columnWidths}})}
function effectiveColumnWidths(){
 const widths=Object.fromEntries(cols.map(key=>[key,columnWidths[key]??ASSET_DEFAULT_WIDTHS[key]]));
 // On a fresh layout fill available space; after manual resize retain precise pixel widths.
 const width=$('#table-wrap')?.clientWidth||0,total=Object.values(widths).reduce((a,b)=>a+b,0);
 if(!Object.keys(columnWidths).length&&width>total){
  const flexible=['name','os','services'].filter(key=>cols.includes(key));
  if(flexible.length){
   const extra=width-total;
   flexible.forEach((key,i)=>widths[key]=boundedColumnWidth(key,widths[key]+Math.floor(extra/flexible.length)+(i===0?extra%flexible.length:0)));
  }
 }
 return widths;
}
function columnTotal(widths){return cols.reduce((total,key)=>total+widths[key],0)}
function columnHandle(key,width){
 return '<span class="column-resize" role="separator" tabindex="0" aria-orientation="vertical" aria-label="'+esc(availableColumns[key])+'列宽，可拖动或使用左右方向键调整" aria-valuemin="'+minColumnWidth(key)+'" aria-valuemax="1400" aria-valuenow="'+width+'" data-resize-column="'+key+'" title="拖动调整列宽"></span>';
}
function rememberTableScroll(){
 const el=$('#table-wrap .table-scroll');if(el)assetScrollLeft=el.scrollLeft;
}
function columnSettingsBody(){
 const visible=columnDraft.cols;
 const moveButton=(key,direction,disabled)=>'<button class="btn column-move" type="button" data-action="column-move" data-key="'+key+'" data-direction="'+direction+'" aria-label="'+esc(availableColumns[key])+(direction<0?'上移':'下移')+'" title="'+(direction<0?'上移':'下移')+'" '+(disabled?'disabled':'')+'>'+(direction<0?'↑':'↓')+'</button>';
 const option=(key,shown,i)=>'<div class="column-option"><label><input type="checkbox" data-column-choice="'+key+'" '+(shown?'checked':'')+' '+(['name','actions'].includes(key)?'disabled':'')+'>'+esc(availableColumns[key])+'</label>'+(shown?'<div class="column-order-controls">'+(['name','actions'].includes(key)?'<span class="muted">固定</span>':moveButton(key,-1,i<=1)+moveButton(key,1,i>=visible.length-2))+'</div>':'')+'</div>';
 return '<div class="column-settings"><div class="section-heading">显示顺序</div><div class="column-options">'+visible.map((key,i)=>option(key,true,i)).join('')+'</div><div class="section-heading">可添加的字段</div><div class="column-options">'+(Object.keys(availableColumns).filter(key=>!visible.includes(key)).map(key=>option(key,false,-1)).join('')||'<p class="muted">全部字段已显示</p>')+'</div><p class="muted">取消勾选隐藏字段，使用 ↑ / ↓ 调整顺序。表头右边缘可拖动调整列宽。</p></div>';
}
function columnsPanel(){
 columnDraft={cols:[...cols],widths:{...columnWidths}};
 panel('列设置','自定义云服务器列表的字段、顺序和列宽。','<div id="column-settings-content">'+columnSettingsBody()+'</div>',btn('恢复默认','reset-columns')+btn('取消','close')+btn('应用','apply-columns',true));
}
function redrawSettings(focusKey,dir){
 const box=$('#column-settings-content');if(!box)return;
 box.innerHTML=columnSettingsBody();
 const selector=dir?('[data-action="column-move"][data-key="'+focusKey+'"][data-direction="'+dir+'"]'):('[data-column-choice="'+focusKey+'"]');
 const target=box.querySelector(selector);if(target&&!target.disabled)target.focus();else if(focusKey)box.querySelector('[data-column-choice="'+focusKey+'"]')?.focus();
}
function moveColumn(key,direction){
 if(!columnDraft||![-1,1].includes(direction))return;
 const next=columnDraft.cols,i=next.indexOf(key),to=i+direction;
 if(i<=0||i>=next.length-1||to<=0||to>=next.length-1)return;
 [next[i],next[to]]=[next[to],next[i]];redrawSettings(key,direction);
}
function toggleColumn(key,checked){
 if(!columnDraft||!Object.hasOwn(ASSET_DEFAULT_WIDTHS,key)||['name','actions'].includes(key))return;
 const next=columnDraft.cols;
 if(checked&&!next.includes(key))next.splice(next.length-1,0,key);
 else if(!checked&&next.includes(key))next.splice(next.indexOf(key),1);
 redrawSettings(key);
}
function resetColumns(){
 if(!columnDraft)return;
 columnDraft={cols:[...ASSET_DEFAULT_COLUMNS],widths:{}};redrawSettings('name');
}
function applyColumns(){
 if(!columnDraft)return;
 cols=validColumns(columnDraft.cols);columnWidths=validWidths(columnDraft.widths);columnDraft=null;
 saveColumnPreference();closePanel();tableRender();toast('列设置已应用');
}
function liveColumnWidths(table){
 return Object.fromEntries([...table.querySelectorAll('th[data-column]')].map(th=>[th.dataset.column,boundedColumnWidth(th.dataset.column,th.getBoundingClientRect().width)]));
}
function applyLiveWidths(table,widths){
 for(const key of cols){
  const col=table.querySelector('col[data-ecs-col="'+key+'"]');
  if(col)col.style.width=widths[key]+'px';
 }
 table.style.width=columnTotal(widths)+'px';
 for(const el of table.querySelectorAll('[data-resize-column]'))el.setAttribute('aria-valuenow',widths[el.dataset.resizeColumn]);
}
document.addEventListener('pointerdown',e=>{
 const handle=e.target.closest?.('[data-resize-column]');if(!handle||view!=='assets'||!canView('assets')||e.button!==0||columnResize)return;
 const key=handle.dataset.resizeColumn,table=handle.closest('table');
 if(!table||!cols.includes(key))return;
 e.preventDefault();
 const widths=liveColumnWidths(table);
 columnResize={pointer:e.pointerId,key,table,handle,widths,startX:e.clientX,startWidth:widths[key],changed:false};
 handle.setPointerCapture?.(e.pointerId);document.body.classList.add('resizing-columns');
});
document.addEventListener('pointermove',e=>{
 const resize=columnResize;if(!resize||resize.pointer!==e.pointerId)return;
 const next=boundedColumnWidth(resize.key,resize.startWidth+e.clientX-resize.startX);
 resize.widths[resize.key]=next;
 resize.changed=next!==resize.startWidth;
 applyLiveWidths(resize.table,resize.widths);
});
function finishColumnResize(e,commit){
 const resize=columnResize;if(!resize||resize.pointer!==e.pointerId)return;
 columnResize=null;document.body.classList.remove('resizing-columns');
 if(resize.handle.hasPointerCapture?.(e.pointerId))resize.handle.releasePointerCapture(e.pointerId);
 if(commit&&resize.changed){
  columnWidths={...columnWidths,...resize.widths};saveColumnPreference();
 }else tableRender();
}
document.addEventListener('pointerup',e=>finishColumnResize(e,true));
document.addEventListener('pointercancel',e=>finishColumnResize(e,false));
document.addEventListener('lostpointercapture',e=>finishColumnResize(e,false));
document.addEventListener('keydown',e=>{
 const handle=e.target.closest?.('[data-resize-column]');
 if(!handle||!['ArrowLeft','ArrowRight'].includes(e.key)||columnResize||view!=='assets'||!canView('assets'))return;
 e.preventDefault();
 const key=handle.dataset.resizeColumn,table=handle.closest('table'),widths=liveColumnWidths(table);
 widths[key]=boundedColumnWidth(key,widths[key]+(e.key==='ArrowLeft'?-12:12));
 columnWidths={...columnWidths,...widths};applyLiveWidths(table,widths);saveColumnPreference();
});
document.addEventListener('change',e=>{const key=e.target.dataset.columnChoice;if(key)toggleColumn(key,e.target.checked)});
