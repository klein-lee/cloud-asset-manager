import json
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
from backend import inventory, product_details as d

def raw(provider,kind,id="test-01",**props):
    return {"provider":provider,"type":kind,"id":id,"name":"sample","project_id":"project-01",
            "region_id":"cn-east-3","properties":props,"state":"Normal"}

class DetailsTests(unittest.TestCase):
    def test_rds_native_nested_and_secret_exclusion(self):
        row=inventory.normalize(raw("rds","instances"))
        payload={"id":row["id"],"status":"ACTIVE","datastore":{"type":"MySQL","version":"8.0"},
                 "volume":{"type":"CLOUDSSD","size":200},"private_ips":["10.0.0.1","10.0.0.2"],
                 "port":3306,"type":"Ha","flavor_ref":"rds.test","db_user_name":"root","password":"not-for-storage"}
        with patch.object(d,"sdk_detail",return_value=payload) as sdk:
            result=inventory.enrich_one("fake","fake",row,lambda a:self.fail("unnecessary Config detail"))
        self.assertEqual(result["properties"]["engine"],"MySQL")
        self.assertEqual(result["properties"]["storage_size"],"200")
        self.assertEqual(result["private_ip"],"10.0.0.1; 10.0.0.2")
        self.assertEqual(result["properties"]["service_status"],"ACTIVE")
        self.assertEqual(result["detail_source"],"RDS API")
        self.assertEqual(result["detail_state"],"available")
        self.assertNotIn("not-for-storage",json.dumps(result))
        self.assertEqual(sdk.call_args.args[2]["cloud_project_id"],"project-01")

    def test_camel_case_nested_fields_and_false_zero(self):
        row=inventory.normalize(raw("evs","volumes",volumeType="SSD",size=100,
                                    attachments=[{"serverId":"a","device":"/dev/sdb","password":"secret"}],
                                    encrypted=False))
        self.assertEqual(row["properties"]["volume_type"],"SSD")
        self.assertEqual(row["properties"]["attached_server"],"a")
        self.assertEqual(row["properties"]["encrypted"],"False")
        self.assertEqual(d.extract("OBS",{"objectNumber":0})["object_count"],"0")
        self.assertNotIn("secret",json.dumps(row))

    def test_config_detail_without_native_query(self):
        row=inventory.normalize(raw("hss","hosts"))
        result=inventory.enrich_one("fake","fake",row,lambda r:{"hostName":"host1","protectStatus":"protected","privateIp":"10.0.0.1","agentStatus":"online"})
        self.assertEqual(result["properties"]["protection"],"protected")
        self.assertEqual(result["detail_source"],"Config 详情")

    def test_native_permission_failure_keeps_list_and_fallback_metadata(self):
        row=inventory.normalize(raw("rds","instances",engine="MySQL"))
        class Denied(Exception):
            status_code=403
        with patch.object(d,"sdk_detail",side_effect=Denied("AK-SK should not leak")):
            result=inventory.enrich_one("fake","fake",row,lambda r:{"datastore":{"version":"8.0"},"privateIps":["10.0.0.8"]})
        self.assertEqual(result["properties"]["engine"],"MySQL")
        self.assertEqual(result["properties"]["engine_version"],"8.0")
        self.assertIn("HTTP 403",result["detail_error"])
        self.assertNotIn("AK-SK",json.dumps(result))
        self.assertEqual(result["detail_state"],"partial")

    def test_vpc_permission_failure_names_query(self):
        row=inventory.normalize(raw("vpc","subnets",cidr="10.0.0.0/24"))
        class Denied(Exception):
            status_code=403
        with patch.object(d,"sdk_detail",side_effect=Denied("secret-bearing error")):
            result=inventory.enrich_one("fake","fake",row,lambda r:{"cidr":"10.0.0.0/24"})
        self.assertIn("show_subnet",result["detail_error"])
        self.assertIn("HTTP 403",result["detail_error"])
        self.assertNotIn("secret-bearing error",json.dumps(result))
        self.assertEqual(result["detail_state"],"partial")

    def test_unknown_product_no_property_still_kept(self):
        row=inventory.normalize(raw("newcloud","objects"))
        result=inventory.enrich_one("fake","fake",row,lambda r:{"unknownSecret":"bad"})
        self.assertEqual(result["detail_state"],"limited")
        self.assertEqual(result["properties"],{})
        self.assertEqual(result["id"],"test-01")

    def test_obs_capacity_console_format_preserves_raw(self):
        cases=[
            ("21,578,743,168 B","20.10 GB"),
            ("183,975,145 B","175.45 MB"),
            ("20,592,640,131 B","19.18 GB"),
            ("1,735,859,883 B","1.62 GB"),
            ("3,225,497,334,509 B","2.93 TB"),
            ("94,375,958,678 B","87.89 GB"),
            ("0 B","0 B"),("1023 B","1023 B"),("1024 B","1.00 KB"),
            ("1,048,576 B","1.00 MB"),("1.62 GB","1.62 GB"),("",""),
            ("100","100"),("1,2 B","1,2 B"),("1152921504606846976 B","1.00 EB")]
        for raw_value,expected in cases:
            with self.subTest(raw=raw_value):
                row={"properties":{"used_capacity":raw_value}}
                self.assertEqual(d.display_field_value(row,"OBS","used_capacity"),expected)
                self.assertEqual(d.field_value(row,"used_capacity"),raw_value)
                self.assertEqual(d.display_field_value(row,"CBR","used_capacity"),raw_value)
        self.assertIsNone(d.format_obs_capacity(None))

    def test_frontend_schema_matches_backend_and_subtypes(self):
        js=Path(__file__).resolve().parents[1]/"frontend"/"resource-schema.js"
        obj=json.loads(js.read_text().removeprefix("const RESOURCE_SCHEMA = ").strip().removesuffix(";"))
        self.assertEqual(set(obj["products"]),set(d.SCHEMA["products"]))
        for p,fs in obj["products"].items():
            self.assertEqual(fs,[{k:v for k,v in f.items() if k!="paths"} for f in d.product_fields(p)])
        self.assertEqual(obj["subtypes"],d.SCHEMA["subtypes"])
        self.assertIn("gateway_ip",{f["key"] for f in d.product_fields("VPC","subnets",True)})
        self.assertIn("protocol",{f["key"] for f in d.product_fields("ELB","listeners",True)})
        self.assertNotIn("system_disk",{f["key"] for f in d.product_fields("RDS")})

    def test_product_adapter_mapping(self):
        self.assertEqual(d.direct_adapter("RDS","instances")[3],"ListInstancesRequest")
        self.assertEqual(d.direct_adapter("VPC","securityGroups")[3],"ShowSecurityGroupRequest")
        self.assertEqual(d.direct_adapter("EIP","bandwidths")[3],"ShowBandwidthRequest")
        self.assertIsNone(d.direct_adapter("HSS","hosts"))

if __name__=="__main__":unittest.main()
