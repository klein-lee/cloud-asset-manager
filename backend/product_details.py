"""Read-only per-product enrichment; only explicitly mapped operational metadata is retained."""
import json
import re
import importlib
from pathlib import Path
from .collector import wire_dict, wire_value

SCHEMA = json.loads(Path(__file__).with_name("resource_schema.json").read_text(encoding="utf-8"))

def key_token(v):
    return re.sub(r"[^a-z0-9]", "", str(v).lower())

def product_fields(product, resource_type="", table=False):
    fields = SCHEMA["products"].get(product, SCHEMA["products"]["OTHER"])
    if not table:
        return fields
    keys = SCHEMA["subtypes"].get(product, {}).get(key_token(resource_type))
    if keys:
        by_key = {f["key"]:f for f in fields}
        return [by_key[k] for k in keys]
    return [f for f in fields if f["table"]]

def path_values(obj, path):
    if isinstance(obj, (tuple,list)):
        return [v for x in obj for v in path_values(x,path)]
    if not path:
        return [obj] if isinstance(obj,(str,int,float,bool)) else []
    if not isinstance(obj,dict):
        return []
    part,*rest=path
    if part in obj:
        return path_values(obj[part],rest)
    wanted=key_token(part)
    # Match only reviewed paths, allowing snake_case / camelCase variants.
    return next((path_values(v,rest) for k,v in obj.items() if key_token(k)==wanted), [])

def scalar(v):
    if v is None or not isinstance(v,(str,int,float,bool)):
        return ""
    s=str(v).strip()
    # No URL credentials, signed query strings, multiline configuration or PEM material.
    if "-----BEGIN " in s or "\n" in s or "\r" in s or re.search(r"(?i)(authorization:|[?&](?:token|signature|accesskey|password|credential|secret)=|://[^/\s]+:[^/\s]+@)",s):
        return ""
    return s[:500]

def extract(product, properties):
    raw=wire_value(properties)
    if not isinstance(raw,dict):
        return {}
    result={}
    for field in product_fields(product):
        for path in field["paths"]:
            values=list(dict.fromkeys(s for v in path_values(raw,path.split(".")) if (s:=scalar(v))))
            if values:
                result[field["key"]]="; ".join(values)[:500]
                break
    return result

def field_value(row,key):
    p=row.get("properties") or {}
    v=row.get(key) if row.get("source")=="ecs" else p.get(key)
    if v is None or v=="":
        v=p.get(key,row.get(key))
    return v if v is not None else ""

def format_obs_capacity(value):
    """Display explicit byte counts using the console's 1024-based units.

    Keep preformatted or unitless Config values intact; their units may differ.
    Integer arithmetic avoids precision loss for large buckets.
    """
    match=re.fullmatch(r"([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)\s*[Bb]",str(value).strip())
    if not match:
        return value
    size=int(match.group(1).replace(",",""))
    units=("B","KB","MB","GB","TB","PB","EB")
    index=0
    divisor=1
    while index<len(units)-1 and size>=divisor*1024:
        index+=1
        divisor*=1024
    if index==0:
        return f"{size} B"
    scaled=(size*100+divisor//2)//divisor
    return f"{scaled//100}.{scaled%100:02d} {units[index]}"

def display_field_value(row,product,key):
    value=field_value(row,key)
    return format_obs_capacity(value) if product=="OBS" and key=="used_capacity" else value

class DetailReadError(RuntimeError):
    pass

def safe_reason(exc):
    if isinstance(exc,DetailReadError):
        return str(exc)
    status=getattr(exc,"status_code",None)
    if isinstance(status,int) and 100<=status<=599:
        return f"HTTP {status}"
    return type(exc).__name__

# Explicit SDK request allowlist. No resource data can select an arbitrary method or endpoint.
# tuple: SDK family, version, client class prefix, request class, method, request ID parameter, response field.
DIRECT = {
 ("RDS","instances"):("rds","v3","Rds","ListInstancesRequest","list_instances","id","instances"),
 ("EVS","volumes"):("evs","v2","Evs","ShowVolumeRequest","show_volume","volume_id","volume"),
 ("VPC","vpcs"):("vpc","v3","Vpc","ShowVpcRequest","show_vpc","vpc_id","vpc"),
 ("VPC","subnets"):("vpc","v2","Vpc","ShowSubnetRequest","show_subnet","subnet_id","subnet"),
 ("VPC","securitygroups"):("vpc","v3","Vpc","ShowSecurityGroupRequest","show_security_group","security_group_id","security_group"),
 ("EIP","publicips"):("eip","v2","Eip","ShowPublicipRequest","show_publicip","publicip_id","publicip"),
 ("EIP","bandwidths"):("eip","v2","Eip","ShowBandwidthRequest","show_bandwidth","bandwidth_id","bandwidth"),
 ("EIP","eips"):("eip","v2","Eip","ShowPublicipRequest","show_publicip","publicip_id","publicip"),
 ("EIP","floatingips"):("eip","v2","Eip","ShowPublicipRequest","show_publicip","publicip_id","publicip"),
 ("ELB","loadbalancers"):("elb","v3","Elb","ShowLoadBalancerRequest","show_load_balancer","loadbalancer_id","loadbalancer"),
 ("ELB","listeners"):("elb","v3","Elb","ShowListenerRequest","show_listener","listener_id","listener"),
 ("ELB","pools"):("elb","v3","Elb","ShowPoolRequest","show_pool","pool_id","pool"),
 ("ELB","healthmonitors"):("elb","v3","Elb","ShowHealthMonitorRequest","show_health_monitor","healthmonitor_id","healthmonitor"),
 ("CBR","vaults"):("cbr","v1","Cbr","ShowVaultRequest","show_vault","vault_id","vault"),
 ("NAT","natgateways"):("nat","v2","Nat","ShowNatGatewayRequest","show_nat_gateway","nat_gateway_id","nat_gateway"),
 ("WAF","hosts"):("waf","v1","Waf","ShowHostRequest","show_host","instance_id",""),
 ("IMS","images"):("ims","v2","Ims","ListImagesRequest","list_images","id","images"),
}
def direct_adapter(product,kind):
    token=key_token(kind)
    if (product,token) in DIRECT:
        return DIRECT[(product,token)]
    # Accept singular aliases (Config versions may use either spelling).
    return DIRECT.get((product,token+"s"))

def sdk_detail(ak,sk,row,adapter):
    family,version,prefix,request_name,method,id_arg,response_field=adapter
    from huaweicloudsdkcore.auth.credentials import BasicCredentials
    from huaweicloudsdkcore.http.http_config import HttpConfig
    if not row.get("cloud_project_id") or row["region"]=="global":
        raise DetailReadError("缺少区域项目 ID")
    sdk=importlib.import_module(f"huaweicloudsdk{family}.{version}")
    reg=importlib.import_module(f"huaweicloudsdk{family}.{version}.region.{family}_region")
    conf=HttpConfig.get_default_config()
    conf.timeout=15
    creds=BasicCredentials(ak,sk,row["cloud_project_id"])
    client=getattr(sdk,prefix+"Client").new_builder().with_credentials(creds).with_region(
        getattr(reg,prefix+"Region").value_of(row["region"])).with_http_config(conf).build()
    args={id_arg:row["id"]}
    if method=="list_instances": args["limit"]=1
    response=getattr(client,method)(getattr(sdk,request_name)(**args))
    result=wire_dict(response);result=result.get(response_field) if response_field else result
    if isinstance(result,list):
        result=next((v for v in result if str(wire_dict(v).get("id"))==row["id"]),None)
    result=wire_dict(result)
    if not result or str(result.get("id"))!=row["id"]:
        raise DetailReadError("产品接口资源 ID 不匹配或未返回")
    return result

def obs_detail(ak,sk,row):
    # OBS only reads bucket metadata/statistics; no object listing/download.
    from obs import ObsClient
    region=row["region"]
    if not re.fullmatch(r"[a-z]{2}(?:-[a-z0-9]+)+-\d+",region):
        raise DetailReadError("OBS 未返回可用的区域 ID")
    name=row["name"]
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]",name):
        raise DetailReadError("OBS 桶名不符合查询要求")
    client=ObsClient(access_key_id=ak,secret_access_key=sk,server=f"https://obs.{region}.myhuaweicloud.com",timeout=15,max_retry_count=0)
    data={};errors=[]
    for method,mapping in (
        ("getBucketStoragePolicy",{"storage_class":"storageClass"}),
        ("getBucketStorageInfo",{"used_capacity":"size","object_count":"objectNumber"}),
        ("getBucketLocation",{"location":"location"}),
    ):
        try:
            response=getattr(client,method)(name)
            if not 200<=response.status<300:
                errors.append(f"{method}: HTTP {int(response.status)}")
                continue
            for key,attr in mapping.items():
                value=getattr(response.body,attr,None)
                if value is not None:
                    data[key]=f"{int(value):,} B" if key=="used_capacity" and str(value).isdigit() else value
        except Exception as exc:
            errors.append(f"{method}: {safe_reason(exc)}")
    if not data:
        raise DetailReadError("；".join(errors) or "OBS 未返回桶属性")
    return data,errors

def rms_detail(client,row):
    # The existing RMS SDK exposes the same Config resource-detail operation.
    from huaweicloudsdkrms.v1 import ShowResourceByIdRequest
    result=wire_dict(client.show_resource_by_id(ShowResourceByIdRequest(
        provider=row["service"].lower(),type=row["resource_type"],resource_id=row["id"])))
    if isinstance(result.get("resource"),dict):result=result["resource"]
    if str(result.get("id"))!=row["id"] or str(result.get("provider","")).upper()!=row["service"] or str(result.get("type"))!=row["resource_type"]:
        raise DetailReadError("Config 详情资源标识不匹配")
    for key,expected in (("region_id",row["region"]),("project_id",row.get("cloud_project_id"))):
        actual=result.get(key)
        if actual and expected and str(actual)!=str(expected):
            raise DetailReadError("Config 详情所属区域或项目不匹配")
    return result.get("properties") or {}
