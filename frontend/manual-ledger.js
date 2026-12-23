'use strict';
// Worksheet-defined columns are indexed, not object keys: duplicate headers are safe.
function manualRows(){return allInv().filter(r=>r.source==='manual')}
function manualTables(){
 const rows=manualRows(),tables=(state.manual_tables||[]).map(t=>({...t,count:rows.filter(r=>r.manual_table_id===t.id).length}));
 const legacy=rows.filter(r=>!r.manual_table_id);
 if(legacy.length)tables.unshift({id:'legacy',name:'原有机房资产',count:legacy.length,headers:manualFields.filter(k=>legacy.some(r=>r[k]!==undefined&&r[k]!==null&&r[k]!=='')).map(k=>invLabel[k]),fields:manualFields.filter(k=>legacy.some(r=>r[k]!==undefined&&r[k]!==null&&r[k]!==''))});
 return tables;
}
function activeManualTable(){
 const tables=manualTables(),t=tables.find(t=>t.id===invState.manualTable)||tables[0];
 invState.manualTable=t?.id||'';
 return t;
}
function manualCellValues(t,r){return t.id==='legacy'?t.fields.map(k=>k==='category'?CATS[r[k]]||r[k]:k==='status'?INV_STATUS[r[k]]||r[k]:r[k]):r.manual_values||[]}
function manualTableRows(t){
 if(!t)return [];
 const q=invState.query.trim().toLowerCase();
 return manualRows().filter(r=>(r.manual_table_id||'legacy')===t.id&&(!q||manualCellValues(t,r).map(v=>String(v??'')).join(' ').toLowerCase().includes(q))).sort((a,b)=>t.id==='legacy'?String(a.name).localeCompare(String(b.name),'zh-CN'):(a.manual_order||0)-(b.manual_order||0));
}
function renderManualLedger(){
 const table=activeManualTable(),tables=manualTables();
 const actions=btn('导入 Excel','manual-excel',!table,'↑')+(table?btn('导出资产','manual-sheet-export'):'')+btn('新增资产',!table||table.id==='legacy'?'manual-add':'manual-row-add',!!table,'+');
 return heading('机房资产','管理由 Excel 导入或手工登记的资产。',actions)+
 '<div class="notice">机房资产独立保存，云端同步不会覆盖或删除这些记录。</div>'+
 '<section class="card"><div class="card-head"><h2>'+esc(table?.name||'机房资产清单')+'</h2></div>'+
 (tables.length?'<div class="category-nav product-category-nav" aria-label="资产工作表">'+tables.map(t=>'<button class="category-tab '+(t.id===table.id?'selected':'')+'" data-action="manual-sheet" data-table="'+esc(t.id)+'" aria-pressed="'+(t.id===table.id)+'">'+esc(t.name)+' <b>'+t.count+'</b></button>').join('')+'</div><div class="filters inv-filter"><label class="search"><span>⌕</span><input type="search" id="inv-search" aria-label="搜索资产" placeholder="搜索当前工作表的任意字段..." value="'+esc(invState.query)+'"></label>'+btn('重置','manual-sheet-reset')+'</div>':'')+
 '<div id="inv-table"></div></section>';
}
function renderManualLedgerTable(){
 const root=$('#inv-table');if(!root)return;
 const t=activeManualTable();
 if(!t){root.innerHTML='<div class="empty manual-sheet-empty">暂无机房资产。导入 Excel 后，将按工作表和表头显示。</div>';savePagePreference();return}
 const rows=manualTableRows(t),pages=Math.max(1,Math.ceil(rows.length/invState.size));
 invState.page=Math.min(Math.max(1,invState.page),pages);const start=(invState.page-1)*invState.size;
 const headers=t.headers.concat('操作');
 const data=rows.slice(start,start+invState.size).map(r=>{
  const values=manualCellValues(t,r),action=t.id==='legacy'?'inv-':'manual-row-';
  return '<tr>'+t.headers.map((h,i)=>'<td><span class="manual-cell" title="'+esc(values[i]??'')+'">'+fmt(values[i])+'</span></td>').join('')+
  '<td><div class="table-actions"><button class="btn text" data-action="'+action+'detail" data-key="'+esc(r.key)+'">详情</button><button class="btn text" data-action="'+action+'edit" data-key="'+esc(r.key)+'">编辑</button></div></td></tr>';
 }).join('');
 let buttons='';for(let p=1;p<=pages;p++){if(p===1||p===pages||Math.abs(p-invState.page)<=1)buttons+='<button class="page-btn '+(p===invState.page?'current':'')+'" data-action="inv-page" data-page="'+p+'">'+p+'</button>';else if(p===2||p===pages-1)buttons+='<span>…</span>'}
 root.innerHTML='<div class="filter-meta"><span>共 <b>'+rows.length+'</b> 条资产</span><span>'+(!t.fields?'Excel 表头 · '+t.headers.length+' 列':'原有资产')+'</span></div><div class="table-scroll"><table class="inventory-table manual-sheet-table"><thead><tr>'+headers.map(h=>'<th title="'+esc(h)+'">'+esc(h)+'</th>').join('')+'</tr></thead><tbody>'+(data||'<tr><td class="empty" colspan="'+headers.length+'">暂无符合条件的资产。</td></tr>')+'</tbody></table></div>'+
 '<div class="footer"><span>显示 '+(rows.length?start+1:0)+'–'+Math.min(rows.length,start+invState.size)+' 条，共 '+rows.length+' 条</span><div class="pager"><select class="field" id="inv-page-size" aria-label="每页资产条数">'+[10,20,50,100].map(n=>'<option '+(n===invState.size?'selected':'')+'>'+n+'</option>').join('')+'</select><span>条 / 页</span><button class="page-btn" data-action="inv-page" data-page="'+(invState.page-1)+'" '+(invState.page===1?'disabled':'')+'>‹</button>'+buttons+'<button class="page-btn" data-action="inv-page" data-page="'+(invState.page+1)+'" '+(invState.page===pages?'disabled':'')+'>›</button></div></div>';
 applyPermissions(root);savePagePreference();
}
function manualExcelPanel(){
 if(!SERVER){toast('Excel 导入仅在自托管版启用');return}
 panel('导入机房资产','无需下载固定模板。每张可见工作表生成一个独立资产清单。',
 '<form class="form" id="manual-excel-form"><label>Excel 文件（.xlsx）<input type="file" name="file" accept=".xlsx" required></label><label>表头所在行<input name="header_row" type="number" min="0" max="100" value="0" required><small>0 自动使用首个非空行；如第一行是总标题，可指定实际表头行号。</small></label><div class="notice">相同工作表名称和表头追加新记录，再次导入时跳过已存在的相同行（按出现次数）；不同表头创建新清单。不会覆盖已有资产。最大 5 MiB。</div></form>',
 btn('取消','close')+'<button class="btn primary" type="submit" form="manual-excel-form">导入</button>');
}
function manualRowPanel(t,r,isEdit){
 if(!t||t.id==='legacy')return;
 const values=r?.manual_values||[];
 if(!isEdit){panel(r.name||'资产详情',t.name,'<div class="detail-grid manual-sheet-details">'+t.headers.map((h,i)=>'<div><span>'+esc(h)+'</span><b>'+fmt(values[i])+'</b></div>').join('')+'</div>',btn('关闭','close')+'<button class="btn primary" data-action="manual-row-edit" data-key="'+esc(r.key)+'">编辑</button>');return}
 if(!canWrite('manual'))return;
 panel(r?'编辑资产':'新增资产',t.name,
 '<form class="form" id="manual-row-form" data-table="'+esc(t.id)+'" data-key="'+esc(r?.key||'')+'">'+t.headers.map((h,i)=>'<label>'+esc(h)+'<textarea name="v'+i+'" rows="2" maxlength="32767">'+esc(values[i]??'')+'</textarea></label>').join('')+'</form>',
 btn('取消','close')+'<button class="btn primary" type="submit" form="manual-row-form">保存资产</button>');
}
document.addEventListener('click',e=>{
 const b=e.target.closest('button');if(!b||view!=='manual')return;
 switch(b.dataset.action){
 case'manual-sheet':invState.manualTable=b.dataset.table;invState.query='';invState.page=1;render();break;
 case'manual-sheet-reset':invState.query='';invState.page=1;render();break;
 case'manual-excel':if(canWrite('manual'))manualExcelPanel();break;
 case'manual-sheet-export':{
  const t=activeManualTable();if(!t)return;
  if(SERVER)location.href='/api/inventory/export?'+new URLSearchParams({source:'manual',table_id:t.id,query:invState.query});
  else if(t.id==='legacy')csvInventory(manualTableRows(t),t.fields.map(k=>[invLabel[k],k]),'机房资产_演示.csv');
  break;}
 case'manual-row-add':if(canWrite('manual'))manualRowPanel(activeManualTable(),null,true);break;
 case'manual-row-detail':case'manual-row-edit':{
  const r=manualRows().find(r=>r.key===b.dataset.key),t=activeManualTable();
  if(r&&t?.id===r.manual_table_id)manualRowPanel(t,r,b.dataset.action==='manual-row-edit');break;}
 }
});
document.addEventListener('submit',async e=>{
 const f=e.target;if(!['manual-excel-form','manual-row-form'].includes(f.id))return;
 e.preventDefault();if(!canWrite('manual')||!SERVER)return;
 const submit=document.querySelector('button[form="'+f.id+'"]');if(submit)submit.disabled=true;
 try{
  const d=new FormData(f);
  if(f.id==='manual-excel-form'){
   const file=d.get('file');if(!file?.size)throw Error('请选择 Excel 文件');
   if(file.size>5*1024*1024)throw Error('文件过大（上限 5 MiB）');
   const result=await api('/manual/tables/import?header_row='+encodeURIComponent(d.get('header_row')),{method:'POST',body:file});
   invState.manualTable=result.tables[0]?.id||'';invState.query='';invState.page=1;
   closePanel();await refresh();toast('导入完成：新增 '+result.added+' 条，重复跳过 '+result.skipped+' 条');
  }else{
   const t=manualTables().find(t=>t.id===f.dataset.table);if(!t)throw Error('资产表不存在');
   const values=t.headers.map((h,i)=>String(d.get('v'+i)??''));
   const key=f.dataset.key;
   await api('/manual/tables/'+encodeURIComponent(t.id)+'/rows'+(key?'/'+encodeURIComponent(key):''),{method:key?'PUT':'POST',body:JSON.stringify({values})});
   closePanel();await refresh();toast('资产已保存');
  }
 }catch(err){toast(err.message)}finally{if(submit)submit.disabled=false}
});
