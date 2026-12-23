import tempfile
import unittest
from pathlib import Path
from io import BytesIO
from unittest.mock import patch
from openpyxl import Workbook, load_workbook
from test_app import app, HEAD, TestClient, login

def book(sheets, hidden=False):
    wb=Workbook();wb.remove(wb.active)
    for name, rows in sheets:
        ws=wb.create_sheet(name)
        for r in rows:ws.append(r)
    if hidden:wb.create_sheet("隐藏").sheet_state="hidden"
    f=BytesIO();wb.save(f);return f.getvalue()

class ManualTableTests(unittest.TestCase):
    def test_import_edit_export_and_legacy(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(app,"DB",Path(temp)/"assets.db"), TestClient(app.app) as c:
            login(c)
            self.assertEqual(c.post('/api/manual',headers=HEAD,json={"name":"old","asset_tag":"OLD"}).status_code,200)
            payload=book([("服务器", [["设备","地址","备注","备注",None],["服务器A","10.0.0.1","=1+1",0,"保留"],["服务器B","10.0.0.2",None,None,None]]),("交换机",[["设备","端口数"],["交换机A",48]])], True)
            res=c.post('/api/manual/tables/import',headers=HEAD,content=payload)
            self.assertEqual(res.status_code,200,res.text)
            self.assertEqual(res.json()["added"],3)
            table=res.json()["tables"][0];tid=table["id"]
            self.assertEqual(table["headers"],["设备","地址","备注","备注","列5"])
            again=c.post('/api/manual/tables/import',headers=HEAD,content=payload).json()
            self.assertEqual((again["added"],again["skipped"]),(0,3))
            state=c.get('/api/state').json()
            self.assertEqual(len(state["manual_tables"]),2)
            rows=[r for r in state["resources"] if r.get("manual_table_id")==tid]
            first=next(r for r in rows if r["manual_order"]==1)
            self.assertEqual(first["manual_values"],["服务器A","10.0.0.1","=1+1","0","保留"])
            self.assertEqual(c.put('/api/manual/'+first["key"],headers=HEAD,json={"name":"bad","asset_tag":"bad"}).status_code,409)
            self.assertEqual(c.put(f'/api/manual/tables/{tid}/rows/{first["key"]}',headers=HEAD,json={"values":["服务器A","10.0.0.1","=1+1","0","新备注"]}).status_code,200)
            self.assertEqual(c.post(f'/api/manual/tables/{tid}/rows',headers=HEAD,json={"values":["服务器C","","","",""]}).status_code,200)
            self.assertEqual(c.post(f'/api/manual/tables/{tid}/rows',headers=HEAD,json={"values":["错误"]}).status_code,400)
            out=c.get('/api/inventory/export',params={"source":"manual","table_id":tid,"query":"新备注"})
            self.assertEqual(out.status_code,200)
            ws=load_workbook(BytesIO(out.content)).active
            self.assertEqual(list(ws.values),[tuple(table["headers"]),("服务器A","10.0.0.1","=1+1","0","新备注")])
            self.assertEqual(ws["C2"].data_type,"s")
            out=c.get('/api/inventory/export',params={"source":"manual"})
            self.assertEqual(set(load_workbook(BytesIO(out.content)).sheetnames),{"机房资产","服务器","交换机"})
            changed=c.post('/api/manual/tables/import',headers=HEAD,content=book([("服务器",[["新标题"],["新值"]])])).json()
            self.assertNotEqual(changed["tables"][0]["id"],tid)
            self.assertEqual(len(c.get('/api/state').json()["manual_tables"]),3)
            app.init_db()
            self.assertEqual(len(c.get('/api/state').json()["manual_tables"]),3)

    def test_header_row_and_invalid_workbook(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(app,"DB",Path(temp)/"assets.db"), TestClient(app.app) as c:
            login(c)
            bad=c.post('/api/manual/tables/import',headers=HEAD,content=b'invalid')
            self.assertEqual(bad.status_code,400)
            data=book([("机柜",[["2026 年台账"],["位置","编号"],["A01","001"],["A01","001"]])])
            res=c.post('/api/manual/tables/import?header_row=2',headers=HEAD,content=data)
            self.assertEqual(res.status_code,200,res.text)
            self.assertEqual(res.json()["tables"][0]["headers"],["位置","编号"])
            self.assertEqual(res.json()["added"],2)
            self.assertEqual(c.post('/api/manual/tables/import?header_row=2',headers=HEAD,content=data).json()["skipped"],2)
            self.assertEqual(c.get('/api/state').json()["resources"][0]["manual_values"],["A01","001"])
            self.assertEqual(c.post('/api/manual/tables/import?header_row=101',headers=HEAD,content=data).status_code,422)

    def test_permission_and_saved_table_selection(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(app,"DB",Path(temp)/"assets.db"), TestClient(app.app) as c, TestClient(app.app) as reader:
            admin=login(c)
            data=book([("自定义资产",[["名称","规格"],["asset","400"]])])
            info=c.post('/api/manual/tables/import',headers=HEAD,content=data).json()["tables"][0]
            tid=info["id"]
            prefs={"user_id":admin["id"],"route":{"view":"manual","inventoryViews":{"manual":{"manualTable":tid,"query":"asset","page":4,"size":20}}}}
            r=c.put('/api/auth/preferences',headers=HEAD,json=prefs)
            self.assertEqual(r.status_code,200,r.text)
            saved=c.get('/api/state').json()["ui_preferences"]["route"]["inventoryViews"]["manual"]
            self.assertEqual((saved["manualTable"],saved["query"],saved["page"],saved["size"]),(tid,"asset",1,20))
            user={"username":"reader","display_name":"reader","password":"ReaderPassword123!","role":"member","permissions":{"inventory":"read"}}
            r=c.post('/api/users',headers=HEAD,json=user);self.assertEqual(r.status_code,200,r.text);key=r.json()["id"]
            login(reader,user["username"],user["password"])
            state=reader.get('/api/state').json()
            self.assertEqual(state["manual_tables"],[])
            self.assertEqual(state["resources"],[])
            self.assertEqual(reader.get('/api/inventory/export',params={"source":"manual","table_id":tid}).status_code,403)
            self.assertEqual(reader.post('/api/manual/tables/import',headers=HEAD,content=data).status_code,403)
            self.assertEqual(c.put('/api/users/'+key,headers=HEAD,json={**user,"password":"","permissions":{"manual":"read"}}).status_code,200)
            login(reader,user["username"],user["password"])
            self.assertEqual(len(reader.get('/api/state').json()["manual_tables"]),1)
            self.assertEqual(reader.get('/api/inventory/export',params={"source":"manual","table_id":tid}).status_code,200)
            self.assertEqual(reader.post(f'/api/manual/tables/{tid}/rows',headers=HEAD,json={"values":["x","y"]}).status_code,403)

if __name__=='__main__':unittest.main()
