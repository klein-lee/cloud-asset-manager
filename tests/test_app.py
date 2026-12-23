import os
import tempfile
import time
import unittest
from unittest.mock import patch
from cryptography.fernet import Fernet

temp = tempfile.TemporaryDirectory()
os.environ.update(ASSET_DATA_DIR=temp.name, ASSET_ADMIN_USER="admin",
                  ASSET_ADMIN_PASSWORD="test-password-123456", ASSET_ENCRYPTION_KEY=Fernet.generate_key().decode())
from fastapi.testclient import TestClient
from backend import app, collector
from openpyxl import load_workbook
from io import BytesIO

SAMPLE = {"id": "instance-1", "name": "demo-node", "status": "ACTIVE", "cpu": 4, "ram": 16, "os":"Ubuntu", "private_ip":"10.0.0.1"}
HEAD = {"X-Asset-Request":"1"}
AUTH = ("admin", "test-password-123456")

def login(client, username=AUTH[0], password=AUTH[1]):
    r=client.post("/api/auth/login",headers=HEAD,json={"username":username,"password":password})
    assert r.status_code==200,r.text
    return r.json()["user"]

class AssetTests(unittest.TestCase):
    def test_daily_schedule_saved_and_durable(self):
        from datetime import datetime, timezone
        from pathlib import Path
        class Clock(datetime):
            @classmethod
            def now(cls, zone=timezone.utc):
                return datetime(2026,12,20,1,0,1,tzinfo=timezone.utc).astimezone(zone)
        with tempfile.TemporaryDirectory() as td, patch.object(app,"DB",Path(td)/"assets.db"), TestClient(app.app) as client:
            login(client)
            self.assertEqual(client.get("/api/state").json()["settings"]["schedule_mode"],"interval")
            self.assertEqual(client.put("/api/settings",headers=HEAD,json={"schedule_mode":"daily","daily_time":"24:00","interval":24}).status_code,422)
            self.assertEqual(client.put("/api/settings",headers=HEAD,json={"schedule_mode":"interval","interval":0}).status_code,400)
            self.assertEqual(client.put("/api/settings",headers=HEAD,json={"schedule_mode":"daily","daily_time":"09:00","interval":24}).status_code,200)
            settings=client.get("/api/state").json()["settings"]
            self.assertEqual(settings["schedule_mode"],"daily")
            self.assertEqual(settings["daily_time"],"09:00")
            with app.db() as con:
                con.execute("UPDATE settings SET value=? WHERE key='schedule_effective_at'",("2026-12-19T00:00:00+00:00",))
            client.post("/api/accounts",headers=HEAD,json={"name":"定时测试","regions":["cn-east-3"],"ak":"fake","sk":"fake"})
            with patch.object(app,"datetime",Clock), patch.object(collector,"collect",return_value=([dict(SAMPLE)],[])):
                app.RUN_LOCK.acquire()
                try:
                    with self.assertRaises(app.HTTPException):
                        app.scheduler_tick()
                finally:
                    app.RUN_LOCK.release()
                app.scheduler_tick()
                for _ in range(200):
                    if not app.RUN_LOCK.locked(): break
                    time.sleep(.01)
                self.assertFalse(app.RUN_LOCK.locked())
                app.scheduler_tick()
                with app.db() as con:
                    self.assertEqual(con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],1)
                    self.assertEqual(con.execute("SELECT trigger FROM jobs").fetchone()[0],"定时")
                    self.assertEqual(con.execute("SELECT value FROM settings WHERE key='last_daily_date'").fetchone()[0],"2026-12-20")
                app.init_db()
                app.scheduler_tick()
                with app.db() as con:
                    self.assertEqual(con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],1)
            self.assertEqual(client.put("/api/settings",headers=HEAD,json={"schedule_mode":"daily","daily_time":"10:30","interval":24}).status_code,200)
            self.assertEqual(client.get("/api/state").json()["settings"]["daily_time"],"10:30")
            self.assertEqual(client.put("/api/settings",headers=HEAD,json={"interval":0}).status_code,200)
            self.assertEqual(client.get("/api/state").json()["settings"]["schedule_mode"],"off")

    def test_end_to_end(self):
        with TestClient(app.app) as client:
            self.assertEqual(client.get("/api/state").status_code,401)
            login(client)
            self.assertEqual(client.post("/api/accounts",json={}).status_code,403)
            resp=client.post("/api/accounts",headers=HEAD,json={"name":"测试账号","regions":["cn-east-3","cn-east-2"],"ak":"foo","sk":"secret"})
            self.assertEqual(resp.status_code,200,resp.text)
            st=client.get("/api/state").json()
            aid=st["accounts"][0]["id"]
            self.assertNotIn("secret",str(st))
            with app.db() as con:
                a=con.execute("SELECT * FROM accounts").fetchone();self.assertNotEqual(a["sk"],"secret");self.assertEqual(app.decrypt(a["sk"]),"secret")
            def run_sync(fn):
                with patch("backend.collector.collect",side_effect=fn):
                    resp=client.post("/api/sync",headers=HEAD,json={})
                    self.assertEqual(resp.status_code,200,resp.text)
                    for _ in range(200):
                        state=client.get("/api/state").json()
                        if state["jobs"][0]["status"]!="RUNNING": return state
                        time.sleep(.01)
                    self.fail("sync not completed")
            st=run_sync(lambda ak,sk,region:([dict(SAMPLE)],[]))
            self.assertEqual(len(st["assets"]),2)
            key=next(a["key"] for a in st["assets"] if a["region"]=="cn-east-3")
            self.assertEqual(client.patch("/api/assets/"+key,headers=HEAD,json={"services":"Jenkins","project":"DevOps"}).status_code,200)
            def partial(ak,sk,region):
                if region=="cn-east-2": raise RuntimeError("failure")
                return ([dict(SAMPLE,cpu=8)],[])
            st=run_sync(partial)
            old=next(a for a in st["assets"] if a["region"]=="cn-east-2")
            new=next(a for a in st["assets"] if a["region"]=="cn-east-3")
            self.assertEqual(old["status"],"ACTIVE")
            self.assertEqual(new["cpu"],8)
            self.assertEqual(new["services"],"Jenkins")
            self.assertEqual(st["jobs"][0]["status"],"PARTIAL")
            st=run_sync(lambda ak,sk,region:([],[]))
            self.assertEqual(st["assets"],[])
            self.assertEqual(st["jobs"][0]["missing"],2)
            with app.db() as con:
                self.assertEqual(con.execute("SELECT COUNT(*) FROM assets WHERE retired_at<>''").fetchone()[0],2)
            st=run_sync(lambda ak,sk,region:([dict(SAMPLE)],[]))
            self.assertEqual(len(st["assets"]),2)
            self.assertEqual(next(a for a in st["assets"] if a["key"]==key)["services"],"Jenkins")
            response=client.get("/api/export")
            self.assertEqual(response.status_code,200)
            wb=load_workbook(BytesIO(response.content));ws=wb.active
            headers={v:i+1 for i,v in enumerate(next(ws.values))}
            for row in range(2,ws.max_row+1):
                ws.cell(row,headers["部署的服务"]).value="Nginx"
            output=BytesIO();wb.save(output)
            r=client.post("/api/import",headers=HEAD,content=output.getvalue())
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(r.json()["updated"],2)
            st=client.get("/api/state").json()
            self.assertTrue(all(a["services"]=="Nginx" for a in st["assets"]))
            self.assertEqual(client.put("/api/settings",headers=HEAD,json={"interval":0}).status_code,200)
            self.assertEqual(client.get("/").status_code,200)
    def test_normalize(self):
        raw={"id":"a","name":"node","status":"ACTIVE","flavor":{"vcpus":"4","ram":"16384","id":"s3"},"metadata":{"image_name":"Ubuntu","os_type":"Linux"},"addresses":{"vpc":[{"addr":"10.0.0.1","os_ext_ips_type":"fixed"},{"addr":"203.0.113.3","OS-EXT-IPS:type":"floating"}]}}
        a=collector.normalize(raw)
        self.assertEqual((a["cpu"],a["ram"],a["private_ip"],a["public_ip"]),(4,16,"10.0.0.1","203.0.113.3"))
        self.assertIsNone(a["data_disk"])

if __name__=="__main__":
    unittest.main()
