"""Optional real-browser regression tests (requires playwright and Chromium)."""
import functools
import http.server
import importlib.util
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

CHROMIUM = shutil.which("chromium") or shutil.which("chromium-browser")
# A distro launcher can be present without the actual browser binary.
if CHROMIUM == "/usr/bin/chromium" and not Path("/usr/lib/chromium/chromium").is_file():
    CHROMIUM = None


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@unittest.skipUnless(CHROMIUM and importlib.util.find_spec("playwright"), "Optional Chromium + playwright required")
class UIPreferencesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        shutil.copytree(Path(__file__).resolve().parents[1] / "frontend", root / "frontend")
        (root / "frontend/config.js").write_text("window.CLOUD_ASSET_SERVER = false;")
        handler = functools.partial(QuietHandler, directory=str(root / "frontend"))
        cls.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.thread = threading.Thread(target=cls.http.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.http.server_port}/"
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox", "--disable-dev-shm-usage"])

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.http.shutdown()
        cls.http.server_close()
        cls.thread.join()
        cls.tmp.cleanup()

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1600, "height": 1000})
        self.p = self.context.new_page()
        self.errors = []
        self.p.on("pageerror", lambda e: self.errors.append(str(e)))
        self.p.goto(self.url)
        self.p.wait_for_function("typeof demoUsers !== 'undefined' && demoUsers.length > 0")
        self.p.click('[data-action="demo-login"]')
        self.p.locator('#app').wait_for(state='visible')
        self.p.click('[data-view="assets"]')

    def tearDown(self):
        self.context.close()
        self.assertEqual(self.errors, [])

    def columns(self):
        return self.p.locator("th[data-column]").evaluate_all("(els)=>els.map(e=>e.dataset.column)")

    def width(self, key):
        return self.p.locator(f'th[data-column="{key}"]').evaluate("(e)=>e.getBoundingClientRect().width")

    def reload(self, view):
        self.p.reload()
        self.p.locator(f'[data-view="{view}"].active').wait_for()

    def test_layout_order_visibility_resize_reload(self):
        p = self.p
        self.assertEqual(self.columns()[-3:], ['project', 'services', 'actions'])
        p.click('[data-action="columns"]')
        p.click('[data-action="column-move"][data-key="services"][data-direction="-1"]')
        p.locator('[data-column-choice="public_ip"]').check()
        p.click('[data-action="apply-columns"]')
        cols = self.columns()
        self.assertIn("public_ip", cols)
        self.assertLess(cols.index("services"), cols.index("project"))
        before = self.width("name")
        handle = p.locator('[data-resize-column="name"]')
        handle.scroll_into_view_if_needed()
        box = handle.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        p.mouse.move(x, y)
        p.mouse.down()
        p.mouse.move(x + 85, y, steps=5)
        p.mouse.up()
        after = self.width("name")
        self.assertAlmostEqual(after, before + 85, delta=2)
        p.locator('[data-resize-column="name"]').press("ArrowRight")
        after = self.width("name")
        self.assertAlmostEqual(after, before + 97, delta=2)
        self.reload("assets")
        self.assertEqual(self.columns(), cols)
        self.assertAlmostEqual(self.width("name"), after, delta=1)
        p.click('[data-action="columns"]')
        p.click('[data-action="reset-columns"]')
        p.locator('#panel .panel-footer [data-action="close"]').click()
        self.assertEqual(self.columns(), cols)
        p.click('[data-action="columns"]')
        p.click('[data-action="reset-columns"]')
        p.click('[data-action="apply-columns"]')
        self.reload("assets")
        self.assertEqual(self.columns()[-3:], ['project', 'services', 'actions'])
        self.assertNotIn("public_ip", self.columns())

    def test_page_and_filter_restoration_and_auth_scope(self):
        p = self.p
        p.locator('[data-action="page"][data-page="2"]').first.click()
        self.reload("assets")
        self.assertEqual(p.locator(".page-btn.current").inner_text(), "1")
        p.locator('[data-action="page"][data-page="2"]').first.click()
        p.locator("#asset-search").fill("prod")
        self.assertEqual(p.locator(".page-btn.current").inner_text(), "1")
        p.locator("#asset-search").fill("")
        p.locator("#page-size").select_option("15")
        p.locator("#asset-search").fill("prod")
        p.click('[data-action="sort"]')
        self.reload("assets")
        self.assertEqual(p.locator("#asset-search").input_value(), "prod")
        self.assertEqual(p.locator("#page-size").input_value(), "15")
        self.assertIn("↓", p.locator('[data-action="sort"]').inner_text())
        p.click('[data-view="inventory"]')
        p.click('[data-action="inv-product"][data-product="OBS"]')
        self.reload("inventory")
        self.assertEqual(p.locator('[data-product="OBS"]').get_attribute("aria-pressed"), "true")
        p.click('[data-view="settings"]')
        p.click('[data-action="settings-tab"][data-tab="sync"]')
        self.reload("settings")
        self.assertIn("selected", p.locator('[data-action="settings-tab"][data-tab="sync"]').get_attribute("class"))
        # Simulate a different authenticated user with only overview permission
        # and an outdated route from previous permissions.
        p.evaluate("""()=>{
          const user={id:'test-readonly',username:'reader',display_name:'Reader',role:'user',permissions:{overview:'read'}};
          sessionStorage.setItem('cloud-asset-demo-ui-route-v1:'+user.id,JSON.stringify({view:'assets'}));
          setUser(user);
        }""")
        self.assertEqual(p.locator("#breadcrumb").inner_text(), "资产总览")
        self.assertTrue(p.locator('[data-view="assets"]').is_hidden())
        self.assertEqual(p.evaluate("cols"), ['name','status','account','region','spec','private_ip','os','project','services','actions'])
