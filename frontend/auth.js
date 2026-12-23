'use strict';
// Static hosted preview: synthetic users only. Real service authenticates and authorizes every protected API.
const MENU_PERMS={overview:'资产总览',inventory:'全部云资源',assets:'云服务器',manual:'机房资产',accounts:'云账号管理',jobs:'同步记录',changes:'资产变更'};
const WRITABLE=['inventory','assets','manual'];
let currentUser=null,settingsTab='users',userRows=[],demoUsers=[],loginBusy=false;
const isAdmin=()=>currentUser?.role==='admin';
const canView=v=>!!currentUser&&v!=='mock'&&(isAdmin()||(v!=='settings'&&!!currentUser.permissions[v]));
const canWrite=v=>!!currentUser&&(isAdmin()||currentUser.permissions[v]==='write');
const firstView=()=>['inventory','assets','manual','overview','accounts','jobs','changes','settings'].find(canView)||'denied';
function actionAllowed(action,button){
 if(!currentUser)return false;
 if(isAdmin())return true;
 if(['retire-cloud','sync','sync-selected-account','sync-account','add-account','edit-account','test-account','reset-demo','user-add','user-edit','settings-tab'].includes(action))return false;
 if(['manual-add','manual-template','manual-import','manual-excel','manual-row-add','manual-row-edit'].includes(action))return canWrite('manual');
 if(['edit','import'].includes(action))return canWrite(view==='inventory'?'inventory':'assets');
 if(action==='inv-edit')return canWrite(view==='manual'?'manual':'inventory');
 if(action==='go-accounts')return canView('accounts');
 if(action==='inv-anomaly'||action==='account-assets'||action==='go-inventory')return canView('inventory');
 if(action==='overview-cat')return canView(button?.dataset.cat==='physical'?'manual':'inventory');
 if(action==='assets')return canView('assets');
 return true;
}
function applyPermissions(root=document){
 root.querySelectorAll('[data-view]').forEach(b=>b.hidden=!canView(b.dataset.view));
 root.querySelectorAll('button[data-action]').forEach(b=>{if(!actionAllowed(b.dataset.action,b))b.hidden=true});
 if(root===document){$('#system-group').hidden=!canView('settings');$('#system-nav').hidden=!canView('settings')}
}
function setUser(user){
 currentUser=user;
 $('#user-name').textContent=user.display_name;
 $('#user-role').textContent=(user.role==='admin'?'管理员':'普通用户')+' · '+user.username;
 $('#user-avatar').textContent=(user.display_name||user.username).slice(0,2).toUpperCase();
 $('#login-screen').hidden=true;$('#app').hidden=false;
 initializePreferences(state.ui_preferences);restoreUI();render();void flushPreferences();
}
function showLogin(message=''){
 stopPreferenceSession();currentUser=null;userRows=[];columnResize=null;columnDraft=null;document.body.classList.remove('resizing-columns');$('#app').hidden=true;$('#overlay').hidden=true;$('#main').innerHTML='';
 $('#login-screen').hidden=false;$('#login-error').textContent=message;$('#login-error').hidden=!message;$('#login-form').reset();
 if(SERVER)state={assets:[],resources:[],accounts:[],jobs:[],changes:[],settings:{}};
}
function updateUser(user){currentUser=user;$('#user-name').textContent=user.display_name;$('#user-role').textContent=(isAdmin()?'管理员':'普通用户')+' · '+user.username;if(!canView(view))view=firstView();}
async function demoHash(password,salt){
 const key=await crypto.subtle.importKey('raw',new TextEncoder().encode(password),'PBKDF2',false,['deriveBits']);
 const bytes=await crypto.subtle.deriveBits({name:'PBKDF2',salt:new TextEncoder().encode(salt),iterations:600000,hash:'SHA-256'},key,256);
 return Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,'0')).join('');
}
function randomHex(){return Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('')}
function publicDemo(u){const {salt,hash,...pub}=u;return pub}
function storeDemoUsers(){localStorage.setItem('asset-demo-users-v4',JSON.stringify(demoUsers))}
async function initDemoUsers(){
 try{demoUsers=JSON.parse(localStorage.getItem('asset-demo-users-v4')||'[]')}catch{demoUsers=[]}
 if(!demoUsers.length){const salt=randomHex();demoUsers=[{id:'demo-admin',username:'admin',display_name:'运维管理员',role:'admin',enabled:true,protected:true,permissions:{},created_at:new Date().toISOString(),salt,hash:await demoHash('DemoAdmin123!',salt)}];storeDemoUsers()}
}
async function startAuth(){
 $('#demo-login-note').hidden=SERVER;
 if(!SERVER){await initDemoUsers();const id=sessionStorage.getItem('asset-demo-session');const u=demoUsers.find(x=>x.id===id&&x.enabled);if(u){setUser(publicDemo(u));if(isAdmin())await loadUsers();return}showLogin();return}
 try{const r=await api('/auth/me');state=await api('/state');setUser(state.user);if(isAdmin())await loadUsers()}catch{showLogin()}
}
async function login(username,password){
 if(loginBusy)return;loginBusy=true;$('#login-submit').disabled=true;$('#login-error').hidden=true;
 try{
  if(SERVER){const r=await api('/auth/login',{method:'POST',body:JSON.stringify({username,password})});state=await api('/state');setUser(state.user)}
  else{const u=demoUsers.find(x=>x.username===username.trim().toLowerCase());if(!u||!u.enabled||await demoHash(password,u.salt)!==u.hash)throw Error('用户名或密码错误，或账号已停用');sessionStorage.setItem('asset-demo-session',u.id);setUser(publicDemo(u))}
  if(isAdmin())await loadUsers();
 }catch(e){$('#login-error').textContent=e.message;$('#login-error').hidden=false}finally{loginBusy=false;$('#login-submit').disabled=false}
}
async function logout(message=''){
 if(SERVER){try{await flushPreferences();await api('/auth/logout',{method:'POST',body:'{}'})}catch(e){if(currentUser){toast('退出失败，请重试');return}}}else sessionStorage.removeItem('asset-demo-session');
 showLogin(message);
}
async function loadUsers(){
 if(!isAdmin())return;
 userRows=SERVER?(await api('/users')).users:demoUsers.map(publicDemo);
 if(view==='settings')render();
}
function renderSyncSettings(){
 const st=state.settings||{},mode=st.schedule_mode||(Number(st.interval??6)>0?'interval':'off');
 return '<section class="card"><div class="card-head"><h2>自动同步</h2></div><form id="settings-form" class="settings">'+
 '<label>同步方式<select name="schedule_mode" id="sync-mode">'+[['daily','每日固定时间'],['interval','按小时周期'],['off','关闭自动同步']].map(([v,l])=>'<option value="'+v+'" '+(mode===v?'selected':'')+'>'+l+'</option>').join('')+'</select></label>'+
 '<label id="daily-time-field" '+(mode!=='daily'?'hidden':'')+'>每日同步时间<input type="time" name="daily_time" value="'+esc(st.daily_time||'09:00')+'" '+(mode!=='daily'?'disabled':'')+' required><small>北京时间（UTC+8）。每天自动执行一次；修改时间后从下一个有效时刻执行。</small></label>'+
 '<label id="interval-field" '+(mode!=='interval'?'hidden':'')+'>同步周期（小时）<input type="number" name="interval" min="1" max="168" required step="1" value="'+esc(Math.max(1,Number(st.interval||6)))+'" '+(mode!=='interval'?'disabled':'')+'><small>从最近一次同步任务开始时间计算。</small></label>'+
 '<p class="muted">'+(SERVER?'后台服务常驻时自动运行；手动同步不影响每日固定时间。':'在线演示仅保存设置，不执行后台定时任务。')+'</p><button class="btn primary" type="submit">保存设置</button></form></section>';
}
function toggleSyncFields(mode){
 for(const [id,active] of [['daily-time-field',mode==='daily'],['interval-field',mode==='interval']]){
  const label=$('#'+id);label.hidden=!active;label.querySelector('input').disabled=!active;
 }
}
function renderUserSettings(){
 const admin=isAdmin();if(!admin)return heading('无权访问','请联系管理员。');
 return heading('系统设置','管理平台用户、菜单权限与自动同步。',settingsTab==='users'?btn('新增用户','user-add',true,'+'): '')+
 '<div class="settings-tabs"><button class="category-tab '+(settingsTab==='users'?'selected':'')+'" data-action="settings-tab" data-tab="users">用户与权限</button><button class="category-tab '+(settingsTab==='sync'?'selected':'')+'" data-action="settings-tab" data-tab="sync">同步设置</button></div>'+
 (settingsTab==='sync'?renderSyncSettings():
 (!SERVER?'<div class="notice">演示模式：用户及权限仅保存在此浏览器，供体验使用。不要填写真实账号或密码；正式版由后端执行权限校验。</div>':'')+
 '<section class="card"><div class="card-head"><h2>平台用户 <small>'+userRows.length+' 位</small></h2></div><div class="table-scroll"><table class="users-table"><thead><tr><th>用户 / 登录账号</th><th>角色</th><th>可见菜单及权限</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead><tbody>'+
 (userRows.map(u=>'<tr><td><b>'+esc(u.display_name)+'</b><span class="subcell">'+esc(u.username)+(u.protected?' · 初始管理员':'')+'</span></td><td><span class="role-pill '+(u.role==='admin'?'role-admin':'')+'">'+(u.role==='admin'?'管理员':'普通用户')+'</span></td><td><div class="perm-chips">'+(u.role==='admin'?'<span class="permission-chip">全部菜单 · 管理</span>':Object.entries(u.permissions).map(([v,p])=>'<span class="permission-chip">'+esc(MENU_PERMS[v])+' · '+(p==='write'?'维护':'查看')+'</span>').join('')||'<span class="subcell">未分配菜单</span>')+'</div></td><td>'+statusBadge(u.enabled?'ACTIVE':'SHUTOFF').replace(u.enabled?'运行中':'已停止',u.enabled?'已启用':'已停用')+'</td><td>'+esc(dt(u.created_at))+'</td><td><button class="btn text" data-action="user-edit" data-key="'+esc(u.id)+'" '+(u.protected&&u.id!==currentUser.id?'disabled':'')+'>编辑 / 权限</button></td></tr>').join('')||'<tr><td colspan="6" class="empty">暂无用户</td></tr>')+
 '</tbody></table></div></section><div class="notice permission-help">管理员拥有所有菜单及系统管理能力。普通用户可逐项设置可见菜单；资产类菜单支持查看或维护，账号配置、立即同步及用户管理仅管理员可操作。全部云资源包含 ECS；同步记录和变更记录是全局日志，请按需授权。</div>');
}
function userPanel(user){
 const u=user||{username:'',display_name:'',role:'member',enabled:true,permissions:{}};
 const self=u.id===currentUser.id,locked=self||u.protected;
 panel(user?'编辑用户及权限':'新增平台用户','分配登录账号、角色与菜单权限。','<form class="form" id="user-form" data-key="'+esc(u.id||'')+'"><div class="grid">'+
 '<label>登录用户名<input name="username" required minlength="3" maxlength="40" autocomplete="off" value="'+esc(u.username)+'" '+(user?'readonly':'')+'></label>'+
 '<label>显示名称<input name="display_name" required maxlength="80" value="'+esc(u.display_name)+'"></label>'+
 '<label>用户角色<select name="role" id="user-role-select" '+(locked?'disabled':'')+'><option value="member" '+(u.role==='member'?'selected':'')+'>普通用户</option><option value="admin" '+(u.role==='admin'?'selected':'')+'>管理员</option></select></label>'+
 '<label>账号状态<select name="enabled" '+(locked?'disabled':'')+'><option value="true" '+(u.enabled?'selected':'')+'>已启用</option><option value="false" '+(!u.enabled?'selected':'')+'>已停用</option></select></label></div>'+
 (!self?'<label>'+(user?'重置密码（留空不修改）':'登录密码')+'<input name="password" type="password" minlength="12" maxlength="128" autocomplete="new-password" '+(user?'':'required')+'><small>至少 12 个字符。'+(!SERVER?' 请使用测试密码。':'')+'</small></label>':'<div class="notice">自己的密码请通过右上角“修改密码”操作。</div>')+
 '<div id="permission-fields" '+(u.role==='admin'?'hidden':'')+'><div class="section-heading">菜单权限</div><p class="subtitle">未授权的菜单不显示。可选择查看或维护。</p><div class="permission-grid">'+Object.entries(MENU_PERMS).map(([v,l])=>'<label><span>'+esc(l)+'</span><select name="perm_'+v+'" aria-label="'+esc(l)+'权限"><option value="" '+(!u.permissions[v]?'selected':'')+'>不显示</option><option value="read" '+(u.permissions[v]==='read'?'selected':'')+'>仅查看</option>'+(WRITABLE.includes(v)?'<option value="write" '+(u.permissions[v]==='write'?'selected':'')+'>可维护</option>':'')+'</select></label>').join('')+'</div></div>'+
 '<div id="admin-permission-note" class="notice" '+(u.role==='admin'?'':'hidden')+'>管理员拥有全部菜单与操作权限，不受菜单选择限制。</div></form>',btn('取消','close')+'<button type="submit" form="user-form" class="btn primary">保存用户</button>');
}
async function saveUser(form){
 const d=Object.fromEntries(new FormData(form)),key=form.dataset.key,u=userRows.find(x=>x.id===key),role=d.role||u?.role||'member';
 const username=d.username.trim().toLowerCase(),display_name=d.display_name.trim(),password=d.password||'';
 if(!/^[a-z0-9_.-]{3,40}$/.test(username)||!display_name)throw Error('请填写有效用户名、显示名称');
 if((!key||password)&&(password.length<12||password.length>128))throw Error('密码须为 12–128 个字符');
 const permissions=role==='member'?Object.fromEntries(Object.keys(MENU_PERMS).filter(v=>d['perm_'+v]).map(v=>[v,d['perm_'+v]])):{};
 if(role==='member'&&!Object.keys(permissions).length&&d.enabled!=='false')throw Error('请至少授权一个菜单，或将账号设为停用');
 const payload={username,display_name,password,role,enabled:d.enabled===undefined?u.enabled:d.enabled==='true',permissions};
 if(SERVER)await api('/users'+(key?'/'+encodeURIComponent(key):''),{method:key?'PUT':'POST',body:JSON.stringify(payload)});
 else{
  if(demoUsers.some(x=>x.username===username&&x.id!==key))throw Error('用户名已存在');
  const existing=demoUsers.find(x=>x.id===key),{password:pw,...pub}=payload;
  let creds={};if(pw){const salt=randomHex();creds={salt,hash:await demoHash(pw,salt)}}
  if(existing)Object.assign(existing,pub,creds);else demoUsers.push({...pub,...creds,id:'demo-user-'+randomHex(),created_at:now(),protected:false});
  storeDemoUsers();
 }
 closePanel();await loadUsers();if(key===currentUser.id){const next=userRows.find(x=>x.id===key);if(next)updateUser(next)}toast('用户及权限已保存');
}
function passwordPanel(){
 panel('修改密码','修改后需重新登录。','<form class="form" id="password-form"><label>当前密码<input type="password" name="current_password" required autocomplete="current-password"></label><label>新密码<input type="password" name="password" required minlength="12" maxlength="128" autocomplete="new-password"></label><label>确认新密码<input type="password" name="confirm" required minlength="12" maxlength="128" autocomplete="new-password"></label></form>',btn('取消','close')+'<button type="submit" class="btn primary" form="password-form">修改密码</button>');
}
document.addEventListener('click',e=>{const b=e.target.closest('button');if(!b||!b.dataset.action)return;if(b.closest('#app,#overlay')&&!actionAllowed(b.dataset.action,b)){e.preventDefault();e.stopImmediatePropagation();toast('当前用户没有操作权限')}},true);
document.addEventListener('submit',e=>{const id=e.target.id,permission={'asset-form':view==='inventory'?'inventory':'assets','generic-form':view==='manual'?'manual':'inventory','manual-form':'manual','manual-excel-form':'manual','manual-row-form':'manual','account-form':'settings','settings-form':'settings','user-form':'settings'}[id];if(permission&&!canWrite(permission)){e.preventDefault();e.stopImmediatePropagation();toast('当前用户没有操作权限')}},true);
document.addEventListener('change',e=>{if(e.target.id==='sync-mode')toggleSyncFields(e.target.value);if(e.target.id==='user-role-select'){const admin=e.target.value==='admin';$('#permission-fields').hidden=admin;$('#admin-permission-note').hidden=!admin}});
document.addEventListener('click',async e=>{const b=e.target.closest('button');if(!b)return;try{switch(b.dataset.action){
 case'demo-login':if(!SERVER){$('#login-form [name=username]').value='admin';$('#login-form [name=password]').value='DemoAdmin123!';await login('admin','DemoAdmin123!')}break;
 case'logout':await logout();break;
 case'password-change':passwordPanel();break;
 case'settings-tab':if(!isAdmin())return;settingsTab=b.dataset.tab;render();break;
 case'user-add':if(isAdmin())userPanel();break;
 case'user-edit':if(isAdmin())userPanel(userRows.find(u=>u.id===b.dataset.key));break;
 }}catch(e){toast(e.message)}});
document.addEventListener('submit',async e=>{const f=e.target;if(!['login-form','user-form','password-form'].includes(f.id))return;e.preventDefault();const d=Object.fromEntries(new FormData(f));if(f.id==='login-form'){await login(d.username,d.password);return}const submit=document.querySelector('button[form="'+f.id+'"]');if(submit)submit.disabled=true;
 try{if(f.id==='user-form'){if(!isAdmin())throw Error('无权管理用户');await saveUser(f)}else{
   if(d.password!==d.confirm||d.password.length<12||d.password.length>128)throw Error('新密码不一致，或长度不符合要求');
   if(SERVER){await flushPreferences();await api('/auth/password',{method:'POST',body:JSON.stringify({current_password:d.current_password,password:d.password})})}
   else{const user=demoUsers.find(u=>u.id===currentUser.id);if(await demoHash(d.current_password,user.salt)!==user.hash)throw Error('当前密码错误');user.salt=randomHex();user.hash=await demoHash(d.password,user.salt);storeDemoUsers();sessionStorage.removeItem('asset-demo-session')}
   showLogin('密码已修改，请重新登录');
 }}catch(e){toast(e.message)}finally{if(submit)submit.disabled=false}
});
