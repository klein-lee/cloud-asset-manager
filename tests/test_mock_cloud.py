import unittest
from test_app import app, AUTH, HEAD, TestClient, login
from backend import mock_cloud, inventory

class MockCloudTests(unittest.TestCase):
    def test_pagination_and_dry_run(self):
        for operation,region in [('ecs','cn-east-3'),('rms','')]:
            args=(operation,'mock-research',region,1)
            code,body,marker=mock_cloud.request_page(*args)
            self.assertEqual(code,200); self.assertTrue(marker)
            code2,body2,_=mock_cloud.request_page(*args,marker)
            self.assertEqual(code2,200); self.assertNotEqual(body,body2)
            r=mock_cloud.simulate(*args,None,'success',True)
            self.assertEqual(r['status'],200); self.assertGreater(len(r['normalized']),1)
            self.assertEqual(len(r['normalized']),len(r['pages']))
            self.assertIsNone(r['next_marker']); self.assertFalse(r['committed'])
            bad=mock_cloud.simulate(*args,None,'second_page_error',True)
            self.assertEqual(bad['status'],500); self.assertEqual(bad['normalized'],[])
            self.assertFalse(bad['committed'])
    def test_http(self):
        fixture=mock_cloud.ACCOUNTS['mock-research']
        uri='/api/mock/huawei/v1/resource-manager/domains/'+fixture['domain_id']+'/all-resources'
        with TestClient(app.app) as client:
            self.assertEqual(client.get(uri).status_code,401)
            login(client)
            before=client.get('/api/state').json()
            self.assertEqual(client.get(uri).status_code,403)
            self.assertEqual(client.post('/api/mock/test',headers=HEAD,json={'operation':'rms'}).status_code,403)
            self.assertEqual(client.get('/mock.js').status_code,404)
            after=client.get('/api/state').json()
            self.assertEqual(before['assets'],after['assets'])
            self.assertEqual(before.get('resources'),after.get('resources'))
            self.assertEqual(before['jobs'],after['jobs'])
