"""Preference persistence, upgrade, validation, and per-session isolation."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from backend import ui_preferences
from test_app import app, AUTH, HEAD, TestClient, login

class PreferenceAPITests(unittest.TestCase):
    def test_upgrade_and_durable_user_preferences(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(app,"DB",Path(temp)/"assets.db"):
            app.init_db()
            with app.db() as con:
                # Simulate an existing installation with no preferences table.
                con.execute("DROP TABLE user_ui_preferences")
                con.execute("INSERT INTO settings VALUES ('test_preserved','yes')")
            app.init_db()
            with app.db() as con:
                self.assertEqual(con.execute("SELECT value FROM settings WHERE key='test_preserved'").fetchone()[0],"yes")
            with TestClient(app.app) as admin, TestClient(app.app) as second:
                user=login(admin)
                self.assertEqual(admin.get("/api/auth/preferences").json(),{"preferences":{}})
                layout={"cols":["name","os","services","actions"],"widths":{"name":350,"services":500}}
                route={"view":"assets","assetFilters":{"query":"prod","region":"cn-east-3"},
                       "assetPage":3,"assetSize":15,"sortAsc":False,
                       "inventoryViews":{"inventory":{"product":"OBS","page":2,"size":20},"manual":{"query":"IDC","page":1}}}
                r=admin.put("/api/auth/preferences",headers=HEAD,json={"user_id":user["id"],"layout":layout,"route":route})
                self.assertEqual(r.status_code,200,r.text)
                expected=r.json()["preferences"]
                self.assertEqual(expected["layout"],layout)
                self.assertEqual(expected["route"]["inventoryViews"]["inventory"]["product"],"OBS")
                self.assertEqual(admin.get("/api/state").json()["ui_preferences"],expected)
                self.assertEqual(admin.put("/api/auth/preferences",json={"user_id":user["id"],"layout":layout}).status_code,403)
                self.assertEqual(admin.put("/api/auth/preferences",headers=HEAD,json={"user_id":user["id"],"route":{**route,"assetPage":4}}).status_code,200)
                self.assertEqual(expected["route"]["assetPage"],1)
                self.assertEqual(expected["route"]["inventoryViews"]["inventory"]["page"],1)
                admin.post("/api/auth/logout",headers=HEAD,json={})
                self.assertEqual(admin.get("/api/auth/preferences").status_code,401)
                login(second)
                self.assertEqual(second.get("/api/auth/preferences").json()["preferences"],expected)
                self.assertEqual(second.get("/api/state").json()["ui_preferences"],expected)
            # Recreate the service against the same DB, then authenticate in a new client.
            with TestClient(app.app) as restarted:
                login(restarted)
                self.assertEqual(restarted.get("/api/auth/preferences").json()["preferences"],expected)

    def test_member_scope_and_payload_validation(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(app,"DB",Path(temp)/"assets.db"):
            with TestClient(app.app) as admin, TestClient(app.app) as viewer:
                a=login(admin)
                p={"username":"viewer","display_name":"查看用户","password":"ViewerPassword123!","role":"member","permissions":{"assets":"read"}}
                self.assertEqual(admin.post("/api/users",headers=HEAD,json=p).status_code,200)
                v=login(viewer,p["username"],p["password"])
                layout={"cols":["name","project","actions"],"widths":{"name":220}}
                self.assertEqual(viewer.put("/api/auth/preferences",headers=HEAD,json={"user_id":v["id"],"layout":layout}).status_code,200)
                self.assertEqual(viewer.put("/api/auth/preferences",headers=HEAD,json={"user_id":a["id"],"layout":layout}).status_code,409)
                self.assertEqual(admin.get("/api/auth/preferences").json()["preferences"],{})
                self.assertEqual(viewer.get("/api/auth/preferences").json()["preferences"]["layout"],layout)
                self.assertEqual(viewer.get("/api/users").status_code,403)
                for invalid in [
                    {"layout":{"cols":["name","bad","actions"]}},
                    {"layout":{"cols":["name","actions","name"]}},
                    {"layout":{"cols":["name","actions"],"widths":{"name":99999}}},
                    {"route":{"view":"assets","assetFilters":{"query":"a"*1001}}},
                    {"route":{"view":"assets","inventoryViews":{"manual":{"password":"secret"}}}},
                    {"route":{"view":"assets","assetPage":0}},
                    {"route":{"view":"assets","assetSize":500}},
                    {"sk":"secret"},
                ]:
                    r=viewer.put("/api/auth/preferences",headers=HEAD,json={"user_id":v["id"],**invalid})
                    self.assertEqual(r.status_code,422,r.text)
                self.assertEqual(viewer.get("/api/auth/preferences").json()["preferences"]["layout"],layout)
