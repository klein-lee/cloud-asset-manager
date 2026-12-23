"""Missing-resource retirement is local, scoped, reversible by genuine discovery."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from io import BytesIO
from openpyxl import load_workbook
from test_app import app, HEAD, SAMPLE, TestClient, login
from test_inventory import raw
from backend import inventory

class RetirementTests(unittest.TestCase):
    def test_replaced_ecs_and_delayed_config(self):
        with tempfile.TemporaryDirectory() as td, patch.object(app,"DB",Path(td)/"assets.db"), TestClient(app.app) as c:
            login(c)
            for name in ("first","second"):
                self.assertEqual(c.post("/api/accounts",headers=HEAD,json={"name":name,"regions":["cn-east-3"],"ak":"fake","sk":"fake"}).status_code,200)
            aid,bid=[a["id"] for a in c.get("/api/state").json()["accounts"]]
            region="cn-east-3"
            old={**SAMPLE,"id":"old","name":"replacement-node","private_ip":"10.0.0.4"}
            new={**old,"id":"new","private_ip":"10.0.0.57"}
            app.merge_region(aid,region,[old])
            key=c.get("/api/state").json()["assets"][0]["key"]
            self.assertEqual(c.patch("/api/assets/"+key,headers=HEAD,json={"services":"旧业务","note":"retain"}).status_code,200)
            app.merge_region(aid,region,[new])
            # The manual fallback handles legacy visible MISSING records.
            with app.db() as con:
                con.execute("UPDATE assets SET retired_at='' WHERE key=?",(key,))
            app.merge_region(bid,region,[old])
            app.merge_region(aid,"cn-north-4",[old])
            mirror=inventory.normalize(raw("ecs","cloudservers","old",name=old["name"]))
            new_mirror=inventory.normalize(raw("ecs","cloudservers","new",name=new["name"]))
            app.merge_rms(aid,[mirror,new_mirror])
            app.merge_rms(bid,[mirror])
            state=lambda:c.get("/api/state").json()
            nk=next(a["key"] for a in state()["assets"] if a["id"]=="new")
            mk=next(a["key"] for a in state()["resources"] if a["id"]=="old" and a["account_id"]==aid)
            self.assertEqual(c.delete("/api/assets/"+nk,headers=HEAD).status_code,409)
            self.assertEqual(c.delete("/api/inventory/"+mk,headers=HEAD).status_code,409)
            self.assertEqual(c.post("/api/users",headers=HEAD,json={"username":"editor","display_name":"editor","password":"editor-password-123","role":"member","permissions":{"assets":"write","inventory":"write"}}).status_code,200)
            login(c,"editor","editor-password-123")
            self.assertEqual(c.delete("/api/assets/"+key,headers=HEAD).status_code,403)
            self.assertEqual(c.delete("/api/inventory/"+mk,headers=HEAD).status_code,403)
            login(c)
            app.RUN_LOCK.acquire()
            try:self.assertEqual(c.delete("/api/assets/"+key,headers=HEAD).status_code,409)
            finally:app.RUN_LOCK.release()
            self.assertEqual(c.delete("/api/assets/"+key,headers=HEAD).status_code,200)
            self.assertEqual(c.delete("/api/assets/"+key,headers=HEAD).status_code,404)
            self.assertEqual(c.patch("/api/assets/"+key,headers=HEAD,json={"note":"changed"}).status_code,404)
            self.assertEqual(len(state()["assets"]),3)
            self.assertNotIn(mk,[r["key"] for r in state()["resources"]])
            with app.db() as con:
                archived=con.execute("SELECT * FROM assets WHERE key=?",(key,)).fetchone()
                self.assertTrue(archived["retired_at"])
                self.assertEqual(archived["note"],"retain")
                self.assertEqual(archived["services"],"旧业务")
                self.assertNotIn(key,[r["key"] for r in app.combined(con)])
            for url in ["/api/export","/api/inventory/export?source=cloud"]:
                wb=load_workbook(BytesIO(c.get(url).content))
                # Export contains new instance and exactly two other-scope old instances.
                rows=list(wb.worksheets[0].values)
                self.assertEqual(len(rows),4)
                self.assertTrue(any("new" in row for row in rows))
            app.init_db()
            app.merge_rms(aid,[mirror,new_mirror])
            app.merge_region(aid,region,[new])
            self.assertNotIn(key,[a["key"] for a in state()["assets"]])
            self.assertNotIn(mk,[r["key"] for r in state()["resources"]])
            self.assertEqual(app.merge_region(aid,region,[new,old]),(0,1,0))
            restored=next(a for a in state()["assets"] if a["key"]==key)
            self.assertEqual(restored["services"],"旧业务")
            self.assertEqual(restored["status"],"ACTIVE")
            self.assertTrue(any(r["type"]=="恢复" for r in state()["changes"]))
            self.assertTrue(any(r["type"]=="移除" for r in state()["changes"]))

    def test_rms_only_retirement(self):
        with tempfile.TemporaryDirectory() as td, patch.object(app,"DB",Path(td)/"assets.db"), TestClient(app.app) as c:
            login(c)
            c.post("/api/accounts",headers=HEAD,json={"name":"test","regions":["cn-east-3"],"ak":"fake","sk":"fake"})
            state=lambda:c.get("/api/state").json()
            aid=state()["accounts"][0]["id"]
            old=inventory.normalize(raw("obs","buckets","removed"))
            new=inventory.normalize(raw("obs","buckets","remaining"))
            app.merge_rms(aid,[old,new])
            key=next(r["key"] for r in state()["resources"] if r["id"]=="removed")
            self.assertEqual(c.delete("/api/inventory/"+key,headers=HEAD).status_code,409)
            app.merge_rms(aid,[new])
            with app.db() as con:
                con.execute("UPDATE inventory SET retired_at='' WHERE key=?",(key,))
            self.assertEqual(c.delete("/api/inventory/"+key,headers=HEAD).status_code,200)
            self.assertEqual([r["id"] for r in state()["resources"]],["remaining"])
            self.assertEqual(app.merge_rms(aid,[new]),(0,0,0))
            self.assertEqual(app.merge_rms(aid,[{**old,"status":"DELETED"},new]),(0,0,0))
            self.assertEqual([r["id"] for r in state()["resources"]],["remaining"])
            app.merge_rms(aid,[old,new])
            self.assertIn(key,[r["key"] for r in state()["resources"]])

    def test_latest_successful_snapshot_and_anomaly_export(self):
        with tempfile.TemporaryDirectory() as td, patch.object(app,"DB",Path(td)/"assets.db"), TestClient(app.app) as c:
            login(c)
            for name in ("first","second"):
                c.post("/api/accounts",headers=HEAD,json={"name":name,"regions":["cn-east-3"],"ak":"fake","sk":"fake"})
            state=lambda:c.get("/api/state").json()
            aid,bid=[a["id"] for a in state()["accounts"]]
            region="cn-east-3"
            old={**SAMPLE,"id":"old","name":"same-name"}
            new={**old,"id":"new"}
            old_disk=inventory.normalize(raw("evs","volumes","old-disk",name="same-volume"))
            new_disk=inventory.normalize(raw("evs","volumes","new-disk",name="same-volume"))
            old_hss=inventory.normalize(raw("hss","hosts","old-hss"))
            mirror=inventory.normalize(raw("ecs","cloudservers","old"))
            # Different resource still present even if its name resembles the released ECS.
            independent=inventory.normalize(raw("evs","volumes","retained-disk",name="same-name"))
            error={**inventory.normalize(raw("rds","instances","error-db")),"status":"ERROR"}
            detail_error={**inventory.normalize(raw("obs","buckets","error-bucket")),"detail_state":"partial","detail_error":"HTTP 403"}
            limited={**inventory.normalize(raw("obs","buckets","limited-bucket")),"detail_state":"limited"}
            app.merge_region(aid,region,[old]); app.merge_region(bid,region,[old])
            app.merge_rms(aid,[old_disk,old_hss,mirror,independent,error,detail_error,limited])
            app.merge_rms(bid,[old_disk])
            # An empty Config scan is ambiguous (recorder scope/permissions); keep data.
            self.assertEqual(app.merge_rms(aid,[]),(0,0,0))
            self.assertIn("old-disk",{r["id"] for r in state()["resources"]})
            self.assertEqual(app.merge_region(aid,region,[new]),(1,0,1))
            self.assertEqual(app.merge_rms(aid,[new_disk,{**old_hss,"status":"DELETED"},mirror,independent,error,detail_error,limited]),(1,0,2))
            with app.db() as con:
                rows=app.combined(con)
                self.assertEqual({r["id"] for r in rows if r["account_id"]==aid},{"new","new-disk","retained-disk","error-db","error-bucket","limited-bucket"})
                self.assertEqual({r["id"] for r in rows if r["account_id"]==bid},{"old","old-disk"})
                self.assertEqual({r["id"] for r in rows if app.is_anomaly(r)},{"error-db","error-bucket"})
                retired={json.loads(r["cloud"])["id"] for r in con.execute("SELECT cloud FROM inventory WHERE retired_at<>''")}
                self.assertEqual(retired,{"old-disk","old-hss"})
            response=c.get("/api/inventory/export?source=cloud&status=ANOMALY")
            self.assertEqual(response.status_code,200)
            wb=load_workbook(BytesIO(response.content))
            rows=list(wb["全部云资源"].values)
            self.assertEqual(len(rows),3)
            self.assertEqual({r[rows[0].index("资源ID")] for r in rows[1:]},{"error-db","error-bucket"})
            # No repeat retire counts / log storm, archive survives restart.
            app.init_db()
            self.assertEqual(app.merge_region(aid,region,[new]),(0,0,0))
            self.assertEqual(app.merge_rms(aid,[new_disk,{**old_hss,"status":"DELETED"},mirror,independent,error,detail_error,limited]),(0,0,0))
            self.assertEqual(len([r for r in state()["changes"] if r["type"]=="自动移除"]),3)
            app.merge_rms(aid,[new_disk,old_disk,old_hss,mirror,independent,error,detail_error,limited])
            self.assertIn("old-hss",{r["id"] for r in state()["resources"]})
