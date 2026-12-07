"""Windows Bluetooth diagnostics and shortcut injection for one paired device."""

import base64
import ctypes as c
from ctypes import wintypes as w
import os
import re
from pathlib import Path
import subprocess
import threading
import time
import uuid

from protocol import PacketBinding, bthport_packet


_u64 = c.c_uint64
_ptr = c.c_void_p
_etw = c.WinDLL('advapi32', use_last_error=True)
_user = c.WinDLL('user32', use_last_error=True)
_kernel = c.WinDLL('kernel32', use_last_error=True)
_cfg = c.WinDLL('cfgmgr32')
_provider = uuid.UUID('8a1f9517-3a8c-4a9e-a018-4f17a200f277').bytes_le


class WnodeHeader(c.Structure):
    _fields_ = [('size', w.ULONG), ('provider', w.ULONG), ('context', _u64),
                ('timestamp', _u64), ('guid', c.c_ubyte * 16), ('clock', w.ULONG), ('flags', w.ULONG)]


class TraceProperties(c.Structure):
    _fields_ = [('header', WnodeHeader)] + [(name, w.ULONG) for name in (
        'buffer_kb', 'min_buffers', 'max_buffers', 'max_file', 'mode', 'flush_timer',
        'enable_flags', 'age_limit', 'buffers', 'free_buffers', 'lost_events', 'written',
        'log_lost', 'real_time_lost')] + [('logger_thread', _ptr), ('path_offset', w.ULONG), ('name_offset', w.ULONG)]


class EventDescriptor(c.Structure):
    _fields_ = [('id', w.USHORT), ('version', c.c_ubyte), ('channel', c.c_ubyte),
                ('level', c.c_ubyte), ('opcode', c.c_ubyte), ('task', w.USHORT), ('keyword', _u64)]


class EventHeader(c.Structure):
    _fields_ = [(name, w.USHORT) for name in ('size', 'type', 'flags', 'properties')] + [
        ('tid', w.ULONG), ('pid', w.ULONG), ('timestamp', _u64), ('provider', c.c_ubyte * 16),
        ('descriptor', EventDescriptor), ('cpu_time', _u64), ('activity', c.c_ubyte * 16)]


class EventRecord(c.Structure):
    _fields_ = [('header', EventHeader), ('buffer_context', w.ULONG), ('extended_count', w.USHORT),
                ('length', w.USHORT), ('extended_data', _ptr), ('data', _ptr), ('context', _ptr)]


_callback_type = c.WINFUNCTYPE(None, c.POINTER(EventRecord))


class TraceLogfile(c.Structure):
    # EVENT_TRACE followed by TRACE_LOGFILE_HEADER occupies 368 bytes on x64.
    _fields_ = [('path', w.LPCWSTR), ('name', w.LPCWSTR), ('time', _u64), ('read', w.ULONG),
                ('mode', w.ULONG), ('trace_headers', c.c_ubyte * 368), ('buffer_callback', _ptr),
                ('buffer_size', w.ULONG), ('filled', w.ULONG), ('lost', w.ULONG),
                ('record_callback', _callback_type), ('kernel_trace', w.ULONG), ('context', _ptr)]


def _api(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = arguments
    return function


_start_trace = _api(_etw, 'StartTraceW', w.ULONG, c.POINTER(_u64), w.LPCWSTR, _ptr)
_control_trace = _api(_etw, 'ControlTraceW', w.ULONG, _u64, w.LPCWSTR, _ptr, w.ULONG)
_enable_trace = _api(_etw, 'EnableTraceEx2', w.ULONG, _u64, _ptr, w.ULONG, c.c_ubyte, _u64, _u64, w.ULONG, _ptr)
_open_trace = _api(_etw, 'OpenTraceW', _u64, c.POINTER(TraceLogfile))
_process_trace = _api(_etw, 'ProcessTrace', w.ULONG, c.POINTER(_u64), w.ULONG, _ptr, _ptr)
_close_trace = _api(_etw, 'CloseTrace', w.ULONG, _u64)
_session_id = _api(_kernel, 'ProcessIdToSessionId', w.BOOL, w.DWORD, c.POINTER(w.DWORD))
_locate_node = _api(_cfg, 'CM_Locate_DevNodeW', w.DWORD, c.POINTER(w.DWORD), w.LPCWSTR, w.ULONG)
_node_status = _api(_cfg, 'CM_Get_DevNode_Status', w.DWORD, c.POINTER(w.ULONG), c.POINTER(w.ULONG), w.DWORD, w.ULONG)
_disable_node = _api(_cfg, 'CM_Disable_DevNode', w.DWORD, w.DWORD, w.ULONG)
_enable_node = _api(_cfg, 'CM_Enable_DevNode', w.DWORD, w.DWORD, w.ULONG)

_device_ids_size = _api(_cfg, 'CM_Get_Device_ID_List_SizeW', w.DWORD, c.POINTER(w.ULONG), w.LPCWSTR, w.ULONG)
_device_ids = _api(_cfg, 'CM_Get_Device_ID_ListW', w.DWORD, w.LPCWSTR, w.LPWSTR, w.ULONG, w.ULONG)
_selfiecom = re.compile(
    r'HID\\\{00001812-0000-1000-8000-00805F9B34FB\}_DEV_VID&02248A_PID&8266_REV&0001_([0-9A-F]{12})\\[^\\]+', re.I)


def _config_check(result, operation):
    if result:
        raise OSError(f'{operation}失败（{result:#x}）')


def _find_selfiecom(ids):
    return [(int(match[1], 16), instance) for instance in ids if (match := _selfiecom.fullmatch(instance))]


def _discover_devices():
    flags = 0x101  # Enumerator filter + devices currently present.
    size = w.ULONG()
    for _ in range(2):
        _config_check(_device_ids_size(c.byref(size), 'HID', flags), '查询 HID 设备列表长度')
        buffer = c.create_unicode_buffer(size.value)
        result = _device_ids('HID', buffer, size.value, flags)
        if result != 0x1a:  # CR_BUFFER_SMALL if the list changed between calls.
            _config_check(result, '读取 HID 设备列表')
            return _find_selfiecom(buffer[:].split('\0'))
    raise OSError('HID 设备列表正在变化')


def _media_node(instance, include_offline=False):
    node = w.DWORD()
    _config_check(_locate_node(c.byref(node), instance, int(include_offline)), '查找 SelfieCom 媒体控制设备')
    return node.value


def _media_status(node):
    status, problem = w.ULONG(), w.ULONG()
    _config_check(_node_status(c.byref(status), c.byref(problem), node, 0), '读取 SelfieCom 媒体控制状态')
    return status.value, problem.value


class MediaControl:
    """Own only the temporary disable performed by this instance."""

    def __init__(self):
        self._owned_instance = None

    @property
    def disabled(self):
        return self._owned_instance is not None

    def suppress(self, instance):
        if not instance or not _selfiecom.fullmatch(instance):
            raise OSError('未识别到 SelfieCom 媒体控制设备。')
        if self.disabled and self._owned_instance != instance:
            self.restore()
        node = _media_node(instance)
        status, problem = _media_status(node)
        if self.disabled and problem == 22:
            return
        if problem or not status & 8:
            raise OSError('SelfieCom 的媒体控制设备未启用，请确认遥控器已连接。')

        # No CM_DISABLE_PERSIST. Windows can recover the device on reboot after an abrupt exit.
        _config_check(_disable_node(node, 0), '停用 SelfieCom 媒体控制')
        self._owned_instance = instance
        try:
            if _media_status(node)[1] != 22:
                raise OSError('Windows 没有确认媒体控制已停用。')
        except OSError:
            self.restore()
            raise

    def restore(self):
        if not self.disabled:
            return
        node = _media_node(self._owned_instance, include_offline=True)
        _config_check(_enable_node(node, 0), '恢复 SelfieCom 媒体控制')
        if _media_status(node)[1] == 22:
            raise OSError('Windows 仍显示 SelfieCom 媒体控制已停用。')
        self._owned_instance = None


def _check(result):
    if result:
        raise c.WinError(result)


class BluetoothTrace:
    def __init__(self, on_packet):
        if c.sizeof(_ptr) != 8:
            raise RuntimeError('需要 64 位 Windows。')
        self.on_packet = on_packet
        session = w.DWORD()
        if not _session_id(os.getpid(), c.byref(session)):
            raise c.WinError(c.get_last_error())
        self.name = f'SelfieComShortcut_{session.value}'
        self.session = _u64()
        self.guid = uuid.uuid4().bytes_le
        self.record_callback = _callback_type(self._event)
        self.logfile = TraceLogfile(name=self.name, mode=0x10000100, record_callback=self.record_callback)
        self.trace_handle = None
        self.reader = None
        self.flush_worker = None
        self.reader_finished = threading.Event()
        self.closed = threading.Event()
        self.properties = self._properties()

    def _properties(self):
        memory = c.create_string_buffer(c.sizeof(TraceProperties) + 512)
        props = TraceProperties.from_buffer(memory)
        props.header.size = c.sizeof(memory)
        props.header.guid[:] = self.guid
        props.header.clock = 2
        props.header.flags = 0x20000
        props.buffer_kb, props.min_buffers, props.max_buffers = 64, 4, 16
        props.mode, props.flush_timer = 0x100, 1
        props.name_offset = c.sizeof(TraceProperties)
        encoded_name = (self.name + '\0').encode('utf-16-le')
        c.memmove(c.addressof(memory) + props.name_offset, encoded_name, len(encoded_name))
        return memory

    def __enter__(self):
        result = _start_trace(c.byref(self.session), self.name, self.properties)
        if result == 183:  # The process mutex guarantees any named session here is stale.
            _check(_control_trace(0, self.name, self.properties, 1))
            self.properties = self._properties()
            result = _start_trace(c.byref(self.session), self.name, self.properties)
        _check(result)
        try:
            _check(_enable_trace(self.session, c.c_char_p(_provider), 1, 4, 0x8000000000000000, 0, 0, None))
            handle = _open_trace(c.byref(self.logfile))
            if handle == 0xffffffffffffffff:
                raise c.WinError(c.get_last_error())
            self.trace_handle = _u64(handle)
            self.reader = threading.Thread(target=self._read, daemon=True)
            self.reader.start()
            self.flush_worker = threading.Thread(target=self._flush, daemon=True)
            self.flush_worker.start()
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *_):
        self.closed.set()
        if self.flush_worker:
            self.flush_worker.join(1)
        _control_trace(self.session, self.name, self.properties, 1)
        if self.trace_handle is not None:
            _close_trace(self.trace_handle)
        if self.reader:
            self.reader.join(1)

    def _read(self):
        try:
            _process_trace(c.byref(self.trace_handle), 1, None, None)
        finally:
            self.reader_finished.set()

    def _flush(self):
        buffer = self._properties()
        while not self.closed.wait(0.08):
            _control_trace(self.session, self.name, buffer, 3)

    def _event(self, event):
        record = event.contents
        desc = record.header.descriptor
        if desc.id == 402 and desc.version == 0 and bytes(record.header.provider) == _provider and record.data:
            packet = bthport_packet(c.string_at(record.data, record.length))
            if packet is not None:
                # ProcessTrace supplies FILETIME. Translate it to the gesture timer's clock.
                event_time = (record.header.timestamp - 116444736000000000) / 10_000_000
                arrival = time.monotonic()
                lag = time.time() - event_time
                when = arrival - lag if 0 < lag < 3 else arrival
                self.on_packet(*packet, when)


_GATT_PROBE = r'''
$ErrorActionPreference="Stop"
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$type=[Windows.Devices.Bluetooth.BluetoothLEDevice,Windows.Devices.Bluetooth,ContentType=WindowsRuntime]
$result=[Windows.Devices.Bluetooth.GenericAttributeProfile.GattDeviceServicesResult,Windows.Devices.Bluetooth,ContentType=WindowsRuntime]
$cache=[Windows.Devices.Bluetooth.BluetoothCacheMode,Windows.Devices.Bluetooth,ContentType=WindowsRuntime]
$asTask=[System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq "AsTask" -and $_.IsGenericMethodDefinition -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -like "IAsyncOperation*" } | Select-Object -First 1
$task=$asTask.MakeGenericMethod($type).Invoke($null,@($type::FromBluetoothAddressAsync([uint64]0xDEVICE_ADDRESS)))
if(!$task.Wait(3000)){exit 2}
$device=$task.Result
if(!$device){exit 0}
try {
    if($device.ConnectionStatus.ToString() -ne "Connected"){exit 0}
    if("MARKER"){
        $operation=$device.GetGattServicesForUuidAsync([Guid]"MARKER",$cache::Uncached)
        $query=$asTask.MakeGenericMethod($result).Invoke($null,@($operation))
        if(!$query.Wait(4000)){exit 2}
    }
    [Console]::WriteLine("connected")
} finally { $device.Dispose() }
'''
_powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'


def _query_connection(address, marker):
    script = _GATT_PROBE.replace('DEVICE_ADDRESS', f'{address:012X}').replace('MARKER', str(marker) if marker else '')
    encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
    result = subprocess.run([str(_powershell), '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
                            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=9)
    return ('connected' if b'connected' in result.stdout else 'offline') if not result.returncode else 'unknown'


class RemoteMonitor:
    def __init__(self, events, stop):
        self.events = events
        self.stop = stop
        self.binding = PacketBinding()
        self.lock = threading.Lock()
        self.instance = None

    def run(self):
        try:
            with BluetoothTrace(self._on_packet) as trace:
                while not self.stop.is_set():
                    if trace.reader_finished.is_set():
                        raise RuntimeError('蓝牙诊断会话已经停止。')
                    try:
                        devices = _discover_devices()
                    except OSError:
                        devices = []
                    address, instance = devices[0] if len(devices) == 1 else (None, None)
                    with self.lock:
                        if instance != self.instance:
                            self.binding.clear()
                            self.instance = instance
                            self.events.put(('reset', None))
                            self.events.put(('device', instance))
                        marker = uuid.uuid4() if instance and self.binding.handle is None else None
                        if marker:
                            self.binding.begin_probe(marker)
                    try:
                        state = _query_connection(address, marker) if instance else 'offline'
                    except subprocess.TimeoutExpired:
                        state = 'unknown'
                    with self.lock:
                        if state != 'connected':
                            if self.binding.handle is not None:
                                self.events.put(('reset', None))
                            self.binding.clear()
                        ready = self.binding.handle is not None
                        if len(devices) > 1:
                            label = '检测到多只 SelfieCom · 请只连接一只'
                        elif state == 'offline':
                            label = '未连接 · 请接通遥控器并检查 Windows 蓝牙'
                        elif state == 'unknown':
                            label = '暂时无法读取蓝牙状态 · 正在重试'
                        elif ready:
                            label = '已连接 · 圆键可用'
                        else:
                            label = '蓝牙已连接 · 正在识别圆键来源'
                        self.events.put(('status', label))
                    self.stop.wait(4 if ready else 2)
        except (OSError, RuntimeError) as error:
            self.events.put(('status', f'监听失败 · {error}'))

    def _on_packet(self, kind, packet, when):
        with self.lock:
            previous = self.binding.handle
            was_held = self.binding.held
            self.binding.observe(kind, packet)
            current = self.binding.handle
            if current != previous:
                self.events.put(('reset', None))
                label = '已连接 · 圆键可用' if current is not None else '蓝牙已断开 · 正在等待重连'
                self.events.put(('status', label))
            elif current is not None and was_held != self.binding.held:
                self.events.put(('edge', (self.binding.held, when)))


class KeyboardInput(c.Structure):
    _fields_ = [('key', w.WORD), ('scan', w.WORD), ('flags', w.DWORD), ('time', w.DWORD), ('extra', c.c_size_t)]


class MouseInput(c.Structure):
    _fields_ = [('x', w.LONG), ('y', w.LONG), ('data', w.DWORD), ('flags', w.DWORD), ('time', w.DWORD), ('extra', c.c_size_t)]


class InputData(c.Union):
    _fields_ = [('keyboard', KeyboardInput), ('mouse', MouseInput)]


class Input(c.Structure):
    _fields_ = [('type', w.DWORD), ('data', InputData)]


_send_input = _api(_user, 'SendInput', w.UINT, w.UINT, c.POINTER(Input), c.c_int)
_key_state = _api(_user, 'GetKeyState', w.SHORT, c.c_int)
_mutex = _api(_kernel, 'CreateMutexW', w.HANDLE, _ptr, w.BOOL, w.LPCWSTR)


def claim_instance():
    handle = _mutex(None, False, r'Local\SelfieComShortcut')
    if not handle:
        raise c.WinError(c.get_last_error())
    return None if c.get_last_error() == 183 else handle


def modifiers_down():
    return tuple(bool(_key_state(code) & 0x8000) for code in (0x11, 0x12, 0x10))


def send_shortcut(keys):
    def key_input(key, release):
        extended = key in {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2d, 0x2e, 0x6f, 0x90}
        return Input(1, InputData(keyboard=KeyboardInput(key, 0, 2 * release + extended, 0, 0)))

    inputs = [key_input(key, False) for key in keys] + [key_input(key, True) for key in reversed(keys)]
    count = _send_input(len(inputs), (Input * len(inputs))(*inputs), c.sizeof(Input))
    if 0 < count < len(inputs):
        releases = [key_input(key, True) for key in reversed(keys[:count])]
        _send_input(len(releases), (Input * len(releases))(*releases), c.sizeof(Input))
    return count == len(inputs)
