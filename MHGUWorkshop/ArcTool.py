# -*- coding: utf-8 -*-
"""MHGU arc 工具箱（替代 Karameru 的替换/提取，且压缩位写法正确）

解决的问题：Karameru 重打包时会把条目的 flag 写成"解压后大小"，丢掉 0x40000000 压缩位。
数据其实是 zlib 压缩的 → 游戏按未压缩读 → 贴图/mrl/mod 全废 → 模型不显示。

功能：
  * 打开 .arc，列出条目（名称 / 大小 / 是否压缩）
  * 提取选中条目到本地文件
  * 用本地文件替换选中条目（自动 zlib 压缩 + 正确 flag）
  * 体检 / 一键修复压缩位（只改 flag，不动数据）
  * 另存为 / 原地保存（自动备份）

用法：py -3 ArcTool.py [某个.arc]
"""
import os
import shutil
import struct
import sys
import time
import zlib

MAGIC = b'ARC\x00'
NAME_LEN = 64
ENTRY_LEN = 80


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
        body, comp = raw, False
        if flag & 0x40000000:
            try:
                body = zlib.decompress(raw)
                comp = True
            except Exception:
                body, comp = raw, False
        else:
            # flag 说未压缩，但内容可能是 zlib（Karameru 的毛病）——嗅探一下
            try:
                body = zlib.decompress(raw)
                comp = True
            except Exception:
                comp = False
        out.append(dict(index=i, name=name, hash=h, csz=csz, flag=flag, ofs=ofs,
                        raw=raw, body=body, zlib=comp,
                        flag_says_compressed=bool(flag & 0x40000000)))
    return dict(ver=ver, entries=out)


def build_arc(parsed, base=None):
    entries = parsed['entries']
    if base is None:
        base = 0x8000
    head = MAGIC + struct.pack('<HH', parsed['ver'], len(entries)) + b'\0\0\0\0'
    table, body_bytes, pos = bytearray(), bytearray(), base
    for e in entries:
        raw = e['raw']
        if e['zlib']:
            # 保证 raw 与 body 一致
            if zlib.decompress(raw) != e['body']:
                raw = zlib.compress(e['body'], 9)
        else:
            raw = e['body']
        flag = (0x40000000 | (len(e['body']) & 0x3FFFFFFF)) if e['zlib'] else len(e['body'])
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
        raise ValueError('条目太多，表放不下')
    return head + bytes(table) + b'\0' * gap + bytes(body_bytes)


def health(parsed):
    bad = []
    for e in parsed['entries']:
        if e['zlib'] != e['flag_says_compressed']:
            bad.append(e)
    return bad


def fix_flags(parsed):
    n = 0
    for e in parsed['entries']:
        if e['zlib'] != e['flag_says_compressed']:
            e['flag_says_compressed'] = e['zlib']
            n += 1
    return n


# ---------------------------------------------------------------- GUI
def run_gui(initial=None):
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox

    state = {'path': None, 'arc': None, 'data': None}
    root = tk.Tk()
    root.title('MHGU arc 工具箱 1.0.0')
    root.geometry('980x620')

    bar = ttk.Frame(root, padding=6)
    bar.pack(fill='x')
    info = ttk.Label(root, text='未打开文件', anchor='w', padding=(8, 2))
    info.pack(fill='x')

    cols = ('name', 'size', 'flag', 'state')
    tv = ttk.Treeview(root, columns=cols, show='headings')
    for c, t, w in (('name', '条目名', 520), ('size', '解压大小', 100),
                    ('flag', 'flag', 110), ('state', '状态', 180)):
        tv.heading(c, text=t)
        tv.column(c, width=w, anchor='w')
    tv.tag_configure('bad', foreground='#c00000')
    tv.pack(fill='both', expand=True, padx=6, pady=4)

    status = ttk.Label(root, text='', anchor='w', padding=(8, 4))
    status.pack(fill='x')

    def refresh(sel=None):
        tv.delete(*tv.get_children())
        a = state['arc']
        if not a:
            return
        for e in a['entries']:
            bad = e['zlib'] != e['flag_says_compressed']
            tv.insert('', 'end', iid=str(e['index']),
                      values=(e['name'], len(e['body']), '0x%08X' % e['flag'],
                              '⚠ 压缩位不对' if bad else ('zlib' if e['zlib'] else '原始')),
                      tags=('bad',) if bad else ())
            if sel is not None and e['index'] == sel:
                tv.selection_set(str(e['index']))
        badn = len(health(a))
        info.config(text='%s   %d 条  %d 字节%s'
                    % (os.path.basename(state['path']), len(a['entries']),
                       len(state['data']),
                       '   ⚠ %d 条压缩位不对' % badn if badn else ''))

    def do_open():
        p = filedialog.askopenfilename(title='打开 .arc',
                                       filetypes=[('MT Framework arc', '*.arc'),
                                                  ('所有文件', '*.*')])
        if not p:
            return
        try:
            d = open(p, 'rb').read()
            a = parse_arc(d)
        except Exception as exc:
            messagebox.showerror('打开失败', str(exc))
            return
        state.update(path=p, arc=a, data=d)
        refresh()
        badn = len(health(a))
        if badn:
            status.config(text='⚠ 有 %d 条压缩位与数据不一致（Karameru 的常见问题），点「修复压缩位」' % badn,
                          foreground='#c00000')
        else:
            status.config(text='压缩位全部正确', foreground='#008800')

    def _sel():
        s = tv.selection()
        if not s:
            messagebox.showinfo('提示', '先在列表里选一条')
            return None
        return state['arc']['entries'][int(s[0])]

    def do_extract():
        e = _sel()
        if not e:
            return
        p = filedialog.asksaveasfilename(title='提取到', initialfile=os.path.basename(e['name']))
        if not p:
            return
        open(p, 'wb').write(e['body'])
        status.config(text='已提取 %d 字节 -> %s' % (len(e['body']), p), foreground='#008800')

    def do_replace():
        e = _sel()
        if not e:
            return
        p = filedialog.askopenfilename(title='用哪个文件替换「%s」' % e['name'])
        if not p:
            return
        body = open(p, 'rb').read()
        e['body'] = body
        e['zlib'] = True
        e['raw'] = zlib.compress(body, 9)
        e['flag_says_compressed'] = True
        refresh(sel=e['index'])
        status.config(text='已替换「%s」为 %d 字节（记得保存）' % (e['name'], len(body)),
                      foreground='#2d6cdf')

    def do_fix():
        if not state['arc']:
            return
        n = fix_flags(state['arc'])
        for e in state['arc']['entries']:
            e['raw'] = zlib.compress(e['body'], 9) if e['zlib'] else e['body']
        refresh()
        status.config(text='已修 %d 条压缩位（数据没动，保存后生效）' % n, foreground='#2d6cdf')

    def _save(to=None):
        if not state['arc']:
            return
        p = to or filedialog.asksaveasfilename(title='另存为', defaultextension='.arc',
                                               filetypes=[('MT Framework arc', '*.arc')])
        if not p:
            return
        try:
            out = build_arc(state['arc'])
        except Exception as exc:
            messagebox.showerror('打包失败', str(exc))
            return
        open(p, 'wb').write(out)
        state['path'], state['data'] = p, out
        state['arc'] = parse_arc(out)
        refresh()
        status.config(text='已保存 %s（%d 字节），压缩位 %s'
                      % (p, len(out), '全部正确' if not health(state['arc']) else '仍有问题'),
                      foreground='#008800')

    def do_save_as():
        _save()

    def do_save_inplace():
        if not state['path']:
            return
        bak = state['path'] + '.bak_' + time.strftime('%Y%m%d_%H%M%S')
        try:
            shutil.copyfile(state['path'], bak)
        except Exception as exc:
            messagebox.showerror('备份失败', str(exc))
            return
        _save(state['path'])
        status.config(text='已原地保存（备份 %s）' % os.path.basename(bak), foreground='#008800')

    for txt, cmd in (('打开 arc', do_open), ('提取选中…', do_extract),
                     ('替换选中…', do_replace), ('修复压缩位', do_fix),
                     ('另存为…', do_save_as), ('原地保存', do_save_inplace)):
        ttk.Button(bar, text=txt, command=cmd).pack(side='left', padx=3)

    if initial and os.path.isfile(initial):
        d = open(initial, 'rb').read()
        state.update(path=initial, arc=parse_arc(d), data=d)
        refresh()
    root.mainloop()
    return 0


if __name__ == '__main__':
    run_gui(sys.argv[1] if len(sys.argv) > 1 else None)
