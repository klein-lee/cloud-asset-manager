'use strict';
// Unified inventory layer. Native ECS table is retained as the specialized compute view.
const CATS={compute:'计算',database:'数据库',storage:'存储',network:'网络',container:'容器',middleware:'中间件',security:'安全',backup:'备份恢复',monitor:'监控日志',physical:'物理设备',other:'其他'};
const CAT_ICON={compute:'▤',database:'▥',storage:'▣',network:'◎',container:'▦',middleware:'◈',security:'◇',backup:'⟳',monitor:'⌁',physical:'▧',other:'⋯'};
const RESOURCE_OPTIONS={physical:['物理服务器','交换机','路由器','硬件防火墙','存储设备','UPS','其他物理设备'],compute:['云服务器','虚拟机','裸金属服务器','GPU 服务器'],database:['MySQL','PostgreSQL','SQL Server','数据库实例'],storage:['对象存储','云硬盘','NAS','文件存储'],network:['弹性公网 IP','负载均衡','VPC','NAT 网关','VPN','专线'],container:['Kubernetes 集群','镜像仓库'],middleware:['Redis','RocketMQ','Kafka','RabbitMQ','其他中间件'],security:['WAF','SSL 证书','安全组','防火墙'],backup:['备份库','备份任务'],monitor:['监控','日志服务'],other:['域名','软件许可','其他资源']};
const PRODUCTS = [
 ['ECS','ECS 云服务器'],['VPC','虚拟私有云 VPC'],['RDS','云数据库 RDS'],['OBS','对象存储 OBS'],['EVS','云硬盘 EVS'],
 ['HSS','企业主机安全 HSS'],['CBR','云备份 CBR'],['ELB','弹性负载均衡 ELB'],['CCM','云证书管理 CCM'],
 ['EIP','弹性公网 IP EIP'],['IMS','镜像服务 IMS'],['SMN','消息通知 SMN'],['NAT','NAT 网关'],['DEW','数据加密 DEW'],['CBH','云堡垒机 CBH'],
 ['CCE','云容器引擎 CCE'],['SWR','容器镜像 SWR'],['DCS','分布式缓存 DCS'],['DMS','分布式消息 DMS'],['WAF','Web 应用防火墙 WAF'],
 ['VPN','虚拟专用网络 VPN'],['DNS','云解析 DNS'],['LTS','云日志 LTS'],['CES','云监控 CES'],['BMS','裸金属 BMS'],['DDS','文档数据库 DDS'],
 ['DRS','数据复制 DRS'],['SFS','弹性文件服务 SFS'],['IAM','身份认证 IAM'],['CTS','云审计 CTS']
];
const PRODUCT_LABELS=Object.fromEntries(PRODUCTS);
function productKey(r){
 const svc=String(r.service||'OTHER').toUpperCase(), type=String(r.resource_type||'').toLowerCase().replace(/[_-]/g,'');
 if(['SCM','CCM','SSL'].includes(svc))return 'CCM';
 if(['KMS','DEW'].includes(svc))return 'DEW';
 if(svc==='VPC'&&['publicip','publicips','eip','eips','floatingip','floatingips','bandwidth','bandwidths'].includes(type))return 'EIP';
 return svc;
}
function inLedgerScope(r){return r.source!=='rms'||productKey(r)!=='VPC'||['vpc','vpcs'].includes(String(r.resource_type||'').toLowerCase().replace(/[^a-z0-9]/g,''))}
function productLabel(key){return PRODUCT_LABELS[key]||key}
function resourceFields(product,type='',table=false){
 const all=RESOURCE_SCHEMA.products[product]||RESOURCE_SCHEMA.products.OTHER;
 if(!table)return all;
 const token=String(type).toLowerCase().replace(/[^a-z0-9]/g,'');
 const keys=RESOURCE_SCHEMA.subtypes[product]?.[product==='VPC'&&(!token||token==='vpc')?'vpcs':token];
 return keys?.length?keys.map(key=>all.find(f=>f.key===key)).filter(Boolean):all.filter(f=>f.table);
}
// Format only explicitly byte-labelled values. Keep the stored API value intact.
function formatObsCapacity(value){
 const match=String(value??'').trim().match(/^([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)\s*[Bb]$/);
 if(!match)return value;
 const size=BigInt(match[1].replace(/,/g,''));
 const units=['B','KB','MB','GB','TB','PB','EB'];
 let index=0,divisor=1n;
 while(index<units.length-1&&size>=divisor*1024n){index++;divisor*=1024n}
 if(index===0)return size+' B';
 const scaled=(size*100n+divisor/2n)/divisor;
 return (scaled/100n)+'.'+String(scaled%100n).padStart(2,'0')+' '+units[index];
}
function rawResourceValue(r,key){
 const props=r.properties||{};
 let v=r.source==='ecs'?r[key]:props[key];
 if(v===null||v===undefined||v==='')v=props[key]??r[key];
 return v;
}
function resourceValue(r,key){
 const raw=rawResourceValue(r,key);
 return productKey(r)==='OBS'&&key==='used_capacity'?formatObsCapacity(raw):raw;
}
function detailSource(r){
 if(r.source==='ecs')return 'ECS API';
 return r.detail_source||'Config 清单';
}
function detailState(r){
 return {available:'已采集',limited:'接口未返回详细属性',partial:'部分详情查询失败',stale:'详情查询失败，保留上次值'}[r.detail_state]||'尚未同步详情';
}
function detailStatusLabel(r){
 return r.detail_state==='partial'||r.detail_state==='stale'?'<span class="subcell detail-warning" title="'+esc(r.detail_error||'')+'">'+esc(detailState(r))+'</span>':'';
}
const SOURCE_NAMES={ecs:'云 API · ECS',rms:'云 API · Config',manual:'手工录入'};
const INV_STATUS={ACTIVE:'运行中',SHUTOFF:'已停止',NORMAL:'保有中',DELETED:'云端已删除',MAINTENANCE:'维修中',STANDBY:'备用',RETIRED:'已退役',MISSING:'未发现',ERROR:'异常',UNKNOWN:'未知',BUILD:'创建中'};
const INV_FILTER_STATUS={ANOMALY:'待核实 / 异常',...INV_STATUS};
function isAnomaly(r){return r.source!=='manual'&&(['ERROR','MISSING','DELETED'].includes(r.status)||['partial','stale'].includes(r.detail_state))}
function anomalyCard(rows){
 const n=rows.filter(isAnomaly).length;
 if(!canView('inventory'))return stat('待核实 / 异常',n,'未发现或查询异常','!','amber');
 return '<button type="button" class="stat anomaly-card" data-action="inv-anomaly" aria-label="查看 '+n+' 项待核实或异常云资源"><div><div class="stat-label">待核实 / 异常</div><div class="stat-value">'+n+'</div><div class="stat-caption">点击查看异常资源</div></div><div class="stat-icon amber">!</div></button>';
}
function showAnomalies(){
 if(!canView('inventory'))return;
 const account=view==='inventory'?invState.account:'';
 if(view!=='inventory')navigate('inventory');
 resetInv();invState.account=account;invState.status='ANOMALY';invState.page=1;render();
 // The filter selection and matching resource list are visible immediately.
 document.querySelector('#inv-table')?.scrollIntoView?.({block:'nearest'});
}
const MANUAL_STATUS={ACTIVE:'运行中',SHUTOFF:'已停止',MAINTENANCE:'维修中',STANDBY:'备用',RETIRED:'已退役',UNKNOWN:'未知'};
const invState={manualTable:'',query:'',source:'',category:'',service:'',product:'',account:'',region:'',resource_type:'',status:'',page:1,size:10};
const manualFields=['asset_tag','name','category','resource_type','platform','region','rack','serial','vendor','model','private_ip','public_ip','management_ip','cpu','ram','system_disk','data_disk','gpu','os','status','purchase_date','warranty_date','project','services','owner','environment','note'];
function demoResources(){
 const t=now(), d=(n,service,type,category,region,account_id,spec,extra={})=>({key:'rms-sample-'+n,id:'sample-cloud-'+n,name:spec[0],service,resource_type:type,category,region,account_id,account:({'demo-a':'示例 · 研发云','demo-b':'示例 · 生产云','demo-c':'示例 · AI 实验室'})[account_id],source:'rms',status:'NORMAL',spec:spec[1],project:spec[2],services:spec[3]||'',created_at:'',last_seen:t,properties:extra,detail_source:'演示数据',detail_state:Object.keys(extra).length?'available':'limited'});
 const rows=[
 d(1,'RDS','instances','database','cn-east-3','demo-b',['prod-mysql-01','MySQL 8.0 · 高可用','业务生产','业务数据库'],{engine:'MySQL',engine_version:'8.0',instance_mode:'Ha',flavor:'rds.mysql.example',private_ip:'10.0.8.10',port:'3306',storage_size:'500',service_status:'ACTIVE'}),
 d(2,'RDS','instances','database','cn-east-3','demo-a',['dev-mysql-01','MySQL 8.0 · 单机','研发环境','测试数据库'],{engine:'MySQL',engine_version:'8.0',instance_mode:'Single',private_ip:'10.0.8.11',port:'3306',storage_size:'100',service_status:'ACTIVE'}),
 d(3,'DCS','redis','middleware','cn-east-3','demo-b',['prod-redis-01','Redis 6.0 · 8 GiB','业务生产','缓存']),
 d(4,'DMS','instances','middleware','cn-east-3','demo-b',['prod-rocketmq','RocketMQ','业务生产','消息队列']),
 d(5,'OBS','buckets','storage','cn-east-3','demo-b',['prod-media-bucket','标准存储','业务生产','文件资源'],{storage_class:'STANDARD',location:'cn-east-3',object_count:'1234',used_capacity:'12,884,901,888 B'}),
 d(6,'OBS','buckets','storage','cn-east-3','demo-a',['devops-backup-bucket','低频存储','DevOps','备份归档'],{storage_class:'WARM',location:'cn-east-3',object_count:'102',used_capacity:'268,435,456 B'}),
 d(7,'EVS','volumes','storage','cn-east-3','demo-c',['ai-training-data','SSD · 2048 GiB','AI 实验室','训练数据'],{size:'2048',volume_type:'SSD',service_status:'in-use',device:'/dev/vdb'}),
 d(8,'EVS','volumes','storage','cn-east-3','demo-b',['prod-data-volume','SSD · 500 GiB','业务生产','数据盘'],{size:'500',volume_type:'SSD',service_status:'in-use',device:'/dev/vdb'}),
 d(9,'ELB','loadbalancers','network','cn-east-3','demo-b',['prod-elb-01','独享型 ELB','业务生产','业务入口'],{private_ip:'172.16.30.10',public_ip:'203.0.113.20',service_status:'ONLINE'}),
 d(10,'VPC','vpcs','network','cn-east-3','demo-a',['devops-vpc','172.16.10.0/24','DevOps','运维网络'],{cidr:'172.16.10.0/24',network_status:'OK'}),
 d(11,'EIP','publicips','network','cn-east-3','demo-b',['prod-eip-web','203.0.113.20 · 20 Mbps','业务生产','公网出口'],{public_ip:'203.0.113.20',bandwidth:'20',ip_type:'5_bgp',service_status:'ACTIVE'}),
 d(12,'NAT','nat_gateways','network','cn-south-1','demo-b',['prod-nat','公网 NAT 网关','业务生产','VPC 出口']),
 d(13,'VPN','gateways','network','cn-east-3','demo-a',['hq-vpn-gw','IPsec VPN','基础设施','机房互联']),
 d(14,'CCE','clusters','container','cn-east-3','demo-b',['prod-cce-01','Kubernetes 集群','业务生产','容器平台']),
 d(15,'SWR','repositories','container','cn-east-3','demo-a',['swr-devops','容器镜像仓库','DevOps','镜像存储']),
 d(16,'WAF','instances','security','cn-east-3','demo-b',['prod-waf','Web 应用防火墙','业务生产','站点防护']),
 d(17,'SCM','certificates','security','global','demo-a',['example-service-cert','SSL 证书','基础设施','TLS']),
 d(18,'CBR','vaults','backup','cn-east-3','demo-a',['server-backup-vault','云服务器备份库','基础设施','备份']),
 d(19,'LTS','groups','monitor','cn-east-3','demo-b',['prod-logs','日志组','业务生产','日志归档']),
 d(20,'DNS','zones','network','global','demo-b',['example.internal','DNS Zone','业务生产','域名解析']),
 d(21,'HSS','hosts','security','cn-east-3','demo-a',['ops-devops-protection','企业版','DevOps','主机防护']),
 d(22,'IMS','images','compute','cn-east-3','demo-a',['ubuntu-2204-base','系统盘镜像','基础设施','标准镜像']),
 d(23,'SMN','topics','monitor','cn-east-3','demo-b',['prod-alert-topic','消息通知主题','业务生产','监控告警']),
 d(24,'DEW','keys','security','cn-east-3','demo-b',['prod-disk-key','KMS 密钥','业务生产','磁盘加密']),
 d(25,'CBH','instances','security','cn-east-3','demo-a',['ops-bastion','云堡垒机','DevOps','运维审计']),
 d(26,'VPC','subnets','network','cn-east-3','demo-a',['devops-subnet','172.16.10.0/25','DevOps','运维子网'],{cidr:'172.16.10.0/25',gateway_ip:'172.16.10.1',vpc_id:'sample-cloud-10'}),
 d(27,'VPC','securityGroups','network','cn-east-3','demo-a',['devops-sg','安全组','DevOps','访问控制']),
 d(28,'VPC','vpcs','network','cn-east-3','demo-b',['prod-vpc','172.16.30.0/24','业务生产','生产网络']),
 d(29,'CES','alarms','monitor','cn-east-3','demo-b',['cloud-prod-alarm','告警规则','业务生产','监控']),
 
 ];
 const manual=(i,name,type,cat,model,rack,ip,extra)=>({key:'manual-sample-'+i,id:'IDC-'+String(i).padStart(3,'0'),asset_tag:'IDC-'+String(i).padStart(3,'0'),name,source:'manual',service:type,resource_type:type,category:cat,account:'自有机房（示例）',platform:'自有机房（示例）',region:'总部机房（示例）',rack,model,private_ip:ip,status:'ACTIVE',vendor:'示例厂商',serial:'SAMPLE-SN-'+i,project:'基础设施',services:'',last_seen:t,...extra});
 return rows.concat([
 manual(1,'idc-virtualization-01','物理服务器','physical','2U 机架式服务器','A01 · U12–13','192.168.10.11',{cpu:'32 核',ram:'256 GiB',system_disk:'480 GiB',data_disk:'4 × 2 TB',os:'Ubuntu 22.04',services:'虚拟化平台',management_ip:'192.168.100.11',spec:'32 核 / 256 GiB'}),
 manual(2,'idc-backup-01','物理服务器','physical','2U 存储服务器','A02 · U18–19','192.168.10.12',{cpu:'16 核',ram:'64 GiB',os:'Ubuntu 22.04',services:'备份服务',spec:'16 核 / 64 GiB'}),
 manual(3,'idc-gpu-01','物理服务器','physical','4U GPU 服务器','A03 · U01–04','192.168.20.11',{cpu:'64 核',ram:'512 GiB',gpu:'示例 GPU × 8',services:'AI 训练',project:'AI 实验室',spec:'64 核 / 512 GiB'}),
 manual(4,'idc-switch-core-01','交换机','physical','核心交换机','A01 · U40','192.168.100.1',{services:'核心网络',spec:'48 口'}),
 manual(5,'idc-nas-01','存储设备','physical','NAS 存储','A02 · U22','192.168.10.30',{services:'共享存储',data_disk:'48 TB',spec:'48 TB',status:'STANDBY'})
 ]);
}
function retireButton(r,source=r.source){
 if(typeof isAdmin==='undefined'||!isAdmin()||!['ecs','rms'].includes(source)||!['MISSING','DELETED'].includes(r.status))return '';
 return '<button type="button" class="btn text retire-cloud" data-action="retire-cloud" data-source="'+esc(source)+'" data-key="'+esc(r.key)+'" title="仅删除台账展示，保留历史">删除</button>';
}
function allInv(){
 const ecs=state.assets.map(a=>({...a,source:'ecs',category:'compute',service:'ECS',resource_type:'cloudservers',spec:(a.cpu??'—')+' 核 / '+(a.ram??'—')+' GiB'}));
 const keys=new Set(ecs.map(a=>[a.account_id,a.region,a.id].join('|')));
 return ecs.concat((state.resources||[]).filter(r=>!(r.source==='rms'&&r.service==='ECS'&&r.resource_type.toLowerCase()==='cloudservers'&&keys.has([r.account_id,r.region,r.id].join('|'))))).filter(inLedgerScope).filter(r=>r.source==='manual'?canView('manual'):r.source==='ecs'?(canView('inventory')||canView('assets')):canView('inventory'));
}
function invBadge(status){const tone=['ACTIVE','NORMAL'].includes(status)?'ok':['MISSING','MAINTENANCE','STANDBY','BUILD'].includes(status)?'warn':['DELETED','ERROR'].includes(status)?'bad':'';return '<span class="status '+tone+'"><i class="dot"></i>'+esc(INV_STATUS[status]||status||'未知')+'</span>'}
function invSource(r){return '<span class="source-pill '+(r.source==='manual'?'source-manual':'source-cloud')+'">'+(r.source==='manual'?'手工':'云 API')+'</span><span class="subcell">'+esc(r.source==='ecs'?'ECS':r.source==='rms'?'Config':'人工维护')+'</span>'}
function invOpts(name,placeholder,options){return '<select aria-label="'+esc(placeholder)+'" data-inv-filter="'+name+'"><option value="">'+esc(placeholder)+'</option>'+options.map(([v,l])=>'<option value="'+esc(v)+'" '+(invState[name]===v?'selected':'')+'>'+esc(l)+'</option>').join('')+'</select>'}
function invSubsets(){return allInv().filter(r=>view==='manual'?r.source==='manual':r.source!=='manual')}
function accountScoped(){return invSubsets().filter(r=>!invState.account||r.account===invState.account)}
function invMatches(){const q=invState.query.trim().toLowerCase();return invSubsets().filter(r=>(!invState.source||invState.source==='cloud'&&r.source!=='manual'||r.source===invState.source)&&(!invState.category||r.category===invState.category)&&(!invState.service||r.service===invState.service)&&(!invState.product||productKey(r)===invState.product)&&(!invState.region||r.region===invState.region)&&(!invState.resource_type||r.resource_type===invState.resource_type)&&(!invState.account||r.account===invState.account)&&(!invState.status||(invState.status==='ANOMALY'?isAnomaly(r):r.status===invState.status))&&(!q||(['name','id','private_ip','public_ip','services','project','region','asset_tag','serial','account','service'].map(k=>r[k]||'').join(' ')+' '+Object.values(r.properties||{}).join(' ')).toLowerCase().includes(q))).sort((a,b)=>(a.source==='manual')-(b.source==='manual')||a.service.localeCompare(b.service)||a.name.localeCompare(b.name))}
function invStats(){const rows=allInv(), manual=rows.filter(r=>r.source==='manual'), cloud=rows.length-manual.length;return '<div class="stats">'+stat('资产总数',rows.length,'统一资产登记','▦')+stat('云资源',cloud,'ECS / Config 自动采集','☁','purple')+stat('手工资产',manual.length,'机房及不支持 API 的设备','▧','green')+anomalyCard(rows)+'</div>'}
function cloudStats(rows){
 const products=new Set(rows.map(productKey)),regions=new Set(rows.map(r=>r.region).filter(Boolean));return '<div class="stats">'+stat('云资源总数',rows.length,invState.account||'全部云账号','▦')+stat('云产品',products.size,'已发现的产品类型','☁','purple')+stat('资源区域',regions.size,'含全局资源','◎','green')+anomalyCard(rows)+'</div>'
}
function renderProductNav(rows){
 const counts=new Map();rows.forEach(r=>{const k=productKey(r);counts.set(k,(counts.get(k)||0)+1)});
 const keys=PRODUCTS.map(x=>x[0]).filter(k=>counts.has(k)).concat([...counts.keys()].filter(k=>!PRODUCT_LABELS[k]).sort());
 const item=(key,label,n)=>'<button class="category-tab '+(invState.product===key?'selected':'')+'" data-action="inv-product" data-product="'+esc(key)+'" aria-pressed="'+(invState.product===key)+'" title="'+esc(label)+'">'+esc(label)+' <b>'+n+'</b></button>';
 return '<div class="category-nav product-category-nav" id="product-nav" aria-label="云产品筛选">'+item('','全部资源',rows.length)+keys.map(k=>item(k,productLabel(k),counts.get(k)||0)).join('')+'</div>';
}
function renderInventory(){
 if(view==='manual'&&typeof renderManualLedger==='function')return renderManualLedger();
 const manual=view==='manual', base=invSubsets(), scoped=accountScoped(), cats=Object.entries(CATS);
 // A selected product may disappear after account change or refresh.
 if(!manual&&invState.product&&!scoped.some(r=>productKey(r)===invState.product)){
  Object.assign(invState,{product:'',region:'',resource_type:'',page:1});
 }
 const options=(k,rs=base)=>[...new Set(rs.map(a=>a[k]).filter(Boolean))].sort().map(v=>[v,k==='region'?regionLabel(v):v]);
 const accountOpts=manual?options('account'):state.accounts.map(a=>[a.name,a.name+(a.enabled?'':'（已停用）')]);
 const actions=(manual?btn('导入模板','manual-template')+btn('批量导入','manual-import'):btn('立即同步',invState.account?'sync-selected-account':'sync'))+btn('导出资产','inv-export')+(manual?btn('新增机房资产','manual-add',true,'+'):'');
 const scope=manual?'':'<div class="account-scope"><div><span class="scope-label">云账号</span>'+invOpts('account','全部云账号',accountOpts)+'</div><span class="scope-hint">共 <b>'+scoped.length+'</b> 项资源 · 包含账号下全部已采集产品</span><button class="btn text" data-action="go-accounts">管理云账号</button></div>';
 const selected=invState.product?scoped.filter(r=>productKey(r)===invState.product):scoped;
 if(invState.product==='VPC'&&invState.resource_type&&!selected.some(r=>r.resource_type===invState.resource_type)){invState.resource_type='';invState.page=1;}
 return heading(manual?'机房资产':'全部云资源',manual?'管理机房服务器、网络设备及其他手工登记资产。':'按云账号和产品查看已采集资源，包括跨区域及全局资源。',actions)+scope+(manual?'<div class="notice">手工资产独立保存，云端同步不会覆盖或删除这些记录。</div>':cloudStats(scoped))+
 '<section class="card"><div class="card-head"><h2>'+(manual?'机房资产清单':(invState.product?productLabel(invState.product):'全部资源'))+'</h2><span class="sync-info"><i class="dot" style="background:'+(!SERVER?'#dca54c':'#27a76d')+'"></i>'+(!SERVER?'演示数据':'最近采集')+' · '+esc(dt(state.last_sync))+'</span></div>'+
 (manual?'<div class="category-nav"><button data-action="inv-cat" data-cat="" class="category-tab '+(!invState.category?'selected':'')+'">全部 <b>'+base.length+'</b></button>'+cats.filter(([k])=>base.some(r=>r.category===k)).map(([k,label])=>'<button data-action="inv-cat" data-cat="'+k+'" class="category-tab '+(invState.category===k?'selected':'')+'">'+esc(label)+' <b>'+base.filter(r=>r.category===k).length+'</b></button>').join('')+'</div>':renderProductNav(scoped))+
 '<div class="filters inv-filter"><label class="search"><span>⌕</span><input type="search" id="inv-search" aria-label="搜索资产" placeholder="名称、IP、资产编号、资源 ID..." value="'+esc(invState.query)+'"></label>'+
 (manual?invOpts('service','全部设备类型',options('service'))+invOpts('account','全部归属',accountOpts):invOpts('region','全部区域',options('region',selected))+invOpts('resource_type','全部资源类型',options('resource_type',selected))+(invState.category?invOpts('category','全部分类',cats):''))+
 invOpts('status','全部状态',Object.entries(manual?MANUAL_STATUS:INV_FILTER_STATUS))+btn('重置','inv-reset')+'</div><div id="inv-table"></div></section>';
}
function renderInvTable(){
 if(view==='manual'&&typeof renderManualLedgerTable==='function')return renderManualLedgerTable();
 if(!['inventory','manual'].includes(view)||!$('#inv-table'))return;const manual=view==='manual', m=invMatches(), pages=Math.max(1,Math.ceil(m.length/invState.size));invState.page=Math.min(Math.max(1,invState.page),pages);const start=(invState.page-1)*invState.size;
 const selectedProduct=!manual&&invState.product;
 const showProductStatus=selectedProduct==='ECS';
 // When one subtype is selected, display its own fields; otherwise display
 // the product-level columns so mixed resource rows still share one table.
 const fields=selectedProduct?resourceFields(selectedProduct,invState.resource_type,true):[];
 const headers=manual?['名称 / 资产编号','设备类型','状态','机房 / 机柜','IP 地址','型号 / 规格','部署服务','操作']:
 selectedProduct?['资源名称 / ID','资源类型','账号 / 区域',...(showProductStatus?['运行状态']:[]),...fields.map(f=>f.label),'操作']:
 ['资源名称 / ID','云产品 / 类型','来源','账号 / 区域','状态','规格 / 地址','所属项目 / 服务','操作'];
 const action=(r)=>'<div class="table-actions"><button class="btn text" data-action="inv-detail" data-key="'+esc(r.key)+'">详情</button><button class="btn text" data-action="inv-edit" data-key="'+esc(r.key)+'">编辑</button>'+retireButton(r)+'</div>';
 const rows=m.slice(start,start+invState.size).map(r=>{
 const name='<button class="name-link" data-action="inv-detail" data-key="'+esc(r.key)+'">'+esc(r.name)+'</button><span class="subcell mono" title="'+esc(r.id)+'">'+esc(r.source==='manual'?r.asset_tag:r.id)+'</span>'+(!manual?detailStatusLabel(r):'')+(selectedProduct&&!showProductStatus&&['ERROR','MISSING','DELETED'].includes(r.status)?'<span class="subcell">'+invBadge(r.status)+'</span>':'');
 const type='<span class="asset-type-icon '+esc(r.category)+'">'+esc(CAT_ICON[r.category]||'⋯')+'</span><b>'+fmt(r.service)+'</b><span class="subcell">'+fmt(manual?CATS[r.category]:r.resource_type)+'</span>';
 const ip='<span class="mono">'+fmt(r.private_ip||r.public_ip)+'</span>'+(r.public_ip&&r.private_ip?'<span class="subcell">'+esc(r.public_ip)+'</span>':'');
 const specs=fmt(r.spec||r.model)+(r.private_ip||r.public_ip?'<span class="subcell mono">'+esc(r.private_ip||r.public_ip)+'</span>':'');
 const scope=fmt(r.account)+'<span class="subcell">'+fmt(regionLabel(r.region))+'</span>';
 let cells;
 if(manual)cells=[name,type,invBadge(r.status),fmt(r.region)+'<span class="subcell">'+fmt(r.rack)+'</span>',ip,fmt(r.model||r.spec)+'<span class="subcell">'+fmt([r.cpu,r.ram].filter(Boolean).join(' / '))+'</span>',fmt(r.services)+'<span class="subcell">'+fmt(r.owner)+'</span>'];
 else if(selectedProduct)cells=[name,fmt(r.resource_type),scope,...(showProductStatus?[invBadge(r.status)]:[]),...fields.map(f=>{const v=resourceValue(r,f.key),raw=rawResourceValue(r,f.key);return '<span class="resource-value" title="'+esc(raw??'')+'">'+fmt(v)+'</span>'})];
 else cells=[name,type,invSource(r),scope,productKey(r)!=='ECS'&&(!r.status||r.status==='UNKNOWN')?'—':invBadge(r.status),specs,fmt(r.project)+'<span class="subcell">'+fmt(r.services)+'</span>'];
 return '<tr>'+cells.concat(action(r)).map(c=>'<td>'+c+'</td>').join('')+'</tr>'}).join('');
 let pageButtons='';for(let i=1;i<=pages;i++){if(i===1||i===pages||Math.abs(i-invState.page)<=1)pageButtons+='<button class="page-btn '+(i===invState.page?'current':'')+'" data-action="inv-page" data-page="'+i+'">'+i+'</button>';else if(i===2||i===pages-1)pageButtons+='<span>…</span>'}
 $('#inv-table').innerHTML='<div class="filter-meta"><span>共 <b>'+m.length+'</b> 项资源</span><span>'+(manual?'仅手工数据':selectedProduct?'— 表示接口未返回或不适用':'选择云产品查看专用字段')+'</span></div><div class="table-scroll"><table class="inventory-table'+(selectedProduct?' product-detail-table':'')+'"><thead><tr>'+headers.map(h=>'<th>'+esc(h)+'</th>').join('')+'</tr></thead><tbody>'+(rows||'<tr><td colspan="'+headers.length+'" class="empty">暂无符合条件的资产'+(manual?'，可点击新增或导入模板。':'。')+'</td></tr>')+'</tbody></table></div><div class="footer"><span>显示 '+(m.length?start+1:0)+'–'+Math.min(m.length,start+invState.size)+' 条，共 '+m.length+' 条</span><div class="pager"><select class="field" id="inv-page-size" aria-label="每页资源条数">'+[10,20,50,100].map(i=>'<option '+(i===invState.size?'selected':'')+'>'+i+'</option>').join('')+'</select><span>条 / 页</span><button class="page-btn" data-action="inv-page" data-page="'+(invState.page-1)+'" '+(invState.page===1?'disabled':'')+'>‹</button>'+pageButtons+'<button class="page-btn" data-action="inv-page" data-page="'+(invState.page>=pages?pages:invState.page+1)+'" '+(invState.page>=pages?'disabled':'')+'>›</button></div></div>';
;applyPermissions($('#inv-table'));if(typeof savePagePreference==='function')savePagePreference()}
function renderUnifiedOverview(){
 const rows=allInv(), groups=Object.entries(CATS).map(([id,label])=>[id,label,rows.filter(r=>r.category===id).length]).filter(([, ,n])=>n>0);
 return heading('资产总览','云资源、机房设备与人工资产统一管理。',btn('查看统一台账','go-inventory',true,'▤'))+invStats()+'<div class="grid-2"><section class="card"><div class="card-head"><h2>资源分类</h2></div><div class="chart-body">'+(groups.map(([id,label,n])=>'<button type="button" class="category-row" data-action="overview-cat" data-cat="'+id+'"><span>'+esc(label)+'</span><div class="bar-bg"><div class="bar" style="width:'+(rows.length?n/rows.length*100:0)+'%"></div></div><b>'+n+'</b></button>').join('')||'<div class="empty">暂无资产</div>')+'</div></section><section class="card"><div class="card-head"><h2>来源分布</h2></div><div class="chart-body donut-wrap"><div class="donut" style="background:conic-gradient(#397ef0 0 '+(rows.length?rows.filter(r=>r.source!=='manual').length/rows.length*100:0)+'%,#21a47e 0)"><div class="donut-inner"><b>'+rows.length+'</b><span>总资产</span></div></div><div class="legend">'+[['#397ef0','云 API',rows.filter(r=>r.source!=='manual').length],['#21a47e','手工录入',rows.filter(r=>r.source==='manual').length]].filter(([, ,n])=>n>0).map(([color,label,n])=>'<div><i class="dot" style="background:'+color+'"></i> '+label+' <b>'+n+'</b></div>').join('')+'</div></div></section></div>';
}
const invLabel={asset_tag:'资产编号',name:'资产名称',category:'资产分类',resource_type:'设备 / 资源类型',platform:'归属平台',region:'机房 / 位置',rack:'机柜 / U 位',serial:'序列号 SN',vendor:'品牌',model:'型号',private_ip:'业务 / 内网 IP',public_ip:'公网 IP',management_ip:'带外管理 IP',cpu:'CPU',ram:'内存',system_disk:'系统盘',data_disk:'数据盘',gpu:'GPU',os:'操作系统',status:'运行状态',purchase_date:'采购日期',warranty_date:'质保到期',project:'所属项目',services:'部署服务',owner:'负责人',environment:'业务环境',note:'备注'};
function invSelect(name,label,options,current){return '<label>'+esc(label)+'<select name="'+name+'">'+options.map(([v,l])=>'<option value="'+esc(v)+'" '+(current===v?'selected':'')+'>'+esc(l)+'</option>').join('')+'</select></label>'}
function manualPanel(r){
 const a=r||{category:'physical',resource_type:'物理服务器',platform:'自有机房',status:'UNKNOWN'},f=(k,type='text',help='')=>field(k,invLabel[k],a[k]||'',type,help);
 const body='<form class="form" id="manual-form" data-key="'+esc(a.key||'')+'"><div class="section-heading">资产基本信息</div><div class="grid">'+f('asset_tag','text','必填，唯一资产编号')+f('name','text','必填，资产名称')+invSelect('category','资产分类',Object.entries(CATS),a.category)+f('resource_type','text','例如物理服务器、交换机、RDS')+f('platform','text','自有机房、其他云厂商等')+invSelect('status','状态',Object.entries(MANUAL_STATUS),a.status)+f('region')+f('rack')+f('vendor')+f('model')+f('serial')+f('private_ip')+f('public_ip')+f('management_ip')+'</div><div class="section-heading">硬件及系统信息（按需填写）</div><div class="grid">'+f('cpu')+f('ram')+f('system_disk')+f('data_disk')+f('gpu')+f('os')+f('purchase_date')+f('warranty_date')+'</div><div class="section-heading">业务归属</div><div class="grid">'+f('project')+f('environment')+f('owner')+'</div>'+f('services','textarea')+f('note','textarea')+'</form>';
 panel(a.key?'编辑手工资产':'新增手工资产','机房服务器、网络设备，以及无法自动采集的其他资产。',body,btn('取消','close')+'<button type="submit" form="manual-form" class="btn primary">保存资产</button>');
}
function detailsGrid(rows){return '<div class="detail-grid">'+rows.map(([k,v])=>'<div><span>'+esc(k)+'</span><b>'+fmt(v)+'</b></div>').join('')+'</div>'}
function genericPanel(r,edit){
 if(r.source==='ecs'){assetPanel(r,edit);return}
 if(r.source==='manual'&&edit){manualPanel(r);return}
 const fields=resourceFields(productKey(r),r.resource_type);
 const extra=r.source==='manual'?'':'<div class="section-heading">'+esc(productLabel(productKey(r)))+' 详细属性</div>'+detailsGrid(fields.map(f=>[f.label,resourceValue(r,f.key)]))+
 (r.detail_error?'<div class="notice warning">'+esc(r.detail_error)+'</div>':'');
 const detail=r.source==='manual'?'<div class="section-heading">资产信息 · 人工录入</div>'+detailsGrid(manualFields.filter(k=>!['project','services','note','owner','environment'].includes(k)).map(k=>[invLabel[k],k==='category'?CATS[r[k]]:k==='status'?INV_STATUS[r[k]]:r[k]])):
 '<div class="section-heading">云端采集信息 · 只读</div>'+detailsGrid([['资源 ID',r.id],['云服务',r.service],['资源类型',r.resource_type],['云账号',r.account],['所在区域',regionLabel(r.region)],['清单状态',INV_STATUS[r.status]||r.status],['操作状态',r.provisioning],['企业项目',r.enterprise_project],['详情来源',detailSource(r)],['详情状态',detailState(r)],['最近采集',dt(r.last_seen)]])+extra;
 const forms='<div class="section-heading">业务信息 · 人工维护</div><form class="form" id="generic-form" data-key="'+esc(r.key)+'"><div class="grid">'+field('project','所属项目',r.project)+field('owner','负责人',r.owner)+field('environment','业务环境',r.environment)+'</div>'+field('services','部署服务',r.services,'textarea')+field('note','备注',r.note,'textarea')+'</form>';
 panel(edit?'编辑业务信息':r.name,r.source==='manual'?'来源：手工录入':'来源：'+detailSource(r),edit?forms+detail:detail+'<div class="section-heading">业务信息</div>'+detailsGrid([['所属项目',r.project],['部署服务',r.services],['负责人',r.owner],['环境',r.environment],['备注',r.note]]),edit?btn('取消','close')+'<button type="submit" form="generic-form" class="btn primary">保存修改</button>':btn('关闭','close')+'<button class="btn primary" data-action="inv-edit" data-key="'+esc(r.key)+'">编辑资产</button>'+retireButton(r));
}
function csvInventory(rows,headers,filename){const sanitize=v=>{let s=String(v??'');if(/^[\s]*[=+\-@]/.test(s))s="'"+s;return '"'+s.replace(/"/g,'""')+'"'};const content=[headers.map(([h,k])=>h),...rows.map(r=>headers.map(([h,k])=>r[k]??''))].map(row=>row.map(sanitize).join(',')).join('\r\n');const url=URL.createObjectURL(new Blob(['\ufeff'+content],{type:'text/csv;charset=utf-8'}));const a=document.createElement('a');a.href=url;a.download=filename;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)}
function invExport(){if(SERVER){const f={...invState,source:view==='manual'?'manual':'cloud'};delete f.page;delete f.size;location.href='/api/inventory/export?'+new URLSearchParams(f)}else {const rows=invMatches(),base=[['名称','name'],['ID','id'],['类型','resource_type'],['归属','account'],['区域','region'],['状态','status']];if(view==='inventory'&&invState.product){const fields=resourceFields(invState.product,invState.resource_type,!!RESOURCE_SCHEMA.subtypes[invState.product]?.[String(invState.resource_type).toLowerCase().replace(/[^a-z0-9]/g,'')]);csvInventory(rows.map(r=>({...r,...Object.fromEntries(fields.map(f=>[f.key,resourceValue(r,f.key)]))})),base.concat(fields.map(f=>[f.label,f.key])),'云资源_'+invState.product+'_演示.csv')}else csvInventory(rows,base.concat([['产品','service'],['规格','spec'],['私网IP','private_ip'],['公网IP','public_ip'],['项目','project'],['服务','services']]),'统一资产台账_演示.csv')}}
function resetInv(){Object.assign(invState,{query:'',source:'',category:'',service:'',product:'',account:'',region:'',resource_type:'',status:'',page:1})}
document.addEventListener('click',e=>{const b=e.target.closest('button');if(!b)return;const action=b.dataset.action;switch(action){
 case'inv-anomaly':showAnomalies();break;
 case'go-inventory':navigate('inventory');break;
 case'go-accounts':navigate('accounts');break;
 case'account-assets':navigate('inventory');resetInv();invState.account=b.dataset.account;render();break;
 case'sync-selected-account':{const a=state.accounts.find(a=>a.name===invState.account);if(a)doSync(a.id);break;}
 case'inv-product':{invState.product=b.dataset.product;invState.region='';invState.resource_type='';invState.category='';invState.page=1;render();break;}

 case'overview-cat':navigate(b.dataset.cat==='physical'?'manual':'inventory');resetInv();invState.category=b.dataset.cat;render();break;
 case'inv-cat':invState.category=b.dataset.cat;invState.page=1;render();break;
 case'inv-reset':{const a=invState.account;resetInv();invState.account=a;render();break;}
 case'inv-page':invState.page=Number(b.dataset.page);renderInvTable();break;
 case'manual-add':manualPanel();break;
 case'inv-detail':case'inv-edit':{const r=allInv().find(x=>x.key===b.dataset.key);if(r)genericPanel(r,action==='inv-edit');break}
 case'inv-export':invExport();break;
 case'manual-template':if(SERVER)location.href='/api/manual/template';else csvInventory([],manualFields.map(k=>[invLabel[k],k]),'手工资产导入模板_演示.csv');break;
 case'manual-import':if(SERVER)$('#manual-import-file').click();else toast('批量 Excel 导入仅在自托管版中启用');break;
 }});
document.addEventListener('input',e=>{if(e.target.id==='inv-search'){invState.query=e.target.value;invState.page=1;renderInvTable()}});
document.addEventListener('change',e=>{if(e.target.dataset.invFilter){const key=e.target.dataset.invFilter;invState[key]=e.target.value;invState.page=1;if(key==='account'&&view==='inventory'){invState.region='';invState.resource_type='';invState.product='';invState.category='';render()}else renderInvTable()}if(e.target.id==='inv-page-size'){invState.size=Number(e.target.value);invState.page=1;renderInvTable()}});
document.addEventListener('submit',async e=>{
 const f=e.target;if(!['manual-form','generic-form'].includes(f.id))return;e.preventDefault();
 const key=f.dataset.key,d=Object.fromEntries(new FormData(f)),submit=document.querySelector('button[form="'+f.id+'"]');if(submit)submit.disabled=true;
 try{
 if(f.id==='manual-form'){
    if(!d.asset_tag.trim()||!d.name.trim()||!d.resource_type.trim()||!d.platform.trim())throw Error('请填写资产编号、名称、资源类型及归属');
    if(SERVER)await api('/manual'+(key?'/'+encodeURIComponent(key):''),{method:key?'PUT':'POST',body:JSON.stringify(d)});
    else{
      if(state.resources.some(r=>r.source==='manual'&&r.key!==key&&r.asset_tag.toLowerCase()===d.asset_tag.trim().toLowerCase()))throw Error('资产编号已存在');
      const row={...d,asset_tag:d.asset_tag.trim(),id:d.asset_tag.trim(),key:key||'manual-'+Date.now(),source:'manual',service:d.resource_type,account:d.platform,spec:[d.model,d.cpu,d.ram].filter(Boolean).join(' / '),last_seen:now()};
      if(key)Object.assign(state.resources.find(r=>r.key===key),row);else{state.resources.push(row);state.changes.unshift({at:now(),name:row.name,type:'手工新增',field:'id',before:'',after:row.id})}
      persist();
    }
    closePanel();await refresh();toast('手工资产已保存');
 }else{
    if(SERVER)await api('/inventory/'+encodeURIComponent(key),{method:'PATCH',body:JSON.stringify(d)});else{Object.assign(state.resources.find(r=>r.key===key),d);persist()}
    closePanel();await refresh();toast('业务信息已保存');
 }
 }catch(err){toast(err.message)}finally{if(submit)submit.disabled=false}
});
document.getElementById('manual-import-file').addEventListener('change',async e=>{const file=e.target.files[0];if(!file)return;try{if(file.size>5*1024*1024)throw Error('文件不能超过 5 MiB');if(!confirm('按资产编号添加新手工记录；已存在的编号会跳过，不覆盖。确认导入？'))return;const r=await api('/manual/import',{method:'POST',body:file,headers:{'Content-Type':'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}});await refresh();toast('新增 '+r.added+' 项；已存在跳过 '+r.skipped+' 项')}catch(err){toast(err.message)}finally{e.target.value=''}});
