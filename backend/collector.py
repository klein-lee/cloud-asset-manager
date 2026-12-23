"""Huawei Cloud read-only collector. Keep SDK imports lazy for offline tests."""
import os
import re

def asdict(obj):
    if isinstance(obj, dict):
        return obj
    return obj.to_dict() if hasattr(obj, "to_dict") else {}

# Huawei SDK's to_dict() can retain models inside nested dictionaries, and
# generated Python field names do not always spell wire keys intuitively.
# Only ECS/EVS use this wire conversion; keep Config's existing asdict contract.
def wire_value(obj):
    if isinstance(obj, dict):
        return {key: wire_value(value) for key, value in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [wire_value(value) for value in obj]
    attributes = getattr(obj, "attribute_map", None)
    if isinstance(attributes, dict) and attributes:
        return {wire: wire_value(getattr(obj, field, None))
                for field, wire in attributes.items()}
    if hasattr(obj, "to_dict"):
        return wire_value(obj.to_dict())
    return obj

def wire_dict(obj):
    result = wire_value(obj)
    return result if isinstance(result, dict) else {}

def pick(d, *names, default=None):
    for name in names:
        if name in d and d[name] is not None:
            return d[name]
    # Supports both the REST spelling and generated SDK spelling, including
    # os_ext_ip_stype / os_extended_volumesvolumes_attached.
    normalized = {re.sub(r"[^a-z0-9]", "", str(name).lower()) for name in names}
    for key, value in d.items():
        if value is not None and re.sub(r"[^a-z0-9]", "", str(key).lower()) in normalized:
            return value
    return default

def number(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None

def tidy_number(v):
    return int(v) if v is not None and float(v).is_integer() else v

def normalize(raw):
    s = wire_dict(raw)
    f = wire_dict(s.get("flavor"))
    meta = s.get("metadata") or {}
    priv, pub = [], []
    for addresses in (s.get("addresses") or {}).values():
        for address in addresses or []:
            a = wire_dict(address)
            ip = a.get("addr")
            kind = str(pick(a, "OS-EXT-IPS:type", "os_ext_ips_type", "type", default="")).lower().strip()
            if ip and kind == "fixed" and ip not in priv:
                priv.append(ip)
            elif ip and kind == "floating" and ip not in pub:
                pub.append(ip)
    ram = number(f.get("ram"))
    gpu = f.get("gpus") or []
    if isinstance(gpu, list):
        gpu = "; ".join(str(g) if not isinstance(g, dict) else " ".join(str(v) for v in g.values() if v is not None) for g in gpu)
    return {
        "id": str(s.get("id") or ""), "name": str(s.get("name") or ""),
        "status": str(s.get("status") or "UNKNOWN"), "flavor": str(pick(f, "name", "id", default="")),
        "cpu": tidy_number(number(f.get("vcpus"))), "ram": tidy_number(ram / 1024 if ram is not None else None),
        "os": str(meta.get("image_name") or ""), "os_type": str(meta.get("os_type") or ""),
        "private_ip": ", ".join(priv), "public_ip": ", ".join(pub),
        "created_at": s.get("created") or "", "gpu": str(gpu or ""),
        "vpc": str(meta.get("vpc_id") or ""), "system_disk": None, "data_disk": None,
        "enterprise_project_id": s.get("enterprise_project_id") or "",
    }

def clients(ak, sk, region):
    from huaweicloudsdkcore.auth.credentials import BasicCredentials
    from huaweicloudsdkcore.http.http_config import HttpConfig
    from huaweicloudsdkecs.v2 import EcsClient
    from huaweicloudsdkecs.v2.region.ecs_region import EcsRegion
    conf = HttpConfig.get_default_config()
    conf.timeout = 30
    # Region and endpoint use SDK's official region map, never arbitrary caller-provided URLs.
    credentials = BasicCredentials(ak, sk)
    ecs = EcsClient.new_builder().with_credentials(credentials).with_region(EcsRegion.value_of(region)).with_http_config(conf).build()
    return ecs, credentials, conf

def test_connection(ak, sk, region):
    from huaweicloudsdkecs.v2 import ListServersDetailsRequest
    ecs, _, _ = clients(ak, sk, region)
    ecs.list_servers_details(ListServersDetailsRequest(limit=1))

class DiskDataError(ValueError):
    """An invalid or incomplete cloud disk attachment, with safe details."""


class DiskCollectionError(RuntimeError):
    """Safe summary of primary and fallback read failures."""


def disk_error_detail(exc):
    if isinstance(exc, (DiskDataError, DiskCollectionError)):
        return str(exc)
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and 100 <= status <= 599:
        return f"{type(exc).__name__} (HTTP {status})"
    # SDK error messages may contain sensitive request context.
    return type(exc).__name__


def disk_totals(volumes, fetch_size=None):
    """Return exact totals, or raise on incomplete/ambiguous data."""
    if not isinstance(volumes, list) or not volumes:
        raise DiskDataError("挂载磁盘列表为空或缺失")
    system = data = systems = 0
    seen = set()
    for raw in volumes:
        vol = wire_dict(raw)
        vid = pick(vol, "volumeId", "id")
        if not vid or vid in seen:
            raise DiskDataError("磁盘 ID 缺失或重复")
        seen.add(vid)
        boot = pick(vol, "bootIndex", "boot_index")
        # Some SCSI data disks expose JSON null instead of a numeric bootIndex.
        # Accept null provisionally as data only when this complete attachment
        # list ultimately contains exactly one explicitly identified system disk.
        if boot is not None and not re.fullmatch(r"-?\d+", str(boot)):
            raise DiskDataError("磁盘启动顺序字段格式异常")
        size = pick(vol, "size")
        if size is None and fetch_size is not None:
            size = fetch_size(vid)
        if not re.fullmatch(r"\d+", str(size)) or int(size) <= 0:
            raise DiskDataError("磁盘容量缺失或无效")
        if boot is not None and int(boot) == 0:
            system += int(size)
            systems += 1
        else:
            data += int(size)
    if systems != 1:
        raise DiskDataError("无法确认唯一系统盘（bootIndex=0）")
    return system, data

def collect_disks(ecs, raw, evs):
    # Official ECS attachment details return both size (GiB) and bootIndex;
    # one request per instance. Fall back to the existing EVS detail lookup.
    try:
        from huaweicloudsdkecs.v2 import ListServerBlockDevicesRequest
        response = ecs.list_server_block_devices(
            ListServerBlockDevicesRequest(server_id=wire_dict(raw)["id"]))
        attachments = pick(wire_dict(response), "volumeAttachments", "volume_attachments")
        return disk_totals(attachments)
    except Exception as primary:
        primary_reason = disk_error_detail(primary)
        if evs is None:
            raise DiskCollectionError(f"ECS 挂载磁盘详情：{primary_reason}；EVS 客户端不可用") from None
        try:
            from huaweicloudsdkevs.v2 import ShowVolumeRequest
            volumes = pick(wire_dict(raw), "os-extended-volumes:volumes_attached",
                           "os_extended_volumes_volumes_attached", "volumes_attached")
            def fetch_size(vid):
                response = evs.show_volume(ShowVolumeRequest(volume_id=vid))
                return wire_dict(wire_dict(response).get("volume")).get("size")
            return disk_totals(volumes, fetch_size)
        except Exception as fallback:
            raise DiskCollectionError(
                f"ECS 挂载磁盘详情：{primary_reason}；EVS 备用查询：{disk_error_detail(fallback)}"
            ) from None

def collect(ak, sk, region):
    from huaweicloudsdkecs.v2 import ListServersDetailsRequest
    ecs, credentials, conf = clients(ak, sk, region)
    seen, results = set(), []
    marker = None
    expected_count = None
    evs = None
    warnings = []
    disks_enabled = os.getenv("COLLECT_DISKS", "true").lower() == "true"
    if disks_enabled:
        try:
            from huaweicloudsdkevs.v2 import EvsClient
            from huaweicloudsdkevs.v2.region.evs_region import EvsRegion
            evs = EvsClient.new_builder().with_credentials(credentials).with_region(EvsRegion.value_of(region)).with_http_config(conf).build()
        except Exception:
            # ECS attachment collection still works without EVS.
            evs = None
    for _ in range(10000):
        req = ListServersDetailsRequest(limit=100, marker=marker)
        response = ecs.list_servers_details(req)
        servers = response.servers
        if not isinstance(servers, list):
            raise RuntimeError("ECS 列表响应无有效实例数组，拒绝覆盖台账")
        if expected_count is None:
            expected_count = getattr(response, "count", None)
        if not servers:
            break
        for raw in servers:
            item = normalize(raw)
            if not item["id"] or item["id"] in seen:
                raise RuntimeError("分页返回缺失或重复实例 ID，拒绝覆盖台账")
            seen.add(item["id"])
            if not item["private_ip"]:
                msg = f"{region}: 部分 ECS 未返回可识别的私网地址，请核对 ECS 网络信息"
                if msg not in warnings:
                    warnings.append(msg)
            if disks_enabled:
                try:
                    item["system_disk"], item["data_disk"] = collect_disks(ecs, raw, evs)
                except Exception as exc:
                    name = " ".join((item["name"] or item["id"]).split())
                    warnings.append(
                        f"{region}: {name} 磁盘采集失败（{disk_error_detail(exc)}），未知容量保留为空"
                    )
            results.append(item)
        marker = str(results[-1]["id"])
        if len(servers) < 100:
            break
    else:
        raise RuntimeError("分页超出安全限制")
    # Count is a consistency guard, where the API supplies a meaningful total.
    if expected_count is not None and expected_count != len(results):
        raise RuntimeError("API 计数与完整列表数量不一致，拒绝覆盖台账")
    return results, warnings
