import ctypes as c
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID

from protocol import PacketBinding, bthport_packet
from gestures import GestureMatcher
import selfie_shortcut
from selfie_shortcut import Settings, Shortcut
from windows import EventRecord, Input, TraceLogfile, TraceProperties
import windows


def acl(handle, att):
    return struct.pack('<HHHH', handle | 0x2000, len(att) + 4, len(att), 4) + att


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.binding = PacketBinding()
        self.marker = UUID('05fe438a-1f1d-453e-9bc9-e80ed52f6402')
        self.probe = acl(17, bytes.fromhex('060100FFFF002802642FD50EE8C99B3E451D1F8A43FE05'))
        self.press = acl(17, bytes.fromhex('1b13000100'))
        self.release = acl(17, bytes.fromhex('1b13000000'))

    def bind(self):
        self.binding.begin_probe(self.marker)
        self.assertFalse(self.binding.observe(4, self.probe))
        self.assertEqual(self.binding.handle, 17)

    def test_requires_target_marker_and_handle(self):
        self.assertFalse(self.binding.observe(3, self.press))
        self.binding.begin_probe(self.marker)
        self.assertFalse(self.binding.observe(4, self.probe[:-1] + b'\x00'))
        self.assertIsNone(self.binding.handle)
        self.bind()
        self.assertFalse(self.binding.observe(3, acl(18, self.press[8:])))
        self.assertTrue(self.binding.observe(3, self.press))

    def test_rejects_truncated_and_unrelated_reports(self):
        self.bind()
        self.assertFalse(self.binding.observe(3, self.press[:-1]))
        self.assertFalse(self.binding.observe(3, acl(17, bytes.fromhex('1b14000100'))))
        self.assertFalse(self.binding.observe(3, acl(17, bytes.fromhex('1b13000200'))))
        self.assertTrue(self.binding.observe(3, self.press))

    def test_only_triggers_once_per_press(self):
        self.bind()
        self.assertTrue(self.binding.observe(3, self.press))
        self.assertFalse(self.binding.observe(3, self.press))
        self.assertFalse(self.binding.observe(4, self.probe))
        self.assertFalse(self.binding.observe(3, self.press))
        self.assertFalse(self.binding.observe(3, self.release))
        self.assertTrue(self.binding.observe(3, self.press))

    def test_disconnected_handle_must_be_bound_again(self):
        self.bind()
        self.binding.observe(2, bytes.fromhex('050400120013'))
        self.assertEqual(self.binding.handle, 17)
        self.binding.observe(2, bytes.fromhex('050400110013'))
        self.assertIsNone(self.binding.handle)
        self.assertFalse(self.binding.observe(3, self.press))
        self.bind()
        self.assertTrue(self.binding.observe(3, self.press))

    def test_etw_event_layout_and_abi(self):
        raw = bytes([0, 0, 0, 3]) + struct.pack('<I', len(self.press)) + self.press
        self.assertEqual(bthport_packet(raw), (3, self.press))
        self.assertIsNone(bthport_packet(raw[:-1]))
        self.assertEqual([c.sizeof(t) for t in (TraceProperties, TraceLogfile, EventRecord, Input)], [120, 448, 112, 40])


class SettingsTests(unittest.TestCase):
    def test_valid_save_reload_and_corrupt_fallback(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(selfie_shortcut, '_settings_path', Path(folder, 'settings.json')):
            self.assertFalse(Settings.load().enabled)
            self.assertEqual(Settings.load().single.label, 'Ctrl + Alt + Shift + V')
            changed = Settings(None, Shortcut(0x77, 'F8', True, False, False), Shortcut(), True)
            changed.save()
            self.assertEqual(Settings.load(), changed)
            self.assertEqual(Settings.load().double.keys, [0xa2, 0x77])
            selfie_shortcut._settings_path.write_text('{', encoding='utf-8')
            self.assertFalse(Settings.load().enabled)

    def test_legacy_shortcut_becomes_only_single_binding(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(selfie_shortcut, '_settings_path', Path(folder, 'settings.json')):
            selfie_shortcut._settings_path.write_text(
                '{"key":119,"name":"F8","ctrl":true,"alt":false,"shift":false,"enabled":true}', encoding='utf-8')
            saved = Settings.load()
            self.assertEqual(saved.single.label, 'Ctrl + F8')
            self.assertIsNone(saved.double)
            self.assertIsNone(saved.long)
            self.assertTrue(saved.enabled)


class GestureTests(unittest.TestCase):
    def test_single_only_is_immediate(self):
        matcher = GestureMatcher()
        self.assertEqual(matcher.edge(True, 5), ('single',))
        self.assertEqual(matcher.edge(False, 5.1), ())

    def test_long_only_configuration_does_not_delay_short_release(self):
        matcher = GestureMatcher(long=True)
        self.assertEqual(matcher.edge(True, 1), ())
        self.assertEqual(matcher.edge(False, 1.2), ('single',))

    def test_single_waits_only_for_double_window(self):
        matcher = GestureMatcher(double=True, long=True)
        self.assertEqual(matcher.edge(True, 1), ())
        self.assertEqual(matcher.edge(False, 1.1), ())
        self.assertEqual(matcher.advance(1.35), ())
        self.assertEqual(matcher.advance(1.41), ('single',))
        self.assertEqual(matcher.advance(1.6), ())

    def test_double_emits_once_and_does_not_emit_single(self):
        matcher = GestureMatcher(double=True, long=True)
        matcher.edge(True, 1)
        matcher.edge(False, 1.1)
        matcher.edge(True, 1.35)
        self.assertEqual(matcher.edge(False, 1.48), ('double',))
        self.assertEqual(matcher.advance(2), ())

    def test_long_fires_while_held_and_never_on_release(self):
        matcher = GestureMatcher(double=True, long=True)
        matcher.edge(True, 1)
        self.assertEqual(matcher.advance(1.6), ())
        self.assertEqual(matcher.advance(1.66), ('long',))
        self.assertEqual(matcher.advance(3), ())
        self.assertEqual(matcher.edge(False, 4.06), ())

    def test_short_then_hold_keeps_both_gestures(self):
        matcher = GestureMatcher(double=True, long=True)
        matcher.edge(True, 1)
        matcher.edge(False, 1.1)
        matcher.edge(True, 1.2)
        self.assertEqual(matcher.edge(False, 2), ('single', 'long'))

    def test_disconnect_cancels_waiting_taps_and_holds(self):
        matcher = GestureMatcher(double=True, long=True)
        matcher.edge(True, 1)
        matcher.edge(False, 1.1)
        matcher.edge(True, 1.2)
        matcher.reset()
        self.assertEqual(matcher.advance(2), ())
        self.assertEqual(matcher.edge(False, 3), ())


_example_node = (r'HID\{00001812-0000-1000-8000-00805F9B34FB}_DEV_VID&02248A_PID&8266_REV&0001_'
                 r'020000000001\TEST&0&0000')


class DiscoveryTests(unittest.TestCase):
    def test_extracts_only_supported_bluetooth_hid_instances(self):
        other_remote = _example_node.replace('PID&8266', 'PID&0000')
        transport = _example_node.replace('HID\\', 'BTHLEDEVICE\\')
        self.assertEqual(windows._find_selfiecom([other_remote, _example_node, transport]),
                         [(0x020000000001, _example_node)])


class MediaControlTests(unittest.TestCase):
    @patch.object(windows, '_disable_node', return_value=0)
    @patch.object(windows, '_media_status', side_effect=[(8, 0), (0, 22), (0, 22)])
    @patch.object(windows, '_media_node', return_value=42)
    def test_recheck_does_not_disable_an_already_suppressed_node_again(self, locate, status, disable):
        control = windows.MediaControl()
        control.suppress(_example_node)
        control.suppress(_example_node)
        disable.assert_called_once_with(42, 0)

    @patch.object(windows, '_disable_node', return_value=0)
    @patch.object(windows, '_media_status', side_effect=[(8, 0), (0, 22), (8, 0), (0, 22)])
    @patch.object(windows, '_media_node', side_effect=[42, 84])
    def test_reapplies_after_windows_restores_media_control(self, locate, status, disable):
        control = windows.MediaControl()
        control.suppress(_example_node)
        control.suppress(_example_node)
        self.assertEqual([call.args for call in disable.call_args_list], [(42, 0), (84, 0)])
        self.assertTrue(control.disabled)

    @patch.object(windows, '_enable_node', return_value=0)
    @patch.object(windows, '_disable_node', return_value=0)
    @patch.object(windows, '_media_status', side_effect=[(8, 0), (0, 22), (8, 0)])
    @patch.object(windows, '_media_node', return_value=42)
    def test_only_disables_temporarily_and_owns_restore(self, locate, status, disable, enable):
        control = windows.MediaControl()
        control.restore()
        enable.assert_not_called()
        control.suppress(_example_node)
        self.assertTrue(control.disabled)
        disable.assert_called_once_with(42, 0)
        control.restore()
        locate.assert_called_with(_example_node, include_offline=True)
        enable.assert_called_once_with(42, 0)
        self.assertFalse(control.disabled)

    @patch.object(windows, '_disable_node')
    @patch.object(windows, '_media_status', return_value=(0, 22))
    @patch.object(windows, '_media_node', return_value=42)
    def test_already_disabled_device_is_not_claimed(self, locate, status, disable):
        control = windows.MediaControl()
        with self.assertRaises(OSError):
            control.suppress(_example_node)
        disable.assert_not_called()
        self.assertFalse(control.disabled)

    @patch.object(windows, '_enable_node', return_value=0)
    @patch.object(windows, '_disable_node', return_value=0)
    @patch.object(windows, '_media_status', side_effect=[(8, 0), (8, 0), (8, 0)])
    @patch.object(windows, '_media_node', return_value=42)
    def test_unconfirmed_disable_is_rolled_back(self, locate, status, disable, enable):
        control = windows.MediaControl()
        with self.assertRaises(OSError):
            control.suppress(_example_node)
        enable.assert_called_once_with(42, 0)
        self.assertFalse(control.disabled)


if __name__ == '__main__':
    unittest.main()
