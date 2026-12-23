"""Offline ECS model and read-only collection regressions."""
import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch
from backend import collector


class SDKModel:
    def __init__(self, mapping, **fields):
        self.attribute_map = mapping
        self.__dict__.update(fields)

    def to_dict(self):
        # Reproduce SDK's Python field names and nested object in a dict.
        return {field: getattr(self, field) for field in self.attribute_map}


def address(addr, kind):
    return SDKModel({"addr": "addr", "os_ext_ip_stype": "OS-EXT-IPS:type"},
                    addr=addr, os_ext_ip_stype=kind)


def attachment(vid, boot, size=None):
    return SDKModel({"id": "id", "boot_index": "bootIndex", "size": "size"},
                    id=vid, boot_index=boot, size=size)


def server():
    return SDKModel({
        "id": "id", "name": "name", "addresses": "addresses",
        "flavor": "flavor", "metadata": "metadata",
        "os_extended_volumesvolumes_attached": "os-extended-volumes:volumes_attached",
    }, id="ecs-001", name="node1",
        addresses={"net1": [address("10.0.0.8", "fixed"),
                            address("203.0.113.8", "floating")],
                   "net2": [address("10.0.0.9", "fixed"),
                            address("10.0.0.8", "fixed")]},
        flavor=SDKModel({"vcpus": "vcpus", "ram": "ram"}, vcpus="8", ram="32768"),
        metadata={"image_name": "Ubuntu"},
        os_extended_volumesvolumes_attached=[attachment("sys", "0"), attachment("data", "1")])


def sdk_modules():
    ecs = ModuleType("huaweicloudsdkecs.v2")
    ecs.ListServerBlockDevicesRequest = SimpleNamespace
    ecs.ListServersDetailsRequest = SimpleNamespace
    evs = ModuleType("huaweicloudsdkevs.v2")
    evs.ShowVolumeRequest = SimpleNamespace
    # Missing EVS client is deliberate: ECS-only collection must still work.
    return {"huaweicloudsdkecs.v2": ecs, "huaweicloudsdkevs.v2": evs}


def block_response(*items):
    return SDKModel({"volume_attachments": "volumeAttachments"},
                    volume_attachments=list(items))


class CollectorTests(unittest.TestCase):
    def test_nested_sdk_and_to_dict(self):
        for raw in (server(), server().to_dict()):
            with self.subTest(type=type(raw)):
                item = collector.normalize(raw)
                self.assertEqual(item["private_ip"], "10.0.0.8, 10.0.0.9")
                self.assertEqual(item["public_ip"], "203.0.113.8")
                self.assertEqual((item["cpu"], item["ram"], item["os"]), (8, 32, "Ubuntu"))

    def test_python_alias_without_attribute_map(self):
        item = collector.normalize({"id": "1", "addresses": {
            "net": [{"addr": "10.0.0.8", "os_ext_ip_stype": "fixed"}]}})
        self.assertEqual(item["private_ip"], "10.0.0.8")
        self.assertEqual(item["public_ip"], "")

    def test_primary_block_devices(self):
        ecs, evs = Mock(), Mock()
        ecs.list_server_block_devices.return_value = block_response(
            attachment("a", 0, 50), attachment("b", 1, 100), attachment("c", -1, 200))
        with patch.dict(sys.modules, sdk_modules()):
            self.assertEqual(collector.collect_disks(ecs, server(), evs), (50, 300))
        self.assertEqual(ecs.list_server_block_devices.call_args.args[0].server_id, "ecs-001")
        evs.show_volume.assert_not_called()

    def test_scsi_null_boot_index_actual_shape(self):
        # Shape observed from a real ECS API response, anonymized.
        response = {"volumeAttachments": [
            {"bootIndex": 0, "volumeId": "sys", "id": "sys", "device": "/dev/sda", "size": 100, "bus": "scsi"},
            {"bootIndex": None, "volumeId": "data", "id": "data", "device": "/dev/sdb", "size": 200, "bus": "scsi"},
        ]}
        ecs, evs = Mock(), Mock()
        ecs.list_server_block_devices.return_value = response
        with patch.dict(sys.modules, sdk_modules()):
            self.assertEqual(collector.collect_disks(ecs, server(), evs), (100, 200))
        evs.show_volume.assert_not_called()

    def test_null_and_numeric_data_disks(self):
        self.assertEqual(collector.disk_totals([
            attachment("a", None, 200), attachment("b", "0", 100),
            attachment("c", 1, 300)
        ]), (100, 500))
        self.assertEqual(collector.disk_totals([
            attachment("a", "0"), attachment("b", None)
        ], lambda vid: {"a": 100, "b": 200}[vid]), (100, 200))

    def test_null_requires_unique_confirmed_root_and_valid_capacity(self):
        for invalid in (
            [attachment("a", None, 100), attachment("b", None, 200)],
            [attachment("a", None, 100), attachment("b", 1, 200)],
            [attachment("a", 0, 100), attachment("b", 0, 200), attachment("c", None, 50)],
            [attachment("a", 0, 100), attachment("b", None, None)],
            [attachment("a", 0, 100), attachment("b", "unknown", 200)],
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                collector.disk_totals(invalid)

    def test_error_summary_retains_both_interfaces_without_raw_sdk_message(self):
        ecs, evs = Mock(), Mock()
        ecs.list_server_block_devices.side_effect = RuntimeError("secret-sdk-request")
        evs.show_volume.side_effect = RuntimeError("secret-fallback-request")
        with patch.dict(sys.modules, sdk_modules()), self.assertRaises(collector.DiskCollectionError) as err:
            collector.collect_disks(ecs, server(), evs)
        self.assertIn("ECS 挂载磁盘详情", str(err.exception))
        self.assertIn("EVS 备用查询", str(err.exception))
        self.assertNotIn("secret", str(err.exception))

    def test_evs_fallback(self):
        ecs, evs = Mock(), Mock()
        ecs.list_server_block_devices.side_effect = RuntimeError("unavailable")
        sizes = {"sys": 40, "data": 200}
        evs.show_volume.side_effect = lambda req: SDKModel({"volume": "volume"}, volume=SDKModel(
            {"size": "size"}, size=sizes[req.volume_id]))
        with patch.dict(sys.modules, sdk_modules()):
            self.assertEqual(collector.collect_disks(ecs, server().to_dict(), evs), (40, 200))
        self.assertEqual(evs.show_volume.call_count, 2)

    def test_no_data_disk_and_invalid_disk_fields(self):
        self.assertEqual(collector.disk_totals([attachment("a", 0, 40)]), (40, 0))
        for invalid in ([], [attachment("a", None, 40)],
                        [attachment("a", 0, 40), attachment("b", 1)],
                        [attachment("a", 1, 40)],
                        [attachment("a", 0, 40), attachment("a", 1, 40)]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                collector.disk_totals(invalid)

    def test_collect_with_evs_unavailable_and_disks_enabled(self):
        ecs = Mock()
        ecs.list_servers_details.return_value = SimpleNamespace(servers=[server()], count=1)
        ecs.list_server_block_devices.return_value = block_response(attachment("sys", 0, 40))
        with patch.dict(sys.modules, sdk_modules()), patch.dict("os.environ", {"COLLECT_DISKS": "true"}), patch.object(
                collector, "clients", return_value=(ecs, None, None)):
            rows, warnings = collector.collect("fake", "fake", "cn-east-3")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["system_disk"], rows[0]["data_disk"]), (40, 0))
        self.assertEqual(warnings, [])

    def test_collect_disk_failure_warns_and_does_not_invent_zero(self):
        ecs = Mock()
        ecs.list_servers_details.return_value = SimpleNamespace(servers=[server()], count=1)
        ecs.list_server_block_devices.side_effect = RuntimeError("unavailable")
        with patch.dict(sys.modules, sdk_modules()), patch.dict("os.environ", {"COLLECT_DISKS": "true"}), patch.object(
                collector, "clients", return_value=(ecs, None, None)):
            rows, warnings = collector.collect("fake", "fake", "cn-east-3")
        self.assertIsNone(rows[0]["system_disk"])
        self.assertIsNone(rows[0]["data_disk"])
        self.assertTrue(warnings)
        self.assertIn("node1", warnings[0])
        self.assertIn("ECS 挂载磁盘详情", warnings[0])

    def test_disabled_disk_collection(self):
        ecs = Mock()
        ecs.list_servers_details.return_value = SimpleNamespace(servers=[server()], count=1)
        with patch.dict(sys.modules, sdk_modules()), patch.dict("os.environ", {"COLLECT_DISKS": "false"}), patch.object(
                collector, "clients", return_value=(ecs, None, None)):
            rows, warnings = collector.collect("fake", "fake", "cn-east-3")
        ecs.list_server_block_devices.assert_not_called()
        self.assertIsNone(rows[0]["system_disk"])
        self.assertEqual(warnings, [])


if __name__ == "__main__":
    unittest.main()
