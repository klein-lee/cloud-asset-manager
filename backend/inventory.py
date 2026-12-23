"""Global Huawei Cloud Config inventory, independent of regional ECS enrichment."""
import json
from .collector import asdict, wire_value
from . import product_details as details
from concurrent.futures import ThreadPoolExecutor
from threading import local

# Unknown providers are preserved in "other", never discarded.
CATEGORIES = {
 "compute": {"ecs","bms","hecs","as","ims","asms","deh","workspace","modelarts"},
 "database": {"rds","gaussdb","gaussdbforopengauss","dds","drs","dws","geminidb","opengauss","taurus"},
 "storage": {"obs","evs","sfs","sfs-turbo","sfsturbo"},
 "network": {"vpc","elb","eip","nat","dns","vpn","dc","vpcep","cc","er","cdn","ga","cfw"},
 "container": {"cce","swr","cci","ucs"},
 "middleware": {"dcs","dms","rocketmq","kafka","rabbitmq","mqs","apig","servicestage","microservice"},
 "security": {"waf","hss","iam","kms","deccs","scm","ccm","ssl","dew","cbh","cse","cts","secMaster","secmaster","dbss","aad","cpts"},
 "backup": {"cbr","csbs","vbs","sdrs"},
 "monitor": {"ces","aom","lts","smn","coc","rms","config"},
}
# Only retain known operational property names. Arbitrary provider payloads
# may contain configuration credentials and must not be stored or exported.
PROPERTY_KEYS = (
 "status","operating_status","provisioning_status","engine","engine_version","db_type","version",
 "flavor","flavor_id","specification","size","volume_size","capacity","storage_size",
 "storage_class","storage_type","bucket_name","vip_address","public_ip_address","private_ip",
 "private_ip_address","ip_address","bandwidth","vpc_id","subnet_id","availability_zone",
 "cluster_type","node_count","instance_type","billing_mode","charging_mode","charge_mode",
 "enabled","protocol","port","domain_name","name","mode","disk_type","replica_count",
)
def category_for(provider):
    return next((c for c,providers in CATEGORIES.items() if provider.lower() in providers),"other")

def product_key(row):
    svc=str(row.get("service") or "OTHER").upper()
    kind=str(row.get("resource_type") or "").lower().replace("_","").replace("-","")
    if svc in ("SCM","CCM","SSL"):return "CCM"
    if svc in ("KMS","DEW"):return "DEW"
    if svc=="VPC" and kind in ("publicip","publicips","eip","eips","floatingip","floatingips","bandwidth","bandwidths"):return "EIP"
    return svc

def in_scope(row):
    """Ledger keeps VPC instances, not their network configuration children.

    Classify first so VPC-provider public IP and bandwidth resources stay in EIP.
    """
    return product_key(row)!="VPC" or details.key_token(row.get("resource_type") or "") in ("vpc","vpcs")

def render_value(v):
    if v is None: return ""
    if isinstance(v, (str,int,float,bool)): return str(v)[:500]
    return "" # do not store unreviewed nested structures

def normalize(raw):
    r=asdict(raw)
    provider=str(r.get("provider") or "").lower()
    resource_type=str(r.get("type") or "")
    res_id=str(r.get("id") or "")
    region=str(r.get("region_id") or "global")
    if not res_id or not provider or not resource_type:
        raise RuntimeError("RMS returned an incomplete resource identity")
    props=r.get("properties") or {}
    if not isinstance(props,dict): props={}
    summary={k:details.scalar(props[k]) for k in PROPERTY_KEYS if k in props and details.scalar(props[k])}
    product=product_key({"service":provider,"resource_type":resource_type})
    summary.update(details.extract(product,props))
    state=str(r.get("state") or "")
    provisioning=str(r.get("provisioning_state") or "")
    # Config's resource state is lifecycle, not server running state.
    status="DELETED" if state.lower()=="deleted" else "ERROR" if provisioning.lower()=="failed" else "NORMAL" if state.lower()=="normal" else "UNKNOWN"
    return {
        "id":res_id,"name":str(r.get("name") or res_id),"service":provider.upper(),
        "resource_type":resource_type,"category":category_for(provider),"region":region,
        "cloud_project_id":str(r.get("project_id") or ""),"enterprise_project_id":str(r.get("ep_id") or ""),
        "enterprise_project":str(r.get("ep_name") or ""),"status":status,"provisioning":provisioning,
        "created_at":str(r.get("created") or ""),"cloud_updated":str(r.get("updated") or ""),
        "private_ip":summary.get("private_ip") or summary.get("private_ip_address") or summary.get("vip_address",""),
        "public_ip":summary.get("public_ip") or summary.get("public_ip_address",""),"spec":summary.get("flavor") or summary.get("specification") or summary.get("size") or "",
        "properties":summary,
        "detail_source":"Config 清单" if summary else "",
    }

def rms_client(ak, sk, domain_id, home_region, timeout=30):
    from huaweicloudsdkcore.auth.credentials import GlobalCredentials
    from huaweicloudsdkcore.http.http_config import HttpConfig
    from huaweicloudsdkrms.v1 import RmsClient
    from huaweicloudsdkrms.v1.region.rms_region import RmsRegion
    conf=HttpConfig.get_default_config()
    conf.timeout=timeout
    creds=GlobalCredentials(ak,sk,domain_id)
    return RmsClient.new_builder().with_credentials(creds).with_region(RmsRegion.value_of(home_region)).with_http_config(conf).build()

def test_rms(ak,sk,domain_id,home_region):
    from huaweicloudsdkrms.v1 import ListAllResourcesRequest
    rms_client(ak,sk,domain_id,home_region).list_all_resources(ListAllResourcesRequest(limit=1))

def collect_rms_list(ak,sk,domain_id,home_region):
    from huaweicloudsdkrms.v1 import ListAllResourcesRequest
    client=rms_client(ak,sk,domain_id,home_region)
    seen=set(); markers=set(); marker=None; results=[]
    for _ in range(10000):
        res=asdict(client.list_all_resources(ListAllResourcesRequest(limit=200,marker=marker)))
        raw=res.get("resources")
        page=asdict(res.get("page_info"))
        if not isinstance(raw,list) or not isinstance(page,dict) or "next_marker" not in page:
            # Some SDK responses omit null next_marker; current_count still establishes page metadata.
            if not isinstance(raw,list) or "current_count" not in page:
                raise RuntimeError("Invalid RMS pagination response")
        if page.get("current_count") is not None and int(page["current_count"])!=len(raw):
            raise RuntimeError("RMS current_count mismatch")
        for r in raw:
            i=normalize(r)
            ident=(i["service"],i["resource_type"],i["region"],i["cloud_project_id"],i["id"])
            if ident in seen: raise RuntimeError("Duplicate RMS resource")
            seen.add(ident);results.append(i)
        marker=page.get("next_marker")
        if not marker: return results
        if marker in markers or not raw: raise RuntimeError("RMS pagination did not progress")
        markers.add(marker)
    raise RuntimeError("RMS pagination limit exceeded")

def enrich_one(ak,sk,row,rms_get):
    if row["service"]=="ECS" and row["resource_type"].lower()=="cloudservers":
        return row  # Regional ECS detailed collector remains authoritative.
    product=product_key(row)
    values=dict(row.get("properties") or {})
    origins=[]
    errors=[]
    adapter=details.direct_adapter(product,row["resource_type"])
    native=False
    if adapter or (product=="OBS" and details.key_token(row["resource_type"]) in ("bucket","buckets")):
        try:
            if product=="OBS":
                raw,obs_errors=details.obs_detail(ak,sk,row)
                errors.extend(obs_errors)
            else:
                raw=details.sdk_detail(ak,sk,row,adapter)
            fields=details.extract(product,raw)
            if fields:
                values.update(fields)
                origins.append(product+" API")
                native=True
        except Exception as exc:
            errors.append(product+" API"+(" "+adapter[4] if product=="VPC" and adapter else "")+"："+details.safe_reason(exc))
    if not native:
        try:
            raw=rms_get(row)
            fields=details.extract(product,raw)
            if fields:
                values.update(fields)
                origins.append("Config 详情")
        except Exception as exc:
            errors.append("Config 详情："+details.safe_reason(exc))
    row["properties"]=values
    if values.get("private_ip"):row["private_ip"]=values["private_ip"]
    if values.get("public_ip"):row["public_ip"]=values["public_ip"]
    if values.get("flavor"):row["spec"]=values["flavor"]
    row["detail_source"]=" / ".join(origins) or ("Config 清单" if values else "Config 仅资源标识")
    usable=any(values.get(f["key"]) not in (None,"") for f in details.product_fields(product))
    row["detail_state"]="partial" if errors else "available" if usable else "limited"
    if errors:row["detail_error"]="；".join(errors)[:500]
    return row

def collect_rms(ak,sk,domain_id,home_region):
    # Validate the complete paginated Config response before narrowing the ledger.
    rows=[r for r in collect_rms_list(ak,sk,domain_id,home_region) if in_scope(r)]
    if not rows:return rows
    tls=local()
    def get_detail(row):
        if not hasattr(tls,"client"):
            tls.client=rms_client(ak,sk,domain_id,home_region,timeout=15)
        return details.rms_detail(tls.client,row)
    def task(row):
        if row.get("status")=="DELETED": return row
        try:
            return enrich_one(ak,sk,row,get_detail)
        except Exception as exc:
            return {**row,"detail_state":"partial","detail_error":"详情处理："+details.safe_reason(exc)}
    # Limit parallelism to reduce API pressure and leave inventory ordering deterministic.
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(task,rows))
