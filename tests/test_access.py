"""End-to-end checks for server-side menu scopes and session revocation."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from test_app import app, AUTH, HEAD, TestClient, login
from backend import access

class AccessTests(unittest.TestCase):
    def test_user_scope_sessions_and_password(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(app,"DB",Path(temp)/"assets.db"):
            with TestClient(app.app) as admin, TestClient(app.app) as viewer:
                self.assertEqual(admin.get("/").status_code,200)
                self.assertEqual(admin.get("/api/state").status_code,401)
                self.assertEqual(admin.get("/api/state",auth=AUTH).status_code,401) # Basic auth retired.
                r=admin.post("/api/auth/login",headers=HEAD,json={"username":AUTH[0],"password":AUTH[1]})
                self.assertEqual(r.status_code,200)
                self.assertIn("HttpOnly",r.headers["set-cookie"])
                self.assertIn("SameSite=strict",r.headers["set-cookie"])
                initial_admin=r.json()["user"]
                account={"name":"cloud","regions":["cn-east-3"],"ak":"a","sk":"s"}
                self.assertEqual(admin.post("/api/accounts",headers=HEAD,json=account).status_code,200)
                manual={"asset_tag":"IDC-SECRET","name":"physical-server"}
                self.assertEqual(admin.post("/api/manual",headers=HEAD,json=manual).status_code,200)
                p={"username":"viewer","display_name":"查看用户","password":"ViewerPassword123!","role":"member","permissions":{"inventory":"read"}}
                r=admin.post("/api/users",headers=HEAD,json=p)
                self.assertEqual(r.status_code,200,r.text);key=r.json()["id"]
                self.assertEqual(admin.post("/api/users",headers=HEAD,json=p).status_code,409)
                self.assertNotIn("password_hash",str(admin.get("/api/users").json()))
                with app.db() as con:
                    row=con.execute("SELECT * FROM users WHERE id=?",(key,)).fetchone()
                    self.assertNotEqual(row["password_hash"],p["password"])
                    self.assertTrue(access.verify(p["password"],row["password_hash"]))
                v=login(viewer,p["username"],p["password"]);self.assertEqual(v["permissions"],p["permissions"])
                st=viewer.get("/api/state").json()
                self.assertEqual(st["resources"],[]);self.assertEqual(st["jobs"],[]);self.assertEqual(st["changes"],[])
                self.assertNotIn("domain_id",st["accounts"][0])
                self.assertEqual(viewer.get("/api/users").status_code,403)
                self.assertEqual(viewer.post("/api/users",headers=HEAD,json=p).status_code,403)
                self.assertEqual(viewer.get("/api/inventory/export?source=manual").status_code,403)
                self.assertEqual(viewer.get("/api/inventory/export").status_code,403)
                self.assertEqual(viewer.get("/api/inventory/export?source=cloud").status_code,200)
                self.assertEqual(viewer.post("/api/manual",headers=HEAD,json=manual).status_code,403)
                self.assertEqual(viewer.post("/api/sync",headers=HEAD,json={}).status_code,403)
                self.assertEqual(viewer.patch("/api/assets/unknown",headers=HEAD,json={}).status_code,403)
                self.assertEqual(admin.put("/api/users/"+initial_admin["id"],headers=HEAD,json={**p,"role":"member"}).status_code,400)
                p.update(password="",permissions={"manual":"write"})
                self.assertEqual(admin.put("/api/users/"+key,headers=HEAD,json=p).status_code,200)
                self.assertEqual(viewer.get("/api/state").status_code,401)
                login(viewer,"viewer","ViewerPassword123!")
                st=viewer.get("/api/state").json()
                self.assertEqual(len(st["resources"]),1);self.assertEqual(st["accounts"],[])
                self.assertEqual(viewer.post("/api/manual",headers=HEAD,json={"asset_tag":"IDC-NEW","name":"host"}).status_code,200)
                self.assertEqual(viewer.get("/api/inventory/export?source=cloud").status_code,403)
                self.assertEqual(viewer.post("/api/auth/password",headers=HEAD,json={"current_password":"ViewerPassword123!","password":"NewPassword123!"}).status_code,200)
                self.assertEqual(viewer.get("/api/state").status_code,401)
                login(viewer,"viewer","NewPassword123!")
                self.assertEqual(viewer.post("/api/auth/logout",headers=HEAD,json={}).status_code,200)
                self.assertEqual(viewer.get("/api/state").status_code,401)
                p["enabled"]=False
                self.assertEqual(admin.put("/api/users/"+key,headers=HEAD,json=p).status_code,200)
                self.assertEqual(viewer.post("/api/auth/login",headers=HEAD,json={"username":"viewer","password":"NewPassword123!"}).status_code,401)

    def test_login_throttle(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(app,"DB",Path(temp)/"assets.db"):
            with TestClient(app.app) as client:
                for _ in range(8):
                    self.assertEqual(client.post("/api/auth/login",headers=HEAD,json={"username":"fake","password":"wrong"}).status_code,401)
                self.assertEqual(client.post("/api/auth/login",headers=HEAD,json={"username":"fake","password":"wrong"}).status_code,429)
