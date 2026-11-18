# -*- coding: utf-8 -*-
"""MHGU 工坊 3.0.0 —— arc 浏览器 + 材质编辑器（主题 / 设置 / 动效）

新增：
  * 主题预设：暗夜紫（默认，黑灰+紫）、石墨黑、深海蓝、暗血红、亮白
  * 设置窗口：切换主题、窗口不透明度、字号、标题栏背景图（近似模糊）、动效开关
  * 动效：启动淡入、树行悬停高亮、打开 arc 时的进度条
  * 半透明：整窗 alpha（Windows 支持）
  * 设置自动保存到 MHGUWorkshop.json
"""
import json
import os
import shutil
import struct
import sys
import time
import zlib

APP_NAME = 'MHGU 工坊'
APP_VER = '5.7.0'
MAGIC = b'ARC\x00'
NAME_LEN = 64
ENTRY_LEN = 80
EXT = {b'TEX\x00': '.tex', b'MOD\x00': '.mod', b'MRL\x00': '.mrl',
       b'CTC\x00': '.ctc', b'XFS\x00': '.xfs', b'ADR\x00': '.adr',
       b'EMS\x00': '.ems', b'SBC\x00': '.sbc'}

#: 条目表里的 hash 是按 magic 固定的官方常量（和路径无关，游戏按名字查条目）
ARC_HASH_BY_MAGIC = {
    b'TEX\x00': 0x241F5DEB,
    b'MRL\x00': 0x2749C8A8,
    b'MOD\x00': 0x58A15856,
    b'CTC\x00': 0x535D969F,
    b'XFS\x00': 0x66C89ED2,
    b'CCL\x00': 0x0026E7FF,
}

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS = os.path.join(HERE, 'MHGUWorkshop.json')

THEMES = {
    'dark-purple': dict(
        name='暗夜紫', ttk_theme='clam',
        bg='#141218', panel='#1b1826', field='#241f31', head='#2a2140',
        head_fg='#f3ecff', head_sub='#b9a8e0',
        fg='#e8e3f5', dim='#9b93b5', accent='#8b5cf6', accent2='#a78bfa',
        stripe='#1f1b2b', sel='#4c2f8f', border='#332b47',
        ok='#5eead4', warn='#fb7185', status='#171420'),
    'graphite': dict(
        name='石墨黑', ttk_theme='clam',
        bg='#111213', panel='#17181a', field='#202225', head='#232427',
        head_fg='#f2f3f5', head_sub='#9aa0a6',
        fg='#e3e4e6', dim='#8e9296', accent='#9aa0a6', accent2='#c3c7cb',
        stripe='#1b1c1e', sel='#3a3d41', border='#2b2d30',
        ok='#68d391', warn='#f87171', status='#141517'),
    'deep-blue': dict(
        name='深海蓝', ttk_theme='clam',
        bg='#0b1220', panel='#111a2b', field='#16243a', head='#122544',
        head_fg='#eaf2ff', head_sub='#8fb3e0',
        fg='#dbe7f7', dim='#8fa3bd', accent='#3b82f6', accent2='#60a5fa',
        stripe='#0f1727', sel='#1e3a6b', border='#1e3350',
        ok='#34d399', warn='#f87171', status='#0d1626'),
    'dark-red': dict(
        name='暗血红', ttk_theme='clam',
        bg='#160f10', panel='#1e1416', field='#2a1a1d', head='#3a1a1f',
        head_fg='#ffeef0', head_sub='#e0a8b0',
        fg='#f6e4e6', dim='#b58b92', accent='#ef4444', accent2='#f87171',
        stripe='#1a1113', sel='#5c1f27', border='#3a2226',
        ok='#4ade80', warn='#fca5a5', status='#120b0c'),
    'light': dict(
        name='亮白', ttk_theme='clam',
        bg='#f4f5f7', panel='#ffffff', field='#ffffff', head='#1f4e79',
        head_fg='#ffffff', head_sub='#cfe0f5',
        fg='#202124', dim='#666a70', accent='#1f4e79', accent2='#2d6cdf',
        stripe='#f4f6f9', sel='#cfe2ff', border='#d5d9e0',
        ok='#0f7b3f', warn='#c00000', status='#eef1f5'),
}
THEME_ORDER = ['dark-purple', 'graphite', 'deep-blue', 'dark-red', 'light']

DEF_SETTINGS = dict(theme='light', opacity=100, font_size=9, animations=True)


def load_settings():
    s = dict(DEF_SETTINGS)
    try:
        with open(SETTINGS, encoding='utf-8') as fh:
            s.update(json.load(fh) or {})
    except Exception:
        pass
    if s.get('theme') not in THEMES:
        s['theme'] = DEF_SETTINGS['theme']
    return s


def save_settings(s):
    try:
        with open(SETTINGS, 'w', encoding='utf-8') as fh:
            json.dump(s, fh, ensure_ascii=False, indent=2)
    except Exception:
        pass


# ---------------------------------------------------------------- arc 读写
def parse_arc(data):
    if data[:4] != MAGIC:
        raise ValueError('不是 .arc 文件')
    ver, cnt = struct.unpack_from('<HH', data, 4)
    out = []
    for i in range(cnt):
        o = 0x0C + ENTRY_LEN * i
        name = data[o:o + NAME_LEN].split(b'\x00', 1)[0].decode('utf-8', 'replace')
        h, csz, flag, ofs = struct.unpack_from('<4I', data, o + 64)
        raw = data[ofs:ofs + csz]
        try:
            body, is_zlib = zlib.decompress(raw), True
        except Exception:
            body, is_zlib = raw, False
        out.append(dict(index=i, name=name, hash=h, csz=csz, flag=flag, ofs=ofs,
                        raw=raw, body=body, zlib=is_zlib,
                        flag_comp=bool(flag & 0x40000000)))
    return dict(ver=ver, entries=out)


def build_arc(parsed, base=0x8000):
    entries = parsed['entries']
    # 条目表 80B/条；条目多了会顶到数据区起点，按 32KB 整块往后推（官方也有 0x10000 的）
    need = 0x0C + ENTRY_LEN * len(entries)
    if base < need:
        base = ((need + 0x7FFF) // 0x8000) * 0x8000
    head = MAGIC + struct.pack('<HH', parsed['ver'], len(entries)) + b'\0\0\0\0'
    table, body_bytes, pos = bytearray(), bytearray(), base
    for e in entries:
        if e['zlib']:
            raw = zlib.compress(e['body'], 9)
            flag = 0x40000000 | (len(e['body']) & 0x3FFFFFFF)
        else:
            raw = e['body']
            flag = len(e['body'])
        table += e['name'].encode('utf-8').ljust(NAME_LEN, b'\0')[:NAME_LEN]
        table += struct.pack('<4I', e['hash'], len(raw), flag, pos)
        body_bytes += raw
        pos += len(raw)
        pad = (-pos) % 8
        if pad:
            body_bytes += b'\0' * pad
            pos += pad
    gap = base - 0x0C - ENTRY_LEN * len(entries)
    if gap < 0:
        raise ValueError('条目太多放不下表')
    return head + bytes(table) + b'\0' * gap + bytes(body_bytes)


def bad_flags(parsed):
    return [e for e in parsed['entries'] if e['zlib'] != e['flag_comp']]


def kind_of(e):
    return EXT.get(e['body'][:4], '')


def kind_label(e):
    b = e['body'][:4]
    return {b'TEX\x00': 'TEX', b'MOD\x00': 'MOD', b'MRL\x00': 'MRL',
            b'CTC\x00': 'CTC', b'XFS\x00': 'XFS'}.get(b, b[:3].decode('ascii', 'replace'))


def human(n):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return ('%d %s' % (n, unit)) if unit == 'B' else ('%.1f %s' % (n, unit))
        n /= 1024.0


# ---------------------------------------------------------------- 条目增删改
def arc_hash_for(body):
    """新条目的 hash：按 magic 取官方常量，认不出的就给 0。"""
    return ARC_HASH_BY_MAGIC.get(bytes(body[:4]), 0)


def clean_entry_name(name):
    """条目名规整： 分隔、去掉扩展名、≤63 字节（表里 name 字段 64 字节）。"""
    s = (name or '').strip().replace('/', '\\')
    for ext in ('.tex', '.mod', '.mrl', '.ctc', '.xfs', '.ccl', '.adr', '.ems',
                '.sbc', '.arc'):
        if s.lower().endswith(ext):
            s = s[:-len(ext)]
            break
    s = s.strip('\\')
    if not s:
        raise ValueError('条目名不能为空')
    n = len(s.encode('utf-8'))
    if n > NAME_LEN - 1:
        raise ValueError('条目名最长 %d 字节（现在 %d）' % (NAME_LEN - 1, n))
    return s


def make_entry(name, body):
    """按现有条目的字段结构造一条新条目（默认 zlib 压缩、压缩位一致）。"""
    body = bytes(body)
    raw = zlib.compress(body, 9)
    return dict(index=-1, name=name, hash=arc_hash_for(body), csz=len(raw),
                flag=0x40000000 | len(body), ofs=0, raw=raw, body=body,
                zlib=True, flag_comp=True)


# ---------------------------------------------------------------- GUI
def run_gui(initial=None):
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, simpledialog
    from tkinter import font as tkfont

    sys.path.insert(0, HERE)
    try:
        import MrlEditor as ME
    except Exception as exc:                                # noqa: BLE001
        raise SystemExit('需要同目录的 MrlEditor.py：%s' % exc)

    cfg = load_settings()
    _env_theme = os.environ.get('WORKSHOP_THEME')
    if _env_theme in THEMES:
        cfg['theme'] = _env_theme
    pal = THEMES[cfg['theme']]
    state = {'path': None, 'arc': None, 'dirty': False, 'mat_tmp': None,
             'mat_entry': None, 'banner_img': None}

    try:
        ME._enable_dpi_awareness()
    except Exception:
        pass

    root = tk.Tk()
    root.title('%s %s' % (APP_NAME, APP_VER))
    _sw, _sh = root.winfo_screenwidth(), root.winfo_screenheight()
    try:
        _k = float(root.tk.call('tk', 'scaling')) / (96.0 / 72.0)
    except Exception:
        _k = 1.0
    _k = max(1.0, min(3.0, _k))
    _W = min(int(1320), int(_sw / _k * 0.965))
    _H = min(int(820), int(_sh / _k * 0.93))
    root.geometry('%dx%d+%d+%d' % (_W, _H,
                                   max(0, int((_sw / _k - _W) / 2)),
                                   max(0, int((_sh / _k - _H) / 2))))
    root.minsize(int(_W * 0.82), int(_H * 0.82))
    root.configure(background=pal['bg'])

    def _dark_title(win, dark=True):
        """Windows 10/11 深色标题栏；失败就当没有。"""
        try:
            import ctypes
            win.update_idletasks()
            val = ctypes.c_int(1 if dark else 0)
            handles = [win.winfo_id()]
            par = ctypes.windll.user32.GetParent(win.winfo_id())
            if par:
                handles.append(par)
            for hwnd in handles:
                for attr in (20, 19):
                    ctypes.windll.dwmapi.DwmSetWindowAttribute(
                        hwnd, attr, ctypes.byref(val), ctypes.sizeof(val))
        except Exception:
            pass

    style = ttk.Style(root)

    fam = 'Microsoft YaHei UI'

    # ---------------- 标题栏 ----------------
    head = tk.Frame(root, height=54, highlightthickness=0)
    head.pack(fill='x')
    head.pack_propagate(False)
    head_lbl = tk.Label(head, text='MHGU 工坊', font=(fam, 15, 'bold'))
    head_lbl.pack(side='left', padx=(14, 8), pady=8)
    head_sub = tk.Label(head, text='arc 浏览器 + 材质编辑器', font=(fam, 9))
    head_sub.pack(side='left', pady=(16, 8))
    head_file = tk.Label(head, text='未打开文件', font=(fam, 10))
    head_file.pack(side='right', padx=14)

    bar = ttk.Frame(root, padding=(10, 8, 10, 4))
    bar.pack(fill='x')

    def mkbtn(parent, text, cmd):
        b = ttk.Button(parent, text=text, command=cmd)
        b.pack(side='left', padx=3)
        return b

    st = tk.Frame(root, height=30, highlightthickness=0)
    st.pack(fill='x', side='bottom')
    st.pack_propagate(False)
    st_file = tk.Label(st, anchor='w', font=(fam, 9))
    st_file.pack(side='left', padx=12)
    st_stat = tk.Label(st, anchor='e', font=(fam, 9, 'bold'))
    st_stat.pack(side='right', padx=12)

    body = ttk.PanedWindow(root, orient='horizontal')
    body.pack(fill='both', expand=True, padx=10, pady=4)

    left = ttk.Labelframe(body, text=' arc 内容 ', padding=(6, 4))
    right = ttk.Frame(body)
    # 树放右边：先加右边的容器（页签），再把树加到最后
    body.add(right, weight=5)
    body.add(left, weight=3)

    sf = ttk.Frame(left)
    sf.pack(fill='x', pady=(0, 4))
    ttk.Label(sf, text='过滤:').pack(side='left')
    filt = tk.StringVar()
    ent = ttk.Entry(sf, textvariable=filt)
    ent.pack(side='left', fill='x', expand=True, padx=(6, 0))

    tree = ttk.Treeview(left, columns=('type', 'size'), show='tree headings',
                        selectmode='browse')
    tree.heading('#0', text='名称')
    tree.heading('type', text='类型')
    tree.heading('size', text='大小')
    tree.column('#0', width=260, anchor='w', stretch=False, minwidth=160)
    tree.column('type', width=56, anchor='center', stretch=False)
    tree.column('size', width=96, anchor='e', stretch=False)

    def _fit_cols(_ev=None):
        w = tree.winfo_width()
        if w < 80:
            return
        tw, sw2 = 56, 96
        tree.column('type', width=tw, stretch=False)
        tree.column('size', width=sw2, stretch=False)
        tree.column('#0', width=max(160, w - tw - sw2 - 30), stretch=False)

    tree.bind('<Configure>', _fit_cols)
    tree.bind('<Map>', lambda ev: tree.after(30, _fit_cols))
    tsb = ttk.Scrollbar(left, orient='vertical', command=tree.yview)
    tree.configure(yscrollcommand=tsb.set)
    tsb.pack(side='right', fill='y')
    tree.pack(side='left', fill='both', expand=True)

    nb = ttk.Notebook(right)
    nb.pack(fill='both', expand=True)
    tab_info = ttk.Frame(nb, padding=10)
    tab_mat = ttk.Frame(nb, padding=6)
    nb.add(tab_info, text='条目信息')
    nb.add(tab_mat, text='材质编辑')

    tab_anim = ttk.Frame(nb, padding=8)




    rowA = ttk.Frame(tab_anim)
    rowA.pack(anchor='w', fill='x')
    ttk.Label(rowA, text='材质').pack(side='left')
    anim_var = tk.StringVar()
    anim_cb = ttk.Combobox(rowA, textvariable=anim_var, state='readonly', width=30)
    anim_cb.pack(side='left', padx=6)

    def _anim_refresh():
        anim_cb['values'] = []
        if not state.get('anim_mrl'):
            return
        f = state['anim_mrl']
        items = []
        for _i, _m in enumerate(f.materials):
            _nm = ''
            try:
                _nm = ME.name_of_hash(_m.param_hash) or ''
            except Exception:
                _nm = ''
            items.append('%d  %08X  %s' % (_i, _m.name_hash, _nm))
        anim_cb['values'] = items
        if items:
            anim_cb.current(0)
        try:
            _anim_summary()
        except Exception:
            pass
        try:
            if 'anim_host' in dir():
                _anim_mount()
        except Exception:
            pass

    def do_open_timeline():
        f = state.get('anim_mrl')
        if not f:
            messagebox.showinfo('时间轴', '先打开一个 arc（材质来自它的 .mrl）')
            return
        sel = anim_cb.current()
        if sel < 0:
            messagebox.showinfo('时间轴', '先选一个材质')
            return
        try:
            import AnimTimeline as AT
            AT.MFX = os.path.join(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))), 'work_nso', 'romfs', 'nativeNX',
                'system', 'app_shader', 'AppShaderPackage.mfx')
            if not os.path.exists(AT.MFX):
                AT.MFX = None

            def _tex(nm):
                try:
                    for _e in state['arc']['entries']:
                        if _e['body'][:4] == b'TEX\x00':
                            base = _e['name'].split('\\')[-1]
                            if base and nm and (base == nm or base in nm or nm in base):
                                return _e['body']
                except Exception:
                    return None
                return None

            AT.TimelineWindow(root, f, sel,
                              on_apply=lambda: (_anim_refresh(), say(
                                  '时间轴已写入内存', pal['warn'])),
                              tex_provider=_tex,
                              on_save=do_anim_commit)
        except Exception as exc:
            messagebox.showerror('时间轴', str(exc))

    def do_anim_commit():
        f = state.get('anim_mrl')
        if not f:
            messagebox.showinfo('保存', '没有可写回的材质')
            return
        try:
            body = f.patch_bytes()
        except Exception as exc:
            messagebox.showerror('保存', str(exc))
            return
        ent = state.get('anim_entry')
        if not ent:
            messagebox.showinfo('保存', '找不到 arc 里的 mrl 条目')
            return
        ent['body'] = body
        ent['csize'] = len(body)
        ent['flag'] = 0x40000000 | len(body)
        if state.get('path'):
            do_save_inplace()
        else:
            say('已写回内存（未保存到磁盘：arc 还没存过）', pal['warn'])
        do_refresh(state.get('path'), None, None) if 'do_refresh' in dir() else None



    anim_host = ttk.Frame(tab_anim)
    anim_host.pack(fill='both', expand=True, pady=(6, 0))

    anim_sum = ttk.Label(tab_anim, foreground='#2d6cdf', text='')
    anim_sum.pack(anchor='w', pady=(8, 0))

    def _anim_summary():
        f = state.get('anim_mrl')
        if not f:
            anim_sum.config(text='（还没打开 arc）')
            return
        parts = ['材质 %d 条' % len(f.materials)]
        for _i, _m in enumerate(f.materials[:6]):
            if _m.anim_size:
                try:
                    _ents = ME.parse_anim_block(
                        bytes(f.raw[_m.anim_off:_m.anim_off + _m.anim_size]))
                    _tr = sum(len(e['tracks']) for e in _ents)
                    if len(_ents) == 1:
                        _fr = _ents[0]['frames']
                        _kn = sum(len(t2['keys']) for t2 in _ents[0]['tracks'])
                        parts.append('材质%d：%d 帧 / %d 轨 / %d 键'
                                     % (_i, _fr, _tr, _kn))
                    else:
                        parts.append('材质%d：%d 段动画' % (_i, len(_ents)))
                except Exception:
                    parts.append('材质%d：有动画' % _i)
        anim_sum.config(text=' ｜ '.join(parts))


    def _anim_apply_to_entry():
        """把时间轴里的动画写回 arc 条目（内存），并标记材质页需要重载。"""
        e = state.get('anim_entry')
        f = state.get('anim_mrl')
        if not e or not f:
            return
        try:
            e['body'] = bytes(f.raw)
            e['csize'] = len(e['body'])
            e['flag'] = 0x40000000 | len(e['body'])
            state['dirty'] = True
            state['anim_dirty_entry'] = True
            tmp = state.get('mat_tmp')
            if tmp and state.get('mat_entry') == e.get('name'):
                with open(tmp, 'wb') as fh:
                    fh.write(e['body'])
        except Exception:
            pass

    def _anim_mount(*_a):
        for _w in anim_host.winfo_children():
            _w.destroy()
        f = state.get('anim_mrl')
        if not f:
            ttk.Label(anim_host, text='先打开一个 arc',
                      foreground='#888').pack(anchor='w', pady=8)
            return
        sel = anim_cb.current()
        if sel is None or sel < 0:
            sel = 0
        try:
            import AnimTimeline as AT
            AT.MFX = os.path.join(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))), 'work_nso', 'romfs', 'nativeNX',
                'system', 'app_shader', 'AppShaderPackage.mfx')
            if not os.path.exists(AT.MFX):
                AT.MFX = None

            def _tex(nm):
                try:
                    for _e in state['arc']['entries']:
                        if _e['body'][:4] == b'TEX\x00':
                            base = _e['name'].split('\\')[-1]
                            if base and nm and (base == nm or base in nm or nm in base):
                                return _e['body']
                except Exception:
                    pass
                return None

            panel = AT.TimelinePanel(anim_host, f, sel,
                                     on_save=do_anim_commit,
                                     tex_provider=_tex,
                                     palette=pal,
                                     on_apply=_anim_apply_to_entry)
            panel.pack(fill='both', expand=True)
            state['anim_panel'] = panel
        except Exception as exc:
            import traceback
            traceback.print_exc()
            ttk.Label(anim_host, text='时间轴加载失败：%s' % exc,
                      foreground='#c00000').pack(anchor='w')

    anim_cb.bind('<<ComboboxSelected>>', _anim_mount)



    nb.add(tab_anim, text='材质动画')


    ops = ttk.Frame(tab_info)
    ops.pack(side='bottom', fill='x', pady=(10, 0))
    det = tk.Text(tab_info, wrap='word', relief='flat', padx=12, pady=10,
                  font=(fam, 10), borderwidth=0, highlightthickness=0)
    det.pack(side='top', fill='both', expand=True)
    det.configure(state='disabled')

    matbar = ttk.Frame(tab_mat)
    matbar.pack(fill='x', pady=(0, 6))

    prog = ttk.Progressbar(root, mode='indeterminate')

    # ---------------- 主题应用 ----------------
    def apply_theme(key, *_a):
        nonlocal pal
        cfg['theme'] = key
        pal = THEMES[key]
        try:
            ME.set_palette({'bg': pal.get('bg'), 'panel': pal.get('panel'),
                            'fg': pal.get('fg'), 'field': pal.get('field'),
                            'sel': pal.get('sel')})
        except Exception:
            pass
        save_settings(cfg)
        # ttk 主题底座
        for th in (pal['ttk_theme'], 'clam'):
            try:
                style.theme_use(th)
                break
            except Exception:
                continue
        size = int(cfg.get('font_size', 9))
        for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont'):
            try:
                tkfont.nametofont(name).configure(family=fam, size=size)
            except Exception:
                pass
        style.configure('.', background=pal['panel'], foreground=pal['fg'],
                        fieldbackground=pal['field'], bordercolor=pal['border'])
        style.configure('TFrame', background=pal['panel'])
        style.configure('TLabel', background=pal['panel'], foreground=pal['fg'])
        style.configure('TLabelframe', background=pal['panel'],
                        bordercolor=pal['border'])
        style.configure('TLabelframe.Label', background=pal['panel'],
                        foreground=pal['accent2'], font=(fam, size, 'bold'))
        style.configure('TButton', background=pal['field'], foreground=pal['fg'],
                        padding=(8, 4), bordercolor=pal['border'])
        style.map('TButton',
                  background=[('!disabled', pal['field']),
                              ('active', pal['accent']),
                              ('pressed', pal['accent'])],
                  foreground=[('!disabled', pal['fg']),
                              ('active', '#ffffff'),
                              ('pressed', '#ffffff')],
                  bordercolor=[('!disabled', pal['border'])],
                  lightcolor=[('!disabled', pal['field'])],
                  darkcolor=[('!disabled', pal['field'])])
        style.configure('Treeview', background=pal['panel'], fieldbackground=pal['panel'],
                        foreground=pal['fg'], rowheight=int(size * 3.0),
                        bordercolor=pal['border'])
        style.configure('Header.TLabel', background=pal['panel'],
                        foreground=pal['fg'], font=(fam, size + 5, 'bold'))
        style.configure('Sub.TLabel', background=pal['panel'],
                        foreground=pal['dim'], font=(fam, size - 1))
        style.configure('Status.TLabel', background=pal['status'],
                        foreground=pal['dim'], font=(fam, size - 1))
        style.configure('Treeview.Item', foreground=pal['fg'])
        style.configure('Treeview.Heading', background=pal['head'],
                        foreground=pal['head_fg'], font=(fam, size, 'bold'))
        style.map('Treeview', background=[('selected', pal['sel'])],
                  foreground=[('selected', '#ffffff')])
        style.map('TLabel', foreground=[('disabled', pal['dim'])])
        style.map('TCheckbutton', foreground=[('disabled', pal['dim'])])
        style.configure('TNotebook', background=pal['panel'],
                        bordercolor=pal['border'])
        style.configure('TNotebook.Tab', background=pal['field'],
                        foreground=pal['dim'], padding=(14, 6),
                        font=(fam, size, 'bold'))
        style.map('TNotebook.Tab',
                  background=[('selected', pal['accent'])],
                  foreground=[('selected', '#ffffff')])
        style.configure('TEntry', fieldbackground=pal['field'],
                        foreground=pal['fg'], insertcolor=pal['fg'],
                        bordercolor=pal['border'])
        style.configure('TScrollbar', background=pal['field'],
                        troughcolor=pal['bg'], bordercolor=pal['border'],
                        arrowcolor=pal['dim'])
        style.configure('TProgressbar', background=pal['accent'],
                        troughcolor=pal['bg'])
        style.configure('TCheckbutton', background=pal['panel'], foreground=pal['fg'])
        style.configure('TCombobox', fieldbackground=pal['field'],
                        background=pal['field'], foreground=pal['fg'],
                        arrowcolor=pal['fg'], selectbackground=pal['field'],
                        selectforeground=pal['fg'], bordercolor=pal['border'])
        style.map('TCombobox',
                  fieldbackground=[('readonly', pal['field']),
                                   ('disabled', pal['panel'])],
                  foreground=[('readonly', pal['fg'])],
                  background=[('readonly', pal['field']),
                              ('active', pal['accent']),
                              ('!disabled', pal['field']),
                              ('pressed', pal['accent'])])
        try:
            root.option_add('*TCombobox*Listbox.background', pal['panel'])
            root.option_add('*TCombobox*Listbox.foreground', pal['fg'])
            root.option_add('*TCombobox*Listbox.selectBackground', pal['sel'])
            root.option_add('*TCombobox*Listbox.selectForeground', '#ffffff')
            root.option_add('*TCombobox*Listbox.font', (fam, size))
        except Exception:
            pass
        style.configure('TSpinbox', fieldbackground=pal['field'],
                        foreground=pal['fg'])
        style.configure('TScale', background=pal['panel'], troughcolor=pal['field'])
        style.configure('TCheckbutton', background=pal['panel'], foreground=pal['fg'],
                        indicatorcolor=pal['field'])
        style.map('TCheckbutton',
                  background=[('active', pal['panel'])],
                  indicatorcolor=[('selected', pal['accent']),
                                  ('!selected', pal['field'])])
        style.configure('TSeparator', background=pal['border'])
        # tk 原生控件
        root.configure(background=pal['bg'])
        head.configure(background=pal['head'])
        head_lbl.configure(background=pal['head'], foreground=pal['head_fg'])
        head_sub.configure(background=pal['head'], foreground=pal['head_sub'])
        head_file.configure(background=pal['head'], foreground=pal['head_fg'])
        st.configure(background=pal['status'])
        st_file.configure(background=pal['status'], foreground=pal['dim'])
        st_stat.configure(background=pal['status'], foreground=pal['ok'])
        det.configure(background=pal['field'], foreground=pal['fg'],
                      insertbackground=pal['fg'])
        det.tag_configure('k', foreground=pal['dim'])
        det.tag_configure('warn', foreground=pal['warn'])
        tree.tag_configure('odd', background=pal['stripe'])
        tree.tag_configure('bad', foreground=pal['warn'])
        tree.tag_configure('mrl', foreground=pal['accent2'])
        tree.tag_configure('hover', background=pal['field'])
        try:
            _dark_title(root, key != 'light')
        except Exception:
            pass
        try:
            _recolor(tab_mat, pal)
            _recolor(tab_info, pal)
            _p = state.get('anim_panel')
            if _p is not None:
                _p.apply_palette(pal)
        except Exception:
            pass

    def _all(w):
        yield w
        for c in w.winfo_children():
            yield from _all(c)

    def _recolor(w, pal):
        """把内嵌 MrlEditor 里的 tk 控件染成当前主题（ttk 控件已经走全局样式）。"""
        cls = w.winfo_class()
        try:
            if cls in ('Frame', 'Label', 'Checkbutton', 'Radiobutton'):
                w.configure(background=pal['panel'])
                if cls != 'Frame':
                    w.configure(foreground=pal['fg'])
                    try:
                        w.configure(disabledforeground=pal['dim'])
                    except Exception:
                        pass
            elif cls in ('Listbox',):
                w.configure(background=pal['field'], foreground=pal['fg'],
                            selectbackground=pal['sel'], selectforeground='#ffffff')
            elif cls in ('Text', 'Entry', 'Spinbox'):
                w.configure(background=pal['field'], foreground=pal['fg'],
                            insertbackground=pal['fg'])
                if cls == 'Text':
                    w.configure(selectbackground=pal['sel'],
                                selectforeground='#ffffff')
            elif cls == 'Button':
                w.configure(background=pal['field'], foreground=pal['fg'],
                            activebackground=pal['accent'],
                            activeforeground='#ffffff')
            elif cls == 'Canvas':
                w.configure(background=pal['panel'], highlightthickness=0)
            elif cls == 'Scrollbar':
                w.configure(background=pal['field'], troughcolor=pal['bg'],
                            activebackground=pal['accent'], highlightthickness=0)
                try:
                    w.configure(borderwidth=0)
                except Exception:
                    pass
            elif cls in ('TLabel', 'TButton', 'TCheckbutton', 'TRadiobutton'):
                w.configure(foreground=pal['fg'])
            elif cls == 'Toplevel':
                w.configure(background=pal['panel'])
                try:
                    _dark_title(w, cfg.get('theme') != 'light')
                except Exception:
                    pass
            elif cls == 'TEntry':
                pass
        except Exception:
            pass
        for c in w.winfo_children():
            _recolor(c, pal)

    def say(msg, color=None):
        st_file.config(text=msg, foreground=color or pal['dim'])

    # ---------------- 选择/详情 ----------------
    def _sel():
        s = tree.selection()
        if not s or not state['arc']:
            return None
        return state['arc']['map'].get(s[0])

    _tex_prev_holder = [None]

    def _tex_preview_show(e):
        """选中 .tex 时在详情里挂一张预览图（纯 Python 解码，不需要 numpy）。"""
        try:
            import texview
        except Exception as exc:
            return
        try:
            _tex_prev_holder[0].destroy()
        except Exception:
            pass
        _tex_prev_holder[0] = None
        det.configure(state='normal')
        name = (e.get('name') or '').lower()
        body = e.get('body') or b''
        if body[:4] != b'TEX\x00':
            return
        try:
            try:
                _avail = max(180, min(420, det.winfo_width() - 46))
            except Exception:
                _avail = 360
            img = texview.photo_image(det, body, _avail)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            det.insert('end', "\n[贴图预览失败] %s\n" % exc, 'v')
            return
        lbl = tk.Label(det, image=img, background=pal['panel'])
        lbl.image = img
        _tex_prev_holder[0] = lbl
        det.insert('end', "\n")
        det.window_create('end', window=lbl)
        det.insert('end', "\n")
        info = texview.parse_tex(body)
        det.insert('end', "  预览 %s（已缩放到 ≤420）\n" % info, 'v')
        det.configure(state='disabled')


    def open_tex_viewer(ent):
        """打开贴图查看器；替换后把新字节写回 arc 条目（内存，之后原地保存）。"""
        try:
            import TexViewer as TV
        except Exception as exc:
            messagebox.showerror('贴图查看', str(exc))
            return
        if not ent or (ent.get('body') or b'')[:4] != b'TEX\x00':
            return

        def _on_replace(new_bytes):
            ent['body'] = new_bytes
            ent['csize'] = len(new_bytes)
            ent['flag'] = 0x40000000 | len(new_bytes)
            state['dirty'] = True
            refresh(state.get('path'), None, ent.get('name'))
            say('贴图已替换（%s），点「原地保存」写回 arc' % human(len(new_bytes)),
                pal['warn'])

        TV.open_viewer(root, ent['body'], on_replace=_on_replace,
                       name=(ent.get('name') or '').split('\\')[-1])

    def _show(e):
        state['cur'] = e
        det.configure(state='normal')
        det.delete('1.0', 'end')
        if e:
            rows = [('名称', e['name'] + kind_of(e)),
                    ('类型', kind_label(e)),
                    ('解压大小', '%s（%d 字节）' % (human(len(e['body'])), len(e['body']))),
                    ('压缩后', '%s（%d 字节）' % (human(e['csz']), e['csz'])),
                    ('flag', '0x%08X   压缩位：%s'
                     % (e['flag'], '有' if e['flag_comp'] else '没有')),
                    ('数据', 'zlib 压缩' if e['zlib'] else '未压缩')]
            for k, v in rows:
                det.insert('end', k + '  ', 'k')
                det.insert('end', v + '\n')
            if e['zlib'] != e['flag_comp']:
                det.insert('end',
                           '\n⚠ 压缩位与数据不一致（Karameru 常见问题）→ 点「修复压缩位」\n',
                           'warn')
        det.configure(state='disabled')


        try:
            _tex_preview_show(e)
        except Exception:
            import traceback
            traceback.print_exc()
    # ---------------- 树 ----------------
    def refresh(path=None, data=None, select_name=None):
        tree.delete(*tree.get_children())
        if path:
            state['path'] = path
            state['arc'] = parse_arc(data if data is not None else open(path, 'rb').read())
            state['dirty'] = False
            try:
                for _e in state['arc']['entries']:
                    if _e['body'][:4] == b'MRL\x00':
                        state['anim_entry'] = _e
                        state['anim_mrl'] = ME.MrlFile(data=_e['body'])
                        break
                else:
                    state['anim_entry'] = None
                    state['anim_mrl'] = None
                _anim_refresh()
            except Exception:
                state['anim_entry'] = None
                state['anim_mrl'] = None
            # 把 arc 里 .mod 的材质名登记进名字缓存（材质编辑器据此显示名字）
            try:
                for _e in state['arc']['entries']:
                    if _e['body'][:4] == b'MOD\x00':
                        ME.mod_material_names(_e['body'])
            except Exception:
                pass
            state['mat_tmp'], state['mat_entry'] = None, None
            for w in list(tab_mat.winfo_children()):
                if w is not matbar:
                    w.destroy()
            head_file.config(text=os.path.basename(path))
        a = state['arc']
        if not a:
            return
        a['map'] = {}
        state['tags'] = {}
        state['hover'] = None
        folders = {}
        text = filt.get().strip().lower()
        seq = shown = 0
        for e in a['entries']:
            if text and text not in e['name'].lower():
                continue
            parts = [p for p in e['name'].replace('/', '\\').split('\\') if p]
            parent_id, key = '', ''
            for d in parts[:-1]:
                key = (key + '\\' + d) if key else d
                if key not in folders:
                    folders[key] = tree.insert(parent_id, 'end', text=d, open=True)
                parent_id = folders[key]
            tags = ['odd'] if seq % 2 else []
            if e['zlib'] != e['flag_comp']:
                tags.append('bad')
            elif kind_label(e) == 'MRL':
                tags.append('mrl')
            seq += 1
            leaf = tree.insert(parent_id, 'end', text=parts[-1] + kind_of(e),
                               values=(kind_label(e), human(len(e['body']))),
                               tags=tuple(tags))
            a['map'][leaf] = e
            shown += 1
            if select_name and e['name'] == select_name:
                tree.selection_set(leaf)
                tree.see(leaf)
                _show(e)
        if not select_name and a['map']:
            first = next(iter(a['map']))
            tree.selection_set(first)
            _show(a['map'][first])
        badn = len(bad_flags(a))
        total = sum(len(e['body']) for e in a['entries'])
        st_stat.config(text='%d 条   %s   %s'
                       % (shown, human(total),
                          ('⚠ %d 条压缩位不对' % badn) if badn else '✔ 压缩位正常'),
                       foreground=pal['warn'] if badn else pal['ok'])
        try:
            tree.update_idletasks()
            tree.after(20, _fit_cols)
        except Exception:
            pass

    filt.trace_add('write', lambda *a: refresh())

    # ---------------- 操作 ----------------
    def do_open():
        p = filedialog.askopenfilename(title='打开 .arc',
                                       filetypes=[('MT Framework arc', '*.arc'),
                                                  ('所有文件', '*.*')])
        if not p:
            return
        if cfg.get('animations'):
            prog.place(relx=0, rely=1.0, relwidth=1.0, anchor='sw', height=4)
            prog.start(12)
        root.update_idletasks()
        try:
            refresh(path=p)
        except Exception as exc:
            messagebox.showerror('打开失败', str(exc))
        finally:
            if cfg.get('animations'):
                prog.stop()
                prog.place_forget()
        say('%s   %s' % (p, human(os.path.getsize(p))), pal['accent2'])

    def do_extract():
        e = _sel()
        if not e:
            return
        p = filedialog.asksaveasfilename(
            title='提取到',
            initialfile=os.path.basename(e['name'].replace('\\', '_')) + kind_of(e))
        if not p:
            return
        open(p, 'wb').write(e['body'])
        say('已提取 %s → %s' % (human(len(e['body'])), os.path.basename(p)), pal['ok'])

    def do_replace():
        e = _sel()
        if not e:
            return
        p = filedialog.askopenfilename(title='用哪个文件替换「%s」' % (e['name'] + kind_of(e)))
        if not p:
            return
        data = open(p, 'rb').read()
        # ★ 材质页的 MrlEditor 不知道时间轴改过动画：回读时把当前条目里的动画并回来，
        #   否则「应用动画 → 回读 mrl」会把动画覆盖掉。
        try:
            if e.get('body'):
                data = _merge_anim_into(data, e['body'])
        except Exception:
            pass
        e['body'], e['zlib'], e['flag_comp'] = data, True, True
        e['raw'] = zlib.compress(data, 9)
        state['dirty'] = True
        refresh(select_name=e['name'])
        say('已替换「%s」为 %s（未保存）' % (os.path.basename(p), human(len(data))),
            pal['warn'])

    def _ask_entry_name(prompt, initial):
        return simpledialog.askstring('arc 条目', prompt, initialvalue=initial,
                                      parent=root)

    def _hook_tex_into_mrl(a, name):
        """新贴图顺手加进 arc 里那条 mrl 的贴图表，材质槽号就能直接选到。"""
        mrl_e = next((x for x in a['entries'] if x['body'][:4] == b'MRL\x00'), None)
        if mrl_e is None:
            return None
        try:
            f = ME.MrlFile(data=mrl_e['body'])
            idx = f.add_texture_entry(name)
            new = bytes(f.patch_bytes())
            mrl_e['body'], mrl_e['zlib'], mrl_e['flag_comp'] = new, True, True
            mrl_e['raw'] = zlib.compress(new, 9)
            mrl_e['csz'] = len(mrl_e['raw'])
            mrl_e['flag'] = 0x40000000 | len(new)
            state['dirty'] = True
            return idx
        except Exception as exc:                        # noqa: BLE001
            say('贴图已加进 arc，但写 mrl 贴图表失败：%s' % exc, pal['warn'])
            return None

    def _add_files(paths, names=None):
        """把一批文件加进 arc；names 为空时逐个弹框问条目名。返回 (已加, 已挂 mrl)。"""
        a = state['arc']
        cur = _sel()
        ddir = cur['name'].rsplit('\\', 1)[0] if (cur and '\\' in cur['name']) else ''
        added, hooked = [], []
        for _i, p in enumerate(paths):
            try:
                data = open(p, 'rb').read()
            except Exception as exc:                    # noqa: BLE001
                messagebox.showerror('加入文件', str(exc))
                continue
            stem = os.path.splitext(os.path.basename(p))[0]
            if names and _i < len(names) and names[_i]:
                nm = names[_i]
            else:
                nm = _ask_entry_name('条目名（不带扩展名，可用 \\ 分目录）\n文件：%s'
                                     % os.path.basename(p),
                                     (ddir + '\\' + stem) if ddir else stem)
            if not nm:
                continue
            try:
                nm = clean_entry_name(nm)
            except ValueError as exc:
                messagebox.showerror('条目名', str(exc))
                continue
            if any(x['name'] == nm for x in a['entries']):
                if not messagebox.askyesno('条目已存在', '「%s」已存在，覆盖它？' % nm):
                    continue
                a['entries'] = [x for x in a['entries'] if x['name'] != nm]
            a['entries'].append(make_entry(nm, data))
            added.append(nm)
            if data[:4] == b'TEX\x00':
                i = _hook_tex_into_mrl(a, nm)
                if i is not None:
                    hooked.append((nm, i + 1))
        if added:
            state['dirty'] = True
            refresh(select_name=added[-1])
            extra = ''
            if hooked:
                extra = '；已在 mrl 贴图表里加引用（第 %s 条）' % '、'.join(
                    str(i) for _, i in hooked)
            say('已加入 %d 个条目：%s（未保存，点「原地保存」写回 arc）%s'
                % (len(added), '、'.join(added[:3]) + ('…' if len(added) > 3 else ''), extra),
                pal['warn'])
        return added, hooked

    def do_add_files():
        if not state['arc']:
            messagebox.showinfo('加入文件', '先打开一个 .arc')
            return
        ps = filedialog.askopenfilenames(
            title='选择要加进 arc 的文件（可多选，.tex / .mod / 任意）')
        if ps:
            _add_files(list(ps))

    def do_rename_entry():
        e = _sel()
        if not e:
            return
        nm = _ask_entry_name('新的条目名（可用 \\ 分目录）', e['name'])
        if not nm:
            return
        try:
            nm = clean_entry_name(nm)
        except ValueError as exc:
            messagebox.showerror('改名', str(exc))
            return
        if nm == e['name']:
            return
        if any(x is not e and x['name'] == nm for x in state['arc']['entries']):
            messagebox.showerror('改名', '「%s」已经存在' % nm)
            return
        old = e['name']
        e['name'] = nm
        state['dirty'] = True
        refresh(select_name=nm)
        tail = '（mrl 里引用它的贴图路径要自己改）' if e['body'][:4] == b'TEX\x00' else ''
        say('已改名：%s → %s%s（未保存）' % (old, nm, tail), pal['warn'])

    def do_delete_entry():
        e = _sel()
        if not e or not state['arc']:
            return
        if not messagebox.askyesno('删除条目',
                                   '删掉「%s」（%s）？\n\n保存后才会真正从 arc 里消失。'
                                   % (e['name'], human(len(e['body'])))):
            return
        state['arc']['entries'] = [x for x in state['arc']['entries'] if x is not e]
        state['dirty'] = True
        refresh()
        say('已删除「%s」（未保存）' % e['name'], pal['warn'])

    def do_fix():
        a = state['arc']
        if not a:
            return
        n = 0
        for e in a['entries']:
            if e['zlib'] != e['flag_comp']:
                e['flag_comp'] = e['zlib']
                n += 1
        if n:
            state['dirty'] = True
        refresh()
        say('已修 %d 条压缩位（保存后生效）' % n if n else '压缩位本来就都对',
            pal['accent2'])

    def do_save(path=None):
        if not state['arc']:
            return
        p = path or filedialog.asksaveasfilename(title='另存为', defaultextension='.arc',
                                                 filetypes=[('MT Framework arc', '*.arc')])
        if not p:
            return
        try:
            out = build_arc(state['arc'])
        except Exception as exc:
            messagebox.showerror('打包失败', str(exc))
            return
        open(p, 'wb').write(out)
        refresh(path=p, data=out)
        say('已保存 %s（%s）' % (os.path.basename(p), human(len(out))), pal['ok'])

    def do_save_as():
        do_save()

    def do_save_inplace():
        if not state['path']:
            return
        _mode = str(cfg.get('backup', 'single'))
        if _mode == 'none':
            bak = None
        elif _mode == 'stamp':
            bak = state['path'] + '.bak_' + time.strftime('%Y%m%d_%H%M%S')
        else:
            bak = state['path'] + '.bak'
        try:
            if bak:
                shutil.copyfile(state['path'], bak)
        except Exception as exc:
            messagebox.showerror('备份失败', str(exc))
            return
        do_save(state['path'])
        say('已原地保存（备份 %s）' % (os.path.basename(bak) if bak else '（未备份）'), pal['ok'])

    def _expand_all(open_=True):
        def walk(iid):
            tree.item(iid, open=open_)
            for c in tree.get_children(iid):
                walk(c)
        for top in tree.get_children(''):
            walk(top)

    def _set_wide(on):
        """树一直在右边；材质页/材质动画页把树调窄，让编辑区更大。"""
        try:
            if not left.winfo_manager():
                body.add(left, weight=3)
            width = body.winfo_width()
            if width < 200:
                return
            tree_w = 300 if on else max(360, int(width * 0.34))
            body.sashpos(0, max(360, width - tree_w))
        except Exception:
            pass

    def _on_body_resize(_ev=None):
        try:
            _set_wide(nb.index('current') in (1, 2))
            root.after(60, _fit_cols)
        except Exception:
            pass

    def _on_tab(ev=None):
        mat = nb.index('current') in (1, 2)
        try:
            root.after(40, lambda: _set_wide(mat))
        except Exception:
            pass
        if nb.index('current') == 1 and state.get('anim_dirty_entry'):
            try:
                if state.get('mat_entry_obj'):
                    do_open_mat(state['mat_entry_obj'])
                    state['anim_dirty_entry'] = False
            except Exception:
                pass
        if nb.index('current') == 2:
            try:
                for _e in state['arc']['entries']:
                    if _e['body'][:4] == b'MRL\x00':
                        state['anim_entry'] = _e
                        state['anim_mrl'] = ME.MrlFile(data=_e['body'])
                        break
                _anim_refresh()
                _anim_mount()
            except Exception:
                pass
        _set_wide(mat)
        if mat:
            for _ms in (50, 300):
                root.after(_ms, lambda: _recolor(tab_mat, pal))

    nb.bind('<<NotebookTabChanged>>', _on_tab)

    def do_open_mat(entry=None):
        e = entry or _sel()
        if not e or kind_label(e) != 'MRL':
            messagebox.showinfo('材质编辑', '先在左边选一个 .mrl 条目（蓝色）')
            return
        for w in list(tab_mat.winfo_children()):
            if w is not matbar:
                w.destroy()
        tmp = os.path.join(os.environ.get('TEMP', '.'),
                           'workshop_%d.mrl' % int(time.time() * 1000))
        open(tmp, 'wb').write(e['body'])
        state['mat_tmp'], state['mat_entry'] = tmp, e['name']
        state['mat_entry_obj'] = e
        state['mat_body_hash'] = hash(bytes(e['body']))
        state['anim_dirty_entry'] = False
        # 同一目录下的 .mod 材质名登记一下，材质列表就能显示真名
        try:
            _dir = os.path.dirname(e['name'])
            for _x in state['arc']['entries']:
                if (_x.get('name') or '').lower().endswith('.mod') and \
                        os.path.dirname(_x['name']) == _dir:
                    ME.register_names_from_mod_bytes(_x['body'])
        except Exception:
            pass
        nb.select(tab_mat)
        try:
            import texview as _tv
        except Exception:
            _tv = None
        if _tv and hasattr(ME, 'set_tex_provider'):
            def _tex_provider(name):
                try:
                    for _e in state['arc']['entries']:
                        if not _e.get('body', b'')[:4] == b'TEX\x00':
                            continue
                        base = _e.get('name', '').split('\\')[-1]
                        if base and name and (base == name or base in name or name in base):
                            return _e['body']
                    for _e in state['arc']['entries']:
                        if _e.get('body', b'')[:4] == b'TEX\x00':
                            return _e['body']
                except Exception:
                    pass
                return None
            ME.set_tex_provider(_tex_provider)
        ME.run_gui(tmp, parent=tab_mat)
        # MrlEditor 会自己 theme_use('clam') 并把 TLabel/TFrame 配成浅色 —— 这里抢回来
        apply_theme(cfg['theme'])
        _recolor(tab_mat, pal)
        for _ms in (150, 400, 900):
            root.after(_ms, lambda: _recolor(tab_mat, pal))
        root.update_idletasks()
        if root.winfo_width() < 1200 or root.winfo_height() < 720:
            root.geometry('%dx%d' % (max(root.winfo_width(), 1320),
                                     max(root.winfo_height(), 820)))
        say('已打开 %s.mrl（改完点「回读 mrl 到 arc」）' % e['name'], pal['accent2'])

    def _merge_anim_into(data, src_body):
        """把 arc 条目里的动画块合并进材质页回读的数据（材质页不编辑动画）。"""
        try:
            src = ME.MrlFile(data=src_body)
            dst = ME.MrlFile(data=data)
        except Exception:
            return data
        n = min(len(src.materials), len(dst.materials))
        copied = 0
        for i in range(n):
            m = src.materials[i]
            if not m.anim_size:
                continue
            blk = bytes(src.raw[m.anim_off:m.anim_off + m.anim_size])
            dst.add_animation_block(blk, [i])
            copied += 1
        if not copied:
            return data
        try:
            return dst.patch_bytes()
        except Exception:
            return bytes(dst.raw)

    def do_readback():
        if not state.get('mat_tmp') or not os.path.exists(state['mat_tmp']):
            messagebox.showinfo('回读', '先在「材质编辑」页打开一个 mrl')
            return
        name = state.get('mat_entry')
        e = None
        for ent2 in (state['arc']['entries'] if state['arc'] else []):
            if ent2['name'] == name and kind_label(ent2) == 'MRL':
                e = ent2
                break
        if e is None:
            messagebox.showinfo('回读', '找不到对应的 arc 条目')
            return
        data = None
        try:
            if getattr(ME, 'ACTIVE_FILE', None) is not None:
                data = bytes(ME.ACTIVE_FILE.raw)
        except Exception:
            data = None
        if not data:
            data = None
        try:
            if getattr(ME, 'ACTIVE_FILE', None) is not None:
                _af = ME.ACTIVE_FILE
                try:
                    data = _af.patch_bytes()      # 带上改过的 float 参数
                except Exception:
                    data = bytes(_af.raw)
        except Exception:
            data = None
        if not data:
            data = open(state['mat_tmp'], 'rb').read()
        else:
            try:
                with open(state['mat_tmp'], 'wb') as _fh:
                    _fh.write(data)          # 让切页重载也能看到最新内容
            except Exception:
                pass
        e['body'], e['zlib'], e['flag_comp'] = data, True, True
        e['raw'] = zlib.compress(data, 9)
        state['dirty'] = True
        refresh(select_name=name)
        say('已回读 mrl 到 arc（%s，未保存）' % human(len(data)), pal['warn'])

    # ---------------- 设置窗口 ----------------
    def open_settings():
        win = tk.Toplevel(root)
        win.title('设置')
        try:
            _dark_title(win, cfg['theme'] != 'light')
            win.after(60, lambda: _dark_title(win, cfg['theme'] != 'light'))
        except Exception:
            pass
        win.transient(root)
        win.configure(background=pal['panel'])
        win.geometry('+%d+%d' % (root.winfo_rootx() + 80, root.winfo_rooty() + 80))
        frm = ttk.Frame(win, padding=14)
        frm.pack(fill='both', expand=True)

        ttk.Label(frm, text='主题').grid(row=0, column=0, sticky='nw', pady=(0, 4))
        tframe = ttk.Frame(frm)
        tframe.grid(row=0, column=1, columnspan=2, sticky='w', pady=(0, 4))
        theme_var = tk.StringVar(value=cfg['theme'])

        def on_theme():
            apply_theme(theme_var.get())
            win.configure(background=pal['panel'])

        for i, key in enumerate(THEME_ORDER):
            rb = ttk.Radiobutton(tframe, text=THEMES[key]['name'], value=key,
                                 variable=theme_var, command=on_theme)
            rb.grid(row=0, column=i, padx=(0, 10))

        ttk.Label(frm, text='窗口不透明度').grid(row=1, column=0, sticky='w', pady=4)
        op_var = tk.DoubleVar(value=float(cfg.get('opacity', 100)))
        op = ttk.Scale(frm, from_=65, to=100, variable=op_var, length=200,
                       command=lambda v: _set_opacity(float(v)))
        op.grid(row=1, column=1, sticky='w')
        op_lbl = ttk.Label(frm, text='%d%%' % int(op_var.get()))
        op_lbl.grid(row=1, column=2, sticky='w', padx=6)

        ttk.Label(frm, text='字号').grid(row=2, column=0, sticky='w', pady=4)
        fs_var = tk.IntVar(value=int(cfg.get('font_size', 9)))
        fs = ttk.Spinbox(frm, from_=8, to=12, textvariable=fs_var, width=5)
        fs.grid(row=2, column=1, sticky='w')

        # ---- 备份策略 ----
        ttk.Label(frm, text='保存时备份').grid(row=3, column=0, sticky='w', pady=4)
        _BK_LABELS = {'single': '单个 .bak（覆盖，推荐）',
                      'none': '不备份',
                      'stamp': '带时间戳（旧行为，会越积越多）'}
        _BK_ORDER = ['single', 'none', 'stamp']
        bk_var = tk.StringVar(value=_BK_LABELS.get(cfg.get('backup', 'single'),
                                                   _BK_LABELS['single']))
        ttk.Combobox(frm, textvariable=bk_var, state='readonly', width=26,
                     values=[_BK_LABELS[k] for k in _BK_ORDER]
                     ).grid(row=3, column=1, sticky='w')
        ttk.Label(frm, foreground='#888',
                  text='只影响以后保存；已有 .bak_* 需要手动清理'
                  ).grid(row=3, column=2, sticky='w', padx=8)

        anim_var = tk.BooleanVar(value=bool(cfg.get('animations', True)))
        ttk.Checkbutton(frm, text='动效（淡入 / 悬停高亮 / 进度条）',
                        variable=anim_var).grid(row=6, column=0, columnspan=3,
                                                sticky='w', pady=6)

        def _set_opacity(v):
            cfg['opacity'] = int(v)
            root.attributes('-alpha', max(0.65, min(1.0, v / 100.0)))
            op_lbl.config(text='%d%%' % int(v))

        def do_apply():
            cfg['font_size'] = int(fs_var.get())
            cfg['animations'] = bool(anim_var.get())
            for _k in _BK_ORDER:
                if _BK_LABELS[_k] == bk_var.get():
                    cfg['backup'] = _k
                    break
            try:
                ME.BACKUP_MODE = cfg.get('backup', 'single')
            except Exception:
                pass
            apply_theme(cfg['theme'])
            _set_opacity(float(op_var.get()))
            save_settings(cfg)
            say('设置已保存', pal['ok'])

        def do_close():
            save_settings(cfg)
            win.destroy()

        row = ttk.Frame(frm)
        row.grid(row=7, column=0, columnspan=3, sticky='e', pady=(10, 0))
        ttk.Button(row, text='应用', command=do_apply).pack(side='left', padx=4)
        ttk.Button(row, text='关闭', command=do_close).pack(side='left')

        win.protocol('WM_DELETE_WINDOW', do_close)

    def _on_close():
        if state['dirty'] and not messagebox.askyesno(
                '未保存', 'arc 有改动还没保存，确定退出吗？'):
            return
        save_settings(cfg)
        root.destroy()

    root.protocol('WM_DELETE_WINDOW', _on_close)

    # ---------------- 悬停高亮 ----------------
    def _hover(ev):
        if not cfg.get('animations'):
            return
        iid = tree.identify_row(ev.y)
        prev = state.get('hover')
        if iid == prev:
            return
        if prev:
            try:
                if tree.exists(prev):
                    tree.item(prev, tags=state.setdefault('tags', {}).get(prev, ()))
            except Exception:
                pass
        state['hover'] = iid
        if iid:
            try:
                cur = tuple(tree.item(iid, 'tags') or ())
                state.setdefault('tags', {})[iid] = cur
                if 'hover' not in cur:
                    tree.item(iid, tags=cur + ('hover',))
            except Exception:
                pass

    tree.bind('<Motion>', _hover)
    tree.bind('<Leave>', lambda ev: _hover(type('E', (), {'y': -1})()))

    # ---------------- 工具栏 ----------------
    mkbtn(bar, '打开 arc', do_open)
    ttk.Separator(bar, orient='vertical').pack(side='left', fill='y', padx=8)
    mkbtn(bar, '提取', do_extract)
    mkbtn(bar, '替换', do_replace)
    mkbtn(bar, '＋ 加入文件', do_add_files)
    mkbtn(bar, '改名', do_rename_entry)
    mkbtn(bar, '删除', do_delete_entry)
    ttk.Separator(bar, orient='vertical').pack(side='left', fill='y', padx=8)
    mkbtn(bar, '修复压缩位', do_fix)
    mkbtn(bar, '展开全部', lambda: _expand_all(True))
    mkbtn(bar, '折叠全部', lambda: _expand_all(False))
    ttk.Separator(bar, orient='vertical').pack(side='left', fill='y', padx=8)
    mkbtn(bar, '另存为', do_save_as)
    mkbtn(bar, '原地保存', do_save_inplace)
    ttk.Button(bar, text='⚙ 设置', command=open_settings).pack(side='right')

    mkbtn(ops, '提取…', do_extract)
    mkbtn(ops, '替换…', do_replace)
    mkbtn(ops, '＋ 加入文件…', do_add_files)
    mkbtn(ops, '查看贴图…',
          lambda: open_tex_viewer(state.get('cur')))
    mkbtn(ops, '编辑材质', do_open_mat)
    mkbtn(ops, '修复压缩位', do_fix)

    mkbtn(matbar, '打开选中的 mrl', do_open_mat)
    mkbtn(matbar, '回读 mrl 到 arc', do_readback)

    def do_readback_save():
        do_readback()
        if state.get('dirty'):
            do_save_inplace()

    mkbtn(matbar, '写回并保存 arc', do_readback_save)
    tk.Label(matbar, text='（双击蓝色 mrl 也能打开；双击 .tex 看图）',
             background=pal['panel'], foreground=pal['dim']).pack(side='left', padx=8)

    tree.bind('<<TreeviewSelect>>', lambda ev: _show(_sel()))
    def do_double(_ev=None):
        _iid = tree.focus()
        _ent = state.get('cur')
        if _ent and (_ent.get('body') or b'')[:4] == b'TEX\x00':
            open_tex_viewer(_ent)
        else:
            do_open_mat()

    tree.bind('<Double-1>', do_double)
    body.bind('<Configure>', _on_body_resize)

    apply_theme(cfg['theme'])
    if os.environ.get('WORKSHOP_OPEN_SETTINGS'):
        root.after(400, open_settings)
    try:
        root.attributes('-alpha', max(0.65, min(1.0, float(cfg.get('opacity', 100)) / 100.0)))
    except Exception:
        pass

    def _later():
        try:
            _set_wide(nb.index('current') in (1, 2))
        except Exception:
            pass
        _fit_cols()

    def _theme_tick():
        try:
            if nb.index('current') == 1:
                _recolor(tab_mat, pal)
        except Exception:
            pass
    if os.environ.get('WORKSHOP_ANIM_TAB'):
        root.after(600, lambda: nb.select(2))
    if os.environ.get('WORKSHOP_ANIM_TL'):
        def _open_tl():
            nb.select(2)
            try:
                do_open_timeline()
            except Exception:
                import traceback
                traceback.print_exc()
        root.after(900, _open_tl)
    root.after(500, _theme_tick)

    root.after(900, _theme_tick)
    root.after(250, _later)
    root.after(900, _later)

    if initial and os.path.isfile(initial):
        refresh(path=initial)
        say(initial, pal['accent2'])
        if os.environ.get('WORKSHOP_AUTO_ADD'):
            def _auto_add():
                try:
                    paths = [x for x in os.environ['WORKSHOP_AUTO_ADD'].split('|') if x]
                    names = [x for x in (os.environ.get('WORKSHOP_AUTO_ADD_NAME') or '').split('|')]
                    _add_files(paths, names if names and names[0] else None)
                    if os.environ.get('WORKSHOP_AUTO_SAVE') and state.get('dirty'):
                        do_save_inplace()
                    print('AUTO_ADD ok, 条目数 = %d, 路径 = %s'
                          % (len(state['arc']['entries']), state.get('path')))
                except Exception:
                    import traceback
                    traceback.print_exc()
                finally:
                    if os.environ.get('WORKSHOP_AUTO_QUIT'):
                        root.after(200, root.destroy)
            root.after(600, _auto_add)
        if os.environ.get('WORKSHOP_AUTO_TEX'):
            def _pick_tex():
                for ent in state['arc']['entries']:
                    if ent['body'][:4] == b'TEX\x00':
                        _show(ent)
                        if os.environ.get('WORKSHOP_TEX_VIEW'):
                            root.after(600, do_double)
                        return
            root.after(400, _pick_tex)
        if os.environ.get('WORKSHOP_AUTO_MAT'):
            def _auto():
                for iid, ent2 in (state['arc']['map'] if state['arc'] else {}).items():
                    if kind_label(ent2) == 'MRL':
                        tree.selection_set(iid)
                        tree.see(iid)
                        _show(ent2)
                        do_open_mat()
                        if os.environ.get('WORKSHOP_AUTO_MESH'):
                            def _mesh():
                                for w in _all(tab_mat):
                                    try:
                                        if (w.winfo_class() == 'TButton'
                                                and '网格' in str(w.cget('text'))):
                                            w.invoke()
                                            return
                                    except Exception:
                                        pass
                            root.after(700, _mesh)
                        return
            root.after(500, _auto)

    # 启动淡入
    if cfg.get('animations'):
        try:
            target = max(0.65, min(1.0, float(cfg.get('opacity', 100)) / 100.0))
            root.attributes('-alpha', 0.0)

            def fade(i=0):
                a = min(target, 0.12 + i * 0.12 * target)
                root.attributes('-alpha', a)
                if a < target - 0.02 and i < 12:
                    root.after(16, lambda: fade(i + 1))
            root.after(30, fade)
        except Exception:
            pass

    root.mainloop()
    return 0


if __name__ == '__main__':
    run_gui(sys.argv[1] if len(sys.argv) > 1 else None)
