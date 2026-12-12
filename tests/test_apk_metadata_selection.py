"""Selective APK metadata preserves legacy rows and bounds unnecessary work."""
from threading import Event
import unittest
from unittest.mock import Mock, patch

from modules.capture_services.openwrt.apk_metadata import AdbReader, read_apk_index


class ApkMetadataSelectionTests(unittest.TestCase):
    def reader(self, names=("unrelated", "tool")):
        reader = Mock(spec=AdbReader)
        reader.take.return_value = (7).to_bytes(4, "little")
        objects = {7: [3, 0, 8], 8: [len(names) + 1]}
        text = {0: ""}
        for position, name in enumerate(names, 1):
            item = 100 * position
            objects[8].append(item)
            fields = [0] * 19
            for index in (1, 2, 5, 13, 15, 16, 18):
                fields[index] = item + index
            objects[item] = fields
            text.update({item + 1: name, item + 2: "1-r1", item + 5: "x86_64"})
        reader.object.side_effect = objects.__getitem__
        reader.text.side_effect = text.__getitem__
        reader.integer.return_value = 123
        reader.dependencies.side_effect = lambda value: [{"name": "dep-" + str(value)}]
        return reader

    def test_default_retains_full_metadata_for_all_packages(self):
        reader = self.reader()
        with patch("modules.capture_services.openwrt.apk_metadata.AdbReader", return_value=reader):
            rows = read_apk_index(b"fixture")
        self.assertEqual([row["name"] for row in rows], ["unrelated", "tool"])
        self.assertEqual(rows[1], dict(name="tool", version="1-r1", architecture="x86_64",
            size=123, filename="tool-1-r1.apk", depends=[{"name": "dep-215"}],
            provides=[{"name": "dep-216"}], install_if=[{"name": "dep-218"}]))
        self.assertEqual(reader.dependencies.call_count, 6)

    def test_filter_skips_unrelated_version_architecture_and_dependencies(self):
        reader = self.reader()
        original = reader.dependencies.side_effect
        def dependencies(value):
            self.assertGreater(value, 200, "Unrelated dependencies must not be parsed")
            return original(value)
        reader.dependencies.side_effect = dependencies
        with patch("modules.capture_services.openwrt.apk_metadata.AdbReader", return_value=reader):
            rows = read_apk_index(b"fixture", names={"tool"})
        self.assertEqual([row["name"] for row in rows], ["tool"])
        self.assertEqual(reader.dependencies.call_count, 3)
        self.assertNotIn(102, [call.args[0] for call in reader.text.call_args_list])
        self.assertNotIn(105, [call.args[0] for call in reader.text.call_args_list])

    def test_unmatched_filter_is_empty_without_calling_dependencies(self):
        reader = self.reader()
        with patch("modules.capture_services.openwrt.apk_metadata.AdbReader", return_value=reader):
            self.assertEqual(read_apk_index(b"fixture", names={"absent"}), [])
        reader.dependencies.assert_not_called()

    def test_cancellation_before_decompression_does_no_work(self):
        cancel = Event()
        cancel.set()
        with patch("modules.capture_services.openwrt.apk_metadata.AdbReader") as constructor:
            with self.assertRaises(RuntimeError):
                read_apk_index(b"fixture", cancel_event=cancel)
        constructor.assert_not_called()

    def test_cancellation_while_skipping_rows_stops_before_selected_package(self):
        cancel = Event()
        reader = self.reader()
        original = reader.text.side_effect
        def text(value):
            value = original(value)
            if value == "unrelated":
                cancel.set()
            return value
        reader.text.side_effect = text
        with patch("modules.capture_services.openwrt.apk_metadata.AdbReader", return_value=reader):
            with self.assertRaises(RuntimeError):
                read_apk_index(b"fixture", names={"tool"}, cancel_event=cancel)
        reader.dependencies.assert_not_called()

    def test_cancellation_during_last_row_is_not_reported_as_success(self):
        cancel = Event()
        reader = self.reader(("tool",))
        def dependencies(value):
            cancel.set()
            return []
        reader.dependencies.side_effect = dependencies
        with patch("modules.capture_services.openwrt.apk_metadata.AdbReader", return_value=reader):
            with self.assertRaises(RuntimeError):
                read_apk_index(b"fixture", names={"tool"}, cancel_event=cancel)

    def test_real_empty_index_is_rejected_even_with_a_filter(self):
        for names in (None, {"tool"}, set()):
            with self.subTest(names=names):
                reader = self.reader(())
                with patch("modules.capture_services.openwrt.apk_metadata.AdbReader", return_value=reader):
                    with self.assertRaisesRegex(ValueError, "Empty APK index"):
                        read_apk_index(b"fixture", names=names)


if __name__ == "__main__":
    unittest.main()
