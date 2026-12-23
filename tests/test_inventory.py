"""Regression for additive schema, distinct sources and import safety."""
import tempfile
import json
import unittest
from pathlib import Path
from unittest.mock import patch
import time
import sqlite3
from io import BytesIO
from openpyxl import load_workbook

from test_app import app, AUTH, HEAD, SAMPLE, TestClient, login
from backend import inventory

def raw(provider, kind, res_id, **kwargs):
    return {"id":res_id,"name":res_id,"provider":provider,"type":kind,"region_id":"cn-east-3","project_id":"project1","state":"Normal","provisioning_state":"Succeeded",**kwargs}

class InventoryTests(unittest.TestCase):
    def test_normalize_preserves_unknown_resources_filters_secrets(self):
        a=inventory.normalize(raw("unknownservice","things","new-123",properties={"size":50,"secretKey":"sensitive","password":"sensitive","nested":{"secret":"no"}}))
        self.assertEqual(a["category"],"other")
        self.assertEqual(a["properties"],{"size":"50","spec":"50"})
        self.assertEqual(a["status"],"NORMAL")
    def test_vpc_scope_before_enrichment(self):
        fixtures=[("vpc","vpcs","test"),("vpc","vpc","prod"),
                  ("vpc","securityGroups","sg"),("vpc","subnets","subnet"),
                  ("vpc","routeTables","rt"),("vpc","publicips","ip"),
                  ("vpc","bandwidths","bw"),("elb","listeners","listener")]
        rows=[inventory.normalize(raw(*f)) for f in fixtures]
        with patch.object(inventory,"collect_rms_list",return_value=rows), \
             patch.object(inventory,"enrich_one",side_effect=lambda ak,sk,row,get_detail:row) as enrich:
            scoped=inventory.collect_rms("ak","sk","domain","cn-north-4")
        self.assertEqual({r["id"] for r in scoped},{"test","prod","ip","bw","listener"})
        self.assertEqual({c.args[2]["id"] for c in enrich.call_args_list},{"test","prod","ip","bw","listener"})
        self.assertEqual(inventory.product_key(next(r for r in scoped if r["id"]=="ip")),"EIP")

    def test_vpc_scope_upgrade_preserves_history_and_manual(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(app,"DB",Path(temp)/"assets.db"), TestClient(app.app) as client:
            login(client)
            account=client.post("/api/accounts",headers=HEAD,json={"name":"vpc-test","regions":["cn-east-3"],"ak":"fake","sk":"fake"}).json()
            aid=client.get("/api/state").json()["accounts"][0]["id"]
            sg=inventory.normalize(raw("vpc","securityGroups","default",region_id="cn-north-1"))
            vpc=inventory.normalize(raw("vpc","vpcs","network-1",properties={"cidr":"172.25.0.0/16"}))
            eip=inventory.normalize(raw("vpc","publicips","ip-1"))
            # Simulate a V0.5.2 stored child with manual metadata.
            with app.db() as con:
                con.execute("INSERT INTO inventory(key,source,account_id,identity,cloud,manual,last_seen) VALUES (?,?,?,?,?,?,?)",
                            ("legacy-sg","rms",aid,app.rms_identity(sg),json.dumps(sg),json.dumps({"note":"retain me"}),"legacy-time"))
                original=dict(con.execute("SELECT * FROM inventory WHERE key='legacy-sg'").fetchone())
            self.assertEqual(app.merge_rms(aid,[vpc,eip,sg]),(2,0,0))
            with app.db() as con:
                self.assertEqual(dict(con.execute("SELECT * FROM inventory WHERE key='legacy-sg'").fetchone()),original)
                self.assertEqual({r["id"] for r in app.combined(con)},{"network-1","ip-1"})
            state=client.get("/api/state").json()
            self.assertEqual({r["id"] for r in state["resources"]},{"network-1","ip-1"})
            export=client.get("/api/inventory/export?source=cloud")
            wb=load_workbook(BytesIO(export.content))
            self.assertEqual(wb["全部云资源"].max_row,3)
            self.assertEqual(wb["VPC"].max_row,2)
            self.assertEqual(wb["EIP"].max_row,2)
            headers=[c.value for c in wb["VPC"][1]]
            self.assertIn("网段 CIDR",headers)
            self.assertNotIn("所属 VPC",headers)
            self.assertEqual(app.merge_rms(aid,[eip]),(0,0,1))
            with app.db() as con:
                self.assertEqual(dict(con.execute("SELECT * FROM inventory WHERE key='legacy-sg'").fetchone()),original)
                self.assertNotIn("network-1",{r["id"] for r in app.combined(con)})
                archived=next(r for r in con.execute("SELECT * FROM inventory WHERE retired_at<>''") if json.loads(r["cloud"])["id"]=="network-1")
                self.assertEqual(json.loads(archived["cloud"])["status"],"MISSING")

    def test_obs_capacity_export_without_db_mutation(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(app,"DB",Path(temp)/"assets.db"), TestClient(app.app) as client:
            login(client)
            client.post("/api/accounts",headers=HEAD,json={"name":"obs-test","regions":["cn-east-3"],"ak":"fake","sk":"fake"})
            aid=client.get("/api/state").json()["accounts"][0]["id"]
            bucket=inventory.normalize(raw("obs","buckets","bucket1",properties={"used_capacity":"21,578,743,168 B","object_count":9956}))
            self.assertEqual(app.merge_rms(aid,[bucket]),(1,0,0))
            for query,sheet in (("source=cloud&product=OBS","云产品资产"),("source=cloud","OBS")):
                resp=client.get("/api/inventory/export?"+query)
                self.assertEqual(resp.status_code,200)
                ws=load_workbook(BytesIO(resp.content))[sheet]
                headers=[c.value for c in ws[1]]
                self.assertIn("已用容量",headers)
                self.assertEqual(ws.cell(2,headers.index("已用容量")+1).value,"20.10 GB")
                self.assertIn("清单状态",headers)  # audit export still retains lifecycle metadata
            r=client.get("/api/state").json()["resources"][0]
            self.assertEqual(r["properties"]["used_capacity"],"21,578,743,168 B")

    def test_unified_sync_manual_assets_excel(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(app,"DB",Path(temp)/"assets.db"):
            # Simulate v0.1 data already present before schema upgrade.
            con=sqlite3.connect(app.DB)
            con.execute("CREATE TABLE accounts(id TEXT PRIMARY KEY,name TEXT NOT NULL UNIQUE,regions TEXT NOT NULL,enabled INTEGER NOT NULL,ak TEXT NOT NULL,sk TEXT NOT NULL)")
            con.execute("INSERT INTO accounts VALUES (?,?,?,?,?,?)",("old-id","legacy","[\"cn-east-3\"]",1,app.encrypt("ak"),app.encrypt("sk")))
            con.commit();con.close()
            with TestClient(app.app) as client:
                login(client)
                initial=client.get("/api/state").json()
                self.assertEqual(initial["accounts"][0]["name"],"legacy")
                self.assertFalse(initial["accounts"][0]["rms_enabled"])
                p={"name":"legacy","regions":["cn-east-3"],"rms_enabled":True,"domain_id":"exampledomain","rms_region":"cn-north-4"}
                self.assertEqual(client.patch("/api/accounts/old-id",headers=HEAD,json=p).status_code,200)
                p={"asset_tag":"IDC-01","name":"idc-server","category":"physical","services":"Jenkins","cpu":"32 核","ram":"128 GiB"}
                resp=client.post("/api/manual",headers=HEAD,json=p)
                self.assertEqual(resp.status_code,200,resp.text)
                key=resp.json()["key"]
                self.assertEqual(client.post("/api/manual",headers=HEAD,json=dict(p,asset_tag="idc-01")).status_code,409)
                def sync_fn(rows):
                    with patch("backend.inventory.collect_rms",return_value=rows),patch("backend.collector.collect",return_value=([dict(SAMPLE)],[])):
                        r=client.post("/api/sync",headers=HEAD,json={})
                        self.assertEqual(r.status_code,200,r.text)
                        for _ in range(150):
                            st=client.get("/api/state").json()
                            if st["jobs"][0]["status"]!="RUNNING":
                                return st
                            time.sleep(.01)
                        self.fail("job timeout")
                rms=[inventory.normalize(raw("ecs","cloudservers",SAMPLE["id"])),inventory.normalize(raw("rds","instances","mysql-01",properties={"datastore":{"type":"MySQL","version":"8.0"},"volume":{"size":100},"port":3306})),
                     inventory.normalize(raw("newsvc","noveltype","new-01"))]
                st=sync_fn(rms)
                self.assertEqual(st["jobs"][0]["status"],"SUCCESS")
                self.assertEqual(len(st["resources"]),4)
                with app.db() as con:
                    self.assertEqual(len(app.combined(con)),4) # 1 ECS + 2 RMS + 1 manual
                self.assertEqual(next(r for r in st["resources"] if r["source"]=="manual")["services"],"Jenkins")
                rk=next(r["key"] for r in st["resources"] if r["service"]=="RDS")
                self.assertEqual(client.patch("/api/inventory/"+rk,headers=HEAD,json={"project":"Production"}).status_code,200)
                st=sync_fn(rms)
                self.assertEqual(next(r for r in st["resources"] if r["key"]==rk)["project"],"Production")
                export=client.get("/api/inventory/export?source=cloud&product=RDS")
                self.assertEqual(export.status_code,200)
                ws=load_workbook(BytesIO(export.content)).active
                heads=[c.value for c in ws[1]]
                self.assertIn("数据库引擎",heads)
                self.assertIn("存储容量 (GiB)",heads)
                self.assertNotIn("系统盘",heads)
                self.assertEqual(ws.cell(2,heads.index("数据库引擎")+1).value,"MySQL")
                cloud_export=client.get("/api/inventory/export?source=cloud")
                wb=load_workbook(BytesIO(cloud_export.content))
                self.assertIn("RDS",wb.sheetnames)
                self.assertIn("ECS",wb.sheetnames)
                self.assertNotIn("机房资产",wb.sheetnames)
                # A detail failure must not erase prior metadata or manual ownership.
                partial=[dict(r) for r in rms]
                partial[1]={**partial[1],"properties":{},"detail_state":"partial","detail_error":"HTTP 403"}
                st=sync_fn(partial)
                r=next(r for r in st["resources"] if r["key"]==rk)
                self.assertEqual(r["properties"]["engine"],"MySQL")
                self.assertEqual(r["detail_state"],"stale")
                self.assertEqual(r["project"],"Production")
                self.assertEqual(st["jobs"][0]["status"],"PARTIAL")
                st=sync_fn([])
                self.assertEqual(st["jobs"][0]["status"],"PARTIAL")
                self.assertEqual(next(r for r in st["resources"] if r["key"]==rk)["status"],"NORMAL")
                self.assertEqual(client.put("/api/manual/"+key,headers=HEAD,json=dict(p,status="RETIRED")).status_code,200)
                export=client.get("/api/inventory/export?source=manual")
                self.assertEqual(export.status_code,200)
                wb=load_workbook(BytesIO(export.content));self.assertEqual(wb.active.max_row,2)
                template=client.get("/api/manual/template")
                wb=load_workbook(BytesIO(template.content));ws=wb.active
                ws.append(["IDC-01","existing"]);ws.append(["IDC-02","new-physical"])
                stream=BytesIO();wb.save(stream)
                r=client.post("/api/manual/import",headers=HEAD,content=stream.getvalue())
                self.assertEqual(r.status_code,200,r.text); self.assertEqual(r.json(),{"added":1,"skipped":1})
                st=client.get("/api/state").json()
                r=next(r for r in st["resources"] if r["key"]==key)
                self.assertEqual(r["status"],"RETIRED");self.assertEqual(r["services"],"Jenkins")
                self.assertEqual(len([r for r in st["resources"] if r["source"]=="manual"]),2)

if __name__=="__main__": unittest.main()
