from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

from gestures import GestureMatcher
from windows import MediaControl, RemoteMonitor, claim_instance, modifiers_down, send_shortcut


_settings_path = Path(os.environ['LOCALAPPDATA']) / 'SelfieComShortcut' / 'settings.json'
_modifier_codes = {0x10, 0x11, 0x12, 0x5b, 0x5c, 0xa0, 0xa1, 0xa2, 0xa3, 0xa4, 0xa5}
_gesture_labels = {'single': '单击', 'double': '快速双击', 'long': '长按'}
_app_name = 'mini remote'


@dataclass(frozen=True)
class Shortcut:
    key: int = 0x56
    name: str = 'V'
    ctrl: bool = True
    alt: bool = True
    shift: bool = True

    @property
    def keys(self):
        return [key for key, required in zip((0xa2, 0xa4, 0xa0), (self.ctrl, self.alt, self.shift)) if required] + [self.key]

    @property
    def label(self):
        return ' + '.join([name for name, required in zip(('Ctrl', 'Alt', 'Shift'), (self.ctrl, self.alt, self.shift)) if required] + [self.name])

    @classmethod
    def parse(cls, raw):
        if raw is None:
            return None
        shortcut = cls(**raw)
        if (type(shortcut.key) is not int or not 0 < shortcut.key < 0xff or shortcut.key in _modifier_codes
                or not isinstance(shortcut.name, str) or not 0 < len(shortcut.name) <= 30
                or any(type(v) is not bool for v in (shortcut.ctrl, shortcut.alt, shortcut.shift))):
            raise ValueError('Invalid shortcut')
        return shortcut


@dataclass(frozen=True)
class Settings:
    single: Shortcut | None = Shortcut()
    double: Shortcut | None = None
    long: Shortcut | None = None
    enabled: bool = False

    @classmethod
    def load(cls):
        try:
            raw = json.loads(_settings_path.read_text(encoding='utf-8'))
            if not isinstance(raw, dict) or type(raw.get('enabled')) is not bool:
                return cls()
            enabled = raw.pop('enabled')
            if 'key' in raw:
                return cls(single=Shortcut.parse(raw), enabled=enabled)
            return cls(**{name: Shortcut.parse(raw[name]) for name in _gesture_labels}, enabled=enabled)
        except (OSError, TypeError, ValueError, KeyError):
            pass
        return cls()

    def save(self):
        _settings_path.parent.mkdir(parents=True, exist_ok=True)
        staging = _settings_path.with_suffix('.tmp')
        staging.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        staging.replace(_settings_path)


class Window:
    def __init__(self, root):
        self.root = root
        self.settings = Settings.load()
        self.status = tk.StringVar(value='正在检查蓝牙连接…')
        self.shortcuts = {name: tk.StringVar() for name in _gesture_labels}
        self.capture_buttons = {}
        self.last_press = tk.StringVar(value='最近按键　暂无')
        self.enabled = tk.BooleanVar(value=self.settings.enabled)
        self.shortcut_only = tk.BooleanVar(value=True)
        self.media_status = tk.StringVar(value='音量键　等待遥控器连接')
        self.media = MediaControl()
        self.remote_ready = False
        self.remote_instance = None
        self.recording = None
        self.matcher = GestureMatcher(double=self.settings.double is not None, long=self.settings.long is not None)
        self.events = queue.SimpleQueue()
        self.stop = threading.Event()
        self.monitor = threading.Thread(target=RemoteMonitor(self.events, self.stop).run, daemon=True)

        root.title(_app_name)
        root.minsize(510, 510)
        root.geometry('550x525')
        root.configure(bg='#f3f7f5')
        self._layout()
        root.bind('<KeyPress>', self._capture)
        root.protocol('WM_DELETE_WINDOW', self._close)
        self.monitor.start()
        root.after(30, self._refresh)
        root.after(250, self._poll_media)

    def _layout(self):
        root = self.root
        card = tk.Frame(root, bg='#f3f7f5', padx=24, pady=17)
        card.pack(fill='both', expand=True)
        card.columnconfigure(0, weight=1)
        card.columnconfigure(1, minsize=120)
        card.columnconfigure(2, minsize=54)
        body = ('Microsoft YaHei UI', 10)
        labels = {'bg': '#f3f7f5', 'fg': '#243b32', 'font': body, 'anchor': 'w'}
        tk.Label(card, text=_app_name, bg='#f3f7f5', fg='#184d40',
                 font=('Microsoft YaHei UI', 20, 'bold'), anchor='w').grid(row=0, column=0, columnspan=3, sticky='ew')
        tk.Label(card, textvariable=self.status, **labels).grid(row=1, column=0, columnspan=3, sticky='ew', pady=(13, 13))
        for index, (name, label) in enumerate(_gesture_labels.items()):
            row = 2 + index * 2
            tk.Label(card, text=label, **labels).grid(row=row, column=0, sticky='ew', pady=(0, 3))
            tk.Label(card, textvariable=self.shortcuts[name], bg='white', fg='#163c33', anchor='w',
                     font=body, padx=10, relief='solid', bd=1).grid(row=row+1, column=0, sticky='nsew', padx=(0, 8), pady=(0, 8), ipady=4)
            button = tk.Button(card, text='录入快捷键', command=lambda gesture=name: self._toggle_capture(gesture), font=body,
                               bg='#184d40', fg='white', activebackground='#296552', activeforeground='white',
                               relief='flat', bd=0, padx=6, pady=3)
            button.grid(row=row+1, column=1, sticky='nsew', pady=(0, 8))
            ttk.Button(card, text='清除', command=lambda gesture=name: self._clear(gesture)).grid(
                row=row+1, column=2, sticky='nsew', padx=(6, 0), pady=(0, 8))
            self.capture_buttons[name] = button
        self._update_shortcuts()
        style = ttk.Style(root)
        style.configure('Remote.TCheckbutton', background='#f3f7f5', foreground='#243b32', font=body)
        ttk.Checkbutton(card, text='按下圆键时发送快捷键', style='Remote.TCheckbutton', variable=self.enabled,
                        command=self._save_enabled).grid(row=8, column=0, columnspan=3, sticky='w', pady=(8, 7))
        self.only_button = ttk.Checkbutton(card, text='仅发送快捷键 · 不调音量', style='Remote.TCheckbutton',
                                           variable=self.shortcut_only, command=self._set_shortcut_only)
        self.only_button.grid(row=9, column=0, columnspan=3, sticky='w', pady=(0, 3))
        tk.Label(card, textvariable=self.media_status, **labels).grid(row=10, column=0, columnspan=3, sticky='ew', pady=(0, 7))
        tk.Label(card, textvariable=self.last_press, **labels).grid(row=11, column=0, columnspan=3, sticky='ew', pady=(0, 8))
        note = tk.Label(card, text='最小化后仍可使用。关闭「仅发送快捷键」或退出工具时会恢复系统音量键。',
                        bg='#f3f7f5', fg='#52685e', font=body, anchor='w', justify='left')
        note.grid(row=12, column=0, columnspan=3, sticky='ew')
        note.bind('<Configure>', lambda event: note.configure(wraplength=event.width))

    def _toggle_capture(self, gesture):
        self._set_capture(None if self.recording == gesture else gesture)

    def _set_capture(self, gesture):
        self.recording = gesture
        self.matcher.reset()
        self._update_shortcuts()
        if gesture:
            self.capture_buttons[gesture].focus_set()

    def _update_shortcuts(self):
        for name, variable in self.shortcuts.items():
            active = self.recording == name
            shortcut = getattr(self.settings, name)
            variable.set('请按键盘组合键 · Esc 取消' if active else shortcut.label if shortcut else '未设置')
            self.capture_buttons[name].configure(text='取消' if active else '录入快捷键')

    def _clear(self, gesture):
        if self._save(replace(self.settings, **{gesture: None})):
            self._set_capture(None)

    def _capture(self, event):
        if not self.recording:
            return None
        ctrl, alt, shift = modifiers_down()
        if event.keysym == 'Escape' and not (ctrl or alt or shift):
            self._set_capture(None)
        elif 0 < event.keycode < 0xff and event.keycode not in _modifier_codes:
            name = event.keysym.upper() if len(event.keysym) == 1 else event.keysym
            shortcut = Shortcut(event.keycode, name, ctrl, alt, shift)
            if self._save(replace(self.settings, **{self.recording: shortcut})):
                self._set_capture(None)
        return 'break'

    def _save_enabled(self):
        old = self.settings
        candidate = replace(old, enabled=self.enabled.get())
        if (not candidate.enabled and not self._restore_media()) or not self._save(candidate):
            self.enabled.set(old.enabled)
        self._sync_media()

    def _poll_media(self):
        if not self.stop.is_set():
            self._sync_media()
            self.root.after(250, self._poll_media)

    def _sync_media(self):
        if not self.shortcut_only.get():
            status = '音量键　允许调整'
        elif not self.settings.enabled:
            status = '音量键　等待开启快捷键发送'
        elif not self.remote_ready:
            status = '音量键　等待遥控器连接'
        else:
            try:
                self.media.suppress(self.remote_instance)
            except OSError:
                status = '音量键　尚未拦截 · 会自动重试'
            else:
                status = '音量键　已拦截'
        if self.media_status.get() != status:
            self.media_status.set(status)

    def _set_shortcut_only(self):
        if not self.shortcut_only.get() and not self._restore_media():
            self.shortcut_only.set(True)
        self._sync_media()

    def _restore_media(self):
        try:
            self.media.restore()
        except OSError as error:
            messagebox.showerror('无法恢复音量键', f'{error}\n请保持遥控器连接后重试。', parent=self.root)
            return False
        return True

    def _save(self, candidate):
        try:
            candidate.save()
        except OSError as error:
            messagebox.showerror('无法保存快捷键', str(error), parent=self.root)
            return False
        self.settings = candidate
        self.matcher = GestureMatcher(double=candidate.double is not None, long=candidate.long is not None)
        return True

    def _dispatch(self, actions):
        for gesture in actions:
            shortcut = getattr(self.settings, gesture)
            outcome = '未设置快捷键' if shortcut is None else '已识别'
            if shortcut is not None and self.settings.enabled:
                outcome = '已发送快捷键' if send_shortcut(shortcut.keys) else '快捷键发送失败'
            self.last_press.set(f'最近按键　{time.strftime("%H:%M:%S")} · {_gesture_labels[gesture]} · {outcome}')

    def _refresh(self):
        while not self.events.empty():
            kind, value = self.events.get_nowait()
            if kind == 'status':
                self.status.set(value)
                ready = value == '已连接 · 圆键可用'
                if ready != self.remote_ready:
                    self.remote_ready = ready
                    if not self.stop.is_set():
                        self._sync_media()
            elif kind == 'reset':
                self.matcher.reset()
            elif kind == 'device':
                self.remote_instance = value
                self.remote_ready = False
                if not self.stop.is_set():
                    self._sync_media()
            elif not self.stop.is_set() and not self.recording:
                self._dispatch(self.matcher.edge(*value))
        if not self.stop.is_set() and not self.recording:
            self._dispatch(self.matcher.advance(time.monotonic() - 0.10))
        if self.stop.is_set() and not self.monitor.is_alive():
            self.root.destroy()
        else:
            self.root.after(30, self._refresh)

    def _close(self):
        if not self._restore_media() and not messagebox.askyesno(
                '仍要退出？', '恢复没有成功。重启 Windows 后会重新启用音量键。', parent=self.root):
            return
        self.stop.set()
        self.root.withdraw()


def main():
    root = tk.Tk()
    if claim_instance() is None:
        root.withdraw()
        messagebox.showinfo(_app_name, '软件已经在运行。')
        root.destroy()
        return
    window = Window(root)
    try:
        root.mainloop()
    finally:
        try:
            window.media.restore()
        except OSError:
            pass  # The disable was nonpersistent, so a Windows restart also recovers it.


if __name__ == '__main__':
    main()
