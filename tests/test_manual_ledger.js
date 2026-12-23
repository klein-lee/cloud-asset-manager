const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const root={innerHTML:''};const document={querySelector:()=>root,addEventListener:()=>{}};
const ctx=vm.createContext({document});
const run=s=>vm.runInContext(s,ctx);
run(`
 const $=()=>root,esc=v=>String(v??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])),fmt=v=>v==null||v===''?'—':esc(v);
 const state={manual_tables:[]},manualFields=['name','asset_tag'],invLabel={name:'名称',asset_tag:'资产编号'},INV_STATUS={},CATS={};
 let data=[],view='manual',invState={manualTable:'',query:'',size:10,page:1};
 const allInv=()=>data,btn=(label)=>label,heading=(t,d,a)=>t+d+a,savePagePreference=()=>{},applyPermissions=()=>{};
`.replace('const $=()=>root','const $=()=>document.querySelector()'));
run(fs.readFileSync('frontend/manual-ledger.js','utf8'));
run('renderManualLedgerTable()');assert.ok(root.innerHTML.includes('暂无机房资产'));assert.ok(!root.innerHTML.includes('资产编号'));
run(`
 state.manual_tables=[{id:'net',name:'交换机',headers:['设备','端口','<备注>']},{id:'server',name:'服务器',headers:['主机名','系统盘']}];
 data=Array.from({length:23},(_,i)=>({source:'manual',key:'k'+i,manual_table_id:'net',manual_order:i+1,manual_values:['设备'+i,'48','<img>']}));
 data.push({source:'manual',key:'c',manual_table_id:'server',manual_order:1,manual_values:['服务器','200']});
 invState.manualTable='net';invState.page=3;renderManualLedgerTable();
`);
assert.ok(root.innerHTML.includes('显示 21–23 条'));
assert.ok(root.innerHTML.includes('&lt;备注&gt;'));assert.ok(!root.innerHTML.includes('<img>'));assert.ok(!root.innerHTML.includes('系统盘'));
run("invState.query='设备1';invState.page=1;renderManualLedgerTable()");
assert.ok(root.innerHTML.includes('共 11 条'));
run("invState.manualTable='server';invState.query='';invState.page=1;renderManualLedgerTable()");
assert.ok(root.innerHTML.includes('系统盘'));assert.ok(!root.innerHTML.includes('端口'));
assert.ok(!fs.readFileSync('frontend/inventory.js','utf8').includes('API 模拟调试'));
assert.ok(!fs.readFileSync('frontend/index.html','utf8').includes('mock.js'));
console.log('Excel worksheet columns, escaping, empty state, search, pagination, switch and removal of debug UI passed');
