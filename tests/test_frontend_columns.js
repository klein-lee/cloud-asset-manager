const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const nodes={};
const document={querySelector:s=>nodes[s]??(nodes[s]={innerHTML:'',textContent:'',value:'',classList:{add(){},toggle(){}}}),getElementById:s=>({addEventListener(){}}),addEventListener(){}};
const ctx=vm.createContext({document,console,URL,URLSearchParams,setTimeout});
vm.runInContext(`
 let view='inventory',SERVER=true,state={assets:[],resources:[],accounts:[],last_sync:''};
 const $=s=>document.querySelector(s), esc=v=>String(v??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'})[c]),fmt=v=>v==null||v===''?'—':esc(v);
 const canView=()=>true,regionLabel=v=>v,applyPermissions=()=>{},dt=v=>v,now=()=>new Date().toISOString(),btn=()=>'',stat=()=>'',heading=()=>'',panel=(a,b,c,d)=>{document.querySelector('#panel').innerHTML=c},field=()=>'',assetPanel=()=>{};
`,ctx);
for(const f of ['resource-schema.js','inventory.js'])vm.runInContext(fs.readFileSync('frontend/'+f,'utf8'),ctx,{filename:f});
vm.runInContext(`
 state.resources=[
  {key:'r1',id:'r1',name:'mysql',service:'RDS',resource_type:'instances',source:'rms',region:'cn-east-3',account:'test',category:'database',status:'NORMAL',properties:{engine:'MySQL',engine_version:'8.0',storage_size:'100',private_ip:'10.0.0.1',port:'3306'},detail_source:'RDS API',detail_state:'available'},
  {key:'vpc1',id:'vpc1',name:'test-vpc',service:'VPC',resource_type:'vpcs',source:'rms',region:'cn-east-3',account:'test',category:'network',status:'NORMAL',properties:{cidr:'10.0.0.0/16',network_status:'ACTIVE'}},
  {key:'vpc2',id:'vpc2',name:'prod-vpc',service:'VPC',resource_type:'vpc',source:'rms',region:'cn-east-3',account:'test',category:'network',status:'NORMAL'},
  {key:'eip1',id:'eip1',name:'publicip',service:'VPC',resource_type:'publicips',source:'rms',region:'cn-east-3',account:'test',category:'network',status:'NORMAL'},
  {key:'sg1',id:'sg1',name:'default-sg',service:'VPC',resource_type:'securityGroups',source:'rms',region:'cn-north-1',account:'test',category:'network',status:'NORMAL'},
  {key:'v1',id:'v1',name:'subnet1',service:'VPC',resource_type:'subnets',source:'rms',region:'cn-east-3',account:'test',category:'network',status:'NORMAL',properties:{cidr:'10.0.0.0/24',gateway_ip:'10.0.0.1'}},
  {key:'e1',id:'e1',name:'disk1',service:'EVS',resource_type:'volumes',source:'rms',region:'cn-east-3',account:'test',category:'storage',status:'NORMAL',properties:{size:'50',volume_type:'SSD'}}
 ];
 state.assets=[{key:'s1',id:'s1',name:'ecs1',account:'test',region:'cn-east-3',cpu:4,ram:8,system_disk:40,data_disk:0,status:'ACTIVE'}];
 invState.product='RDS';renderInvTable()
`,ctx);
const html=()=>nodes['#inv-table'].innerHTML;
assert.match(html(),/<th>数据库引擎<\/th>/);
assert.match(html(),/<th>存储容量 \(GiB\)<\/th>/);
assert.match(html(),/>MySQL</);
assert.doesNotMatch(html(),/<th>清单状态<\/th>|<th>运行状态<\/th>/);
assert.doesNotMatch(html(),/系统盘|数据盘|<th>CPU/);
vm.runInContext("genericPanel(state.resources[0],false)",ctx);
assert.match(nodes['#panel'].innerHTML,/数据库引擎/);
assert.match(nodes['#panel'].innerHTML,/RDS API/);
vm.runInContext("invState.product='VPC';invState.resource_type='';renderInvTable()",ctx);
assert.match(html(),/<th>网段 CIDR<\/th>/);
assert.match(html(),/test-vpc/);
assert.match(html(),/prod-vpc/);
assert.doesNotMatch(html(),/subnet1|default-sg|所属 VPC|网关地址/);
assert.equal(vm.runInContext("allInv().filter(r=>productKey(r)==='VPC').length",ctx),2);
assert.equal(vm.runInContext("allInv().filter(r=>productKey(r)==='EIP').length",ctx),1);
vm.runInContext("invState.resource_type='subnets';renderInventory()",ctx);
assert.equal(vm.runInContext("invState.resource_type",ctx),'');
assert.doesNotMatch(html(),/数据库引擎/);
vm.runInContext("invState.product='EVS';invState.resource_type='';renderInvTable()",ctx);
assert.match(html(),/<th>容量 \(GiB\)<\/th>/);
assert.match(html(),/>SSD</);
vm.runInContext("invState.product='ECS';renderInvTable()",ctx);
assert.match(html(),/<th>运行状态<\/th>/);
assert.match(html(),/运行中/);
assert.match(html(),/<th>系统盘 \(GiB\)<\/th>/);
assert.match(html(),/title="0">0</);
vm.runInContext("invState.product='OBS';renderInvTable()",ctx);
assert.match(html(),/colspan="\d+" class="empty"/);
assert.doesNotMatch(fs.readFileSync('frontend/index.html','utf8'),/sidebar-bottom|V0\.4\.2|mode-label|mode-desc/);
assert.doesNotMatch(fs.readFileSync('frontend/app.js','utf8'),/真实 API 模式|后端采集服务/);
// Navigation reflects actual products of the current account, not every supported service.
let nav=vm.runInContext("renderProductNav(allInv().filter(r=>r.source!=='ecs'))",ctx);
assert.match(nav,/data-product="RDS"/);
assert.match(nav,/data-product="VPC"[^>]*>虚拟私有云 VPC <b>2<\/b>/);
assert.match(nav,/data-product="EIP"[^>]*>弹性公网 IP EIP <b>1<\/b>/);
assert.doesNotMatch(nav,/data-product="CCE"|data-product="OBS"|data-product="ECS"/);
nav=vm.runInContext("renderProductNav([{service:'DOMAINS',resource_type:'domains'}])",ctx);
assert.match(nav,/data-product="DOMAINS"/);
assert.doesNotMatch(nav,/data-product="RDS"/);
nav=vm.runInContext("renderProductNav([])",ctx);
assert.equal((nav.match(/data-product=/g)||[]).length,1);
assert.match(nav,/全部资源 <b>0<\/b>/);
// Account switch/refresh with a stale selected product returns to all resources.
vm.runInContext("invState.product='OBS';invState.resource_type='buckets';invState.region='cn-east-3';renderInventory()",ctx);
assert.equal(vm.runInContext("invState.product",ctx),'');
assert.equal(vm.runInContext("invState.resource_type",ctx),'');
assert.equal(vm.runInContext("invState.region",ctx),'');
// Explicit bytes use the console's binary unit convention, without altering raw data.
const capacityCases=[
 ['21,578,743,168 B','20.10 GB'],['183,975,145 B','175.45 MB'],
 ['20,592,640,131 B','19.18 GB'],['1,735,859,883 B','1.62 GB'],
 ['3,225,497,334,509 B','2.93 TB'],['94,375,958,678 B','87.89 GB'],
 ['0 B','0 B'],['1023 B','1023 B'],['1024 B','1.00 KB'],['1,048,576 B','1.00 MB'],
 ['1.62 GB','1.62 GB'],['',''],['100','100'],['1,2 B','1,2 B'],['1152921504606846976 B','1.00 EB']
];
for(const [raw,expected] of capacityCases){
 assert.equal(vm.runInContext('formatObsCapacity('+JSON.stringify(raw)+')',ctx),expected);
}
vm.runInContext(`
 state.resources.push({key:'obs1',name:'bucket1',id:'obs1',service:'OBS',source:'rms',resource_type:'buckets',account:'test',region:'cn-east-3',category:'storage',status:'UNKNOWN',properties:{used_capacity:'21,578,743,168 B'}});
 state.resources.push({key:'obs2',name:'bucket2',id:'obs2',service:'OBS',source:'rms',resource_type:'buckets',account:'test',region:'cn-east-3',category:'storage',status:'MISSING',properties:{used_capacity:'0 B'}});
 invState.product='OBS';renderInvTable()
`,ctx);
assert.match(html(),/<th>已用容量<\/th>/);
assert.match(html(),/title="21,578,743,168 B">20.10 GB</);
assert.match(html(),/title="0 B">0 B</);
assert.match(html(),/未发现/);
assert.doesNotMatch(html(),/<th>清单状态<\/th>|>未知<|已用容量（接口原值）/);
vm.runInContext("genericPanel(state.resources.find(r=>r.key==='obs1'),false)",ctx);
assert.match(nodes['#panel'].innerHTML,/20.10 GB/);
assert.equal(vm.runInContext("state.resources.find(r=>r.key==='obs1').properties.used_capacity",ctx),'21,578,743,168 B');
vm.runInContext("invState.product='';renderInvTable()",ctx);
assert.doesNotMatch(html(),/>未知</);
assert.match(html(),/未发现/);
assert.match(html(),/运行中/);
vm.runInContext("state.resources=state.resources.filter(r=>r.service!=='OBS')",ctx);
console.log('Product-specific RDS/VPC/EVS/ECS rendering, details, empty states, and sidebar checks passed');

// Overview charts omit zero-category and zero-source rows, while retaining summary cards.
let overview=vm.runInContext("renderUnifiedOverview()",ctx);
assert.match(overview,/data-cat="database"/);
assert.match(overview,/data-cat="network"/);
assert.doesNotMatch(overview,/data-cat="container"|data-cat="middleware"|data-cat="physical"|手工录入 <b>0/);
overview=vm.runInContext("state.assets=[];state.resources=[];renderUnifiedOverview()",ctx);
assert.match(overview,/暂无资产/);
assert.doesNotMatch(overview,/data-cat=/);
// Settings rendering supports legacy interval mode, fixed time and disabled mode.
const ctxSettings=vm.createContext({document,console,SERVER:true,state:{settings:{interval:24}},esc:String});
vm.runInContext(fs.readFileSync('frontend/auth.js','utf8'),ctxSettings);
let settings=vm.runInContext("renderSyncSettings()",ctxSettings);
assert.match(settings,/value="interval" selected/);
assert.match(settings,/id="daily-time-field" hidden/);
settings=vm.runInContext("state.settings={schedule_mode:'daily',daily_time:'09:00',interval:24};renderSyncSettings()",ctxSettings);
assert.match(settings,/value="daily" selected/);
assert.match(settings,/name="daily_time" value="09:00"  required/);
assert.match(settings,/id="interval-field" hidden/);
settings=vm.runInContext("state.settings.schedule_mode='off';renderSyncSettings()",ctxSettings);
assert.match(settings,/value="off" selected/);
assert.match(settings,/id="daily-time-field" hidden/);
assert.match(settings,/id="interval-field" hidden/);
console.log('Overview and daily schedule settings checks passed');

// Retirement is available only for missing/deleted cloud records and admins.
let adminMode=true; ctx.isAdmin=()=>adminMode;
vm.runInContext("state.assets=[{key:'old',id:'old',name:'same-name',account:'test',region:'cn-east-3',status:'MISSING'},{key:'new',id:'new',name:'same-name',account:'test',region:'cn-east-3',status:'ACTIVE'}]; invState.product='ECS';invState.resource_type='';renderInvTable()",ctx);
assert.match(html(),/data-action="retire-cloud" data-source="ecs" data-key="old"/);
assert.doesNotMatch(html(),/data-action="retire-cloud" data-source="ecs" data-key="new"/);
assert.equal(vm.runInContext("retireButton({source:'manual',status:'MISSING',key:'manual'})",ctx),'');
assert.match(vm.runInContext("retireButton({source:'rms',status:'DELETED',key:'rms'})",ctx),/data-source="rms" data-key="rms"/);
adminMode=false; vm.runInContext("renderInvTable()",ctx);
assert.doesNotMatch(html(),/data-action="retire-cloud"/);
console.log('Retirement action checks passed');

// Clicking the anomaly card preserves account context, clears other filters,
// goes to page 1, and lists exactly the same predicate used by the counter.
ctx.render=()=>vm.runInContext('renderInvTable()',ctx);
vm.runInContext(`
 state.assets=[{key:'old',id:'old',name:'legacy',account:'test',region:'cn-east-3',status:'MISSING'},{key:'new',id:'new',name:'running',account:'test',region:'cn-east-3',status:'ACTIVE'}];
 state.resources=[
 {key:'db-error',id:'db-error',name:'db-error',account:'test',region:'cn-east-3',service:'RDS',resource_type:'instances',source:'rms',category:'database',status:'ERROR'},
 {key:'obs-error',id:'obs-error',name:'obs-error',account:'test',region:'cn-east-3',service:'OBS',resource_type:'buckets',source:'rms',category:'storage',status:'UNKNOWN',detail_state:'partial'},
 {key:'obs-limited',id:'obs-limited',name:'obs-limited',account:'test',region:'cn-east-3',service:'OBS',resource_type:'buckets',source:'rms',category:'storage',status:'UNKNOWN',detail_state:'limited'},
 {key:'other-error',id:'other-error',name:'other-error',account:'other',region:'cn-east-3',service:'OBS',resource_type:'buckets',source:'rms',category:'storage',status:'ERROR'}];
 Object.assign(invState,{account:'test',query:'nothing',product:'OBS',region:'wrong',resource_type:'buckets',page:4,status:'ACTIVE'});
`,ctx);
assert.match(vm.runInContext("cloudStats(accountScoped())",ctx),/data-action="inv-anomaly" aria-label="查看 3 项/);
vm.runInContext("showAnomalies()",ctx);
assert.equal(vm.runInContext("invState.page",ctx),1);
assert.equal(vm.runInContext("invState.account",ctx),'test');
assert.equal(vm.runInContext("invState.status",ctx),'ANOMALY');
assert.equal(vm.runInContext("invState.query",ctx),'');
assert.equal(vm.runInContext("invState.product",ctx),'');
for(const key of ['old','db-error','obs-error'])assert.match(html(),new RegExp('data-key="'+key+'"'));
for(const key of ['new','obs-limited','other-error'])assert.doesNotMatch(html(),new RegExp('data-key="'+key+'"'));
console.log('Anomaly count and click-through filter checks passed');
