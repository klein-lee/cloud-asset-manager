"""Isolated Huawei Cloud API simulator. Never loads credentials or invokes an SDK client."""
import json
from pathlib import Path
from urllib.parse import urlencode
from . import collector, inventory

FIXTURE = Path(__file__).resolve().parent / "mock-fixtures.json"
ACCOUNTS = json.loads(FIXTURE.read_text())["accounts"]
ERRORS = {
 "forbidden":(403,"MOCK.IAM.403","Simulated missing read permission"),
 "throttled":(429,"MOCK.API.429","Simulated request throttling"),
 "server_error":(500,"MOCK.API.500","Simulated service error"),
}
SCENARIOS = {"success","empty","forbidden","throttled","server_error","second_page_error"}

def request_page(operation, account, region="cn-east-3", limit=5, marker=None, scenario="success"):
    """Pure fixture-based page. Markers for ECS use server IDs; RMS uses opaque mock offsets."""
    if account not in ACCOUNTS or operation not in ("ecs","rms") or scenario not in SCENARIOS or not 1<=limit<=100:
        return 400, {"error_code":"MOCK.PARAM.400","error_msg":"Invalid mock parameters"}, None
    if scenario in ERRORS or scenario=="second_page_error" and marker:
        code,error,message=ERRORS.get(scenario,ERRORS["server_error"])
        return code,{"error_code":error,"error_msg":message},None
    fixture=ACCOUNTS[account]
    rows=[r["server"] for r in fixture["ecs"] if not region or r["region"]==region] if operation=="ecs" else [r for r in fixture["rms"] if not region or r["region_id"]==region]
    if scenario=="empty":rows=[]
    start=0
    if marker:
        try:
            if operation=="ecs":start=next(i for i,r in enumerate(rows) if r["id"]==marker)+1
            else:
                if not marker.startswith("mock-page-"):raise ValueError()
                start=int(marker.removeprefix("mock-page-"))
                if start<=0 or start>=len(rows):raise ValueError()
        except (StopIteration,ValueError):
            return 400,{"error_code":"MOCK.MARKER.400","error_msg":"Invalid mock marker"},None
    page=rows[start:start+limit];end=start+len(page)
    nxt=(page[-1]["id"] if operation=="ecs" else f"mock-page-{end}") if end<len(rows) and page else None
    if operation=="ecs":body={"servers":page,"count":len(rows)}
    else:body={"resources":page,"page_info":{"current_count":len(page),"next_marker":nxt}}
    return 200,body,nxt

def request_info(operation, account, region, limit, marker, scenario):
    f=ACCOUNTS[account]
    path=f"/v1/{f['project_id']}/cloudservers/detail" if operation=="ecs" else f"/v1/resource-manager/domains/{f['domain_id']}/all-resources"
    query={"limit":limit}
    if marker:query["marker"]=marker
    if operation=="rms" and region:query["region_id"]=region
    return {"method":"GET","path":path,"query":query,"local_path":"/api/mock/huawei"+path+"?"+urlencode({**query,"scenario":scenario,**({"region":region} if operation=="ecs" else {})})}

def simulate(operation,account,region,limit,marker,scenario,dry_run=False):
    """A real normalizer dry-run against mocked payloads; no database writes."""
    request=request_info(operation,account,region,limit,None if dry_run else marker,scenario)
    code,body,nxt=request_page(operation,account,region,limit,None if dry_run else marker,scenario)
    result={"mock":True,"request":request,"status":code,"response":body,"next_marker":nxt,"dry_run":dry_run,
            "committed":False,"normalized":[],"pages":[],"message":"模拟调用，不修改真实台账"}
    if dry_run:result["next_marker"]=None
    if code!=200:
        result["message"]="模拟 API 请求失败；无数据写入"
        return result
    normalizer=collector.normalize if operation=="ecs" else inventory.normalize
    attr="servers" if operation=="ecs" else "resources"
    def normalized(payload):
        return [normalizer(row) for row in payload.get(attr,[])]
    if not dry_run:
        result["normalized"]=normalized(body)
        result["pages"]=[{"page":1,"status":200,"count":len(result["normalized"]),"marker":marker}]
        return result
    total=[];seen=set();current=None;page_number=1
    while True:
        status,b,next_marker=request_page(operation,account,region,limit,current,scenario)
        page_rows=normalized(b) if status==200 else []
        result["pages"].append({"page":page_number,"status":status,"count":len(page_rows),"marker":current})
        if status!=200:
            result["status"]=status;result["message"]="分页采集失败：模拟预检查拒绝提交，原有资产保留";result["error"]=b;return result
        for row in page_rows:
            ident=(row.get("service","ECS"),row.get("resource_type","cloudservers"),row.get("region",region),row["id"])
            if not row["id"] or ident in seen:
                result["status"]=500;result["message"]="模拟一致性检查失败，拒绝提交";return result
            seen.add(ident);total.append(row)
        if not next_marker:break
        current=next_marker;page_number+=1
        if page_number>200:
            result["status"]=500;result["message"]="模拟分页超过上限";return result
    result["normalized"]=total
    result["message"]=f"模拟全量采集通过：{len(total)} 项，{page_number} 页；仅预览，不写入数据库" if total else "模拟空清单：检查记录器和权限，原台账不修改"
    return result
