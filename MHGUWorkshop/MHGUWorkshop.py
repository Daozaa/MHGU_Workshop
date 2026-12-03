import json
import os
import shutil
import struct
import sys
import tempfile
import time
import zlib
from pathlib import Path

APP_NAME = 'MHGU 工坊'
APP_VER = '5.8.7'
MAGIC = b'ARC\x00'
NAME_LEN = 64
ENTRY_LEN = 80

EXT = {b'TEX\x00': '.tex', b'MOD\x00': '.mod', b'MRL\x00': '.mrl',
       b'CTC\x00': '.ctc', b'XFS\x00': '.xfs', b'ADR\x00': '.adr',
       b'EMS\x00': '.ems', b'SBC\x00': '.sbc'}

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
                        compressed_for=body if is_zlib else None,
                        flag_comp=bool(flag & 0x40000000)))
    return dict(ver=ver, entries=out)

def build_arc(parsed, base=0x8000):
    entries = parsed['entries']

    need = 0x0C + ENTRY_LEN * len(entries)
    if base < need:
        base = ((need + 0x7FFF) // 0x8000) * 0x8000
    head = MAGIC + struct.pack('<HH', parsed['ver'], len(entries)) + b'\0\0\0\0'
    table, body_bytes, pos = bytearray(), bytearray(), base
    for e in entries:
        if e['zlib']:
            raw = (e['raw'] if e.get('compressed_for') is e['body'] else
                   zlib.compress(e['body'], 9))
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

def arc_hash_for(body):
    return ARC_HASH_BY_MAGIC.get(bytes(body[:4]), 0)

def clean_entry_name(name):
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
    body = bytes(body)
    raw = zlib.compress(body, 9)
    return dict(index=-1, name=name, hash=arc_hash_for(body), csz=len(raw),
                flag=0x40000000 | len(body), ofs=0, raw=raw, body=body,
                zlib=True, flag_comp=True, compressed_for=body)

def _path_key(name):
    return name.replace('/', '\\').lower()

def _related(entries, entry, magic):
    matches = [e for e in entries if e['body'].startswith(magic)]
    key = _path_key(entry['name'])
    for candidates in ([e for e in matches if _path_key(e['name']) == key],
                       [e for e in matches if _path_key(e['name']).rpartition('\\')[0]
                        == key.rpartition('\\')[0]], matches):
        if candidates:
            return candidates[0] if len(candidates) == 1 else None
    return None

def _texture_entry(entries, name):
    key = _path_key(name)
    textures = [e for e in entries if e['body'].startswith(b'TEX\0')]
    matches = [e for e in textures if _path_key(e['name']) == key]
    if not matches and '\\' not in key:
        matches = [e for e in textures if _path_key(e['name']).rsplit('\\', 1)[-1] == key]
    return matches[0] if len(matches) == 1 else None

def _texture_body(entries, name):
    entry = _texture_entry(entries, name)
    return entry['body'] if entry is not None else None

def plan_atlas(entries, model, material, texture, new_model=None, *, prefer_existing=False):
    import MrlEditor as ME
    import texview

    tex = texview.parse_tex(texture)
    if tex.version != 160 or not tex.width or not tex.height or not all(m[2] for m in tex.mips):
        raise ValueError('TEX 的尺寸或 mip 数据不完整')
    if tex.header_size + tex.overall != len(texture):
        raise ValueError('TEX 长度与头部不符')
    body = new_model if new_model is not None else model['body']
    mod = ME.read_mod_materials(body)
    if not mod or not mod['meshes']:
        raise ValueError('模型需要包含 MHGU (0xD4) 网格')
    if len(mod['meshes']) != struct.unpack_from('<H', body, 8)[0]:
        raise ValueError('模型的网格表不完整')
    used = sorted({mesh['material'] for mesh in mod['meshes'] if mesh['verts']})
    if any(i >= len(mod['names']) or not mod['names'][i] for i in used):
        raise ValueError('模型中有网格引用不存在的材质名')
    f = ME.MrlFile(data=material['body'])
    bindings = []
    for i in used:
        name = mod['names'][i]
        matches = [m for m in f.materials if m.param_hash == ME.name_hash(name)]
        if len(matches) != 1:
            raise ValueError(f'模型材质「{name}」在 MRL 里找不到唯一对应项')
        m = matches[0]
        old_slot = f.material_tex_slot(m.index)
        if old_slot:
            if old_slot > f.tex_count:
                raise ValueError(f'模型材质「{name}」的基础贴图槽超出 MRL 贴图表')
            bindings.append((name, m.index, bool(m.anim_size)))
    if not bindings:
        raise ValueError('该模型没有可绑定基础贴图的材质')

    hashes = {f.materials[i].param_hash for _, i, _ in bindings}
    related_models = 0
    for other in entries:
        if other is model or not other['body'].startswith(b'MOD\0'):
            continue
        if _related(entries, other, b'MRL\0') is material:
            related_models += 1
            info = ME.read_mod_materials(other['body'])
            if info is None or any(ME.name_hash(name) in hashes for name in info['names']):
                raise ValueError('同一个 MRL 材质被包内其他模型共用，请先拆分材质')

    if prefer_existing and not related_models:
        slots = {f.material_tex_slot(i) for _, i, _ in bindings}
        if len(slots) == 1:
            path = f.textures[next(iter(slots)) - 1]['name']
            key = _path_key(path)
            stem = _path_key(model['name']) + '_'
            existing = [e for e in entries if e['body'].startswith(b'TEX\0')
                        and _path_key(e['name']) == key]
            if len(existing) == 1 and key.startswith(stem):
                if existing[0].get('compressed_for') is existing[0]['body'] and existing[0]['body'] == texture:
                    return dict(existing[0]), material['body'], bindings
                return make_entry(existing[0]['name'], texture), material['body'], bindings

    prefix = material['name'].replace('/', '\\').rpartition('\\')[0]
    used_paths = {_path_key(e['name']) for e in entries}
    used_paths.update(_path_key(t['name']) for t in f.textures)
    stem = model['name'].replace('/', '\\').rsplit('\\', 1)[-1]
    stem = ''.join(c if c.isascii() and (c.isalnum() or c == '_') else '_' for c in stem)
    max_stem = 63 - len(prefix.encode('ascii')) - bool(prefix) - len('_atlas_BM_999')
    if max_stem < 1:
        raise ValueError('模型目录路径太长，无法给图集分配名称')
    stem = stem[:max_stem]
    for n in range(1000):
        name = stem + '_atlas_BM' + (f'_{n}' if n else '')
        name = prefix + '\\' + name if prefix else name
        if _path_key(name) not in used_paths:
            break
    else:
        raise ValueError('找不到可用的图集条目名')
    slot = f.add_texture_entry(name) + 1
    for _, i, _ in bindings:
        f.set_material_tex_slot(i, slot)
    return make_entry(name, texture), f.patch_bytes(), bindings

def prepare_character_materials(entries, model, *, opaque_template=None, translucent_slots=(),
                                names=None, base_path=None):
    import base64
    import MrlEditor as ME

    source = model['body']
    info = ME.read_mod_materials(source)
    if not info or 'meshes' not in info:
        raise ValueError('需要一个有效的 MHGU MOD')
    material = _related(entries, model, b'MRL\0')
    if material is None:
        raise ValueError('找不到唯一匹配的 MRL')
    mrl = ME.MrlFile(data=material['body'])
    visible = {mesh['material'] for mesh in info['meshes'] if mesh['verts']}
    alpha = set(translucent_slots)
    if not visible or alpha - visible or visible - set(range(len(info['names']))):
        raise ValueError('MOD 可见材质槽无效')
    names = dict(names or {})
    if names.keys() - visible:
        raise ValueError('只能重命名存在的可见材质槽')
    target_names = [names.get(i, name) for i, name in enumerate(info['names'])]
    all_hashes = [ME.name_hash(name) for name in target_names]
    if len(set(all_hashes)) != len(all_hashes):
        raise ValueError('MOD 材质名称或哈希重复')

    local_slot = None
    if base_path is not None:
        hits = [i + 1 for i, row in enumerate(mrl.textures)
                if _path_key(row['name']) == _path_key(base_path)]
        if len(hits) != 1 or _texture_body(entries, base_path) is None:
            raise ValueError('目标 Base Color 路径缺少 ARC 内唯一的贴图')
        local_slot = hits[0]
    translucent = next(t for t in ME.MAT_TEMPLATES if t['name'] == '半透明·常规')
    blend_template = base64.b64decode(translucent['blob'])
    out = bytearray(source)

    indices = {}
    for slot in sorted(visible):
        old = ME.name_hash(info['names'][slot])
        matching = [row.index for row in mrl.materials if row.param_hash == old]
        if len(matching) != 1:
            raise ValueError(f'MOD 材质槽 {slot} 缺少唯一的 MRL 对应项')
        indices[slot] = matching[0]
        changed = all_hashes[slot]
        if any(row.param_hash == changed and row.index != matching[0] for row in mrl.materials):
            raise ValueError(f'新材质名称与现有 MRL 记录冲突（槽 {slot}）')

    replacement = None
    if local_slot is not None:
        used = {mrl.material_tex_slot(index) for index in indices.values()}
        if len(used) != 1 or 0 in used or max(used) > mrl.tex_count:
            raise ValueError('可见材质没有共用一张图集，请先用工坊绑定图集')
        old_slot = next(iter(used))
        path = mrl.textures[old_slot - 1]['name']
        if _path_key(path) != _path_key(base_path):
            replacement = _texture_entry(entries, path)
            if replacement is None:
                raise ValueError('当前可见材质的图集并未写进 ARC')
    for slot, index in indices.items():
        base_slot = local_slot or mrl.material_tex_slot(index)
        if not 1 <= base_slot <= mrl.tex_count:
            raise ValueError(f'MRL 材质 {index} 缺少有效 Base Color 槽')
        template = blend_template if slot in alpha else opaque_template
        if template is not None:
            layouts = {struct.unpack_from('<I', source, info['mesh_off'] + m['index'] * 48 + 20)[0]
                       for m in info['meshes'] if m['verts'] and m['material'] == slot}
            if layouts != {0x14D40022}:
                raise ValueError(f'材质槽 {slot} 的 FVF 与平光预设不匹配，请选对应布局的分件')
            configured = bytearray(template)

            if len(configured) == 860:
                struct.pack_into('<I', configured, 60 + 0x10C, base_slot)
            mrl.apply_material_template(index, configured, keep_tex_slot=False)
        if not mrl.set_material_tex_slot(index, base_slot):
            if mrl.material_tex_slot(index) != base_slot:
                raise ValueError(f'MRL 材质 {index} 无法更新 Base Color 槽')
        if slot in names:
            encoded = names[slot].encode('ascii')
            if not 1 <= len(encoded) <= 127 or b'\0' in encoded:
                raise ValueError('材质名需为 1–127 字节 ASCII')
            offset = info['mat_off'] + 128 * slot
            if offset < 64 or offset + 128 > len(out):
                raise ValueError('MOD 材质表越界')
            out[offset:offset + 128] = encoded.ljust(128, b'\0')
            mrl.materials[index].param_hash = all_hashes[slot]
    baked_model, baked_mrl = bytes(out), mrl.patch_bytes()
    if replacement is not None:
        target = next(e for e in entries if e['body'].startswith(b'TEX\0')
                      and _path_key(e['name']) == _path_key(base_path))
        _replace_body(target, replacement['body'], compressed_source=replacement)
    _replace_body(model, baked_model)
    _replace_body(material, baked_mrl)
    return len(visible)

def _replace_body(entry, body, *, compressed_source=None):
    if entry.get('compressed_for') is entry['body'] and entry['body'] == body:
        return
    new = compressed_source
    if new is None or new.get('compressed_for') is not body:
        new = make_entry(entry['name'], body)
    for field in ('body', 'raw', 'csz', 'flag', 'zlib', 'flag_comp', 'compressed_for'):
        entry[field] = new[field]

def _atomic_write(path, body):
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.tmp', delete=False) as fh:
        temp = Path(fh.name)
    try:
        temp.write_bytes(body)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)

def _bone_section(body):
    if body.startswith(b'MOD\0') and len(body) >= 0x40:
        start, _groups, end = struct.unpack_from('<III', body, 0x24)
        if 0 < start <= end <= len(body):
            return body[start:end]
    return None

def _archive_bones(arc):
    return {e['name']: _bone_section(e['body']) or e['body']
            for e in arc['entries'] if e['body'].startswith(b'MOD\0')}

def run_gui(initial=None):
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, simpledialog
    from tkinter import font as tkfont

    sys.path.insert(0, HERE)
    try:
        import MrlEditor as ME
    except Exception as exc:
        raise SystemExit('需要同目录的 MrlEditor.py：%s' % exc)

    cfg = load_settings()
    _env_theme = os.environ.get('WORKSHOP_THEME')
    if _env_theme in THEMES:
        cfg['theme'] = _env_theme
    pal = THEMES[cfg['theme']]
    state = {'path': None, 'arc': None, 'dirty': False, 'mat_editor': None,
             'mat_entry_obj': None, 'banner_img': None}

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
    nb.add(tab_mat, text='模型与材质')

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
                return _texture_body(state['arc']['entries'], nm)

            AT.TimelineWindow(root, f, sel,
                              on_apply=lambda: (_anim_apply_to_entry(), _anim_refresh(), say(
                                  '时间轴已写入内存', pal['warn'])),
                              tex_provider=_tex,
                              on_save=do_anim_commit)
        except Exception as exc:
            messagebox.showerror('时间轴', str(exc))

    def do_anim_commit():
        if _anim_apply_to_entry():
            do_save_inplace()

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
        e = state.get('anim_entry')
        f = state.get('anim_mrl')
        if not e or not f or not any(x is e for x in state['arc']['entries']):
            return False
        try:
            _replace_body(e, f.patch_bytes())
        except Exception as exc:
            messagebox.showerror('动画写入失败', str(exc))
            return False
        state['dirty'] = True
        if state.get('mat_entry_obj') is e:
            state['anim_dirty_entry'] = True
        return True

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
                return _texture_body(state['arc']['entries'], nm)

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

    def _sel():
        s = tree.selection()
        if not s or not state['arc']:
            return None
        return state['arc']['map'].get(s[0])

    _tex_prev_holder = [None]

    def _tex_preview_show(e):
        try:
            import texview
        except Exception as exc:
            return
        try:
            _tex_prev_holder[0].destroy()
        except Exception:
            pass
        _tex_prev_holder[0] = None
        body = e['body'] if e else b''
        if body[:4] != b'TEX\x00':
            return
        det.configure(state='normal')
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
            det.configure(state='disabled')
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
        enabled = 'normal' if e and kind_label(e) == 'MOD' else 'disabled'
        for button in (atlas_button, atlas_replace):
            button.configure(state=enabled)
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

    def refresh(path=None, data=None, select_name=None, select_entry=None):
        if path:
            parsed = parse_arc(data if data is not None else Path(path).read_bytes())
            state['path'] = path
            state['arc'] = parsed
            state['source_bones'] = _archive_bones(parsed)
            state['sidecar_current'] = True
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

            try:
                for _e in state['arc']['entries']:
                    if _e['body'][:4] == b'MOD\x00':
                        ME.mod_material_names(_e['body'])
            except Exception:
                pass
            close_editor()
            nb.select(tab_info)
            head_file.config(text=os.path.basename(path))
        tree.delete(*tree.get_children())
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
            if e is select_entry or (select_entry is None and select_name and e['name'] == select_name):
                tree.selection_set(leaf)
                tree.see(leaf)
                _show(e)
        if not tree.selection() and a['map']:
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

    def do_open():
        p = filedialog.askopenfilename(title='打开 .arc',
                                       filetypes=[('MT Framework arc', '*.arc'),
                                                  ('所有文件', '*.*')])
        if not p or not confirm_discard('打开另一个 ARC'):
            return
        if cfg.get('animations'):
            prog.place(relx=0, rely=1.0, relwidth=1.0, anchor='sw', height=4)
            prog.start(12)
        root.update_idletasks()
        try:
            refresh(path=p)
        except Exception as exc:
            messagebox.showerror('打开失败', str(exc))
            return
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
        if not p or not commit_editor():
            return
        try:
            data = Path(p).read_bytes()
            if e['body'][:4] in EXT and data[:4] != e['body'][:4]:
                raise ValueError('替换文件与当前条目的资源类型不同')
            data = _merge_anim_into(data, e['body'])
            _replace_body(e, data)
        except Exception as exc:
            messagebox.showerror('替换失败', str(exc))
            return
        state['dirty'] = True
        refresh(select_entry=e)
        if state.get('mat_entry_obj') is e:
            do_open_mat(e, commit=False)
        say('已替换「%s」（未保存）' % os.path.basename(p), pal['warn'])

    def _ask_entry_name(prompt, initial):
        return simpledialog.askstring('arc 条目', prompt, initialvalue=initial,
                                      parent=root)

    def _hook_tex_into_mrl(a, name):
        mrl_e = next((x for x in a['entries'] if x['body'][:4] == b'MRL\x00'), None)
        if mrl_e is None:
            return None
        try:
            f = ME.MrlFile(data=mrl_e['body'])
            for texture in f.textures:
                if _path_key(texture['name']) == _path_key(name):
                    return texture['index']
            idx = f.add_texture_entry(name)
            new = bytes(f.patch_bytes())
            mrl_e['body'], mrl_e['zlib'], mrl_e['flag_comp'] = new, True, True
            mrl_e['raw'] = zlib.compress(new, 9)
            mrl_e['csz'] = len(mrl_e['raw'])
            mrl_e['flag'] = 0x40000000 | len(new)
            state['dirty'] = True
            return idx
        except Exception as exc:
            say('贴图已加进 arc，但写 mrl 贴图表失败：%s' % exc, pal['warn'])
            return None

    def _add_files(paths, names=None):
        if not commit_editor():
            return [], []
        a = state['arc']
        cur = _sel()
        ddir = cur['name'].rsplit('\\', 1)[0] if (cur and '\\' in cur['name']) else ''
        added, hooked = [], []
        for _i, p in enumerate(paths):
            try:
                data = open(p, 'rb').read()
            except Exception as exc:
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
            match = [x for x in a['entries'] if _path_key(x['name']) == _path_key(nm)
                     and x['hash'] == arc_hash_for(data)]
            if match:
                if not messagebox.askyesno('条目已存在', '「%s」已存在，覆盖它？' % nm):
                    continue
                _replace_body(match[0], data)
            else:
                a['entries'].append(make_entry(nm, data))
            added.append(nm)
            if data[:4] == b'TEX\x00':
                i = _hook_tex_into_mrl(a, nm)
                if i is not None:
                    hooked.append((nm, i + 1))
        if added:
            state['dirty'] = True
            if state.get('mat_entry_obj') is not None:
                do_open_mat(state['mat_entry_obj'], commit=False)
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
        if any(x is not e and _path_key(x['name']) == _path_key(nm) and x['hash'] == e['hash']
               for x in state['arc']['entries']):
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
        if state.get('mat_entry_obj') is e:
            close_editor()
        state['arc']['entries'].remove(e)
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
        if not state['arc'] or not commit_editor():
            return False
        p = path or filedialog.asksaveasfilename(title='另存为', defaultextension='.arc',
                                                 filetypes=[('MT Framework arc', '*.arc')])
        if not p:
            return False
        source = Path(state['path'])
        dest = Path(p)
        inplace = dest.resolve() == source.resolve()
        sidecar = Path(str(source) + '.mtbones.json')
        same_bones = _archive_bones(state['arc']) == state['source_bones']
        backup = None
        try:
            out = build_arc(state['arc'])
            if inplace:
                mode = cfg.get('backup', 'single')
                if mode != 'none' and source.is_file():
                    suffix = '.bak_' + time.strftime('%Y%m%d_%H%M%S') if mode == 'stamp' else '.bak'
                    backup = Path(str(source) + suffix)
                    shutil.copyfile(source, backup)
            _atomic_write(dest, out)
        except Exception as exc:
            messagebox.showerror('保存失败', str(exc))
            return False
        note = '已保存 %s（%s）' % (dest.name, human(len(out)))
        if backup:
            note += '，备份 ' + backup.name
        sidecar_current = same_bones and state['sidecar_current']
        if sidecar.is_file() and not inplace:
            if sidecar_current:
                try:
                    _atomic_write(str(dest) + '.mtbones.json', sidecar.read_bytes())
                    note += '，已复制骨骼尾端文件'
                except OSError as exc:
                    sidecar_current = False
                    messagebox.showwarning('骨骼尾端文件复制失败', str(exc))
            else:
                note += '，模型骨骼数据已变化'
        state['path'] = str(dest)
        state['dirty'] = False
        state['source_bones'] = _archive_bones(state['arc'])
        state['sidecar_current'] = sidecar_current
        for e in state['arc']['entries']:
            e['flag_comp'] = e['zlib']
            e['flag'] = (0x40000000 if e['zlib'] else 0) | len(e['body'])
        head_file.config(text=dest.name)
        refresh(select_entry=state.get('cur'))
        say(note, pal['ok'])
        return True

    def do_save_as():
        return do_save()

    def do_save_inplace():
        if state['path']:
            return do_save(state['path'])
        return False

    def _expand_all(open_=True):
        def walk(iid):
            tree.item(iid, open=open_)
            for c in tree.get_children(iid):
                walk(c)
        for top in tree.get_children(''):
            walk(top)

    def _set_wide(on):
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
        selected = nb.index('current')
        if selected == 1 and state.get('anim_dirty_entry'):
            e = state.get('mat_entry_obj')
            if e is not None:
                do_open_mat(e, commit=False)
        if selected == 2 and state['arc'] and commit_editor():
            e = state.get('mat_entry_obj')
            if e is None:
                e = next((x for x in state['arc']['entries'] if kind_label(x) == 'MRL'), None)
            state['anim_entry'] = e
            state['anim_mrl'] = ME.MrlFile(data=e['body']) if e else None
            _anim_refresh()
            _anim_mount()
        mat = selected in (1, 2)
        _set_wide(mat)
        if mat:
            root.after(50, lambda: _recolor(tab_mat, pal))

    nb.bind('<<NotebookTabChanged>>', _on_tab)

    def close_editor():
        state['mat_editor'] = None
        state['mat_entry_obj'] = None
        state['anim_dirty_entry'] = False
        for w in list(tab_mat.winfo_children()):
            if w is not matbar:
                w.destroy()

    def commit_editor():
        getter = state.get('mat_editor')
        e = state.get('mat_entry_obj')
        if not getter or not e or state.get('anim_dirty_entry'):
            return True
        f = getter()
        if f is None:
            return True
        try:
            data = f.patch_bytes()
            if data != e['body']:
                _replace_body(e, data)
                state['dirty'] = True
        except Exception as exc:
            messagebox.showerror('材质修改无法写入', str(exc))
            return False
        return True

    def confirm_discard(action):
        if not commit_editor():
            return False
        return not state['dirty'] or messagebox.askyesno(
            '未保存', f'当前 ARC 有改动。放弃改动并{action}吗？', parent=root)

    def do_open_mat(entry=None, commit=True):
        e = entry or _sel()
        if e and kind_label(e) == 'MOD':
            e = _related(state['arc']['entries'], e, b'MRL\0')
        if not e or kind_label(e) != 'MRL':
            messagebox.showinfo('模型与材质', '请选择一个 MRL，或有唯一对应 MRL 的 MOD')
            return
        if commit and not commit_editor():
            return
        if commit and state.get('mat_entry_obj') is e and not state.get('anim_dirty_entry'):
            nb.select(tab_mat)
            return
        close_editor()
        entries = state['arc']['entries']
        state['mat_entry_obj'] = e

        def arc_model():
            model = _related(entries, e, b'MOD\0')
            if model is None:
                raise ValueError('找不到唯一对应的 ARC 模型')
            def apply(data, original):
                if (state.get('mat_entry_obj') is not e or model['body'] != original
                        or not any(x is model for x in state['arc']['entries'])):
                    raise ValueError('ARC 模型已变化，请重新打开网格列表')
                _replace_body(model, data)
                state['dirty'] = True
                refresh(select_entry=model)
                say('已更新网格材质，保存 ARC 时一起写入', pal['warn'])
            return model['name'] + '.mod', model['body'], apply

        ME.set_tex_provider(lambda name: _texture_body(entries, name))
        state['mat_editor'] = ME.run_gui(e['name'] + '.mrl', parent=tab_mat,
                                          initial_data=e['body'], arc_model=arc_model)
        nb.select(tab_mat)
        apply_theme(cfg['theme'])
        _recolor(tab_mat, pal)
        root.update_idletasks()
        if root.winfo_width() < 1200 or root.winfo_height() < 720:
            root.geometry('%dx%d' % (max(root.winfo_width(), 1320),
                                     max(root.winfo_height(), 820)))
        say('已打开 %s，保存 ARC 时会一起写入材质修改' % (e['name'] + '.mrl'), pal['accent2'])

    def do_apply_atlas(replace_model=False):
        model = _sel()
        if model is None or kind_label(model) != 'MOD':
            messagebox.showinfo('套用图集', '请在左侧选中目标 MOD')
            return
        entries = state['arc']['entries']
        material = _related(entries, model, b'MRL\0')
        if material is None:
            messagebox.showerror('套用图集', '找不到唯一对应的 MRL')
            return
        new_path = None
        if replace_model:
            new_path = filedialog.askopenfilename(title='选择已重排图集 UV 的 MOD',
                                                  filetypes=[('模型', '*.mod *.mod.new')])
            if not new_path:
                return
        hint = Path(state['path']).with_suffix('.tex')
        hint = hint.with_name(hint.stem + '_atlas.tex')
        tex_path = filedialog.askopenfilename(title='选择 Blender 导出的图集 TEX',
                                              initialdir=str(hint.parent),
                                              initialfile=hint.name if hint.is_file() else '',
                                              filetypes=[('贴图', '*.tex')])
        if not tex_path or not commit_editor():
            return
        try:
            new_mod = Path(new_path).read_bytes() if new_path else None
            tex_entry, mrl, bindings = plan_atlas(entries, model, material,
                                                  Path(tex_path).read_bytes(), new_mod,
                                                  prefer_existing=True)
        except Exception as exc:
            messagebox.showerror('套用图集失败', str(exc))
            return
        names = '\n'.join(name for name, _, _ in bindings[:12])
        if len(bindings) > 12:
            names += f'\n… 共 {len(bindings)} 个材质'
        question = '将这些模型材质的基础贴图指向图集。请确认模型的 UV 已重排。\n\n' + names
        existing_tex = next((e for e in entries if e['hash'] == tex_entry['hash']
                             and _path_key(e['name']) == _path_key(tex_entry['name'])), None)
        if existing_tex is not None:
            question += '\n\n将替换此 ARC 的原基础贴图，引用同一条贴图的材质会一起换图。'
        if any(animated for _, _, animated in bindings):
            question += '\n\n部分材质含动画。请检查 UV 动画是否仍在图集区域内。'
        if not messagebox.askokcancel('套用图集', question, parent=root):
            return
        if new_mod is not None:
            _replace_body(model, new_mod)
        _replace_body(material, mrl)
        if existing_tex is None:
            entries.insert(entries.index(material), tex_entry)
        else:
            existing_tex.update(tex_entry)
        state['dirty'] = True
        refresh(select_entry=model)
        do_open_mat(material, commit=False)
        say(f'已套用图集到 {len(bindings)} 个材质，保存 ARC 时一起写入', pal['ok'])

    def _merge_anim_into(data, src_body):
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
        if not confirm_discard('退出'):
            return
        save_settings(cfg)
        root.destroy()

    root.protocol('WM_DELETE_WINDOW', _on_close)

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

    mkbtn(matbar, '打开选中的模型 / 材质', do_open_mat)
    mkbtn(matbar, '保存 ARC', do_save_inplace)
    atlas_ops = ttk.Frame(tab_info)
    atlas_ops.pack(side='bottom', fill='x', pady=(3, 0), after=ops)
    atlas_button = mkbtn(atlas_ops, '套用图集 TEX…', do_apply_atlas)
    atlas_replace = mkbtn(atlas_ops, '替换模型并套用图集…', lambda: do_apply_atlas(True))
    _show(state.get('cur'))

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
