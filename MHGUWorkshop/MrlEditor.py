import base64
import json
import os
import struct
import sys
import zlib

__version__ = "3.10.4"
__build__ = "2026-11-14"

MAGIC = b"MRL\x00"
TEX_SZ = 76
DESC_SZ = 60
DATA_SZ = 0x320
BIN_SZ = 0x154
NFLOAT = (DATA_SZ - BIN_SZ) // 4

TEX_HASH = 0x241F5DEB

PARAM_SLOTS = [
    (0, 3, "fDiffuseColor 漫反射色", "color", (0.0, 4.0), 8,
     "MFX CBMaterial float[0..2]; 63% 的材质是 (0,0,0), 其余为调色板预设"),
    (3, 1, "fTransparency 透明度", "scalar", (0.0, 1.0), 74,
     "MFX CBMaterial float[3]; 72% 的材质 = 1.0 (不透明)"),
    (4, 3, "fReflectiveColor 反射色", "color", (0.0, 4.0), 73,
     "MFX CBMaterial float[4..6]; 72% 的材质 = (1,1,1)"),
    (7, 1, "fTransparencyVolume 体积透明", "scalar", (0.0, 1.0), 25,
     "MFX CBMaterial float[7]; 57% = 1.0, 39% = 0.0"),
    (8, 4, "fUVTransform UV变换1", "vector", (-10.0, 10.0), 35,
     "MFX CBMaterial float[8..11]"),
    (16, 4, "fUVTransform2 UV变换2", "vector", (-10.0, 10.0), 48,
     "MFX CBMaterial float[16..19]; 未启用时 = (1,0,0,1)"),
    (24, 4, "fUVTransform3 UV变换3", "vector", (-10.0, 10.0), 9,
     "MFX CBMaterial float[24..27]; 未启用时 = (1,0,0,1)"),

    (36, 3, "未命名[36..38]", "color", (0.0, 1.0), 74,
     "游戏里会变 (1.0/0.9/0.8), 但尚未在 MFX 里对上名字"),
    (63, 3, "未命名[63..65]", "color", (0.0, 1.0), 91, "同上 (0.5/0.2/0.6)"),
    (76, 3, "未命名[76..78]", "color", (0.0, 1.0), 3, "同上 (1/0/0.7)"),
    (79, 3, "未命名[79..81]", "color", (0.0, 1.0), 72,
     "同上 (0.4/0/0.2); 你之前验证过 =0 后仍有自阴影, 所以不是自阴影开关"),
    (82, 1, "未命名[82]", "scalar", (0.0, 100.0), 14, "同上 (16/0.1/100)"),
    (83, 3, "未命名[83..85]", "color", (0.0, 1.0), 130, "同上 (0/0.5/1)"),
]

PARAM_SLOTS_LEVEL = 2

IDX_UNLIT = (7, 8, 9)
IDX_SHADOW = (79, 80, 81)

def slot_names_reliable(flag):
    return ((flag & 0xF00) == 0x300) and (((flag & 0x0F0) >> 4) == PARAM_SLOTS_LEVEL)

PALETTE = dict(bg="#1f1f24", panel="#26262c", fg="#e6e6ea",
               field="#33333a", sel="#4b3a78", dim="#9aa0aa")

def set_palette(pal):
    if pal:
        for k in ("bg", "panel", "fg", "field", "sel"):
            if k in pal and pal[k]:
                PALETTE[k] = pal[k]

def paint(widget):
    stack = [widget]
    while stack:
        w = stack.pop()
        try:
            stack.extend(w.winfo_children())
            cls = w.winfo_class()
            if cls in ("Toplevel", "Frame", "Labelframe"):
                w.configure(background=PALETTE["bg"])
            elif cls == "Label":
                w.configure(background=PALETTE["bg"], foreground=PALETTE["fg"])
            elif cls == "Listbox":
                w.configure(background=PALETTE["field"], foreground=PALETTE["fg"],
                            selectbackground=PALETTE["sel"], selectforeground="#ffffff",
                            highlightthickness=0, borderwidth=0)
            elif cls == "Text":
                w.configure(background=PALETTE["panel"], foreground=PALETTE["fg"],
                            insertbackground=PALETTE["fg"],
                            selectbackground=PALETTE["sel"])
            elif cls == "Canvas":
                w.configure(background=PALETTE["bg"])
            elif cls == "Button":
                w.configure(background=PALETTE["panel"], foreground=PALETTE["fg"],
                            activebackground=PALETTE["field"], borderwidth=0)
            elif cls == "Entry":
                w.configure(background=PALETTE["field"], foreground=PALETTE["fg"],
                            insertbackground=PALETTE["fg"])
        except Exception:
            pass

ACTIVE_FILE = None

BACKUP_MODE = 'single'

class Material(object):
    def __init__(self, index, desc_off, data_off, size):
        self.index = index
        self.desc_off = desc_off
        self.data_off = data_off
        self.size = size
        self.name_hash = 0
        self.param_hash = 0
        self.extra_hashes = [0] * 5
        self.floats = [0.0] * NFLOAT
        self.binary = b""

        self.raw_floats = b""
        self.dirty_floats = set()

        self.flag = 0

        self.anim_size = 0
        self.anim_off = 0

    @property
    def nfloat(self):
        return max(0, (self.size - BIN_SZ) // 4)

    @property
    def major(self):
        return self.flag & 0xF00

    @property
    def level(self):
        return (self.flag & 0x0F0) >> 4

    def level_name(self):
        import MrlFamily as _MF
        return "%s L%d" % (_MF.MAJOR_NAMES.get(self.major, "?"), self.level)

    def get(self, i):
        return self.floats[i] if 0 <= i < len(self.floats) else 0.0

    def set(self, i, v):
        if 0 <= i < len(self.floats):
            self.floats[i] = float(v)
            self.dirty_floats.add(i)

    def set_floats(self, values):
        self.floats = [float(v) for v in values]
        self.dirty_floats = set(range(len(self.floats)))

    @property
    def unlit(self):
        return all(self.get(i) != 0.0 for i in IDX_UNLIT)

    @property
    def shadow(self):
        return self.get(IDX_SHADOW[0])

    def summary(self):
        return "material %d  hash=0x%08X  unlit=%s  shadow=%.2f" % (
            self.index, self.param_hash, "ON" if self.unlit else "off", self.shadow)

class MrlFile(object):

    def __init__(self, path=None, data=None):
        if data is None:
            with open(path, "rb") as fh:
                data = fh.read()
        self.raw = bytearray(data)
        self.path = path

        self.binary_dirty = set()
        self._parse()

    def _u32(self, o):
        return struct.unpack_from("<I", self.raw, o)[0]

    def _parse(self):
        d = self.raw
        if len(d) < 0x1C or bytes(d[:4]) != MAGIC:
            raise ValueError("不是有效的 .mrl 文件 (magic=%r)" % bytes(d[:4]))
        self.version = self._u32(4)
        self.mat_count = self._u32(8)
        self.tex_count = self._u32(0x0C)
        self.file_hash = self._u32(0x10)
        self.tex_off = self._u32(0x14)
        self.desc_off = self._u32(0x18)

        self.textures = []
        for i in range(self.tex_count):
            b = self.tex_off + i * TEX_SZ
            name = bytes(d[b + 12:b + 12 + 64]).split(b"\x00")[0]
            self.textures.append(dict(
                index=i, off=b, hash=self._u32(b),
                a=self._u32(b + 4), b=self._u32(b + 8),
                name=name.decode("ascii", "replace"), dirty=False))

        self.materials = []
        for i in range(self.mat_count):
            b = self.desc_off + i * DESC_SZ
            off = self._u32(b + 0x34)
            size = self._u32(b + 8)
            m = Material(i, b, off, size)
            m.name_hash = self._u32(b)
            m.param_hash = self._u32(b + 4)
            m.flag = self._u32(b + 8)
            m.anim_size = self._u32(b + 0x30)
            m.anim_off = self._u32(b + 0x38)
            m.extra_hashes = [self._u32(b + 0x0C + k * 4) for k in range(5)]
            m.desc_tail = bytes(d[b + 0x20:b + 0x34])
            m.desc_unk = self._u32(b + 0x38)
            m.binary = bytes(d[off:off + BIN_SZ])
            nf = max(0, (size - BIN_SZ) // 4)
            m.raw_floats = bytes(d[off + BIN_SZ:off + BIN_SZ + nf * 4])
            m.floats = [struct.unpack_from("<f", d, off + BIN_SZ + k * 4)[0]
                        for k in range(nf)]
            self.materials.append(m)

    BASE_TEX_COMMAND = b"\xc3\xcd\x1d\x37"
    TEX_HASH_OFF = 0xA0

    @classmethod
    def _base_tex_slot_offset(cls, binary):

        offsets = [off + 4 for off in range(0, min(len(binary), BIN_SZ) - 7, 12)
                   if binary[off:off + 4] == cls.BASE_TEX_COMMAND]
        return offsets[0] if len(offsets) == 1 else None

    def set_texture_name(self, index, name):
        if not (0 <= index < len(self.textures)):
            raise ValueError("贴图下标越界")
        t = self.textures[index]
        t["name"] = str(name)
        t["dirty"] = True
        return t["name"]

    def material_tex_slot(self, index):
        b = self.materials[index].binary
        offset = self._base_tex_slot_offset(b)
        return b[offset] if offset is not None else 0

    def material_tex_hash(self, index):
        b = self.materials[index].binary
        if len(b) < self.TEX_HASH_OFF + 4:
            return 0
        return struct.unpack_from("<I", b, self.TEX_HASH_OFF)[0]

    def set_material_tex_slot(self, index, slot):
        slot = int(slot)
        if not (0 <= slot <= 64):
            raise ValueError("槽号应在 0~64（1 起，0 = 不引用贴图）")
        if slot > self.tex_count:
            raise ValueError("贴图只有 %d 个，槽号最大 %d（要新增请先「＋ 贴图条目」）"
                             % (self.tex_count, self.tex_count))
        m = self.materials[index]
        b = bytearray(m.binary)
        offset = self._base_tex_slot_offset(b)
        if offset is None:
            raise ValueError("材质 %d 没有可识别的基础贴图槽" % index)
        b[offset] = slot
        m.binary = bytes(b)
        self.binary_dirty.add(index)
        return slot

    def used_tex_slots(self):
        out = {}
        for m in self.materials:
            slot = self.material_tex_slot(m.index)
            if not slot:
                continue
            h = struct.unpack_from("<I", m.binary, self.TEX_HASH_OFF)[0] \
                if len(m.binary) >= self.TEX_HASH_OFF + 4 else 0
            out.setdefault(slot, []).append((m.index, h))
        return out

    def add_texture_entry(self, path, index=None):
        path = (path or "").strip()
        if not path:
            raise ValueError("贴图路径不能为空")
        p = path.encode("ascii")
        if len(p) > 63:
            raise ValueError("路径最长 63 字节（arc 条目名，不带扩展名）")
        n = self.tex_count
        idx = n if index is None else int(index)
        if not (0 <= idx <= n):
            raise ValueError("插入位置应在 0~%d" % n)
        ent = bytearray(TEX_SZ)
        struct.pack_into("<I", ent, 0, TEX_HASH)
        ent[12:12 + len(p)] = p
        ins = self.tex_off + TEX_SZ * idx
        d = bytearray(self.patch_bytes())
        d[ins:ins] = bytes(ent)
        struct.pack_into("<I", d, 0x0C, n + 1)
        desc_off = struct.unpack_from("<I", d, 0x18)[0] + TEX_SZ
        struct.pack_into("<I", d, 0x18, desc_off)
        for i in range(self.mat_count):
            b = desc_off + i * DESC_SZ
            for fld in (0x34, 0x38):
                v = struct.unpack_from("<I", d, b + fld)[0]
                if v >= ins:
                    struct.pack_into("<I", d, b + fld, v + TEX_SZ)

        if idx < n:
            for i in range(self.mat_count):
                b = desc_off + i * DESC_SZ
                doff = struct.unpack_from("<I", d, b + 0x34)[0]
                offset = self._base_tex_slot_offset(self.materials[i].binary)
                if offset is None or not (0 < doff < len(d) - offset):
                    continue
                s = d[doff + offset]
                if s and s > idx:
                    d[doff + offset] = s + 1
        self.raw = d
        self.binary_dirty.clear()
        self._parse()
        return idx

    def delete_texture_entry(self, index):
        if not (0 <= index < self.tex_count):
            raise ValueError("贴图下标越界")
        start = self.tex_off + TEX_SZ * index
        d = bytearray(self.patch_bytes())
        del d[start:start + TEX_SZ]
        struct.pack_into("<I", d, 0x0C, self.tex_count - 1)
        desc_off = struct.unpack_from("<I", d, 0x18)[0] - TEX_SZ
        struct.pack_into("<I", d, 0x18, desc_off)
        for i in range(self.mat_count):
            b = desc_off + i * DESC_SZ
            for fld in (0x34, 0x38):
                v = struct.unpack_from("<I", d, b + fld)[0]
                if v > start:
                    struct.pack_into("<I", d, b + fld, v - TEX_SZ)
        for i in range(self.mat_count):
            b = desc_off + i * DESC_SZ
            doff = struct.unpack_from("<I", d, b + 0x34)[0]
            offset = self._base_tex_slot_offset(self.materials[i].binary)
            if offset is None or not (0 < doff < len(d) - offset):
                continue
            s = d[doff + offset]
            if s == index + 1:
                d[doff + offset] = 0
            elif s > index + 1:
                d[doff + offset] = s - 1
        self.raw = d
        self.binary_dirty.clear()
        self._parse()
        return self.tex_count

    EFFECT_FMT = 3
    EFFECT_FIELDS = ("floats", "size", "extras", "binary", "anim")

    EFFECT_KEEP_RANGES = ((0x100, 4), (0x10C, 4))

    EFFECT_KEEP_EXTRAS = (1, 3)

    def material_effect(self, index):
        if not (0 <= index < len(self.materials)):
            raise ValueError("材质下标越界")
        m = self.materials[index]
        blk = bytes(self.raw[m.anim_off:m.anim_off + m.anim_size]) if m.anim_size else b""
        return dict(
            fmt=self.EFFECT_FMT,
            size=int(m.size),
            floats=[float(v) for v in m.floats],
            extras=[int(x) & 0xFFFFFFFF for x in m.extra_hashes],
            binary=base64.b64encode(bytes(m.binary)).decode("ascii"),
            anim=base64.b64encode(blk).decode("ascii") if blk else "",
        )

    def apply_material_effect(self, index, effect):
        if not (0 <= index < len(self.materials)):
            raise ValueError("材质下标越界")
        m = self.materials[index]
        size = int(effect.get("size", 0))
        if size and size != m.size:
            raise ValueError(
                "参数块大小不同（源 %d / 目标 %d）：这是不同的着色器家族/等级，"
                "不能直接套用效果。先用「换家族」或材质模板统一布局。" % (size, m.size))
        vals = list(effect.get("floats") or [])
        if not vals:
            raise ValueError("效果里没有参数值")
        n = min(len(vals), len(m.floats))
        for k in range(n):
            m.set(k, float(vals[k]))
        ex = effect.get("extras") or []
        if len(ex) == 5:
            have = list(m.extra_hashes)
            for k in range(5):
                if k in self.EFFECT_KEEP_EXTRAS:
                    continue
                have[k] = int(ex[k]) & 0xFFFFFFFF
            m.extra_hashes = have
        b64 = effect.get("binary") or ""
        if b64:
            blob = base64.b64decode(b64)
            if len(blob) < len(m.binary):
                raise ValueError("参数块长度不对（源 %d / 目标 %d）"
                                 % (len(blob), len(m.binary)))
            nb = bytearray(blob[:len(m.binary)])
            for off, ln in self.EFFECT_KEEP_RANGES:
                for k in range(off, min(off + ln, len(nb))):
                    nb[k] = m.binary[k]
            source_slot = self._base_tex_slot_offset(m.binary)
            target_slot = self._base_tex_slot_offset(nb)
            if source_slot is not None and target_slot is not None:
                nb[target_slot] = m.binary[source_slot]
            m.binary = bytes(nb)
            self.binary_dirty.add(index)
        a64 = effect.get("anim") or ""
        if a64:
            self.set_animation(index, base64.b64decode(a64))
        return n

    def apply_material_states(self, index, extras=None, words=None):
        if not (0 <= index < len(self.materials)):
            raise ValueError("材质下标越界")
        m = self.materials[index]
        if extras:
            ex = list(m.extra_hashes)
            for k, v in extras.items():
                if 0 <= int(k) < 5:
                    ex[int(k)] = int(v) & 0xFFFFFFFF
            m.extra_hashes = ex
        if words:
            nb = bytearray(m.binary)
            for off, v in words.items():
                struct.pack_into("<I", nb, int(off), int(v) & 0xFFFFFFFF)
            m.binary = bytes(nb)
            self.binary_dirty.add(index)
        return m

    def patch_bytes(self):
        out = bytearray(self.raw)
        for m in self.materials:

            struct.pack_into("<I", out, m.desc_off + 0x00, m.name_hash & 0xFFFFFFFF)
            struct.pack_into("<I", out, m.desc_off + 0x04, m.param_hash & 0xFFFFFFFF)
            for k in range(5):
                struct.pack_into("<I", out, m.desc_off + 0x0C + k * 4,
                                 m.extra_hashes[k] & 0xFFFFFFFF)

            base = m.data_off + BIN_SZ
            for k in sorted(m.dirty_floats):
                if 0 <= k < len(m.floats):
                    struct.pack_into("<f", out, base + k * 4, float(m.floats[k]))

            if m.index in self.binary_dirty:
                nb = bytes(m.binary)
                out[m.data_off:m.data_off + len(nb)] = nb

        for t in self.textures:
            if not t.get("dirty"):
                continue
            b = t["off"] + 12
            nb = t["name"].encode("ascii", "replace")[:63]
            out[b:b + 64] = nb + b"\x00" * (64 - len(nb))
        return bytes(out)

    def save(self, path=None):
        path = path or self.path
        if not path:
            raise ValueError("没有指定保存路径")
        data = self.patch_bytes()
        with open(path, "wb") as fh:
            fh.write(data)
        return len(data)

    def unchanged_bytes(self):
        return bytes(self.raw)

    def animations(self, index):
        m = self.materials[index]
        if not m.anim_size:
            return []
        return parse_anim_block(bytes(self.raw[m.anim_off:m.anim_off + m.anim_size]))

    def validate(self):
        probs = []
        n = len(self.raw)
        for m in self.materials:
            if m.anim_size:
                if m.anim_off <= 0 or m.anim_off + m.anim_size > n:
                    probs.append("材质 %d 的动画块越界（off=0x%X size=%d，文件 %d 字节）"
                                 % (m.index, m.anim_off, m.anim_size, n))
                elif m.anim_off < m.data_off + m.size:
                    probs.append("材质 %d 的动画块和参数块重叠（off=0x%X）"
                                 % (m.index, m.anim_off))
        return probs

    def repair_anim(self):
        n = len(self.raw)
        fixed = 0
        for m in self.materials:
            if m.anim_size and (m.anim_off <= 0 or m.anim_off + m.anim_size > n
                                or m.anim_off < m.data_off + m.size):
                struct.pack_into("<I", self.raw, m.desc_off + 0x30, 0)
                struct.pack_into("<I", self.raw, m.desc_off + 0x38, 0)
                m.anim_size, m.anim_off = 0, 0
                fixed += 1
        return fixed

    def add_material_copy(self, src_index, name, copy_anim=True):
        if not (0 <= src_index < len(self.materials)):
            raise ValueError("源材质下标越界")
        if not name:
            raise ValueError("必须给个名字（要和 .mod 里的材质名一致）")
        src = self.materials[src_index]
        d = self.raw
        ins = self.desc_off + DESC_SZ * len(self.materials)

        param_len = src.size
        param = bytes(d[src.data_off:src.data_off + param_len])
        p_off = len(d)
        d += param

        a_off, a_size = 0, 0
        if copy_anim and src.anim_size:
            blk = bytes(d[src.anim_off:src.anim_off + src.anim_size])
            a_off, a_size = len(d), len(blk)
            d += blk

        p_off += DESC_SZ
        if a_off:
            a_off += DESC_SZ

        desc = bytearray(d[src.desc_off:src.desc_off + DESC_SZ])
        struct.pack_into("<I", desc, 0x04, name_hash(name))
        try:
            register_name(name)
        except Exception:
            pass
        struct.pack_into("<I", desc, 0x08, param_len)
        struct.pack_into("<I", desc, 0x34, p_off)
        struct.pack_into("<I", desc, 0x30, a_size)
        struct.pack_into("<I", desc, 0x38, a_off)

        d[ins:ins] = desc

        for m in self.materials:
            for field in (0x34, 0x38):
                o = m.desc_off + field
                if m.desc_off < ins:
                    v = struct.unpack_from("<I", d, o)[0]
                    if v >= ins:
                        struct.pack_into("<I", d, o, v + DESC_SZ)

        struct.pack_into("<I", d, 0x08, len(self.materials) + 1)

        tex_off = struct.unpack_from("<I", d, 0x14)[0]
        if tex_off >= ins:
            struct.pack_into("<I", d, 0x14, tex_off + DESC_SZ)

        self.raw = d
        self._parse()
        return len(self.materials) - 1

    def copy_animation(self, src_index, dst_index):
        s = self.materials[src_index]
        d = self.materials[dst_index]
        if src_index == dst_index:
            return len(self.raw)
        if not s.anim_size:
            raise ValueError("材质 %d 没有动画块" % src_index)
        blk = bytes(self.raw[s.anim_off:s.anim_off + s.anim_size])
        new_off = len(self.raw)
        self.raw += blk
        struct.pack_into("<I", self.raw, d.desc_off + 0x30, len(blk))
        struct.pack_into("<I", self.raw, d.desc_off + 0x38, new_off)
        d.anim_size, d.anim_off = len(blk), new_off
        return len(self.raw)

    def copy_animation_from(self, other, src_index, dst_indexes):
        s = other.materials[src_index]
        if not s.anim_size:
            raise ValueError("源材质 %d 没有动画块" % src_index)
        blk = bytes(other.raw[s.anim_off:s.anim_off + s.anim_size])
        n = 0
        for di in dst_indexes:
            if not (0 <= di < len(self.materials)):
                continue
            d = self.materials[di]
            off = len(self.raw)
            self.raw += blk
            struct.pack_into("<I", self.raw, d.desc_off + 0x30, len(blk))
            struct.pack_into("<I", self.raw, d.desc_off + 0x38, off)
            d.anim_size, d.anim_off = len(blk), off
            n += 1
        return n

    def delete_material(self, index):
        if not (0 <= index < len(self.materials)):
            raise ValueError("材质下标越界")
        keep = [m for m in self.materials if m.index != index]
        prefix = bytes(self.raw[:self.desc_off])
        prefix = bytearray(prefix)
        struct.pack_into("<I", prefix, 0x08, len(keep))

        descs = []
        body = bytearray()
        base_off = self.desc_off + 60 * len(keep)
        pos = base_off
        for m in keep:
            d = bytearray(self.raw[m.desc_off:m.desc_off + 60])
            param = bytes(self.raw[m.data_off:m.data_off + m.size])
            struct.pack_into("<I", d, 0x34, pos)
            pos += len(param)
            anim = b""
            if m.anim_size:
                anim = bytes(self.raw[m.anim_off:m.anim_off + m.anim_size])
                struct.pack_into("<I", d, 0x30, len(anim))
                struct.pack_into("<I", d, 0x38, pos)
                pos += len(anim)
            else:
                struct.pack_into("<I", d, 0x30, 0)
                struct.pack_into("<I", d, 0x38, 0)
            descs.append(bytes(d))
            body += param + anim
        new = bytes(prefix) + b"".join(descs) + bytes(body)
        self.raw = bytearray(new)
        self._parse()
        return len(keep)

    def set_uv_keys(self, index, keys):
        if not (0 <= index < len(self.materials)):
            raise ValueError("材质下标越界")
        if len(keys) < 2:
            raise ValueError("至少要有 2 个关键帧")
        tpl = None
        for p in ANIM_PRESETS:
            if "流水" in p["name"]:
                tpl = parse_anim_block(base64.b64decode(p["blk"]))
                break
        if not tpl:
            raise ValueError("找不到 UV 流动模板")
        en = dict(tpl[0])
        tr = dict(en["tracks"][0])
        arity = len(tr["keys"][0])
        rows = []
        for (fr, du, dv) in sorted(keys, key=lambda k: k[0]):
            row = [int(fr)] + [0.0] * (arity - 1)
            vals = [float(du), float(dv), 1.0, 1.0, 0.0]
            for i, v in enumerate(vals[:arity - 1]):
                row[i + 1] = v
            rows.append(row)
        tr["keys"] = rows
        tr["off"] = 0
        en["tracks"] = [tr]
        en["frames"] = int(max(k[0] for k in keys))
        en["off"] = 8
        en["cbs"] = [tr["cb"]]
        blk = serialize_anim_block([en])
        self.add_animation_block(blk, [index])
        return len(blk)

    def set_uv_flow(self, index, du=0.0, dv=-1.0, frames=200):
        if not (0 <= index < len(self.materials)):
            raise ValueError("材质下标越界")

        tpl = None
        for p in ANIM_PRESETS:
            if "流水" in p["name"]:
                tpl = parse_anim_block(base64.b64decode(p["blk"]))
                break
        if not tpl:
            raise ValueError("找不到 UV 流动模板")
        en = dict(tpl[0])
        tr = dict(en["tracks"][0])
        arity = len(tr["keys"][0])
        row0 = [0] + [0.0] * (arity - 1)
        row1 = [int(frames)] + [0.0] * (arity - 1)
        vals0 = [0.0, 0.0, 1.0, 1.0, 0.0]
        vals1 = [float(du), float(dv), 1.0, 1.0, 0.0]
        for i, v in enumerate(vals0[:arity - 1]):
            row0[i + 1] = v
        for i, v in enumerate(vals1[:arity - 1]):
            row1[i + 1] = v
        tr["keys"] = [row0, row1]
        tr["off"] = 0
        en["tracks"] = [tr]
        en["frames"] = int(frames)
        en["off"] = 8
        en["cbs"] = [tr["cb"]]
        blk = serialize_anim_block([en])
        self.add_animation_block(blk, [index])
        return len(blk)

    def add_animation_block(self, blk, idxs):
        n = 0
        for di in idxs:
            if not (0 <= di < len(self.materials)):
                continue
            d = self.materials[di]
            off = len(self.raw)
            self.raw += blk
            struct.pack_into("<I", self.raw, d.desc_off + 0x30, len(blk))
            struct.pack_into("<I", self.raw, d.desc_off + 0x38, off)
            d.anim_size, d.anim_off = len(blk), off
            n += 1
        return n

    def set_animation(self, index, blk):
        if not (0 <= index < len(self.materials)):
            raise ValueError("材质下标越界")
        d = self.materials[index]
        if not blk:
            struct.pack_into("<I", self.raw, d.desc_off + 0x30, 0)
            struct.pack_into("<I", self.raw, d.desc_off + 0x38, 0)
            d.anim_size, d.anim_off = 0, 0
            return 0
        off = len(self.raw)
        self.raw += blk
        struct.pack_into("<I", self.raw, d.desc_off + 0x30, len(blk))
        struct.pack_into("<I", self.raw, d.desc_off + 0x38, off)
        d.anim_size, d.anim_off = len(blk), off
        return len(blk)

    def apply_material_template(self, index, blob, keep_tex_slot=True):
        if not (0 <= index < len(self.materials)):
            raise ValueError("材质下标越界")
        desc = bytes(blob[:DESC_SZ])
        param = bytearray(blob[DESC_SZ:])
        if len(desc) != DESC_SZ or not param:
            raise ValueError("模板数据不对")
        m0 = self.materials[index]
        if keep_tex_slot:
            slot = self._base_tex_slot_offset(m0.binary)
            target = self._base_tex_slot_offset(param)
            if slot is not None and target is not None:
                param[target] = m0.binary[slot]
        param = bytes(param)
        d = self.materials[index].desc_off
        self.raw = bytearray(self.patch_bytes())
        self.binary_dirty.clear()
        name = struct.unpack_from("<I", self.raw, d + 4)[0]
        off = len(self.raw)
        self.raw += param
        self.raw[d:d + DESC_SZ] = desc
        struct.pack_into("<I", self.raw, d + 4, name)
        struct.pack_into("<I", self.raw, d + 8, len(param))
        struct.pack_into("<I", self.raw, d + 0x34, off)
        struct.pack_into("<I", self.raw, d + 0x30, 0)
        struct.pack_into("<I", self.raw, d + 0x38, 0)
        self._parse()
        return len(param)

    def enable_normal_map(self, index, nm_path, level=4, nm_slot=0):
        import MrlFamily as _MF
        raw = bytes(self.raw)
        if len(raw) < 0x1C or raw[:4] != MAGIC:
            raise ValueError("不是有效的 .mrl")
        hdr_end = 0x1C
        tex_count = struct.unpack_from("<I", raw, 0x0C)[0]
        sh_off_old = struct.unpack_from("<I", raw, 0x18)[0]
        shader_count = struct.unpack_from("<I", raw, 0x08)[0]
        if sh_off_old != hdr_end + tex_count * TEX_SZ:
            raise ValueError("贴图区与描述表不对齐, 拒绝修改")

        ent = bytearray(TEX_SZ)
        struct.pack_into("<I", ent, 0, TEX_HASH)
        p = nm_path.encode("ascii", "replace")[:63]
        ent[12:12 + len(p)] = p
        new_entry = bytes(ent)

        if nm_slot < tex_count:
            cur = [bytes(raw[hdr_end + i * TEX_SZ:hdr_end + (i + 1) * TEX_SZ])
                   for i in range(tex_count)]
            cur_names = [bytes(t[12:76]).split(b"\x00")[0].decode("ascii", "replace")
                         for t in cur]

            if nm_path in cur_names:
                cur[cur_names.index(nm_path)] = new_entry
                new_texs = cur
            else:
                new_texs = cur[:nm_slot] + [new_entry] + cur[nm_slot:]
            grew = len(new_texs) != tex_count
        else:
            new_texs = [bytes(raw[hdr_end + i * TEX_SZ:hdr_end + (i + 1) * TEX_SZ])
                        for i in range(tex_count)] + [new_entry]
            nm_slot = len(new_texs) - 1
            grew = True
        new_tex_count = len(new_texs)
        sh_off_new = hdr_end + new_tex_count * TEX_SZ
        desc_delta = sh_off_new - sh_off_old

        blocks = []
        for i in range(shader_count):
            b = sh_off_old + i * DESC_SZ
            blocks.append({"desc": bytes(raw[b:b + DESC_SZ]),
                           "off": struct.unpack_from("<I", raw, b + 0x34)[0]})
        for i, blk in enumerate(blocks):
            end = blocks[i + 1]["off"] if i + 1 < len(blocks) else len(raw)
            blk["data"] = bytes(raw[blk["off"]:end])
        pad = blocks[0]["off"] - (sh_off_old + shader_count * DESC_SZ) if blocks else 0
        if not (0 <= pad <= 64):
            raise ValueError("着色器表与参数块的填充异常 (%d), 拒绝修改" % pad)

        converted = _MF.convert_level(raw, index, level, verbose=False)
        csum = _MF.parse_summary(converted)
        cm = csum["materials"][index]
        old_len = len(blocks[index]["data"])
        new_len = cm["size"]
        blocks[index]["data"] = bytes(
            converted[cm["paramOff"]:cm["paramOff"] + new_len])

        out = bytearray(raw[:hdr_end])
        struct.pack_into("<I", out, 0x0C, new_tex_count)
        struct.pack_into("<I", out, 0x14, hdr_end)
        struct.pack_into("<I", out, 0x18, sh_off_new)
        for t in new_texs:
            out += t
        run = 0
        for i, blk in enumerate(blocks):
            d = bytearray(blk["desc"])
            struct.pack_into("<I", d, 0x34, (blk["off"] + desc_delta + run) & 0xFFFFFFFF)
            if i == index:
                struct.pack_into("<I", d, 0x00, cm["nameHash"] & 0xFFFFFFFF)
                struct.pack_into("<I", d, 0x08, cm["flag"] & 0xFFFFFFFF)
                for k in range(5):
                    struct.pack_into("<I", d, 0x0C + 4 * k, cm["extra"][k] & 0xFFFFFFFF)

            out += d
            if i == index:
                run += new_len - old_len
        out += b"\x00" * pad
        for blk in blocks:
            out += blk["data"]
        return bytes(out)

    def name_hash_of(self, index):
        return self.materials[index].param_hash

    def set_material_name(self, index, name):
        h = name_hash(name)
        try:
            register_name(name)
        except Exception:
            pass
        struct.pack_into("<I", self.raw, self.materials[index].desc_off + 0x04, h)
        self.materials[index].param_hash = h
        return h

    def set_family_hash(self, index, family_hash):
        m = self.materials[index]
        struct.pack_into("<I", self.raw, m.desc_off + 0x00, family_hash & 0xFFFFFFFF)
        m.name_hash = family_hash & 0xFFFFFFFF
        return m.name_hash

    def convert_family_full(self, index, target_hash, keep_values=True):
        import MrlFamily as _MF
        new_bytes = _MF.convert_family(bytes(self.raw), index, target_hash,
                                       full=True, keep_values=keep_values,
                                       verbose=False)
        self.raw = bytearray(new_bytes)
        self._parse()
        return len(new_bytes)

    def family_info(self):
        import MrlFamily as _MF
        out = []
        for m in self.materials:
            flag_actual = struct.unpack_from("<I", self.raw, m.desc_off + 8)[0]
            p = _MF.layout_of(m.name_hash, m.size)
            exact = bool(p and p["blockSize"] == m.size)
            out.append({
                "index": m.index, "name_hash": m.name_hash, "size": m.size,
                "known": p is not None,
                "exact_layout": exact,
                "count": p["count"] if p else 0,
                "layout_variants": len(_MF.profiles_of(m.name_hash)),
                "flag_expected": p["flag"] if p else None,
                "flag_actual": flag_actual,
                "block_expected": p["blockSize"] if p else None,
                "nfloat": max(0, (m.size - BIN_SZ) // 4),
            })
        return out

    def list_params(self, index, only_variable=True):
        m = self.materials[index]
        flag = struct.unpack_from("<I", self.raw, m.desc_off + 8)[0]
        reliable = slot_names_reliable(flag)
        major, level = (flag & 0xF00), ((flag & 0x0F0) >> 4)
        out = []
        for (start, n, name, kind, rng, distinct, evidence) in PARAM_SLOTS:
            if start + n > len(m.floats):
                continue
            vals = [m.get(start + k) for k in range(n)]
            if only_variable and all(v == 0.0 for v in vals):
                continue
            out.append({
                "slot": name if reliable else ("%s (位置未验证, 本材质是 %s L%d)"
                                               % (name, {0x300: "标准", 0x200: "卡通",
                                                         0x000: "不可见"}.get(major, "?"), level)),
                "slot_raw": name, "reliable": reliable,
                "kind": kind, "start": start, "count": n,
                "values": vals, "min": rng[0], "max": rng[1],
                "game_distinct": distinct, "evidence": evidence,
            })
        return out

    def set_param(self, index, slot, values):
        m = self.materials[index]
        raw_slot = str(slot)
        base_slot = raw_slot.split(" (位置未验证")[0]
        found = None
        for (start, n, name, kind, rng, distinct, evidence) in PARAM_SLOTS:
            if name == base_slot or name == raw_slot or str(start) == raw_slot:
                found = (start, n, name, kind, rng)
                break
        if found is None:
            raise ValueError("没有这个参数槽位: %r" % (slot,))
        start, n, name, kind, rng = found
        if not isinstance(values, (list, tuple)):
            values = [values] * n
        values = list(values)[:n]
        if len(values) < n:
            values += [values[-1]] * (n - len(values))
        clamped = []
        for v in values:
            v = float(v)
            v = max(rng[0], min(rng[1], v))
            clamped.append(v)
        for k, v in enumerate(clamped):
            if start + k < len(m.floats):
                m.set(start + k, v)
        return clamped

FAMILY_PRESETS = [
    ("卡通·无阴影无高光", 0x3C8994E1),
    ("卡通·同1", 0x23823D1B),
    ("卡通·同1", 0x11B2E584),
    ("标准光照(默认)", 0x5FB0EBE4),
    ("标准·同默认", 0x29149B32),
    ("不可见", 0x0854D484),
]

ANIM_KIND_FLOATS = {0: 1, 1: 4, 3: 1, 6: 5}

ANIM_NAMES = ['Solid', 'Liquid', 'Gas', 'Sol_to_Liq', 'Liq_to_Sol', 'Liq_to_Gas',
              'Gas_to_Liq', 'Sol_to_Gas', 'Gas_to_Sol', 'Small', 'SmalltoLarge',
              'LargetoSmall', 'Large',
              'Light_On', 'Light_Off', 'Light_OnToOff', 'Light_OffToOn',
              'Light_Loop', 'Light_Start', 'Light_End']
ANIM_NAME_HASH = {}

def _fmt_float(v, nd=4):
    try:
        v = float(v)
    except Exception:
        return str(v)
    if abs(v) < 1e-6:
        return "0"
    s = ("%." + str(nd) + "f") % v
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"

NAME_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "name_cache.json")

def _load_cache():
    try:
        with open(NAME_CACHE, encoding="utf-8") as fh:
            return {int(k, 16): v for k, v in (json.load(fh) or {}).items()}
    except Exception:
        return {}

def _save_cache(d):
    try:
        with open(NAME_CACHE, "w", encoding="utf-8") as fh:
            json.dump({("%08X" % k): v for k, v in list(d.items())[-4000:]},
                      fh, ensure_ascii=False, indent=0)
    except Exception:
        pass

def register_names_from_mod_bytes(mod_bytes):
    try:
        names = mod_material_names(mod_bytes)
    except Exception:
        return []
    for n in names:
        try:
            register_name(n)
        except Exception:
            pass
    return names

def register_names_from_mod(mod_path):
    try:
        data = open(mod_path, "rb").read()
        names = mod_material_names(data)
    except Exception:
        return []
    for n in names:
        try:
            register_name(n)
        except Exception:
            pass
    return names

def name_of_hash(h):
    return _load_cache().get(int(h) & 0xFFFFFFFF, "")

def register_name(name):
    h = name_hash(name)
    d = _load_cache()
    if d.get(h) != name:
        d[h] = name
        _save_cache(d)
    return h

def name_hash(name):
    return (zlib.crc32(name.encode('ascii', 'replace')) ^ 0xFFFFFFFF) & 0xFFFFFFFF

for _n in ANIM_NAMES:
    ANIM_NAME_HASH[name_hash(_n)] = _n

def anim_name_of(h):
    return ANIM_NAME_HASH.get(h, '0x%08X' % h)

def parse_anim_block(blk):
    if len(blk) < 4:
        return []
    n = struct.unpack_from('<I', blk, 0)[0]
    if n <= 0 or n > 64 or 4 + 4 * n > len(blk):
        return []
    offs = struct.unpack_from('<%dI' % n, blk, 4)
    out = []
    for o in offs:
        if o + 16 > len(blk):
            continue
        frames, flags, cbl, nh = struct.unpack_from('<4I', blk, o)
        nt = (cbl - o - 16) // 4
        if nt < 0 or nt > 64 or o + 16 + 4 * nt > len(blk):
            continue
        toffs = struct.unpack_from('<%dI' % nt, blk, o + 16)
        ncb = (flags >> 16) // 4
        cbs = list(struct.unpack_from('<%dI' % ncb, blk, cbl)) if ncb else []
        tracks = []
        for t in toffs:
            if t + 12 > len(blk):
                continue
            cbw, kind, nk, pad, var = struct.unpack_from('<IBBHI', blk, t)
            nf = ANIM_KIND_FLOATS.get(kind & 0xF)
            if nf is None:
                continue
            fmt = '<II' if (kind & 0xF) == 3 else '<I%df' % nf
            step = 4 * (1 + nf)
            keys = []
            for k in range(nk):
                if t + 12 + k * step + step > len(blk):
                    break
                keys.append(list(struct.unpack_from(fmt, blk, t + 12 + k * step)))
            tracks.append(dict(cb=cbw, kind=kind, var=var, keys=keys, off=t))
        out.append(dict(off=o, frames=frames, flags=flags, name=nh,
                        cbs=cbs, tracks=tracks))
    return out

_MFX_CACHE = {}

def _mfx_read(path):
    if path in _MFX_CACHE:
        return _MFX_CACHE[path]
    d = open(path, 'rb').read()
    magic = d[:4]
    if magic == b'MFX\x00':
        stroff_at, offs_at = 0x10, 0x18
    elif magic == b'LFX\x00':
        stroff_at, offs_at = 0x20, 0x2C
    else:
        raise ValueError('不是 shader 包: %r' % magic)
    n = struct.unpack_from('<I', d, 0xC)[0]
    stroff = struct.unpack_from('<I', d, stroff_at)[0]
    _MFX_CACHE[path] = (d, stroff, offs_at, n)
    return _MFX_CACHE[path]

def _mfx_cstr(d, o):
    e = d.find(b'\0', o)
    return d[o:e if e >= 0 else len(d)].decode('latin1')

def mfx_rec_name(path, word):
    try:
        d, stroff, offs_at, n = _mfx_read(path)
        key = ('rec', word & 0xFFF)
        cache = _mfx_read.__dict__.setdefault('rec', {})
        if key in cache:
            return cache[key]
        out = None
        for i in range(n - 1):
            o = struct.unpack_from('<I', d, offs_at + 4 * i)[0]
            w = struct.unpack_from('<6I', d, o)
            if (w[3] >> 16) == (word & 0xFFF):
                out = _mfx_cstr(d, stroff + w[0])
                break
        cache[key] = out
        return out
    except Exception:
        return None

def mfx_cb_layout(path, cbname):
    try:
        d, stroff, offs_at, n = _mfx_read(path)
        cache = _mfx_read.__dict__.setdefault('cb', {})
        if cbname in cache:
            return cache[cbname]
        out = {}
        for i in range(n - 1):
            o = struct.unpack_from('<I', d, offs_at + 4 * i)[0]
            if _mfx_cstr(d, stroff + struct.unpack_from('<I', d, o)[0]) != cbname:
                continue
            for k in range(struct.unpack_from('<H', d, o + 24)[0]):
                v = struct.unpack_from('<7I', d, o + 40 + 28 * k)
                out[_mfx_cstr(d, stroff + v[0])] = ((v[4] >> 8) & 0xFFFF,
                                                   (v[2] >> 8) & 0xF,
                                                   (v[2] >> 4) & 0xF)
            break
        cache[cbname] = out
        return out
    except Exception:
        return {}

def anim_track_label(mfx, cbword, varword):
    fo = (varword >> 12) & 0xFF
    if not mfx or not os.path.exists(mfx):
        return ('cb:%08X' % cbword, 'f%d' % fo)
    cb = mfx_rec_name(mfx, cbword) or ('cb:%08X' % cbword)
    lay = mfx_cb_layout(mfx, cb) if not cb.startswith('cb:') else {}
    for k, (o, r, c) in lay.items():
        if o == fo and k[:1] in 'fbi':
            return (cb, k)
    return (cb, 'f%d' % fo)

def find_mfx(mrl_path):
    here = os.path.dirname(os.path.abspath(mrl_path))
    cands = [os.path.join(here, 'AppShaderPackage.mfx'),
             os.path.join(here, '..', 'dump', 'gu', 'AppShaderPackage.mfx'),
             os.path.join(here, '..', '..', 'system', 'app_shader',
                          'AppShaderPackage.mfx'),
             os.path.join(here, '..', '..', '..', 'system', 'app_shader',
                          'AppShaderPackage.mfx')]
    env = os.environ.get('MHGU_MFX')
    if env:
        cands.insert(0, env)
    for c in cands:
        if c and os.path.isfile(c):
            return os.path.abspath(c)
    return None

def read_mod_materials(mod_bytes):
    if len(mod_bytes) < 0x40 or mod_bytes[:4] != b'MOD\0':
        return None
    ver = struct.unpack_from('<h', mod_bytes, 4)[0] & 0xFFFF
    if ver != 0xD4:
        return None
    nb, nm, nmat = struct.unpack_from('<HHH', mod_bytes, 6)
    if nmat <= 0:
        return dict(version=ver, names=[], mesh_mats=[])
    mats_off, mesh_off = struct.unpack_from('<II', mod_bytes, 0x2C)
    names = [mod_bytes[mats_off + 128 * i: mats_off + 128 * (i + 1)]
             .split(b'\0', 1)[0].decode('ascii', 'replace') for i in range(nmat)]
    mesh_mats = []
    meshes = []
    for i in range(nm):
        o = mesh_off + 48 * i
        if o + 12 > len(mod_bytes):
            break
        dm, vc = struct.unpack_from('<HH', mod_bytes, o)
        d0 = struct.unpack_from('<I', mod_bytes, o + 4)[0]
        mi = (d0 >> 12) & 0xFFF
        mesh_mats.append(mi)
        meshes.append(dict(index=i, type=dm, verts=vc, material=mi,
                           group=d0 & 0xFFF, lod=(d0 >> 24) & 0xFF))
    return dict(version=ver, names=names, mesh_mats=mesh_mats, meshes=meshes,
                mesh_off=mesh_off, mat_off=mats_off)

def mod_set_mesh_material(mod_bytes, mesh_index, mat_index):
    info = read_mod_materials(mod_bytes)
    if info is None:
        raise ValueError("不是 MHGU(v0xD4) 的 .mod")
    if not (0 <= mesh_index < len(info["meshes"])):
        raise ValueError("网格下标越界")
    if not (0 <= mat_index < len(info["names"])):
        raise ValueError("材质下标越界（这个 .mod 只有 %d 个材质）" % len(info["names"]))
    d = bytearray(mod_bytes)
    o = info["mesh_off"] + 48 * mesh_index
    d0 = struct.unpack_from("<I", d, o + 4)[0]
    d0 = (d0 & ~(0xFFF << 12)) | ((mat_index & 0xFFF) << 12)
    struct.pack_into("<I", d, o + 4, d0)
    return bytes(d)

def arc_replace_body(arc_bytes, new_body, magic=b"MRL\x00", base=None):
    d = bytes(arc_bytes)
    if d[:4] != b"ARC\x00":
        raise ValueError("不是 .arc 文件")
    ver, cnt = struct.unpack_from("<HH", d, 4)
    entries = []
    for i in range(cnt):
        o = 0x0C + 80 * i
        name = d[o:o + 64].split(b"\x00", 1)[0]
        h, csz, flag, ofs = struct.unpack_from("<4I", d, o + 64)
        body = None
        raw = d[ofs:ofs + csz]
        if flag & 0x40000000:
            try:
                body = zlib.decompress(raw)
            except Exception:
                body = raw
        else:
            body = raw
        entries.append(dict(name=name, hash=h, body=body))
    hit = False
    for e in entries:
        if not hit and e["body"][:4] == magic:
            e["body"] = new_body
            hit = True
    if not hit:
        raise ValueError("arc 里没有找到 %r 条目" % magic)
    if base is None:

        base = 0x8000
        for i in range(cnt):
            o = 0x0C + 80 * i
            ofs = struct.unpack_from("<I", d, o + 76)[0]
            base = min(base, ofs) if ofs else base
    head = b"ARC\x00" + struct.pack("<HH", ver, len(entries)) + b"\0\0\0\0"
    table, body_bytes, pos = bytearray(), bytearray(), base
    for e in entries:
        raw = zlib.compress(e["body"], 9)
        table += e["name"].ljust(64, b"\0")[:64]
        table += struct.pack("<4I", e["hash"], len(raw),
                             0x40000000 | (len(e["body"]) & 0x3FFFFFFF), pos)
        body_bytes += raw
        pos += len(raw)
        pad = (-pos) % 8
        if pad:
            body_bytes += b"\0" * pad
            pos += pad
    gap = base - 0x0C - 80 * len(entries)
    if gap < 0:
        raise ValueError("条目太多，0x%X 之前放不下表（需要 %d 字节）"
                         % (base, 0x0C + 80 * len(entries)))
    return head + bytes(table) + b"\0" * gap + bytes(body_bytes)

def arc_check_flags(arc_bytes):
    d = bytes(arc_bytes)
    ver, cnt = struct.unpack_from("<HH", d, 4)
    bad = []
    for i in range(cnt):
        o = 0x0C + 80 * i
        name = d[o:o + 64].split(b"\x00", 1)[0].decode("utf-8", "replace")
        h, csz, flag, ofs = struct.unpack_from("<4I", d, o + 64)
        raw = d[ofs:ofs + csz]
        try:
            zlib.decompress(raw)
            comp = True
        except Exception:
            comp = False
        if comp != bool(flag & 0x40000000):
            bad.append((name, flag, comp))
    return bad

def mod_material_names(mod_bytes):
    if mod_bytes[:4] != b"MOD\x00":
        raise ValueError("不是 .mod 文件")
    n = struct.unpack_from("<H", mod_bytes, 0x0A)[0]
    off = struct.unpack_from("<I", mod_bytes, 0x2C)[0]
    out = []
    for i in range(n):
        b = off + 128 * i
        raw = mod_bytes[b:b + 128].split(b"\x00")[0]
        nm = raw.decode("ascii", "replace")
        out.append(nm)
        try:
            register_name(nm)
        except Exception:
            pass
    return out

def mod_add_material_name(mod_bytes, name):
    name = (name or "").strip()
    if not name:
        raise ValueError("名字不能为空")
    if len(name) > 127:
        raise ValueError("名字最长 127 字节")
    d = bytearray(mod_bytes)
    if d[:4] != b"MOD\x00":
        raise ValueError("不是 .mod 文件")
    n = struct.unpack_from("<H", d, 0x0A)[0]
    off = struct.unpack_from("<I", d, 0x2C)[0]
    ins = off + 128 * n
    if ins > len(d):
        raise ValueError("材质名数组越界，文件可能不是标准 .mod")
    d[ins:ins] = name.encode("ascii", "replace").ljust(128, b"\x00")[:128]
    for p in (0x24, 0x28, 0x2C, 0x30, 0x34, 0x38, 0x3C):
        v = struct.unpack_from("<I", d, p)[0]
        if 0 < v and v >= ins:
            struct.pack_into("<I", d, p, v + 128)
    struct.pack_into("<H", d, 0x0A, n + 1)
    return bytes(d)

def mod_remove_material_name(mod_bytes, index):
    d = bytearray(mod_bytes)
    n = struct.unpack_from("<H", d, 0x0A)[0]
    off = struct.unpack_from("<I", d, 0x2C)[0]
    if not (0 <= index < n):
        raise ValueError("材质下标越界")
    start = off + 128 * index
    del d[start:start + 128]
    for p in (0x24, 0x28, 0x2C, 0x30, 0x34, 0x38, 0x3C):
        v = struct.unpack_from("<I", d, p)[0]
        if 0 < v and v > start:
            struct.pack_into("<I", d, p, v - 128)
    struct.pack_into("<H", d, 0x0A, n - 1)
    return bytes(d)

def check_link(mrl_bytes, mod_bytes):
    info = read_mod_materials(mod_bytes)
    if info is None:
        return None
    mc = struct.unpack_from('<I', mrl_bytes, 8)[0]
    moff = struct.unpack_from('<I', mrl_bytes, 0x18)[0]
    have = {struct.unpack_from('<I', mrl_bytes, moff + 60 * i + 4)[0]
            for i in range(mc)}
    rows = [dict(index=i, name=n, hash=name_hash(n), ok=name_hash(n) in have)
            for i, n in enumerate(info['names'])]
    dead = sorted({mi for mi in info['mesh_mats']
                   if mi < len(rows) and not rows[mi]['ok']})
    return dict(rows=rows, missing=[r for r in rows if not r['ok']],
                dead_meshes=dead, mesh_mats=info['mesh_mats'])

ANIM_PRESETS = [
    dict(name="呼吸·自发光", desc="自发光+漫反射 白→黑→白，90 帧",
         frames=90, tracks=["$Globals.fEmissionColor", "CBMaterial.fDiffuseColor"],
         blk='AQAAAAgAAABaAAAACwAIACAAAACA+VzwKAAAAIQAAABtISx7FBKAbG0hLHsRBAAAAQhDWwAAAAAAAIA/AACAPwAAgD8AAIA/HgAAAAAAgD8AAIA/AACAPwAAgD9GAAAAAAAAAAAAAAAAAAAAAACAP1oAAAAAAIA/AACAPwAAgD8AAIA/FBKAbBEDAAABCACFAAAAAAAAgD8AAIA/AACAPwAAgD9GAAAAAAAAAAAAAAAAAAAAAACAP1oAAAAAAIA/AACAPwAAgD8AAIA/'),
    dict(name="流水·平滑", desc="舞台水面原装 UV 流动（2 关键帧连续插值，×30 速度）",
         frames=2048, tracks=["CBMaterial.fUVTransform"],
         blk='AQAAAAgAAAAACAAABwAEABwAAACA+VzwIAAAABQSgGwUEoBsFgIAAAGNAIUAAAAAAAAAAAAAAIAAAIA/AACAPwAAAIAACAAAAAAAAAAAgL8AAIA/AACAPwAAAIA='),
    dict(name="呼吸·游戏原装", desc="实测有效：游戏原装自发光呼吸（120 帧 3 键）",
         frames=120, tracks=['$Globals.fEmissionColor'], blk='AQAAAAgAAAB4AAAABwAEABwAAAAbIiLsIAAAAG0hLHttISx7EQMAAAEIQ1sAAAAAAACAP0uxEz8AAAAAAACAPzwAAADNzMw9zczMPc3MzD0AAIA/eAAAAAAAgD9LsRM/AAAAAAAAgD8='),
    dict(name="流水·游戏原装", desc="实测有效：游戏原装 UV 流动（200 帧 2 键）",
         frames=200, tracks=['CBMaterial.fUVTransform'], blk='AQAAAAgAAADIAAAABwAEABwAAACFVc/nIAAAABQSgGwUEoBsFgIAAAGNAIUAAAAAAAAAAAAAAIAAAIA/AACAPwAAAADIAAAAAAAAAAAAgL8AAIA/AACAPwAAAAA='),
    dict(name="反光·染色", desc="实测有反应（偏色）：游戏原装反光颜色动画（30 帧 4 键）",
         frames=30, tracks=['CBMaterial.fReflectiveColor'], blk='AQAAAAgAAAAeAAAABwAEABwAAACA+VzwIAAAABQSgGwUEoBsEQQAAAFIAIUAAAAAzczMPWZmZj+L4Ac/zcxMPwoAAADNzMw9ZmZmP4vgBz+amZk+FAAAAM3MzD1mZmY/i+AHP83MTD8eAAAAzczMPWZmZj+L4Ac/zcxMPw=='),
]

TEX_PROVIDER = None

def set_tex_provider(fn):
    global TEX_PROVIDER
    TEX_PROVIDER = fn

USER_PRESET_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "anim_presets_user.json")

def load_user_presets():
    try:
        with open(USER_PRESET_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        return [p for p in data if isinstance(p, dict) and p.get("blk")]
    except Exception:
        return []

def save_user_presets(items):
    try:
        with open(USER_PRESET_PATH, "w", encoding="utf-8") as fh:
            json.dump(items, fh, ensure_ascii=False, indent=1)
        return True
    except Exception as exc:
        print("保存用户预设失败: %s" % exc)
        return False

def add_user_preset(name, desc, blk_bytes):
    items = load_user_presets()
    try:
        ents = parse_anim_block(blk_bytes)
    except Exception:
        ents = []
    frames = max([e["frames"] for e in ents], default=0)
    tracks = []
    for en in ents:
        for tr in en["tracks"]:
            tracks.append(tr.get("var"))
    rec = dict(name=name, desc=desc, frames=frames,
               tracks=[t for t in tracks if t is not None],
               blk=base64.b64encode(blk_bytes).decode("ascii"),
               user=True)
    replaced = False
    for i, old in enumerate(items):
        if old.get("name") == name:
            items[i] = rec
            replaced = True
            break
    if not replaced:
        items.append(rec)
    save_user_presets(items)
    return len(items), replaced

def del_user_preset(name):
    items = [p for p in load_user_presets() if p.get("name") != name]
    save_user_presets(items)

EFFECT_PRESET_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "mat_effect_presets.json")

def load_effect_presets():
    try:
        with open(EFFECT_PRESET_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        return [p for p in data
                if isinstance(p, dict) and p.get("name")
                and (p.get("floats") or p.get("binary"))]
    except Exception:
        return []

def save_effect_presets(items):
    try:
        with open(EFFECT_PRESET_PATH, "w", encoding="utf-8") as fh:
            json.dump(items, fh, ensure_ascii=False, indent=1)
        return True
    except Exception as exc:
        print("保存材质效果预设失败: %s" % exc)
        return False

def add_effect_preset(name, effect, desc=""):
    items = load_effect_presets()
    rec = dict(effect)
    rec["name"] = str(name)
    rec["desc"] = str(desc or "")
    rec["user"] = True
    for i, old in enumerate(items):
        if old.get("name") == name:
            items[i] = rec
            if not save_effect_presets(items):
                raise IOError("无法写入 %s" % EFFECT_PRESET_PATH)
            return len(items), True
    items.append(rec)
    if not save_effect_presets(items):
        raise IOError("无法写入 %s" % EFFECT_PRESET_PATH)
    return len(items), False

def del_effect_preset(name):
    items = [p for p in load_effect_presets() if p.get("name") != name]
    if not save_effect_presets(items):
        raise IOError("无法写入 %s" % EFFECT_PRESET_PATH)
    return len(items)
    return len(items)

def serialize_anim_block(entries):
    n = len(entries)
    offs, chunks = [], []
    pos = 4 + 4 * n
    for e in entries:
        nt = len(e["tracks"])
        cb_off = pos + 16 + 4 * nt
        cbs = list(e.get("cbs") or [])
        tpos = cb_off + 4 * len(cbs)
        toffs, tchunks = [], []
        for tr in e["tracks"]:
            toffs.append(tpos)
            tb = serialize_anim_track(tr)
            tchunks.append(tb)
            tpos += len(tb)
        hdr = struct.pack("<4I", e["frames"] & 0xFFFFFFFF, e["flags"] & 0xFFFFFFFF,
                          cb_off, e["name"] & 0xFFFFFFFF)
        if nt:
            hdr += struct.pack("<%dI" % nt, *toffs)
        cbl = struct.pack("<%dI" % len(cbs), *cbs) if cbs else b""
        body = hdr + cbl + b"".join(tchunks)
        offs.append(pos)
        chunks.append(body)
        pos += len(body)
    head = struct.pack("<I%dI" % n, n, *offs) if n else struct.pack("<I", 0)
    return head + b"".join(chunks)

def serialize_anim_track(tr):
    kind = tr["kind"]
    nf = ANIM_KIND_FLOATS.get(kind & 0xF, 1)
    out = bytearray(struct.pack("<IBBHI", tr["cb"], kind, len(tr["keys"]), 0, tr["var"]))
    for k in tr["keys"]:
        out += struct.pack("<I", int(k[0]))
        if (kind & 0xF) == 3:
            out += struct.pack("<I", int(k[1]))
        else:
            for v in k[1:]:
                out += struct.pack("<f", float(v))
    return bytes(out)

def anim_get_loop(entry):
    return bool(entry["flags"] & 1)

def anim_set_loop(entry, loop):
    if loop:
        entry["flags"] |= 1
    else:
        entry["flags"] &= ~1
    return entry

def anim_scale_keys(entry, new_frames):
    old = entry["frames"] or 1
    new = max(1, int(new_frames))
    for tr in entry["tracks"]:
        keys = []
        for k in tr["keys"]:
            f = int(round(k[0] * new / float(old)))
            keys.append([f] + list(k[1:]))

        keys.sort(key=lambda x: x[0])
        dedup = []
        for k in keys:
            if dedup and k[0] == dedup[-1][0]:
                dedup[-1] = k
            else:
                dedup.append(k)
        dedup[0][0] = 0
        dedup[-1][0] = new
        tr["keys"] = dedup
    entry["frames"] = new
    return entry

def anim_set_speed(entry, speed):
    speed = float(speed)
    if speed <= 0:
        raise ValueError("倍速要大于 0")
    new_frames = max(1, min(65535, int(round(entry["frames"] / speed))))
    return anim_scale_keys(entry, new_frames)

def anim_entry_from_mrl(mrl, mat):
    blk = animation_block(mrl, mat)
    if not blk:
        return None, None
    ents = parse_anim_block(blk)
    return (ents[0] if ents else None), ents

ANIM_PROPS = [
    dict(name='fAlbedoBlendColor', cb='$Globals', cbword=0x7B2C216D, var=0x5B404C01, kind=0x11, n=4, desc='底色混合'),
    dict(name='fAlbedoColor', cb='$Globals', cbword=0x7B2C216D, var=0x5B401801, kind=0x11, n=4, desc='底色'),
    dict(name='fConstantColor', cb='$Globals', cbword=0x7B2C216D, var=0x5B434C01, kind=0x11, n=4, desc='常色（卡通吃这个）'),
    dict(name='fEmissionColor', cb='$Globals', cbword=0x7B2C216D, var=0x5B430801, kind=0x21, n=4, desc='自发光'),
    dict(name='fSpecularColor', cb='$Globals', cbword=0x7B2C216D, var=0x5B42C801, kind=0x11, n=4, desc='高光色'),
    dict(name='fDiffuseColor', cb='CBMaterial', cbword=0x6C801214, var=0x85000801, kind=0x21, n=4, desc='漫反射色'),
    dict(name='fReflectiveColor', cb='CBMaterial', cbword=0x6C801214, var=0x85004801, kind=0x11, n=4, desc='反射色'),
    dict(name='fTransparency', cb='CBMaterial', cbword=0x6C801214, var=0x85003001, kind=0x20, n=1, desc='透明度'),
    dict(name='fUVTransform', cb='CBMaterial', cbword=0x6C801214, var=0x85008D01, kind=0x06, n=5, desc='UV 变换 1'),
    dict(name='fUVTransform2', cb='CBMaterial', cbword=0x6C801214, var=0x85010D01, kind=0x16, n=5, desc='UV 变换 2'),
    dict(name='fUVTransform3', cb='CBMaterial', cbword=0x6C801214, var=0x85018D01, kind=0x16, n=5, desc='UV 变换 3'),
]

_PRIORITY = ["fConstantColor", "fTransparency", "fUVTransform", "fEmissionColor",
             "fDiffuseColor", "fReflectiveColor", "fSpecularColor", "fUVTransform2",
             "fUVTransform3", "fAlbedoColor", "fAlbedoBlendColor"]
ANIM_PROPS.sort(key=lambda p: _PRIORITY.index(p["name"])
                if p["name"] in _PRIORITY else 99)

def prop_by_name(name):
    for p in ANIM_PROPS:
        if p["name"] == name:
            return p
    return None

def anim_structure_hint(var):
    import base64 as _b64
    for p in ANIM_PRESETS:
        try:
            blk = _b64.b64decode(p["blk"])
            ents = parse_anim_block(blk)
        except Exception:
            continue
        for e in ents:
            for tr in e["tracks"]:
                if tr["var"] == var:
                    return dict(flags=e["flags"], name=e["name"], frames=e["frames"])
    return None

def make_anim_track(prop, keys):
    return dict(cb=prop["cbword"], kind=prop["kind"], var=prop["var"],
                keys=[[int(k[0])] + [float(x) for x in k[1:]] for k in keys])

def new_anim_block(frames=90, loop=True, tracks=None, hint=None):
    tracks = list(tracks or [])
    cbs = []
    for tr in tracks:
        if tr["cb"] not in cbs:
            cbs.append(tr["cb"])
    flags = (((len(tracks) << 2) & 0xFFFC)
             | (3 if loop else 2)
             | ((len(cbs) * 4) << 16))
    name = (zlib.crc32(b"Solid") ^ 0xFFFFFFFF) & 0xFFFFFFFF
    if hint:
        flags = (flags & 0xFFFF0000) | (hint["flags"] & 0xFFFC) | (flags & 0x3)
        name = hint.get("name", name)
    entry = dict(frames=int(frames), flags=flags, name=name, cbs=cbs, tracks=tracks)
    return serialize_anim_block([entry])

TRANS_EXTRAS = {0: 0x23BAF188, 2: 0x5342A1CE, 4: 0x918C0000}
TRANS_WORDS = {0x64: 0xA826A57E, 0xA0: 0x8E54A573}
TRANS_ANIM_NAME = 0xF05CF980

def make_transparency_anim(frames=120, low=0.35):
    prop = prop_by_name("fTransparency")
    if prop is None:
        return b""
    frames = max(4, int(frames))
    keys = [(0, low), (frames // 2, 1.0), (frames, low)]
    tr = make_anim_track(prop, keys)
    return new_anim_block(frames=frames, loop=True, tracks=[tr],
                          hint=dict(flags=0x00040007, name=TRANS_ANIM_NAME,
                                    frames=frames))

def apply_static_alpha(f, index):
    m = f.materials[index]
    if m.size != 800:
        raise ValueError("贴图 Alpha 支持 800B 标准材质（当前 %d B）" % m.size)
    f.apply_material_states(index, TRANS_EXTRAS, TRANS_WORDS)

def apply_transparency(f, index, frames=120, low=0.35):
    apply_static_alpha(f, index)
    blk = make_transparency_anim(frames, low)
    f.set_animation(index, blk)
    return len(blk)

try:
    _tb = make_transparency_anim(120)
    if _tb:
        ANIM_PRESETS.append(dict(
            name="透明呼吸", frames=120,
            desc="透明度 0.35↔1.0 呼吸（材质需为混合状态；用「透明呼吸」按钮会自动设好）",
            tracks=["CBMaterial.fTransparency"],
            blk=base64.b64encode(_tb).decode("ascii")))
except Exception:
    pass

def anim_add_key(entry, prop, frame, values):
    var = prop["var"]

    if entry.get("name") == (zlib.crc32(b"Solid") ^ 0xFFFFFFFF) & 0xFFFFFFFF:
        h = anim_structure_hint(var)
        if h:
            entry["name"] = h["name"]
            entry["flags"] = ((entry["flags"] & ~0xFFFC)
                              | (h["flags"] & 0xFFFC) | (entry["flags"] & 0x3))
    tr = next((x for x in entry["tracks"] if x["var"] == var), None)
    if tr is None:
        tr = make_anim_track(prop, [])
        entry["tracks"].append(tr)
        cbs = entry.setdefault("cbs", [])
        if prop["cbword"] not in cbs:
            cbs.append(prop["cbword"])
        entry["flags"] = (((len(entry["tracks"]) << 2) & 0xFFFC)
                          | (entry["flags"] & 0x3)
                          | ((len(cbs) * 4) << 16))
    vals = [float(x) for x in values][:prop["n"]]
    while len(vals) < prop["n"]:
        vals.append(1.0 if prop["n"] == 4 else 0.0)
    key = [int(frame)] + vals
    tr["keys"] = [k for k in tr["keys"] if int(k[0]) != int(frame)]
    tr["keys"].append(key)
    tr["keys"].sort(key=lambda x: x[0])
    return tr

def anim_drop_track(entry, var):
    entry["tracks"] = [x for x in entry["tracks"] if x["var"] != var]
    cbs = []
    for tr in entry["tracks"]:
        if tr["cb"] not in cbs:
            cbs.append(tr["cb"])
    entry["cbs"] = cbs
    entry["flags"] = (((len(entry["tracks"]) << 2) & 0xFFFC)
                      | (entry["flags"] & 0x3) | ((len(cbs) * 4) << 16))

FAMILY_SWAPS = [
    ("卡通", 0x3C8994E1),
    ("平光(不受光)", 0x23823D1B),
    ("标准", 0x5FB0EBE4),
]

MAT_TEMPLATES = [
    dict(name="半透明·卡通",
         desc="游戏原装半透明卡通材质（3C8994E1 / 608 字节）",
         blob='4ZSJPPhbQylgAgAAjtGx07mRE7jOoUJTDcANAAAAjJEAAAAAAAAAAAAAAAAAAAAAVAAAALABAABwDQAAwM39Xuy1yV3vVSB4wc1NIaAAAAAUEoBswM0NX+0F6dDwpXnXwM0dX/HFA9TxxQPUwM0tX+5l4KPydfZlwc3dFiABAABtISx7wM3dV3XHq4x95XYcw80dNwEAAABx8wbNws0tIiKSp8oikqfKwM0Nd3HXfD5wV9o2wM0td3PXPmBy1ziUwM0tV3Zn9j5y1R0XwM0tWqOl6mOiZf3+AAAAAAAAgD8AAIA/AACAPwAAgD8AAIA/AACAPwAAgD8AACBBAACAPwAAAIAAAAAAAAAAAAAAAAAAAIA/AAAAAAAAAAAAAIA/AAAAgAAAAAAAAAAAAAAAAAAAgD8AAAAAAAAAAAAAgD8AAACAAAAAAAAAAAAAAAAAAACAPwAAAAAAAAAAAAAAAAAAgD8AAIA/AACAPwAAgD8AAIA/AACAPwAAgD8AAIA/AACAPwAAgD8AAIA/AAAAAJqZGT8K1yM8AACAPwAAgEAAAIBCAAAAAAAAAAAAAIA/AACAPwAAgD8AAAAAAACAPwAAgD8AAIA/zczMPQAAAD8AAAA/AAAAPwAAAAAAAIA/AACAPwAAAAAAAAAAAAAAAAAAAADNzEw9zcxMPQAAgD8AAIA/AACAPwAAgD8AAIA/AACAPwAAgD8AAIBBAAAAPwAAAD8AAAA/AAAAAAAAAEAAAABAAAAAQAAAgD+amZk+AACAPwAAAAAAAAAAsHKoPqMG8z6TGMQ+AAAAAAAAAAAAAIA/AAAAAAAAgD9Mpqo+AACAPwAAgD/NzEw+AACAPwAAgD8AAIA/AAAAAAAAgD8AAIA/AACAPwAAAAA='),
    dict(name="半透明·平光",
         desc="游戏原装平光半透明（23823D1B / 608 字节）：无光照平涂 + 透明混合，武器上能显示、不播材质动画",
         blob='Gz2CI4WGDvVgAgAAjtGx07mRE7jOoUJTDcANIQAAnJEAAAAAAAAAAAAAAAAAAAAARAIAAAACAACgCgAAwM39Xuy1yV3vVSB4wc1NIaAAAAAUEoBswM0NX+0F6dDwpXnXwM0dX/HFA9TxxQPUwM0tX+5l4KPydfZlwc3dFiABAABtISx7wM3dV3XHq4x95XYcw80dNwEAAABx8wbNws0tIiKSp8oikqfKwM0Nd3HXfD5wV9o2wM0td3PXPmBy1ziUwM0tV3Zn9j5y1R0XwM0tWqOl6mOiZf3+AAAAAAAAgD8AAIA/AACAPwAAgD8AAIA/AACAPwAAgD8AACBBAACAPwAAAIAAAAAAAAAAAAAAAAAAAIA/AAAAAAAAAAAAAIA/AAAAgAAAAAAAAAAAAAAAAAAAgD8AAAAAAAAAAAAAgD8AAACAAAAAAAAAAAAAAAAAAACAPwAAAAAAAAAAAAAAAAAAgD8AAIA/AACAPwAAgD8AAIA/AACAPwAAgD8AAIA/AACAPwAAgD8AAIA/AAAAAJqZGT8K1yM8AACAPwAAgEAAAIBCAAAAAAAAAAAAAIA/AACAPwAAgD8AAAAAAACAPwAAgD8AAIA/zczMPQAAAD8AAAA/AAAAPwAAAAAAAIA/AACAPwAAAAAAAAAAAAAAAAAAAADNzEw9zcxMPQAAgD8AAIA/AACAPwAAgD8AAIA/AACAPwAAgD8AAIBBAAAAPwAAAD8AAAA/AAAAAAAAgD8AAIA/AACAPwAAgD+amZk+AACAPwAAAAAAAAAAsHKoPqMG8z6TGMQ+AAAAAAAAAAAAAIA/AAAAAAAAgD9Mpqo+AACAPwAAgD/NzEw+AACAPwAAgD8AAIA/AAAAAAAAgD8AAIA/AACAPwAAAAA='),
    dict(name="卡通带阴影",
         desc="库拉蒂 V2 的 608B 不透明卡通材质，保留当前基础贴图槽。阴影随场景变化。",
         blob=(
             'Gz2CI9UADl1gAgAAhtGyYrmRE7jC8YwQDcANIAAAgIwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAwM39Xuy1yV3v'
             'VSB4wc1NIaAAAAAUEoBswM0NX+0F6dDwpXnXwM0dX/HFA9TxxQPUwM0tX+5l4KPydfZlwc3dFiABAABtISx7wM3dV3XH'
             'q4x95XYcw80dNwEAAABx8wbNws0tIiKSp8oikqfKwM0Nd3HXfD5wV9o2wM0td3PXPmBy1ziUwM0tV3Zn9j5y1R0XwM0t'
             'WqOl6mOiZf3+AAAAAAAAgD8AAIA/AACAPwAAgD8AAIA/AACAPwAAgD8AACBBAACAPwAAAIAAAAAAAAAAAAAAAAAAAIA/'
             'AAAAAAAAAAAAAIA/AAAAgAAAAAAAAAAAAAAAAAAAgD8AAAAAAAAAAAAAgD8AAACAAAAAAAAAAAAAAAAAAACAPwAAAAAA'
             'AAAAAAAAAAAAgD8AAIA/AACAPwAAgD8AAIA/AACAPwAAgD8AAIA/AACAPwAAgD8AAIA/AAAAAJqZGT8K1yM8AACAPwAA'
             'gEAAAIBCAAAAAAAAAAAAAIA/AACAPwAAgD8AAAAAAACAPwAAgD8AAIA/zczMPQAAAD8AAAA/AAAAPwAAAAAAAIA/AACA'
             'PwAAAAAAAAAAAAAAAAAAAADNzEw9zcxMPQAAgD8AAIA/AACAPwAAgD8AAIA/AACAPwAAgD8AAIBBAAAAPwAAAD8AAAA/'
             'AAAAAAAAgD8AAIA/AACAPwAAgD+amZk+AACAPwAAAAAAAAAAsHKoPqMG8z6TGMQ+AAAAAAAAAAAAAIA/AAAAAAAAgD9M'
             'pqo+AACAPwAAgD/NzEw+AACAPwAAgD8AAIA/AAAAAAAAgD8AAIA/AACAPwAAAAA=')),
]

_flat_alpha_source = next(t for t in MAT_TEMPLATES if t["name"] == "半透明·平光")
_flat_alpha_blob = bytearray(base64.b64decode(_flat_alpha_source["blob"]))
struct.pack_into("<I", _flat_alpha_blob, 12, TRANS_EXTRAS[0])
MAT_TEMPLATES.append(dict(
    name="半透明·常规",
    desc="平光材质，使用常规 Alpha 混合。可用贴图查看器的「缩放 Alpha…」调低整体不透明度。",
    blob=base64.b64encode(_flat_alpha_blob).decode("ascii"),
))

def _arc_table(data):
    if data[:4] != b'ARC\x00':
        return []
    _v, count = struct.unpack_from('<HH', data, 4)
    out = []
    for i in range(count):
        o = 0x0C + 80 * i
        name = data[o:o + 64].split(b'\0', 1)[0].decode('utf-8', 'replace')
        h, csz, flag, ofs = struct.unpack_from('<4I', data, o + 64)
        out.append((name, h, csz, flag, ofs))
    return out

def mrl_from_arc(path):
    data = open(path, 'rb').read()
    for name, _h, csz, _flag, ofs in _arc_table(data):
        if '.' in os.path.basename(name) or not csz or csz > 262144:
            continue
        try:
            body = zlib.decompress(data[ofs:ofs + csz])
        except Exception:
            continue
        if body[:4] == b'MRL\x00':
            return body
    return None

def animation_block(mrl, index):
    if mrl[:4] != b'MRL\x00':
        return None
    n = struct.unpack_from('<I', mrl, 8)[0]
    off = struct.unpack_from('<I', mrl, 0x18)[0]
    if not (0 <= index < n):
        return None
    sz = struct.unpack_from('<I', mrl, off + 60 * index + 0x30)[0]
    ao = struct.unpack_from('<I', mrl, off + 60 * index + 0x38)[0]
    if not sz or ao + sz > len(mrl):
        return None
    return mrl[ao:ao + sz]

def anim_label(rec):
    bits = []
    for tr in rec['tracks'][:3]:
        k = tr['keys']
        if not k:
            continue
        first, last = k[0][1:], k[-1][1:]
        bits.append('%s %s→%s' % (tr['var'], first, last))
    return '; '.join(bits)[:120]

def scan_animation_library(arc_root, progress=None):
    out = []
    n_arc = 0
    for dirpath, _dirs, files in os.walk(arc_root):
        for fn in files:
            if not fn.lower().endswith('.arc'):
                continue
            p = os.path.join(dirpath, fn)
            try:
                data = open(p, 'rb').read()
            except Exception:
                continue
            n_arc += 1
            rel = os.path.relpath(p, arc_root).replace('\\', '/')
            for name, _h, csz, _flag, ofs in _arc_table(data):
                if '.' in os.path.basename(name) or not csz or csz > 262144:
                    continue
                try:
                    body = zlib.decompress(data[ofs:ofs + csz])
                except Exception:
                    continue
                if body[:4] != b'MRL\x00':
                    continue
                try:
                    nm = struct.unpack_from('<I', body, 8)[0]
                    moff = struct.unpack_from('<I', body, 0x18)[0]
                except Exception:
                    continue
                for i in range(nm):
                    b = moff + 60 * i
                    sz = struct.unpack_from('<I', body, b + 0x30)[0]
                    ao = struct.unpack_from('<I', body, b + 0x38)[0]
                    if not sz or ao + sz > len(body):
                        continue
                    ents = parse_anim_block(body[ao:ao + sz])
                    tracks = []
                    for e in ents:
                        for tr in e['tracks']:
                            cb, var = anim_track_label(find_mfx(p), tr['cb'], tr['var'])
                            tracks.append(dict(cb=cb, var=var, kind=tr['kind'],
                                               keys=[[k[0]] + [round(x, 3) for x in k[1:]]
                                                     for k in tr['keys']][:8]))
                    if tracks:
                        rec = dict(arc=rel, mat=i,
                                   frames=ents[0]['frames'] if ents else 0,
                                   size=sz, tracks=tracks)
                        rec['label'] = anim_label(rec)
                        out.append(rec)
            if progress and n_arc % 200 == 0:
                progress('%d 个 arc / %d 条动画' % (n_arc, len(out)))
    if progress:
        progress('完成：%d 个 arc / %d 条动画' % (n_arc, len(out)))
    return out

def dump_fields(path, out_csv=None):
    f = MrlFile(path)
    rows = []

    def add(scope, key, val):
        rows.append((os.path.basename(path), scope, key, val))

    add("header", "version", f.version)
    add("header", "matCount", f.mat_count)
    add("header", "texCount", f.tex_count)
    add("header", "fileHash", "0x%08X" % f.file_hash)
    for t in f.textures:
        add("tex%d" % t["index"], "name", t["name"])
        add("tex%d" % t["index"], "hash", "0x%08X" % t["hash"])
    for m in f.materials:
        s = "mat%d" % m.index
        add(s, "nameHash", "0x%08X" % m.name_hash)
        add(s, "paramHash", "0x%08X" % m.param_hash)
        for k, h in enumerate(m.extra_hashes):
            add(s, "desc_h%d" % k, "0x%08X" % h)
        add(s, "dataOff", "0x%X" % m.data_off)
        for k in range(len(m.binary) // 4):
            add(s, "bin_%03d" % k,
                "0x%08X" % struct.unpack_from("<I", m.binary, k * 4)[0])
        for k in range(len(m.floats)):
            if k in IDX_UNLIT or k in IDX_SHADOW:
                add(s, "float_%03d" % k, "%g" % m.get(k))
    if out_csv:
        import csv
        with open(out_csv, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["file", "scope", "key", "value"])
            w.writerows(rows)
    return rows

def scan_folder(folder, recursive=True):
    import glob as _glob
    pat = os.path.join(folder, "**", "*.mrl") if recursive else os.path.join(folder, "*.mrl")
    files = sorted(_glob.glob(pat, recursive=recursive))
    by_h0 = {}
    total = 0
    for p in files:
        try:
            f = MrlFile(p)
        except Exception:
            continue
        for m in f.materials:
            total += 1
            by_h0.setdefault(m.name_hash, []).append(
                "%s#%d" % (os.path.basename(p), m.index))
    return files, total, by_h0

def catalog_shaders(folder, recursive=True, out_csv=None):
    import glob as _glob
    pat = os.path.join(folder, "**", "*.mrl") if recursive else os.path.join(folder, "*.mrl")
    files = sorted(_glob.glob(pat, recursive=recursive))
    by_sig = {}
    total = 0
    for p in files:
        try:
            f = MrlFile(p)
        except Exception:
            continue
        for m in f.materials:
            total += 1
            sig = (m.name_hash, tuple(m.extra_hashes))
            by_sig.setdefault(sig, []).append("%s#%d" % (os.path.basename(p), m.index))
    rows = []
    for sig, who in sorted(by_sig.items(), key=lambda kv: -len(kv[1])):
        rows.append((sig[0], " ".join("%08X" % h for h in sig[1]), len(who),
                     "; ".join(who[:6])))
    if out_csv:
        import csv
        with open(out_csv, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["nameHash", "extraHashes", "count", "examples"])
            w.writerows(rows)
    return files, total, by_sig

def selftest(paths):
    ok = True
    for p in paths:
        if not os.path.isfile(p):
            print("  [skip] %s" % p)
            continue
        f = MrlFile(p)
        same = f.patch_bytes() == bytes(f.raw)
        print("  %-16s mats=%d texs=%d  round-trip=%s" % (
            os.path.basename(p), f.mat_count, f.tex_count,
            "BYTE-IDENTICAL" if same else "*** DIFFERS ***"))
        if not same:
            ok = False
        for m in f.materials:
            print("      %s" % m.summary())

        before = f.patch_bytes()
        apply_shader_family(f, [0], 0x3C8994E1)
        after = f.patch_bytes()
        diff = [i for i in range(min(len(before), len(after)))
                if before[i] != after[i]]
        print("      family '卡通' on mat0 -> %d bytes changed" % len(diff))
    print("SELFTEST:", "ALL OK" if ok else "FAILED")
    return ok

def apply_shader_family(file, indices, name_hash):
    n = 0
    for i in indices:
        if not (0 <= i < len(file.materials)):
            continue
        file.materials[i].name_hash = name_hash
        n += 1
    return n

def batch_apply_family(folder, name_hash, recursive=True, dry_run=False,
                       backup=True, verbose=True):
    import glob
    import shutil

    pat = "**/*.mrl" if recursive else "*.mrl"
    files = sorted(glob.glob(os.path.join(folder, pat), recursive=recursive))
    nf = nm = skip = 0
    for p in files:
        try:
            f = MrlFile(p)
        except Exception as e:
            skip += 1
            if verbose:
                print("  跳过 %s (%s)" % (os.path.basename(p), str(e)[:40]))
            continue
        idx = [i for i in range(len(f.materials))
               if f.materials[i].name_hash != name_hash]
        if not idx:
            skip += 1
            continue
        if dry_run:
            nf += 1
            nm += len(idx)
            if verbose:
                print("  [预览] %-40s %d 个材质 -> 0x%08X" % (
                    os.path.basename(p), len(idx), name_hash))
            continue
        if backup:
            b = p + ".bak"
            if not os.path.exists(b):
                try:
                    shutil.copy2(p, b)
                except Exception:
                    pass
        apply_shader_family(f, idx, name_hash)
        try:
            f.save(p)
        except Exception as e:
            skip += 1
            if verbose:
                print("  保存失败 %s (%s)" % (os.path.basename(p), str(e)[:40]))
            continue
        nf += 1
        nm += len(idx)
        if verbose and nf % 200 == 0:
            print("  ...已处理 %d 个文件" % nf)
    return nf, nm, skip

def batch_convert_family(folder, target_hash, recursive=True, dry_run=False,
                         backup=True, verbose=True, only=None, keep_values=True):
    import glob
    import shutil

    pat = "**/*.mrl" if recursive else "*.mrl"
    files = sorted(glob.glob(os.path.join(folder, pat), recursive=recursive))
    nf = nm = skip = 0
    for p in files:
        try:
            f = MrlFile(p)
        except Exception:
            skip += 1
            continue
        idx = [m.index for m in f.materials
               if (only is None or m.name_hash == only)]
        if not idx:
            continue
        if dry_run:
            nf += 1
            nm += len(idx)
            if verbose:
                print("  [试运行] %s: %d 个材质" % (os.path.basename(p), len(idx)))
            continue
        if backup:
            b = p + ".bak"
            if not os.path.exists(b):
                try:
                    shutil.copy2(p, b)
                except Exception:
                    pass
        try:
            for i in idx:
                f.convert_family_full(i, target_hash, keep_values=keep_values)
            f.save(p)
        except Exception as e:
            skip += 1
            if verbose:
                print("  转换失败 %s (%s)" % (os.path.basename(p), str(e)[:50]))
            continue
        nf += 1
        nm += len(idx)
        if verbose and nf % 200 == 0:
            print("  ...已处理 %d 个文件" % nf)
    return nf, nm, skip

def resolve_family(token):
    t = str(token).strip()
    names = [p[0] for p in FAMILY_PRESETS]
    hashes = [p[1] for p in FAMILY_PRESETS]
    if t in names:
        return hashes[names.index(t)]
    try:
        if t.lower().startswith("0x"):
            return int(t, 16)
        v = int(t)
        if 0 <= v < len(hashes):
            return hashes[v]
        return v
    except ValueError:
        pass
    for nm, h in FAMILY_PRESETS:
        if t and t in nm:
            return h
    raise ValueError("无法识别的家族: %r" % token)

def _enable_dpi_awareness():
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

def run_gui(initial=None, parent=None, *, initial_data=None, arc_model=None):
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox

    _enable_dpi_awareness()
    state = {"file": None}

    _embed = parent is not None
    root = parent if _embed else tk.Tk()
    if not _embed:
        root.title("MrlEditor %s — MT Framework .mrl 材质编辑器" % __version__)

    _tops = []
    def _on_close():
        for w in list(_tops):
            try:
                w.destroy()
            except Exception:
                pass
        try:
            root.quit()
            root.destroy()
        except Exception:
            pass

    if not _embed:
        root.protocol("WM_DELETE_WINDOW", _on_close)

    _sw, _sh = root.winfo_screenwidth(), root.winfo_screenheight()
    try:
        _k = float(root.tk.call("tk", "scaling")) / (96.0 / 72.0)
    except Exception:
        _k = 1.0
    _k = max(1.0, min(3.0, _k))
    _w = min(int(1240 * _k), int(_sw * 0.94))
    _h = min(int(880 * _k), int(_sh * 0.92))
    if not _embed:
        root.geometry("%dx%d+%d+%d" % (_w, _h, max(0, (_sw - _w) // 2), max(0, (_sh - _h) // 2)))
    if not _embed:
        root.minsize(min(int(900 * _k), _w), min(int(560 * _k), _h))

    _UI = "Microsoft YaHei UI"
    style = ttk.Style()
    try:
        style.theme_use("clam")
    except Exception:
        pass
    try:
        style.configure(".", font=(_UI, 9), background="#f4f5f7")
        style.configure("TFrame", background="#f4f5f7")
        style.configure("TLabel", background="#f4f5f7")
        style.configure("TButton", padding=(9, 4))
        style.configure("Header.TLabel", font=(_UI, 14, "bold"), background="#f4f5f7")
        style.configure("Sub.TLabel", foreground="#5a6472", background="#f4f5f7")
        style.configure("Status.TLabel", foreground="#5a6472", background="#e9ebef")
        style.configure("TLabelframe", background="#f4f5f7", bordercolor="#d5d9e0")
        style.configure("TLabelframe.Label", background="#f4f5f7", foreground="#2d6cdf",
                        font=(_UI, 9, "bold"))
        style.configure("Treeview", rowheight=23, background="#ffffff",
                        fieldbackground="#ffffff")
        style.configure("Treeview.Heading", font=(_UI, 9, "bold"))
    except Exception:
        pass

    header = ttk.Frame(root, padding=(10, 8, 10, 2))
    header.pack(fill="x")
    ttk.Label(header, text="MrlEditor", style="Header.TLabel").pack(side="left")
    ttk.Label(header, text=".mrl 材质编辑器  v%s" % __version__, style="Sub.TLabel").pack(
        side="left", padx=(8, 0), pady=(6, 0))
    lbl = ttk.Label(header, text="未打开文件", anchor="e", style="Sub.TLabel")
    lbl.pack(side="right", fill="x", expand=True)

    body = ttk.PanedWindow(root, orient="horizontal")
    body.pack(fill="both", expand=True, padx=10, pady=(0, 4))

    left = ttk.Frame(body)
    right = ttk.Frame(body)
    body.add(left, weight=1)
    body.add(right, weight=2)

    lf = ttk.LabelFrame(left, text=" 材质 ", padding=4)
    lf.pack(fill="both", expand=True)
    mat_list = tk.Listbox(lf, exportselection=False, font=(_UI, 9), activestyle="none",
                          width=34,
                          borderwidth=0, highlightthickness=1,
                          highlightbackground="#d5d9e0", selectbackground="#2d6cdf",
                          selectforeground="#ffffff")
    _msb = ttk.Scrollbar(lf, orient="vertical", command=mat_list.yview)
    mat_list.configure(yscrollcommand=_msb.set)
    _msb.pack(side="right", fill="y")
    mat_list.pack(side="left", fill="both", expand=True)

    _wrap = ttk.Frame(right)
    _wrap.pack(fill="both", expand=True)
    _canvas = tk.Canvas(_wrap, highlightthickness=0, background="#f4f5f7")
    _vsb = ttk.Scrollbar(_wrap, orient="vertical", command=_canvas.yview)
    _hsb = ttk.Scrollbar(_wrap, orient="horizontal", command=_canvas.xview)
    _canvas.configure(yscrollcommand=_vsb.set, xscrollcommand=_hsb.set)
    _vsb.pack(side="right", fill="y")
    _hsb.pack(side="bottom", fill="x")
    _canvas.pack(side="left", fill="both", expand=True)
    inner = ttk.Frame(_canvas, padding=(0, 0, 8, 0))
    _cw = _canvas.create_window((0, 0), window=inner, anchor="nw")
    inner.bind("<Configure>", lambda _e: _canvas.configure(scrollregion=_canvas.bbox("all")))
    _canvas.bind("<Configure>", lambda e: _canvas.itemconfigure(_cw, width=e.width))
    _canvas.configure(xscrollincrement=24)
    def _on_wheel(e):

        px, py = _canvas.winfo_pointerxy()
        x0, y0 = _canvas.winfo_rootx(), _canvas.winfo_rooty()
        if x0 <= px <= x0 + _canvas.winfo_width() and y0 <= py <= y0 + _canvas.winfo_height():
            _canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")
    _canvas.bind_all("<MouseWheel>", _on_wheel)
    right = inner

    tex_frame = ttk.LabelFrame(right, text=" 贴图（路径 = 实际加载的文件名） ", padding=4)
    tex_frame.pack(fill="x", pady=(2, 6))
    tex_box = ttk.Frame(tex_frame)
    tex_box.pack(fill="x")
    tex_entries = []

    def _tex_add():
        ff = state["file"]
        if not ff:
            messagebox.showinfo("加贴图", "先打开一个 .mrl")
            return
        nm = _ask_string("加贴图条目",
                         "贴图路径（arc 里的条目名，不带扩展名）\n"
                         "例：weapon\\w01\\one131\\one131_BM",
                         "")
        if not nm:
            return
        try:
            idx = ff.add_texture_entry(nm.strip())
        except Exception as exc:
            messagebox.showerror("加贴图", str(exc))
            return
        _refresh_tex()
        _refresh_slot_choices()
        _refresh_detail()
        status_lbl.config(
            text="已加第 %d 条贴图：%s —— 用下面「贴图引用槽号」指给材质"
                 % (idx + 1, nm.strip()), foreground="#2d6cdf")

    def _tex_del(index):
        ff = state["file"]
        if not ff:
            return
        nm = ff.textures[index]["name"] if 0 <= index < len(ff.textures) else ""
        if not messagebox.askyesno("删贴图",
                                   "删掉第 %d 条贴图？\n%s\n\n"
                                   "引用了它的材质会改成 0（不引用贴图）。"
                                   % (index + 1, nm)):
            return
        try:
            n = ff.delete_texture_entry(index)
        except Exception as exc:
            messagebox.showerror("删贴图", str(exc))
            return
        _refresh_tex()
        _refresh_slot_choices()
        _refresh_detail()
        status_lbl.config(text="已删第 %d 条贴图，剩 %d 条" % (index + 1, n),
                          foreground="#2d6cdf")

    texbar = ttk.Frame(tex_frame)
    texbar.pack(fill="x", pady=(4, 0))
    ttk.Button(texbar, text="＋ 贴图条目", width=11, command=_tex_add).pack(side="left")
    ttk.Label(texbar,
              text="（序号 1 起 = 材质的「贴图引用槽号」；路径 = arc 里同名条目）",
              foreground="#9aa3ae").pack(side="left", padx=(6, 0))

    par_frame = ttk.LabelFrame(right, text=" 材质参数（只列出会变的几个 float） ", padding=4)
    par_frame.pack(fill="x", pady=(0, 6))
    grid = ttk.Frame(par_frame)
    grid.pack(fill="x")
    float_vars = {}
    slot_rows = []

    def _apply_slot(slot, vars_):
        f = state["file"]
        sel = mat_list.curselection()
        if not f or not sel:
            return
        try:
            vals = [float(v.get()) for v in vars_]
        except ValueError:
            return
        f.set_param(sel[0], slot["name"], vals)
        _refresh_detail()

    def _pick_color(slot, vars_):
        try:
            from tkinter import colorchooser
        except Exception:
            return
        cur = []
        for v in vars_[:3]:
            try:
                cur.append(max(0.0, min(1.0, float(v.get()))))
            except ValueError:
                cur.append(0.0)
        while len(cur) < 3:
            cur.append(0.0)
        init = "#%02x%02x%02x" % tuple(int(round(c * 255)) for c in cur)
        try:
            res = colorchooser.askcolor(color=init, title=slot["name"])
        except Exception:
            return
        if not res or not res[0]:
            return
        rgb = [c / 255.0 for c in res[0]]
        for k in range(min(3, len(vars_))):
            vars_[k].set("%.4f" % rgb[k])
        _apply_slot(slot, vars_)

    show_unnamed = tk.BooleanVar(value=False)
    show_raw = tk.BooleanVar(value=False)
    opts = ttk.Frame(par_frame)
    opts.pack(fill="x", pady=(0, 2), before=grid)
    ttk.Label(opts, text="参数", font=("", 9, "bold")).pack(side="left")
    ttk.Checkbutton(opts, text="显示未命名槽位", variable=show_unnamed,
                    command=lambda: _toggle_rows()).pack(side="right")
    ttk.Checkbutton(opts, text="显示底层字段", variable=show_raw,
                    command=lambda: _toggle_raw()).pack(side="right", padx=8)

    for _ti, _tpl in enumerate(MAT_TEMPLATES):
        ttk.Button(opts, text=_tpl["name"], width=11,
                   command=(lambda i=_ti: _apply_template(i))
                   ).pack(side="right", padx=(0, 6))

    def _fx_sel():
        f, sel = state["file"], mat_list.curselection()
        if not f or not sel:
            messagebox.showinfo("材质效果", "先在左边选中一个材质")
            return None, None
        return f, sel[0]

    def _fx_refresh_combo():
        names = [p.get("name") for p in load_effect_presets()]
        preset_cb["values"] = names
        if names and preset_var.get() not in names:
            preset_var.set(names[0])

    def _fx_copy():
        f, i = _fx_sel()
        if f is None:
            return
        state["effect_clip"] = f.material_effect(i)
        nm = name_of_hash(f.materials[i].param_hash) or ("材质 %d" % i)
        status_lbl.config(
            text="已复制「%s」的材质效果：参数 + 渲染状态 + 动画 %d 字节（不含贴图引用）"
                 % (nm, f.materials[i].anim_size), foreground="#2d6cdf")

    def _fx_paste():
        clip = state.get("effect_clip")
        if not clip:
            messagebox.showinfo("粘贴效果", "先选一个源材质点「复制效果」")
            return
        f, i = _fx_sel()
        if f is None:
            return
        try:
            f.apply_material_effect(i, clip)
        except Exception as exc:
            messagebox.showerror("粘贴效果", str(exc))
            return
        _refresh_list()
        mat_list.selection_clear(0, tk.END)
        mat_list.selection_set(i)
        _refresh_detail()
        status_lbl.config(
            text="已把材质效果粘贴到材质 %d：参数 + 渲染状态 + 动画（贴图引用保留）" % i,
            foreground="#2d6cdf")

    def _fx_save():
        f, i = _fx_sel()
        if f is None:
            return
        eff = state.get("effect_clip") or f.material_effect(i)
        nm = _ask_string("保存材质效果预设",
                         "预设名字（下次可在同一个下拉里选）：",
                         initial="效果_%d" % i)
        if not nm:
            return
        try:
            total, replaced = add_effect_preset(nm.strip(), eff)
        except Exception as exc:
            messagebox.showerror("保存材质效果预设", str(exc))
            return
        _fx_refresh_combo()
        preset_var.set(nm.strip())
        status_lbl.config(text="材质效果预设已保存：%s（%d 个）%s"
                          % (nm.strip(), total, "，已覆盖" if replaced else ""),
                          foreground="#2d6cdf")

    def _fx_apply_preset():
        name = preset_var.get()
        if not name:
            return
        rec = next((p for p in load_effect_presets()
                    if p.get("name") == name), None)
        if rec is None:
            messagebox.showerror("材质效果预设", "找不到预设：%s" % name)
            return
        f, i = _fx_sel()
        if f is None:
            return
        try:
            f.apply_material_effect(i, rec)
        except Exception as exc:
            messagebox.showerror("材质效果预设", str(exc))
            return
        _refresh_list()
        mat_list.selection_clear(0, tk.END)
        mat_list.selection_set(i)
        _refresh_detail()
        status_lbl.config(text="已套用材质效果预设「%s」→ 材质 %d（贴图引用保留）"
                          % (name, i), foreground="#2d6cdf")

    def _fx_del_preset():
        name = preset_var.get()
        if not name:
            return
        if not messagebox.askyesno("删除材质效果预设", "删除预设「%s」？" % name):
            return
        try:
            del_effect_preset(name)
        except Exception as exc:
            messagebox.showerror("删除材质效果预设", str(exc))
            return
        preset_var.set("")
        _fx_refresh_combo()
        status_lbl.config(text="已删除材质效果预设：%s" % name, foreground="#2d6cdf")

    fxbar = ttk.Frame(par_frame)
    fxbar.pack(fill="x", pady=(2, 2))
    ttk.Label(fxbar, text="材质效果", font=("", 9, "bold")).pack(side="left")
    ttk.Button(fxbar, text="复制效果", width=8, command=_fx_copy).pack(side="left", padx=2)
    ttk.Button(fxbar, text="粘贴效果", width=8, command=_fx_paste).pack(side="left", padx=2)
    ttk.Button(fxbar, text="存为预设…", width=10, command=_fx_save).pack(side="left", padx=2)
    preset_var = tk.StringVar()
    preset_cb = ttk.Combobox(fxbar, textvariable=preset_var, width=16,
                             state="readonly")
    preset_cb.pack(side="left", padx=(8, 2))
    ttk.Button(fxbar, text="套用预设", width=8,
               command=_fx_apply_preset).pack(side="left", padx=2)
    ttk.Button(fxbar, text="删预设", width=7,
               command=_fx_del_preset).pack(side="left", padx=2)
    def _fx_trans(animated):
        f, i = _fx_sel()
        if f is None:
            return
        try:
            if animated:
                apply_transparency(f, i, 120)
            else:
                apply_static_alpha(f, i)
        except Exception as exc:
            messagebox.showerror("透明设置", str(exc))
            return
        _refresh_list()
        mat_list.selection_clear(0, tk.END)
        mat_list.selection_set(i)
        _refresh_detail()
        status_lbl.config(
            text="材质 %d 已启用%s" % (i, "透明呼吸" if animated else "贴图 Alpha"),
            foreground="#2d6cdf")

    ttk.Button(fxbar, text="贴图 Alpha", command=lambda: _fx_trans(False)).pack(side="left", padx=(8, 2))
    ttk.Button(fxbar, text="透明呼吸", width=8, command=lambda: _fx_trans(True)).pack(side="left", padx=2)
    _fx_refresh_combo()

    def _refresh_slot_choices():
        f = state["file"]
        sel = mat_list.curselection()
        if not f or not sel:
            slot_cb["values"] = []
            slot_var.set("")
            return
        vals = []
        for t in f.textures:
            _nm = (t["name"] or "").split("\\")[-1]
            vals.append("%d: %s" % (t["index"] + 1, _nm))
        vals.append("0: （不引用贴图）")
        slot_cb["values"] = vals
        cur = f.material_tex_slot(sel[0])
        slot_var.set(next((v for v in vals if v.split(":")[0].strip() == str(cur)), ""))

    def _apply_slot():
        f, i = _fx_sel()
        if f is None:
            return
        txt = (slot_var.get() or "").strip()
        head = txt.split(":")[0].strip()
        if not head.isdigit():
            messagebox.showinfo("贴图引用槽号", "先在下拉里选一个槽号")
            return
        try:
            slot = f.set_material_tex_slot(i, int(head))
        except Exception as exc:
            messagebox.showerror("贴图引用槽号", str(exc))
            return
        _refresh_detail()
        status_lbl.config(
            text="材质 %d 已使用第 %d 条贴图" % (i, slot), foreground="#2d6cdf")

    slotbar = ttk.Frame(par_frame)
    slotbar.pack(anchor="w", pady=(4, 0))
    ttk.Label(slotbar, text="贴图引用槽号").pack(side="left")
    slot_var = tk.StringVar()
    slot_cb = ttk.Combobox(slotbar, textvariable=slot_var, width=6,
                           state="readonly")
    slot_cb.pack(side="left", padx=(4, 2))
    ttk.Button(slotbar, text="应用槽号", width=9,
               command=_apply_slot).pack(side="left", padx=2)
    ttk.Label(slotbar, text="（1 基，指向上面贴图表第几条；0 = 不引用贴图）",
              foreground="#9aa3ae").pack(side="left", padx=(6, 0))

    r = 1
    for (start, n, name, kind, rng, distinct, evidence) in PARAM_SLOTS:
        ws = []
        lab = ttk.Label(grid, text=name)
        lab.grid(row=r, column=0, sticky="w", padx=(0, 6))
        ws.append(lab)
        rng_lab = ttk.Label(grid, text="[%d]  %.2f~%.2f" % (start, rng[0], rng[1]),
                            foreground="#9aa3ae", width=14)
        rng_lab.grid(row=r, column=1, sticky="w")
        ws.append(rng_lab)
        vs = []
        for k in range(4):
            idx = start + k
            if k >= n:
                blank = ttk.Label(grid, text="", width=8)
                blank.grid(row=r, column=2 + k, padx=2)
                ws.append(blank)
                continue
            v = tk.StringVar()
            float_vars[idx] = v
            vs.append(v)
            e = ttk.Entry(grid, textvariable=v, width=8, justify="right")
            e.grid(row=r, column=2 + k, padx=2, pady=1, sticky="w")
            e.bind("<FocusOut>", lambda _e, i=idx: _apply_float(i))
            e.bind("<Return>", lambda _e, i=idx: _apply_float(i))
            ws.append(e)
        slot = dict(start=start, n=n, name=name, kind=kind, rng=rng,
                    evidence=evidence, widgets=ws)
        slot_rows.append((slot, vs))
        if kind == "color":
            btn = ttk.Button(grid, text="取色", width=5,
                             command=lambda s=slot, v=vs: _pick_color(s, v))
            btn.grid(row=r, column=2 + n, padx=(6, 0))
            ws.append(btn)
        r += 1

    hash_lbl = ttk.Label(par_frame, text="", justify="left")
    hash_lbl.pack(anchor="w", pady=6)
    hash_lbl.pack_forget()

    def _apply_template(ti=0):
        f, sel = state["file"], mat_list.curselection()
        if not f or not sel:
            messagebox.showinfo("材质模板", "先在左边选中一个材质")
            return
        ti = max(0, min(int(ti), len(MAT_TEMPLATES) - 1))
        if not messagebox.askyesno(
                "套用材质模板",
                "将「%s」套用到 %d 个选中材质。\n%s\n\n"
                "保留名称与可识别的基础贴图槽。模板会替换渲染方式并清除旧动画。"
                % (MAT_TEMPLATES[ti]["name"], len(sel), MAT_TEMPLATES[ti]["desc"])):
            return
        blob = base64.b64decode(MAT_TEMPLATES[ti]["blob"])
        try:
            edited = MrlFile(path=f.path, data=f.patch_bytes())
            for index in sel:
                edited.apply_material_template(index, blob)
        except Exception as exc:
            messagebox.showerror("材质模板", str(exc))
            return
        state['file'] = edited
        _refresh_list()
        mat_list.selection_clear(0, tk.END)
        for index in sel:
            mat_list.selection_set(index)
        _refresh_detail()
        status_lbl.config(text="已套用「%s」到 %d 个材质" % (MAT_TEMPLATES[ti]['name'], len(sel)))

    def _swap_family(h, nm):
        f, sel = state["file"], mat_list.curselection()
        if not f or not sel:
            messagebox.showinfo("换家族", "先在左边选中一个材质")
            return
        idx = sel[0]
        try:
            f.set_family_hash(idx, h)
        except Exception as exc:
            messagebox.showerror("换家族", str(exc))
            return
        _refresh_list()
        mat_list.selection_clear(0, tk.END)
        mat_list.selection_set(idx)
        _refresh_detail()
        status_lbl.config(text="材质 %d 已换成「%s」家族（%08X）——参数/贴图没动，另存后生效"
                               % (idx, nm, h), foreground="#2d6cdf")

    fswap = ttk.Frame(par_frame)
    fswap.pack(anchor="w", pady=(6, 0))
    ttk.Label(fswap, text="换家族（安全，不改贴图槽位）：").pack(side="left")
    for _nm, _h in FAMILY_SWAPS:
        ttk.Button(fswap, text=_nm, width=10,
                   command=lambda h=_h, nm=_nm: _swap_family(h, nm)).pack(side="left", padx=2)

    def _toggle_rows():
        show = bool(show_unnamed.get())
        for slot, _vs in slot_rows:
            if "未命名" not in slot["name"]:
                continue
            for w in slot.get("widgets", []):
                if show:
                    w.grid()
                else:
                    w.grid_remove()

    def _toggle_raw():
        if show_raw.get():
            hash_lbl.pack(anchor="w", pady=6)
        else:
            hash_lbl.pack_forget()

    _toggle_rows()

    anim_box = ttk.LabelFrame(right, text=" 材质动画（选属性 → 填帧和值 → K 帧） ", padding=4)

    anim_info = ttk.Label(anim_box, text="没有选中材质", foreground="#5a6472")
    anim_info.pack(anchor="w", pady=(0, 2))

    arow0 = ttk.Frame(anim_box)
    arow0.pack(fill="x", pady=(2, 0))
    ttk.Button(arow0, text="新建动画", width=9, command=lambda: _new_anim()).pack(side="left")
    ttk.Button(arow0, text="删掉整段", width=9, command=lambda: _anim_clear()).pack(side="left", padx=4)
    ttk.Label(arow0, text="长度").pack(side="left", padx=(10, 2))
    frames_var = tk.StringVar(value="90")
    ttk.Spinbox(arow0, textvariable=frames_var, from_=1, to=100000, width=6).pack(side="left")
    ttk.Label(arow0, text="帧").pack(side="left", padx=(2, 6))
    loop_var = tk.BooleanVar(value=True)
    ttk.Checkbutton(arow0, text="循环", variable=loop_var).pack(side="left")
    ttk.Button(arow0, text="应用", width=6, command=lambda: _anim_apply()).pack(side="left", padx=4)
    ttk.Button(arow0, text="拉伸关键帧", width=10,
               command=lambda: _anim_apply(scale=True)).pack(side="left")
    ttk.Label(arow0, text="速度×").pack(side="left", padx=(10, 2))
    speed_var = tk.StringVar(value="1.0")
    ttk.Spinbox(arow0, textvariable=speed_var, from_=0.05, to=200, increment=0.5,
                width=6).pack(side="left")
    ttk.Button(arow0, text="应用速度", width=9,
               command=lambda: _anim_speed()).pack(side="left", padx=4)

    arow1 = ttk.Frame(anim_box)
    arow1.pack(fill="x", pady=(4, 0))
    ttk.Label(arow1, text="属性").pack(side="left")
    prop_var = tk.StringVar()
    prop_combo = ttk.Combobox(arow1, textvariable=prop_var, state="readonly", width=34)
    prop_combo["values"] = ["%s — %s" % (p["name"], p["desc"]) for p in ANIM_PROPS]
    prop_combo.current(0)
    prop_combo.pack(side="left", padx=4)

    arow2 = ttk.Frame(anim_box)
    arow2.pack(fill="x", pady=(4, 0))
    ttk.Label(arow2, text="帧").pack(side="left")
    kf_var = tk.StringVar(value="0")
    ttk.Entry(arow2, textvariable=kf_var, width=6).pack(side="left", padx=(2, 8))
    ttk.Label(arow2, text="值").pack(side="left")
    kv_var = tk.StringVar(value="1, 1, 1, 1")
    ttk.Entry(arow2, textvariable=kv_var, width=26).pack(side="left", padx=(2, 4))
    ttk.Button(arow2, text="取色", width=5,
               command=lambda: _pick_color_key()).pack(side="left")
    _kbtn = ttk.Button(arow2, text="K 帧", width=6, command=lambda: _stamp())
    _kbtn.pack(side="left", padx=6)
    for _w in arow2.winfo_children():
        if isinstance(_w, ttk.Entry):
            _w.bind("<Return>", lambda _e: _stamp())

    tr_tv = ttk.Treeview(anim_box, columns=("prop", "n"), show="headings", height=4)
    tr_tv.heading("prop", text="已有动画属性")
    tr_tv.heading("n", text="帧数")
    tr_tv.column("prop", width=330, anchor="w")
    tr_tv.column("n", width=60, anchor="center")
    tr_tv.pack(fill="x", pady=(6, 0))

    key_tv = ttk.Treeview(anim_box, columns=("frame", "vals"), show="headings", height=4)
    key_tv.heading("frame", text="帧")
    key_tv.heading("vals", text="值")
    key_tv.column("frame", width=60, anchor="center")
    key_tv.column("vals", width=380, anchor="w")
    key_tv.pack(fill="x", pady=(4, 0))

    arow3 = ttk.Frame(anim_box)
    arow3.pack(fill="x", pady=(4, 0))
    ttk.Button(arow3, text="改成这个值", width=11,
               command=lambda: _key_edit("set")).pack(side="left")
    ttk.Button(arow3, text="删这一帧", width=9,
               command=lambda: _key_edit("del")).pack(side="left", padx=4)
    ttk.Button(arow3, text="删掉这个属性", width=12,
               command=lambda: _drop_track()).pack(side="left")
    ttk.Button(arow3, text="选 shader 包…", width=12,
               command=lambda: _pick_mfx()).pack(side="right")

    def _cur_mat():
        f = state["file"]
        sel = mat_list.curselection()
        return (f, sel[0]) if f and sel else (f, None)

    def _cur_entry():
        st = state.get("anim")
        return st["entry"] if st else None

    def _prop():
        i = prop_combo.current()
        return ANIM_PROPS[i if 0 <= i < len(ANIM_PROPS) else 0]

    def _prop_label(var):
        for p in ANIM_PROPS:
            if p["var"] == var:
                return "%s — %s" % (p["name"], p["desc"])
        return "0x%08X" % var

    def _anim_reload():
        f, mi = _cur_mat()
        tr_tv.delete(*tr_tv.get_children())
        key_tv.delete(*key_tv.get_children())
        state["anim"] = None
        if not f or mi is None:
            anim_info.config(text="没有选中材质")
            return
        m = f.materials[mi]
        blk = bytes(f.raw[m.anim_off:m.anim_off + m.anim_size]) if m.anim_size else b""
        ents = parse_anim_block(blk) if blk else []
        if not ents:
            return
        e = ents[0]
        state["anim"] = dict(entry=e, mat=mi)
        anim_info.config(text="材质 %d：按属性 K 帧，共 %d 个属性 / %d 帧 / 循环 %s"
                         % (mi, len(e["tracks"]), e["frames"],
                            "开" if anim_get_loop(e) else "关"))
        for i, trr in enumerate(e["tracks"]):
            tr_tv.insert("", "end", iid=str(i),
                         values=(_prop_label(trr["var"]), len(trr["keys"])))
        frames_var.set(str(e["frames"]))
        loop_var.set(anim_get_loop(e))
        if e["tracks"]:
            tr_tv.selection_set("0")
            _show_keys()

    def _show_keys(_e=None):
        e = _cur_entry()
        key_tv.delete(*key_tv.get_children())
        sel = tr_tv.selection()
        if not e or not sel:
            return
        trr = e["tracks"][int(sel[0])]
        for i, k in enumerate(trr["keys"]):
            key_tv.insert("", "end", iid=str(i),
                          values=(k[0], " ".join("%g" % v for v in k[1:])))
        if trr["keys"]:
            key_tv.selection_set("0")

    def _pick_key(_e=None):
        e = _cur_entry()
        ts, ks = tr_tv.selection(), key_tv.selection()
        if not e or not ts or not ks:
            return
        trr = e["tracks"][int(ts[0])]
        k = trr["keys"][int(ks[0])]
        kf_var.set(str(k[0]))
        kv_var.set(", ".join("%g" % v for v in k[1:]))
        for i, p in enumerate(ANIM_PROPS):
            if p["var"] == trr["var"]:
                prop_combo.current(i)
                break

    def _commit(blk=None):
        f, mi = _cur_mat()
        st = state.get("anim")
        if not f or mi is None or not st:
            return False
        data = blk if blk is not None else serialize_anim_block([st["entry"]])
        f.set_animation(mi, data)
        _refresh_list()
        _anim_reload()
        return True

    def _new_anim():
        f, mi = _cur_mat()
        if not f or mi is None:
            messagebox.showinfo("动画", "先选中一个材质")
            return
        try:
            n = int(float(frames_var.get()))
        except ValueError:
            n = 90
        hint = anim_structure_hint(_prop()["var"])
        blk = new_anim_block(n, bool(loop_var.get()), [], hint=hint)
        f.set_animation(mi, blk)
        _refresh_list()
        _anim_reload()
        anim_info.config(text="材质 %d：已新建空动画（%d 帧），现在选属性 K 帧" % (mi, n))

    def _anim_speed():
        e = _cur_entry()
        if not e:
            messagebox.showinfo("动画", "这个材质还没有动画")
            return
        try:
            sp = float(speed_var.get())
        except ValueError:
            messagebox.showinfo("动画", "速度要填数字")
            return
        anim_set_speed(e, sp)
        _commit()
        anim_info.config(text="已按 ×%g 调整，现在 %d 帧" % (sp, e["frames"]))

    def _anim_apply(scale=False):
        e = _cur_entry()
        if not e:
            messagebox.showinfo("动画", "这个材质还没有动画")
            return
        try:
            n = int(float(frames_var.get()))
        except ValueError:
            messagebox.showinfo("动画", "长度要填数字")
            return
        if n < 1:
            return
        if scale:
            anim_scale_keys(e, n)
        else:
            e["frames"] = n
        anim_set_loop(e, bool(loop_var.get()))
        _commit()

    def _stamp():
        e = _cur_entry()
        if not e:
            messagebox.showinfo("动画", "先点「新建动画」或从动画库套一条")
            return
        p = _prop()
        try:
            fr = int(float(kf_var.get()))
        except ValueError:
            messagebox.showinfo("动画", "帧要填数字")
            return
        raw = kv_var.get().replace("，", ",").split(",")
        try:
            vals = [float(x) for x in raw if x.strip() != ""]
        except ValueError:
            messagebox.showinfo("动画", "值要填数字，用逗号分隔")
            return
        if not vals:
            messagebox.showinfo("动画", "值不能空")
            return
        anim_add_key(e, p, fr, vals)
        _commit()
        trr = next((x for x in e["tracks"] if x["var"] == p["var"]), None)
        if trr is not None and len(trr["keys"]) < 2:
            anim_info.config(
                text="材质 %d：%s 现在只有 1 帧 = 常量，不会动。再 K 一个不同帧号才会动"
                     % (_cur_mat()[1], p["name"]))

    def _key_edit(what):
        e = _cur_entry()
        ts, ks = tr_tv.selection(), key_tv.selection()
        if not e or not ts:
            messagebox.showinfo("动画", "先选一个属性")
            return
        trr = e["tracks"][int(ts[0])]
        if not ks:
            messagebox.showinfo("动画", "先在下面选一帧")
            return
        k = trr["keys"][int(ks[0])]
        if what == "del":
            if len(trr["keys"]) <= 1:
                messagebox.showinfo("动画", "这个属性至少留一帧")
                return
            del trr["keys"][int(ks[0])]
        else:
            try:
                k[0] = int(float(kf_var.get()))
            except ValueError:
                return
            raw = kv_var.get().replace("，", ",").split(",")
            try:
                vals = [float(x) for x in raw if x.strip() != ""]
            except ValueError:
                return
            for j, v in enumerate(vals[:len(k) - 1]):
                k[1 + j] = v
            trr["keys"].sort(key=lambda x: x[0])
        _commit()

    def _drop_track():
        e, ts = _cur_entry(), tr_tv.selection()
        if not e or not ts:
            messagebox.showinfo("动画", "先选一个属性")
            return
        trr = e["tracks"][int(ts[0])]
        if not messagebox.askyesno("动画", "删掉「%s」这条属性的所有帧？" % _prop_label(trr["var"])):
            return
        anim_drop_track(e, trr["var"])
        _commit()

    def _pick_color_key():
        try:
            from tkinter import colorchooser
        except Exception:
            return
        raw = kv_var.get().replace("，", ",").split(",")
        cur = []
        for x in raw[:3]:
            try:
                cur.append(max(0.0, min(1.0, float(x))))
            except ValueError:
                cur.append(1.0)
        while len(cur) < 3:
            cur.append(1.0)
        init = "#%02x%02x%02x" % tuple(int(round(c * 255)) for c in cur)
        try:
            res = colorchooser.askcolor(color=init, title="选颜色")
        except Exception:
            return
        if not res or not res[0]:
            return
        rgb = [c / 255.0 for c in res[0]]
        p = _prop()
        if p["n"] == 4:
            kv_var.set("%g, %g, %g, 1" % (round(rgb[0], 4), round(rgb[1], 4), round(rgb[2], 4)))
        elif p["n"] == 1:
            kv_var.set("%g" % round(sum(rgb) / 3.0, 4))
        else:
            kv_var.set(", ".join("%g" % round(c, 4) for c in rgb))

    def _anim_clear():
        f, mi = _cur_mat()
        if not f or mi is None:
            return
        if not messagebox.askyesno("动画", "删掉材质 %d 的整段动画？" % mi):
            return
        f.set_animation(mi, None)
        _refresh_list()
        _anim_reload()

    def _pick_mfx():
        p = filedialog.askopenfilename(
            title="选择 shader 包 (AppShaderPackage.mfx)",
            filetypes=[("shader package", "*.mfx;*.lfx"), ("所有文件", "*.*")])
        if p:
            state["mfx"] = p
            _anim_reload()

    tr_tv.bind("<<TreeviewSelect>>", _show_keys)
    key_tv.bind("<<TreeviewSelect>>", _pick_key)

    def _open_lib_window():
        win = tk.Toplevel(root)
        _tops.append(win)
        win.title("动画库 — 挑一段材质动画套到当前材质")
        _sw3, _sh3 = root.winfo_screenwidth(), root.winfo_screenheight()

        top = ttk.Frame(win, padding=(8, 8, 8, 4))
        win.after(30, lambda w=win: paint(w))
        top.pack(fill="x")
        ttk.Label(top, text="选一条 → 套用到左边选中的材质（做完记得另存）",
                  foreground="#5a6472").pack(side="left")
        info = ttk.Label(top, text="还没扫描", foreground="#2d6cdf")
        info.pack(side="right")

        mid = ttk.Frame(win)
        mid.pack(fill="both", expand=True, padx=8)
        cols = ("effect", "frames", "src")
        tv = ttk.Treeview(mid, columns=cols, show="headings", height=16)
        tv.heading("effect", text="效果（变量 首帧→末帧）")
        tv.heading("frames", text="帧")
        tv.heading("src", text="来源 arc")
        tv.column("effect", width=430, anchor="w")
        tv.column("frames", width=50, anchor="center")
        tv.column("src", width=280, anchor="w")
        sb = ttk.Scrollbar(mid, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        tv.pack(side="left", fill="both", expand=True)

        bar = ttk.Frame(win, padding=8)
        bar.pack(fill="x")

        def preset_recs():
            recs = [dict(label="%s — %s" % (p["name"], p["desc"]),
                         frames=p["frames"], arc="（内置预设）",
                         blk=p["blk"], mat=0, tracks=p.get("tracks"))
                    for p in ANIM_PRESETS]
            for p in load_user_presets():
                recs.append(dict(label="★ %s — %s" % (p["name"], p.get("desc") or ""),
                                 frames=p.get("frames", ""), arc="（我的预设）",
                                 blk=p["blk"], mat=0, tracks=p.get("tracks"),
                                 user=True, name=p["name"]))
            return recs

        def fill(recs):
            tv.delete(*tv.get_children())
            state["animlib"] = recs
            for i, r in enumerate(recs):
                tv.insert("", "end", iid=str(i),
                          values=(r.get("label") or "", r.get("frames", ""), r.get("arc", "")))
            info.config(text="共 %d 条" % len(recs))

        def scan():
            d = filedialog.askdirectory(title="选择 arc 根目录（例如 romfs\\nativeNX\\arc）")
            if not d:
                return
            info.config(text="扫描中…（大目录 1~2 分钟）")
            win.update_idletasks()

            def prog(msg):
                info.config(text=msg)
                win.update_idletasks()
            try:
                recs = scan_animation_library(d, progress=prog)
            except Exception as exc:
                messagebox.showerror("扫描失败", str(exc))
                return
            state["arc_root"] = d
            fill(preset_recs() + recs)

        def apply_sel():
            f = state["file"]
            sel = mat_list.curselection()
            pick = tv.selection()
            if not f or not sel:
                messagebox.showinfo("动画库", "先在主窗口选中一个材质")
                return
            if not pick:
                messagebox.showinfo("动画库", "先在列表里选一条动画")
                return
            recs = state.get("animlib") or []
            idx = int(pick[0])
            if not (0 <= idx < len(recs)):
                return
            rec = recs[idx]
            if rec.get("blk"):
                blk = base64.b64decode(rec["blk"])
            else:
                arc_path = os.path.join(state.get("arc_root") or "", rec["arc"])
                if not os.path.isfile(arc_path):
                    messagebox.showerror("动画库", "找不到源 arc：%s" % arc_path)
                    return
                mb = mrl_from_arc(arc_path)
                blk = animation_block(mb, rec["mat"]) if mb else None
            if not blk:
                messagebox.showerror("动画库", "源材质没有动画块")
                return
            n = f.add_animation_block(blk, [sel[0]])
            _refresh_list()
            mat_list.selection_clear(0, tk.END)
            mat_list.selection_set(sel[0])
            _refresh_detail()
            messagebox.showinfo(
                "动画库", "已套用到材质 %d（%d 字节）\n\n"
                "同一个材质只保留最后套的那一段动画，另存后才写进文件。"
                % (sel[0], n))

        fill(preset_recs())
        state["lib_tv"] = tv

        def save_current():
            f = state["file"]
            sel = mat_list.curselection()
            if not f or not sel:
                messagebox.showinfo("存预设", "先在主窗口选中一个**带动画**的材质")
                return
            m = f.materials[sel[0]]
            if not m.anim_size:
                messagebox.showinfo("存预设", "材质 %d 没有动画块" % sel[0])
                return
            blk = bytes(f.raw[m.anim_off:m.anim_off + m.anim_size])
            try:
                ents = parse_anim_block(blk)
                frames = max([e["frames"] for e in ents], default=0)
            except Exception:
                frames = 0
            nm = _ask_string("存为预设", "预设名字（同名会覆盖）：", "我的动画")
            if not nm:
                return
            desc = _ask_string("存为预设", "备注（可留空）：", "%d 帧" % frames) or ""
            total, replaced = add_user_preset(nm.strip(), desc.strip(), blk)
            fill(preset_recs())
            messagebox.showinfo("存预设",
                                "%s预设「%s」（%d 帧，%d 字节）\n\n现在共 %d 条用户预设，"
                                "已保存到 anim_presets_user.json"
                                % ("已覆盖" if replaced else "已新增", nm.strip(),
                                   frames, len(blk), total))

        def del_preset():
            pick = tv.selection()
            recs = state.get("animlib") or []
            if not pick:
                return
            idx = int(pick[0])
            if not (0 <= idx < len(recs)) or not recs[idx].get("user"):
                messagebox.showinfo("删预设", "只能删除「我的预设」里的条目")
                return
            nm = recs[idx].get("name") or ""
            if not messagebox.askyesno("删预设", "删除用户预设「%s」？" % nm):
                return
            left = del_user_preset(nm)
            fill(preset_recs())
            info.config(text="已删除，剩 %d 条用户预设" % left)

        ttk.Button(bar, text="扫描 arc 文件夹…", command=scan).pack(side="left")
        ttk.Button(bar, text="套用到选中材质", command=apply_sel).pack(side="left", padx=8)
        ttk.Button(bar, text="＋ 存为预设", command=save_current).pack(side="left")
        ttk.Button(bar, text="删除预设", command=del_preset).pack(side="left", padx=6)
        ttk.Button(bar, text="关闭", command=win.destroy).pack(side="right")
        state["lib_opener"] = _open_lib_window
        fit_window(win, min_w=880, min_h=460)
        return win

    state["lib_opener"] = _open_lib_window

    def _refresh_anim():
        _anim_reload()

    def _apply_float(idx):
        f = state["file"]
        if not f:
            return
        sel = mat_list.curselection()
        if not sel:
            return
        m = f.materials[sel[0]]
        try:
            m.set(idx, float(float_vars[idx].get()))
        except ValueError:
            pass
        _refresh_detail()

    def _refresh_list():
        keep = mat_list.curselection()
        mat_list.delete(0, tk.END)
        f = state["file"]
        if not f:
            return
        for m in f.materials:
            _lvl = (m.flag & 0xF0) >> 4 if m.flag else 0
            _nm = name_of_hash(m.param_hash)
            _txt = "%d   %08X   L%d%s%s" % (
                m.index, m.name_hash, _lvl,
                ("   " + _nm) if _nm else "",
                ("   动画 %dB" % m.anim_size) if m.anim_size else "")
            mat_list.insert(tk.END, _txt)
        if keep:
            mat_list.selection_set(keep[0])
            mat_list.see(keep[0])

    def _refresh_detail():
        f = state["file"]
        sel = mat_list.curselection()
        if not f or not sel:
            hash_lbl.config(text="")
            return
        m = f.materials[sel[0]]
        for idx, v in float_vars.items():
            v.set(_fmt_float(m.get(idx)))
        _slot = f.material_tex_slot(sel[0]) if hasattr(f, "material_tex_slot") else 0
        _th = f.material_tex_hash(sel[0]) if hasattr(f, "material_tex_hash") else 0
        hash_lbl.config(text=(
            "描述表[0] = 0x%08X   (7 个文件 16 份材质全部相同 -> 是常量, 不是每材质选 shader)\n"
            "描述表[1] = 0x%08X   (每份材质唯一 -> 材质标识哈希)\n"
            "附加哈希 = %s\n数据块 @0x%X  大小 0x%X\n"
            "贴图绑定 = 槽 %d / 哈希 0x%08X   (贴图区 path 只是标签)" % (
                m.name_hash, m.param_hash,
                " ".join("%08X" % h for h in m.extra_hashes),
                m.data_off, m.size, _slot, _th)))
        try:
            _refresh_slot_choices()
        except Exception:
            pass
        _refresh_anim()

    def _on_select(_evt=None):
        _refresh_detail()

    mat_list.bind("<<ListboxSelect>>", _on_select)

    def _refresh_tex():
        for e in tex_entries:
            e.destroy()
        del tex_entries[:]
        f = state["file"]
        if not f:
            return
        for t in f.textures:
            row = ttk.Frame(tex_box)
            row.pack(fill="x", pady=1)
            ttk.Label(row, text="%d" % (t["index"] + 1), width=3).pack(side="left")
            var = tk.StringVar(value=t["name"])
            ent = ttk.Entry(row, textvariable=var)
            ent.pack(side="left", fill="x", expand=True)
            ttk.Label(row, text="0x%08X" % t["hash"], width=12).pack(side="left")
            ttk.Button(row, text="×", width=2,
                       command=(lambda i=t["index"]: _tex_del(i))).pack(side="left")

            def _commit(_e=None, tt=t, vv=var):
                ff = state["file"]
                if ff:
                    try:
                        ff.set_texture_name(tt["index"], vv.get())
                    except Exception:
                        tt["name"] = vv.get()
            ent.bind("<FocusOut>", _commit)
            ent.bind("<Return>", _commit)
            tex_entries.append(row)

    def do_open():
        p = filedialog.askopenfilename(
            title="选择 .mrl 文件",
            filetypes=[("MT Framework material", "*.mrl"), ("所有文件", "*.*")])
        if not p:
            return
        try:
            f = MrlFile(p)
        except Exception as exc:
            messagebox.showerror("打开失败", str(exc))
            return
        state["file"] = f
        globals()['ACTIVE_FILE'] = f
        try:
            _mod = os.path.splitext(p)[0] + ".mod"
            if os.path.exists(_mod):
                register_names_from_mod(_mod)
        except Exception:
            pass
        try:
            _probs = f.validate()
        except Exception:
            _probs = []
        if _probs:
            status_lbl.config(text="⚠ " + _probs[0] + ("（还有 %d 处）" % (len(_probs) - 1)
                                                      if len(_probs) > 1 else ""),
                              foreground="#c00000")
            messagebox.showwarning("mrl 有问题", "\n".join(_probs[:6]) +
                                   "\n\n点「修复动画偏移」可以先把坏的动画清掉。")
        lbl.config(text="%s   (%d 材质 / %d 贴图)" % (p, f.mat_count, f.tex_count))
        state["mfx"] = find_mfx(p)
        _refresh_list()
        _refresh_tex()
        if f.materials:
            mat_list.selection_clear(0, tk.END)
            mat_list.selection_set(0)
            _refresh_detail()

    def do_add_material():
        f = state["file"]
        if not f:
            messagebox.showinfo("复制材质", "先打开一个 .mrl")
            return
        sel = state.get("matselection") or []
        src = sel[0] if sel else 0
        name = _ask_string(
            "复制材质",
            "新材质的名字（必须和 .mod 里的材质名一致，游戏里才认）：\n"
            "现在这个 mrl 只有一个材质，复制它会得到同样参数的第二份。",
            initial="mat_copy_%d" % (len(f.materials)))
        if not name:
            return
        try:
            idx = f.add_material_copy(src, name.strip())
        except Exception as exc:
            messagebox.showerror("复制材质", str(exc))
            return
        state["file"] = f
        globals()['ACTIVE_FILE'] = f
        _refresh_list()
        mat_list.selection_clear(0, "end")
        mat_list.selection_set(idx)
        mat_list.see(idx)
        _refresh_detail()
        status_lbl.config(text="已新增材质 %d「%s」——记得点「另存为」，并给 .mod 加同名材质"
                      % (idx, name.strip()), foreground="#2d6cdf")

    def do_save():
        f = state["file"]
        if not f:
            return
        p = filedialog.asksaveasfilename(
            title="保存为", defaultextension=".mrl",
            initialfile=os.path.basename(f.path or "new.mrl"),
            filetypes=[("MT Framework material", "*.mrl")])
        if not p:
            return
        try:
            n = f.save(p)
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc))
            return
        messagebox.showinfo("已保存", "写入 %d 字节\n%s" % (n, p))

    def do_dump():
        f = state["file"]
        if not f:
            return
        p = filedialog.asksaveasfilename(
            title="导出字段清单 (CSV)", defaultextension=".csv",
            initialfile=os.path.basename((f.path or "dump") + ".csv"),
            filetypes=[("CSV", "*.csv")])
        if not p:
            return
        try:
            rows = dump_fields(f.path, p) if f.path else None
            if rows is None:
                import csv
                with open(p, "w", newline="", encoding="utf-8-sig") as fh:
                    w = csv.writer(fh)
                    w.writerow(["file", "scope", "key", "value"])
                    for m in f.materials:
                        w.writerow(["<mem>", "mat%d" % m.index,
                                    "paramHash", "0x%08X" % m.param_hash])
        except Exception as exc:
            messagebox.showerror("导出失败", str(exc))
            return
        messagebox.showinfo("已导出", p)

    def _show_meshmap(mod_path, arc_bytes=None, apply_to_arc=None):
        f = state["file"]
        if not f or not mod_path:
            return None
        try:
            if arc_bytes is None:
                with open(mod_path, "rb") as fh:
                    mod_bytes = fh.read()
            else:
                mod_bytes = arc_bytes
        except Exception as exc:
            messagebox.showerror("网格 → 材质", str(exc))
            return None
        info = read_mod_materials(mod_bytes)
        if info is None:
            messagebox.showinfo("网格 → 材质", "这个 .mod 不是 MHGU(v0xD4)")
            return None
        pending_mod = mod_bytes
        def _have():
            cur = state.get("file") or f
            return {m.param_hash for m in cur.materials}

        def _mat_name(mi):
            return info["names"][mi] if 0 <= mi < len(info["names"]) else "?"

        def _ok(mi):
            n = _mat_name(mi)
            return n != "?" and name_hash(n) in _have()

        win = tk.Toplevel(root)
        _tops.append(win)
        if apply_to_arc:
            win.transient(root.winfo_toplevel())
            win.grab_set()
        win.title("网格 → 材质  ·  %s" % os.path.basename(mod_path))
        _sw2, _sh2 = root.winfo_screenwidth(), root.winfo_screenheight()
        win.geometry("%dx%d" % (min(1060, int(_sw2 * 0.72)),
                                min(620, int(_sh2 * 0.64))))
        win.after(30, lambda w=win: paint(w))
        ttk.Label(win, foreground="#666",
                  text=("选网格和材质后点「套用」，再点「写入当前 ARC」。红色表示 MRL 缺少同名材质。"
                        if apply_to_arc else "编号对应 Blender 的 Mesh_00N。红色表示 MRL 缺少同名材质。")
                  ).pack(anchor="w", padx=6, pady=(6, 2))
        cols = ("mesh", "type", "verts", "mat", "name", "ok")
        tv = ttk.Treeview(win, columns=cols, show="headings", height=14)
        for c, txt, w in (("mesh", "网格", 60), ("type", "类型", 90),
                          ("verts", "顶点", 70), ("mat", "材质#", 60),
                          ("name", "材质名", 430), ("ok", "链接", 70)):
            tv.heading(c, text=txt)
            tv.column(c, width=w, anchor="w")
        tv.tag_configure("miss", foreground="#c00000")
        tvf = ttk.Frame(win)
        tvf.pack(fill="both", expand=True, padx=6, pady=4)
        tsb = ttk.Scrollbar(tvf, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=tsb.set)
        tsb.pack(side="right", fill="y")
        tv.pack(side="left", fill="both", expand=True)

        def _fill():
            sel = tv.selection()
            keep = tv.item(sel[0], "values")[0] if sel else None
            tv.delete(*tv.get_children())
            for m in info["meshes"]:
                mi = m["material"]
                ok = _ok(mi)
                tv.insert("", "end",
                          values=(m["index"] + 1, "0x%04X" % m["type"], m["verts"],
                                  mi, _mat_name(mi), "OK" if ok else "缺失"),
                          tags=() if ok else ("miss",))
            if keep is not None:
                for iid in tv.get_children():
                    if tv.item(iid, "values")[0] == keep:
                        tv.selection_set(iid)
                        break

        _fill()

        edit = ttk.Frame(win)
        edit.pack(fill="x", padx=6, pady=(2, 0))
        row1 = ttk.Frame(edit)
        row1.pack(fill="x")
        ttk.Label(row1, text="改选中网格的材质：").pack(side="left")
        pick_var = tk.StringVar()
        pick = ttk.Combobox(row1, textvariable=pick_var, state="readonly", width=40)
        choices = list(info['names'])
        if apply_to_arc:
            for material in f.materials:
                name = name_of_hash(material.param_hash)
                if name and name_hash(name) == material.param_hash and name not in choices:
                    choices.append(name)
        pick['values'] = choices
        pick.pack(side="left", padx=4)

        def _apply_mat():
            nonlocal pending_mod
            sel = tv.selection()
            if not sel:
                messagebox.showinfo("网格 → 材质", "先在表里选一个网格")
                return
            vi = pick.current()
            if vi < 0:
                messagebox.showinfo("网格 → 材质", "先选一个材质")
                return
            mesh_i = int(tv.item(sel[0], "values")[0]) - 1
            try:
                target = choices[vi]
                data = pending_mod
                if apply_to_arc and name_hash(target) not in _have():
                    raise ValueError('该名字在 MRL 中找不到对应材质')
                if not apply_to_arc:
                    mi = vi
                elif target not in info['names']:
                    data = mod_add_material_name(data, target)
                    mi = len(info['names'])
                else:
                    mi = info['names'].index(target)
                pending_mod = mod_set_mesh_material(data, mesh_i, mi)
            except Exception as exc:
                messagebox.showerror("网格 → 材质", str(exc))
                return
            nmat = read_mod_materials(pending_mod)
            info.update(nmat)
            _fill()
            status.config(text="网格 %d 已改为材质 %d「%s」（记得「保存 .mod」）"
                          % (mesh_i + 1, mi, _mat_name(mi)), foreground="#2d6cdf")

        ttk.Button(row1, text="套用", width=6, command=_apply_mat).pack(side="left")

        row2 = ttk.Frame(edit)
        row2.pack(fill="x", pady=(4, 0))

        def _add_mat_name():
            nonlocal pending_mod
            nm = _ask_string(
                "给 .mod 加材质名",
                "新材质名（要和 mrl 里新材质的名字一模一样）:",
                initial="mat_new")
            if not nm:
                return
            try:
                pending_mod = mod_add_material_name(pending_mod, nm.strip())
            except Exception as exc:
                messagebox.showerror("加材质名", str(exc))
                return
            info["names"] = mod_material_names(pending_mod)
            choices[:] = info['names']
            pick['values'] = choices

            bound = None
            mrl = state.get("file")
            if mrl:
                have = {name_hash(n) for n in info["names"]}
                for mi2, mat in enumerate(mrl.materials):
                    if mat.param_hash not in have:
                        mrl.set_material_name(mi2, nm.strip())
                        bound = mi2
                        break
            if bound is None:
                status.config(text="已加材质名「%s」（第 %d 个）——记得保存 .mod；"
                                   "注意：没有自动绑定材质（可能 mrl 里每个材质都已有名字）"
                              % (nm.strip(), len(info["names"]) - 1), foreground="#d97706")
            else:
                status.config(text="已加材质名「%s」并绑到 mrl 材质 %d（记得保存 .mod 和 mrl）"
                              % (nm.strip(), bound), foreground="#2d6cdf")

        if not apply_to_arc:
            ttk.Button(row2, text="＋ 加材质名", width=11,
                       command=_add_mat_name).pack(side="left", padx=(6, 0))

        def _align_names():
            mrl = state.get("file")
            if not mrl:
                messagebox.showinfo("对齐材质名", "先打开一个 .mrl")
                return
            fixed = []
            for i2 in range(min(len(info["names"]), len(mrl.materials))):
                want = M.name_hash(info["names"][i2])
                if mrl.materials[i2].param_hash != want:
                    mrl.set_material_name(i2, info["names"][i2])
                    fixed.append(i2)
            _fill()
            if fixed:
                status.config(text="已按序号对齐材质名：材质 %s（记得保存 mrl）"
                              % ", ".join(str(x) for x in fixed), foreground="#2d6cdf")
            else:
                status.config(text="材质名本来就都对得上", foreground="#008800")

        if not apply_to_arc:
            ttk.Button(row2, text="对齐材质名", width=11,
                       command=_align_names).pack(side="left", padx=(6, 0))

        def _save_mod():
            if apply_to_arc:
                try:
                    apply_to_arc(pending_mod, mod_bytes)
                except Exception as exc:
                    messagebox.showerror("写入模型失败", str(exc), parent=win)
                    return
                win.destroy()
                return
            p = filedialog.asksaveasfilename(
                title="保存 .mod", defaultextension=".mod",
                initialfile=os.path.splitext(os.path.basename(mod_path))[0] + "_改.mod",
                filetypes=[("MT Framework model", "*.mod"), ("所有文件", "*.*")])
            if not p:
                return
            try:
                with open(p, "wb") as fh:
                    fh.write(pending_mod)
            except Exception as exc:
                messagebox.showerror("保存失败", str(exc))
                return
            status.config(text="已保存 %s" % p, foreground="#008800")

        ttk.Button(row2, text="写入当前 ARC" if apply_to_arc else "保存 .mod…", width=14,
                   command=_save_mod).pack(side="right")

        status = ttk.Label(win, text="共 %d 个网格、%d 个材质"
                           % (len(info["meshes"]), len(info["names"])),
                           foreground="#666")
        status.pack(anchor="w", padx=6, pady=(4, 6))

        fit_window(win, min_w=820, min_h=420)

        _am = os.environ.get("MHGU_UITEST_ADDMOD")
        if _am:
            os.environ["MHGU_TEST_ANSWER"] = _am
            try:
                _add_mat_name()
            finally:
                os.environ.pop("MHGU_TEST_ANSWER", None)
            print("   加材质名后: %d 个 (%s)" % (len(info["names"]), info["names"][-1]))
        return win, tv

    def do_meshmap():
        if not state["file"]:
            messagebox.showinfo("网格 → 材质", "先打开一个 .mrl")
            return
        if arc_model:
            try:
                model = arc_model()
            except ValueError as exc:
                messagebox.showinfo("网格 → 材质", str(exc))
                return
            _show_meshmap(*model)
            return
        p = filedialog.askopenfilename(
            title="选择 .mod（看每个网格用哪个材质）",
            filetypes=[("MT Framework model", "*.mod;*.new"), ("所有文件", "*.*")])
        if p:
            _show_meshmap(p)

    def do_apply_family():
        f = state["file"]
        if not f:
            return
        i = fam_combo.current()
        if i < 0 or i >= len(FAMILY_PRESETS):
            messagebox.showinfo("家族", "请先选择家族")
            return
        label, name_hash = FAMILY_PRESETS[i]
        sel = list(mat_list.curselection())
        if sel:
            targets = sel
            scope = "选中的 %d 个材质" % len(sel)
        else:
            if not messagebox.askyesno(
                    "家族转换范围",
                    "你没有选中任何材质。\n\n要把**全部 %d 个**材质都换成「%s」吗？\n"
                    "（只改某一个的话，先在左边列表里点它）" % (f.mat_count, label)):
                return
            targets = list(range(f.mat_count))
            scope = "全部 %d 个材质" % f.mat_count
        full = bool(full_var.get())
        done, failed, reasons = 0, 0, []
        for k in targets:
            try:
                if full:
                    f.convert_family_full(k, name_hash)
                else:
                    f.set_family_hash(k, name_hash)
                done += 1
            except Exception as exc:
                failed += 1
                reasons.append("材质 %d: %s" % (k, exc))
        if done == 0:
            messagebox.showerror(
                "家族转换失败",
                "没有材质转换成功（可能 family_profiles.json 里没有这个家族布局）")
            return
        _refresh_list()
        try:
            mat_list.selection_clear(0, tk.END)
            mat_list.selection_set(targets[0])
        except Exception:
            pass
        _refresh_detail()
        why = ("\n\n失败原因：\n  " + "\n  ".join(reasons[:5])) if reasons else ""
        why = "\n\n作用范围：%s" % scope + why
        try:
            if full:
                sizes = sorted({f.materials[k].size for k in targets
                                if 0 <= k < len(f.materials)})
                status_lbl.config(text="家族已完整转换：%s，参数块 %s 字节"
                                  % (label, "/".join(str(x) for x in sizes)),
                                  foreground="#2d6cdf")
            else:
                status_lbl.config(text="家族哈希已改：%s（参数块保持原样）" % label,
                                  foreground="#2d6cdf")
        except Exception:
            pass
        if full:
            msg = ("已把 %d 个材质**完整转换**为 %s = 0x%08X"
                   "%s\n\n参数块布局也换成了该家族的（608 字节那种）。"
                   % (done, label, name_hash,
                      ("\n失败 %d 个（缺布局）" % failed) if failed else "") + why)
        else:
            msg = ("已把 %d 个材质的**家族哈希**改为 %s = 0x%08X"
                   "%s\n\n参数块保持原样（旧版 MrlEditor 就是这么做的）。"
                   "想要真正的卡通参数块，勾上「完整转换」。"
                   % (done, label, name_hash,
                      ("\n失败 %d 个" % failed) if failed else "") + why)
        messagebox.showinfo("家族已切换", msg)

    bar = ttk.Frame(root, padding=(6, 2))
    bar.pack(fill="x")
    if initial_data is None:
        ttk.Button(bar, text="打开 .mrl", command=do_open).pack(side="left")
    ttk.Button(bar, text="导出 MRL…" if initial_data is not None else "另存为",
               command=do_save).pack(side="left", padx=4)
    ttk.Button(bar, text="导出字段CSV", command=do_dump).pack(side="left", padx=4)
    ttk.Button(bar, text="网格 → 材质…", command=do_meshmap).pack(side="left", padx=4)
    ttk.Button(bar, text="＋ 复制材质", command=do_add_material).pack(side="left", padx=4)
    def do_rename_material():
        f = state["file"]
        if not f:
            messagebox.showinfo("材质改名", "先打开一个 .mrl")
            return
        sel = mat_list.curselection()
        if not sel:
            messagebox.showinfo("材质改名", "先选中一个材质")
            return
        i0 = sel[0]
        cur = name_of_hash(f.materials[i0].param_hash) or ""
        nm = _ask_string("材质改名",
                         "新材质名（要和 .mod 里的材质名一致，游戏里才认）：",
                         initial=cur or ("mat_%d" % i0))
        if not nm:
            return
        try:
            f.set_material_name(i0, nm.strip())
        except Exception as exc:
            messagebox.showerror("材质改名", str(exc))
            return
        _refresh_list()
        mat_list.selection_clear(0, "end")
        mat_list.selection_set(i0)
        _refresh_detail()
        status_lbl.config(text="材质 %d 已改名为「%s」"
                               % (i0, nm.strip()), foreground="#2d6cdf")

    ttk.Button(bar, text="材质改名…", command=do_rename_material).pack(side="left", padx=4)

    def do_del_material():
        f = state["file"]
        sel = mat_list.curselection()
        if not f or not sel:
            messagebox.showinfo("删除材质", "先选中要删除的材质")
            return
        idx = sel[0]
        if len(f.materials) <= 1:
            messagebox.showinfo("删除材质", "至少要留一条材质")
            return
        if not messagebox.askyesno(
                "删除材质",
                "删除材质 %d？\n\n注意：如果 .mod 里有网格正用着它，\n"
                "删掉后那些网格会没有材质（游戏里不显示）。\n"
                "可以先在「网格 → 材质」里把网格改到别的材质。" % idx):
            return
        try:
            left = f.delete_material(idx)
        except Exception as exc:
            messagebox.showerror("删除材质", str(exc))
            return
        _refresh_list()
        if left:
            mat_list.selection_set(0)
            _refresh_detail()
        status_lbl.config(text="已删除材质 %d，剩 %d 条（记得另存）" % (idx, left),
                          foreground="#c00000")

    def do_uv_flow():
        f = state["file"]
        sel = mat_list.curselection()
        if not f or not sel:
            messagebox.showinfo("UV 流动", "先选中一个材质")
            return
        win2 = tk.Toplevel(root)
        _tops.append(win2)
        frm2 = ttk.Frame(win2, padding=10)
        win2.after(30, lambda w=win2: paint(w))
        frm2.pack(fill="both", expand=True)

        dir_var = tk.StringVar(value="V 向下（最常用）")
        ttk.Label(frm2, text="方向").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Combobox(frm2, textvariable=dir_var, state="readonly", width=22,
                     values=["V 向下（最常用）", "V 向上", "U 向右", "U 向左",
                             "斜向 ↘", "斜向 ↖"]).grid(row=0, column=1, sticky="w")

        ttk.Label(frm2, text="流动距离（1.0 = 一整张贴图）").grid(
            row=1, column=0, sticky="w", pady=3)
        dist_var = tk.StringVar(value="1.0")
        ttk.Entry(frm2, textvariable=dist_var, width=10).grid(row=1, column=1, sticky="w")

        ttk.Label(frm2, text="总帧数（越大越慢）").grid(row=2, column=0, sticky="w", pady=3)
        frames_var = tk.StringVar(value="200")
        ttk.Entry(frm2, textvariable=frames_var, width=10).grid(row=2, column=1, sticky="w")

        prev = ttk.Label(frm2, text="", foreground="#2d6cdf")
        prev.grid(row=3, column=0, columnspan=2, sticky="w", pady=(6, 2))

        def calc():
            try:
                dist = float(dist_var.get())
            except Exception:
                dist = 1.0
            d = dir_var.get()
            if d.startswith("V 向下"):
                du, dv = 0.0, -dist
            elif d.startswith("V 向上"):
                du, dv = 0.0, dist
            elif d.startswith("U 向右"):
                du, dv = dist, 0.0
            elif d.startswith("U 向左"):
                du, dv = -dist, 0.0
            elif "↘" in d:
                du, dv = dist, -dist
            else:
                du, dv = -dist, dist
            prev.config(text="U 位移 %.3f ／ V 位移 %.3f ／ %s 帧"
                             % (du, dv, frames_var.get()))
            return du, dv

        def do_calc(*_a):
            calc()

        for _var in (dir_var, dist_var, frames_var):
            try:
                _var.trace_add("write", do_calc)
            except Exception:
                _var.trace("w", do_calc)
        do_calc()

        def apply():
            du, dv = calc()
            try:
                frames = max(2, int(float(frames_var.get())))
            except Exception:
                frames = 200
            try:
                n = f.set_uv_flow(sel[0], du, dv, frames)
            except Exception as exc:
                messagebox.showerror("UV 流动", str(exc))
                return
            _refresh_list()
            mat_list.selection_clear(0, tk.END)
            mat_list.selection_set(sel[0])
            _refresh_detail()
            status_lbl.config(text="材质 %d 已加 UV 流动（U%+.2f V%+.2f / %d 帧 / %d 字节）"
                              % (sel[0], du, dv, frames, n), foreground="#008800")
            win2.destroy()

        bb = ttk.Frame(frm2)
        bb.grid(row=4, column=0, columnspan=2, sticky="e", pady=(8, 0))
        ttk.Button(bb, text="应用", command=apply).pack(side="left")
        ttk.Button(bb, text="取消", command=win2.destroy).pack(side="left", padx=6)

    ttk.Button(bar, text="－ 删除材质", command=do_del_material).pack(side="left", padx=4)

    def do_uv_drag():
        f = state["file"]
        sel = mat_list.curselection()
        if not f or not sel:
            messagebox.showinfo("UV 拖拽", "先选中一个材质")
            return
        mi = sel[0]
        win3 = tk.Toplevel(root)
        _tops.append(win3)
        frm3 = ttk.Frame(win3, padding=8)
        win3.after(30, lambda w=win3: paint(w))
        frm3.pack(fill="both", expand=True)

        tex_bytes = None
        tex_name = ""
        try:
            slot = f.material_tex_slot(mi)
            if TEX_PROVIDER and 1 <= slot <= len(f.textures):
                tex_name = f.textures[slot - 1]['name']
                tex_bytes = TEX_PROVIDER(tex_name)
        except Exception:
            tex_bytes = None

        photo = None
        tex_src = None
        if tex_bytes:
            try:
                import texview
                tex_src = texview.decode_preview(tex_bytes, 320)
                photo = texview.photo_image(win3, tex_bytes, 320)
            except Exception as exc:
                print("贴图解码失败:", exc)
                photo = None

        cw = ch = 320
        canvas = tk.Canvas(frm3, width=cw, height=ch, bg="#2b2b2b",
                           highlightthickness=1, highlightbackground="#555")
        canvas.grid(row=0, column=0, rowspan=6, padx=(0, 10))
        if photo is not None:
            canvas.create_image(0, 0, image=photo, anchor="nw")
            win3._uv_photo = photo
        else:
            for i in range(0, cw, 16):
                for j in range(0, ch, 16):
                    if ((i // 16) + (j // 16)) % 2 == 0:
                        canvas.create_rectangle(i, j, i + 16, j + 16,
                                                fill="#555", outline="")
            canvas.create_text(cw // 2, 12, text="（没有贴图预览，用棋盘格代替）",
                               fill="#ddd", font=("", 9))

        info3 = ttk.Label(frm3, text="在图上按住左键拖动 = 挪 UV" +
                                    ("　底图: %s" % tex_name if tex_name else ""),
                          foreground="#666")
        info3.grid(row=0, column=1, sticky="w")
        off_lbl = ttk.Label(frm3, text="U = 0.000   V = 0.000",
                            foreground="#2d6cdf")
        off_lbl.grid(row=1, column=1, sticky="w", pady=2)

        frame_var = tk.StringVar(value="0")
        row_f = ttk.Frame(frm3)
        row_f.grid(row=2, column=1, sticky="w", pady=2)
        ttk.Label(row_f, text="帧号").pack(side="left")
        ttk.Entry(row_f, textvariable=frame_var, width=8).pack(side="left", padx=4)

        keys = []
        lst = tk.Listbox(frm3, height=6, width=34)
        lst.grid(row=3, column=1, sticky="we", pady=4)

        cur = {"u": 0.0, "v": 0.0, "drag": None}

        def redraw():
            off_lbl.config(text="U = %+.3f   V = %+.3f" % (cur["u"], cur["v"]))

        def on_down(ev):
            cur["drag"] = (ev.x, ev.y, cur["u"], cur["v"])

        def on_move(ev):
            if not cur["drag"]:
                return
            x0, y0, u0, v0 = cur["drag"]
            du = (ev.x - x0) / float(cw)
            dv = (ev.y - y0) / float(ch)
            cur["u"] = round(u0 + du, 4)
            cur["v"] = round(v0 + dv, 4)
            redraw()

        def on_up(_ev):
            cur["drag"] = None

        canvas.bind("<ButtonPress-1>", on_down)
        canvas.bind("<B1-Motion>", on_move)
        canvas.bind("<ButtonRelease-1>", on_up)

        def key_it():
            try:
                fr = int(float(frame_var.get()))
            except Exception:
                fr = 0
            keys.append((fr, cur["u"], cur["v"]))
            keys.sort(key=lambda k: k[0])
            lst.delete(0, tk.END)
            for k in keys:
                lst.insert(tk.END, "帧 %-5d U%+.3f V%+.3f" % k)
            frame_var.set(str(fr + 30))

        def reset():
            keys.clear()
            lst.delete(0, tk.END)
            cur["u"] = cur["v"] = 0.0
            redraw()

        def apply():
            if len(keys) < 2:
                messagebox.showinfo("UV 拖拽", "至少要 K 两个关键帧（不同帧号）")
                return
            try:
                n = f.set_uv_keys(mi, keys)
            except Exception as exc:
                messagebox.showerror("UV 拖拽", str(exc))
                return
            _refresh_list()
            mat_list.selection_clear(0, tk.END)
            mat_list.selection_set(mi)
            _refresh_detail()
            status_lbl.config(text="材质 %d 已按 %d 个关键帧生成 UV 动画（%d 字节）"
                              % (mi, len(keys), n), foreground="#008800")
            win3.destroy()

        bb3 = ttk.Frame(frm3)
        bb3.grid(row=4, column=1, sticky="we", pady=4)
        ttk.Button(bb3, text="K 一帧", command=key_it).pack(side="left")
        ttk.Button(bb3, text="清空", command=reset).pack(side="left", padx=6)
        ttk.Button(bb3, text="生成动画", command=apply).pack(side="left")
        ttk.Button(bb3, text="关闭", command=win3.destroy).pack(side="right")

    def do_repair_anim():
        f = state["file"]
        if not f:
            return
        n = f.repair_anim()
        _refresh_list()
        status_lbl.config(text=("已清掉 %d 个越界动画块" % n) if n else "没有发现越界动画块",
                          foreground="#2d6cdf")

    ttk.Button(bar, text="修复动画偏移", command=do_repair_anim).pack(side="left", padx=4)

    def do_write_arc():
        f = state["file"]
        if not f:
            messagebox.showinfo("写回 arc", "先打开一个 .mrl")
            return
        p = filedialog.askopenfilename(
            title="选择要写入的 .arc", filetypes=[("MT Framework arc", "*.arc"),
                                                  ("所有文件", "*.*")])
        if not p:
            return
        try:
            cur = open(p, "rb").read()
        except Exception as exc:
            messagebox.showerror("写回 arc", str(exc))
            return
        try:
            new = arc_replace_body(cur, bytes(f.patch_bytes()), b"MRL\x00")
        except Exception as exc:
            messagebox.showerror("写回失败", str(exc))
            return
        _mode = globals().get('BACKUP_MODE', 'single')
        if _mode == 'none':
            bak = None
        elif _mode == 'stamp':
            bak = p + ".bak_" + time.strftime("%Y%m%d_%H%M%S")
        else:
            bak = p + ".bak"
        try:
            if bak:
                shutil.copyfile(p, bak)
            open(p, "wb").write(new)
        except Exception as exc:
            messagebox.showerror("写回失败", str(exc))
            return
        bad = arc_check_flags(new)
        status_lbl.config(text="已写回 %s（%d 字节），备份 %s%s"
                          % (os.path.basename(p), len(new), (os.path.basename(bak) if bak else '（未备份）'),
                             "" if not bad else "，⚠ %d 条压缩位仍不一致" % len(bad)),
                          foreground="#008800" if not bad else "#c00000")
        messagebox.showinfo("写回 arc",
                            "已写入 %s\n备份：%s\n\n压缩位检查：%s"
                            % (os.path.basename(p), (os.path.basename(bak) if bak else '（未备份）'),
                               "全部正确" if not bad else "有 %d 条不一致" % len(bad)))

    if not _embed:
        ttk.Button(bar, text="写回 arc…", command=do_write_arc).pack(side="left", padx=4)

    status = ttk.Frame(root)
    status.pack(fill="x", side="bottom")
    status_lbl = ttk.Label(status, text="就绪 —— 用「打开 .mrl」载入材质文件",
                           style="Status.TLabel", anchor="w", padding=(10, 3))
    status_lbl.pack(fill="x")

    if initial_data is not None or (initial and os.path.isfile(initial)):
        try:
            f = MrlFile(path=initial, data=initial_data)
            state["file"] = f
            globals()['ACTIVE_FILE'] = f
            lbl.config(text="%s   (%d 材质 / %d 贴图)" % (
                initial, f.mat_count, f.tex_count))
            _refresh_list(); _refresh_tex()
            if f.materials:
                mat_list.selection_set(0); _refresh_detail()
        except Exception as exc:
            messagebox.showerror("打开失败", str(exc))

    if UI_TEST:

        root.update_idletasks()
        root.update()
        print("   DPI: 屏幕 %dx%d  tk scaling %.3f  窗口 %dx%d"
              % (root.winfo_screenwidth(), root.winfo_screenheight(),
                 float(root.tk.call("tk", "scaling")),
                 root.winfo_width(), root.winfo_height()))
        n_entry = sum(1 for w in _walk(root) if isinstance(w, tk.Entry))
        n_label = sum(1 for w in _walk(root) if isinstance(w, ttk.Label))
        n_slot = len(PARAM_SLOTS)
        print("UI TEST: 控件树构建成功")
        print("   Entry %d 个 (参数表 %d 槽位 / %d 个 float 输入框)"
              % (n_entry, n_slot, sum(p[1] for p in PARAM_SLOTS)))
        print("   Label %d 个" % n_label)
        if state.get("lib_opener"):
            _w = state["lib_opener"]()
            root.update_idletasks()
            print("   动画库窗口: %s（%d 行，应为内置预设）"
                  % (getattr(_w, "title", lambda: "?")(),
                     len(state["lib_tv"].get_children()) if state.get("lib_tv") else -1))
            _w.destroy()
        print("   参数框[0..5] = %s" % [float_vars[i].get() for i in range(min(6, len(float_vars)))])
        f = state.get("file")
        if f and f.materials:
            print("   已载入 %d 个材质" % len(f.materials))
            slots = f.list_params(0)
            print("   材质 0 可编辑槽位 %d 个: %s"
                  % (len(slots), ", ".join(s["slot"] for s in slots)))
            for _i in range(len(f.materials)):
                mat_list.selection_clear(0, tk.END)
                mat_list.selection_set(_i)
                _refresh_detail()
                _lines = [anim_info.cget("text")]
                print("   材质 %d 动画区: %s"
                      % (_i, _lines[0] if _lines else "(空)"))
            ui_fit = True
            _tm = os.environ.get("MHGU_TEST_MOD")
            if _tm:
                _res = _show_meshmap(_tm)
                if _res:
                    _w, _tv = _res
                    _w.update_idletasks()
                    _ww, _wh = _w.winfo_width(), _w.winfo_height()
                    _rw, _rh = _w.winfo_reqwidth(), _w.winfo_reqheight()
                    _kids = [c for c in _w.winfo_children()]
                    _over = [c.winfo_class() for c in _kids
                             if c.winfo_ismapped()
                             and c.winfo_x() + c.winfo_width() > _ww + 1]
                    print("   网格 → 材质 窗口: %d 行, 实际 %dx%d, 需要 %dx%d, 超出控件 %s"
                          % (len(_tv.get_children()), _ww, _wh, _rw, _rh, _over or "无"))
                    ui_fit = (_ww >= _rw - 2) and not _over
                    root.update_idletasks()
                    _w.destroy()
            _addname = os.environ.get("MHGU_UITEST_ADD")
            if _addname:
                _n0 = len(state["file"].materials)
                os.environ["MHGU_TEST_ANSWER"] = _addname
                try:
                    do_add_material()
                finally:
                    os.environ.pop("MHGU_TEST_ANSWER", None)
                _n1 = len(state["file"].materials)
                print("   复制材质: %d -> %d 个（新名字 %s）" % (_n0, _n1, _addname))
                ok_add = (_n1 == _n0 + 1)
            else:
                ok_add = True
        ok = (n_entry >= sum(p[1] for p in PARAM_SLOTS)) and ok_add and ui_fit
        print("UI TEST 结果: %s" % ("通过 OK" if ok else "*** 参数输入框数量不足 ***"))
        root.destroy()
        return 0 if ok else 1
    _automesh = os.environ.get('MHGU_AUTOMESH')
    if _automesh and os.path.isfile(_automesh):
        root.after(600, lambda: _show_meshmap(_automesh))

    if not _embed:
        root.mainloop()
    else:
        return lambda: state['file']

def _walk(w):
    yield w
    for c in w.winfo_children():
        for x in _walk(c):
            yield x

UI_TEST = False

def fit_window(win, min_w=820, min_h=420, slack_w=0.94, slack_h=0.92):
    try:
        win.update_idletasks()
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        need_w = max(win.winfo_reqwidth() + 24, min_w)
        need_h = max(win.winfo_reqheight() + 24, min_h)
        w = min(need_w, int(sw * slack_w))
        h = min(need_h, int(sh * slack_h))
        win.geometry("%dx%d" % (w, h))
        win.minsize(w, min(h, int(sh * slack_h)))
        if need_w > w:
            print("NOTE: 窗口需要 %d 像素宽，屏幕只能给 %d" % (need_w, w))
    except Exception:
        pass

def _ask_string(title, prompt, initial=""):
    auto = os.environ.get("MHGU_TEST_ANSWER")
    if auto is not None:
        return auto
    from tkinter import simpledialog
    return simpledialog.askstring(title, prompt, initialvalue=initial)

def gui_smoketest():
    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    f = tk.Frame(root)
    tk.Button(f, text="x").pack()
    tk.Listbox(f).pack()
    tk.Entry(f).pack()
    root.update()
    root.destroy()
    print("GUI SMOKETEST: tkinter OK")

if __name__ == "__main__":
    args = [a for a in sys.argv[1:]]
    if "--selftest" in args:
        args.remove("--selftest")
        DIRP = args[0] if args else os.curdir
        import glob
        files = sorted(glob.glob(os.path.join(DIRP, "*.mrl")))
        if not files:
            sys.exit("用法: python MrlEditor.py --selftest <含 .mrl 样本的目录>")
        ok = selftest(files)
        sys.exit(0 if ok else 1)
    elif "--apply-family" in args:
        args.remove("--apply-family")
        if len(args) < 2:
            print("用法: python MrlEditor.py --apply-family <文件夹> <家族> [选项]")
            print("      家族: 序号(0起) / 名字(如 卡通 / 标准) / 0x十六进制")
            print("      选项: --dry-run 只预览不写; --no-backup 不生成 .bak; --no-recursive 不递归")
            print("\n可选家族:")
            for i, (nm, h) in enumerate(FAMILY_PRESETS):
                print("   [%d] %-24s 0x%08X" % (i, nm, h))
            sys.exit(2)
        folder = args[0]
        try:
            nh = resolve_family(args[1])
        except ValueError as e:
            print("错误:", e)
            sys.exit(2)
        dry = "--dry-run" in args
        nobak = "--no-backup" in args
        norec = "--no-recursive" in args
        print("批量应用 shader 家族: %s" % folder)
        print("  目标 nameHash = 0x%08X%s%s%s" % (
            nh, "  [预览模式]" if dry else "",
            "  [不备份]" if nobak else "  [自动 .bak 备份]",
            "  [不递归]" if norec else ""))
        nf, nm, skip = batch_apply_family(
            folder, nh, recursive=not norec, dry_run=dry, backup=not nobak)
        print("\n完成: 改动 %d 个文件 / %d 份材质, 跳过 %d 个" % (nf, nm, skip))
    elif "--texture" in args:

        args.remove("--texture")
        if len(args) < 3:
            print("用法: python MrlEditor.py --texture <文件.mrl> <贴图序号 1起>"
                  " <新路径> [输出.mrl]")
            print("例:   python MrlEditor.py --texture f_body620.mrl 1 "
                  "\"player\\mod\\common\\f_skin_BM\" out.mrl")
            sys.exit(2)
        _src, _ti, _path = args[0], int(args[1]) - 1, args[2]
        if _ti < 0:
            print("错误: 贴图序号从 1 开始")
            sys.exit(1)
        _out = args[3] if len(args) > 3 else (
            os.path.splitext(_src)[0] + ".tex.mrl")
        _f = MrlFile(_src)
        _old = _f.textures[_ti]["name"]
        _f.set_texture_name(_ti, _path)
        _f.save(_out)
        print("贴图 %d: %s" % (_ti + 1, _old))
        print("     -> %s" % _path)
        print("已写入:", _out)
    elif "--texbind" in args:

        args.remove("--texbind")
        if len(args) < 3:
            print("用法: python MrlEditor.py --texbind <文件.mrl> <材质下标> <槽号1起> [输出.mrl]")
            print("说明: 修改材质基础贴图命令的 1 基槽号，0 表示取消引用。")
            sys.exit(2)
        _src, _idx, _slot = args[0], int(args[1]), int(args[2])
        _out = args[3] if len(args) > 3 else (
            os.path.splitext(_src)[0] + ".texbind.mrl")
        _f = MrlFile(_src)
        _old = _f.material_tex_slot(_idx)
        try:
            _f.set_material_tex_slot(_idx, _slot)
        except ValueError as e:
            print("错误:", e)
            sys.exit(1)
        _f.save(_out)
        print("材质 %d: 贴图槽 %d -> %d" % (_idx, _old, _slot))
        print("已写入:", _out)
    elif "--params" in args:

        args.remove("--params")
        if not args:
            print("用法: python MrlEditor.py --params <文件.mrl> [材质下标]")
            sys.exit(2)
        src = args[0]
        idx = int(args[1]) if len(args) > 1 else 0
        f = MrlFile(src)
        print("%s: %d 材质 / %d 贴图" % (src, f.mat_count, f.tex_count))
        print("材质 %d: nameHash=0x%08X 参数块 %d 字节 / %d float"
              % (idx, f.materials[idx].name_hash, f.materials[idx].size,
                 len(f.materials[idx].floats)))
        print("\n%-14s %-6s %-8s %-8s %-30s %s"
              % ("槽位", "下标", "类型", "游戏内", "当前值", "范围 / 证据"))
        for s in f.list_params(idx, only_variable=False):
            print("%-14s [%3d]x%d %-8s %-8d %-30s [%.2f, %.2f]  %s"
                  % (s["slot"], s["start"], s["count"], s["kind"], s["game_distinct"],
                     str([round(v, 3) for v in s["values"]]), s["min"], s["max"],
                     s["evidence"][:52]))
    elif "--set" in args:

        args.remove("--set")
        if len(args) < 4:
            print("用法: python MrlEditor.py --set <文件.mrl> <材质下标> <槽位名或下标>"
                  " <值[,值,值]> [输出.mrl]")
            print("例:   python MrlEditor.py --set f_body001.mrl 0 颜色A 1,0.5,0.2 out.mrl")
            sys.exit(2)
        src, idx, slot, val = args[0], int(args[1]), args[2], args[3]
        out = args[4] if len(args) > 4 else None
        vals = [float(x) for x in val.split(",")]
        f = MrlFile(src)
        before = f.list_params(idx, only_variable=False)
        got = f.set_param(idx, slot, vals)
        after = f.list_params(idx, only_variable=False)
        b = [s for s in before if str(s["start"]) == str(slot) or s["slot"] == slot]
        a = [s for s in after if str(s["start"]) == str(slot) or s["slot"] == slot]
        if b and a:
            print("槽位 %s [%d]x%d: %s -> %s"
                  % (a[0]["slot"], a[0]["start"], a[0]["count"],
                     [round(v, 4) for v in b[0]["values"]],
                     [round(v, 4) for v in a[0]["values"]]))
        n = f.save(out)
        print("已写入 %s (%d 字节)" % (out or src, n))
    elif "--familyinfo" in args:
        args.remove("--familyinfo")
        if not args:
            print("用法: python MrlEditor.py --familyinfo <文件.mrl>")
            sys.exit(2)
        f = MrlFile(args[0])
        for x in f.family_info():
            print("材质 %d: nameHash=0x%08X 参数块 %d 字节 (%d float)  档案=%s 布局变体 %d 种"
                  % (x["index"], x["name_hash"], x["size"], x["nfloat"],
                     "有" if x["known"] else "无", x["layout_variants"]))
            if x["known"]:
                print("        flag 实际 0x%03X / 档案 0x%03X   块大小 实际 %d / 档案 %d  -> %s"
                      % (x["flag_actual"], x["flag_expected"], x["size"],
                         x["block_expected"],
                         "精确命中 OK" if x["exact_layout"] else "用同家族其它布局的档案"))
    elif "--cfamily" in args:

        args.remove("--cfamily")
        if len(args) < 3:
            print("用法: python MrlEditor.py --cfamily <文件.mrl> <材质下标> "
                  "<目标家族 0x...或序号> [输出.mrl]")
            sys.exit(2)
        src, idx, fam = args[0], int(args[1]), resolve_family(args[2])
        out = args[3] if len(args) > 3 else None
        f = MrlFile(src)
        n = f.convert_family_full(idx, fam)
        print("已完整转换为 0x%08X, 文件 %d 字节" % (fam, n))
        for x in f.family_info():
            print("   材质 %d: nameHash=0x%08X 块 %d 字节 flag 0x%03X"
                  % (x["index"], x["name_hash"], x["size"], x["flag_actual"]))
        if out:
            f.save(out)
            print("已写出 %s" % out)
    elif "--scan" in args:
        args.remove("--scan")
        if not args:
            print("用法: python MrlEditor.py --scan <文件夹>")
            sys.exit(2)
        files, total, by_h0 = scan_folder(args[0])
        print("扫描到 %d 个 .mrl, 共 %d 份材质" % (len(files), total))
        print("\n描述表第一个 dword (shader/类型哈希) 的分布:")
        for h, who in sorted(by_h0.items(), key=lambda kv: -len(kv[1])):
            print("  0x%08X  x%-4d  例: %s" % (h, len(who), ", ".join(who[:4])))
    elif "--catalog" in args:
        args.remove("--catalog")
        if not args:
            print("用法: python MrlEditor.py --catalog <文件夹> [输出.csv]")
            sys.exit(2)
        folder = args[0]
        out = args[1] if len(args) > 1 else None
        files, total, by_sig = catalog_shaders(folder, out_csv=out)
        print("扫描到 %d 个 .mrl, 共 %d 份材质, %d 种 shader 签名\n" % (
            len(files), total, len(by_sig)))
        for sig, who in sorted(by_sig.items(), key=lambda kv: -len(kv[1])):
            print("  nameHash=%08X  extra=%s  x%-4d  例: %s" % (
                sig[0], " ".join("%08X" % h for h in sig[1]),
                len(who), "; ".join(who[:4])))
    elif "--dump" in args:
        args.remove("--dump")
        if not args:
            print("用法: python MrlEditor.py --dump 文件.mrl [输出.csv]")
            sys.exit(2)
        src = args[0]
        out = args[1] if len(args) > 1 else None
        rows = dump_fields(src, out)
        for r in rows:
            print("%-16s %-8s %-12s %s" % r)
        print("共 %d 项" % len(rows))
    elif "--normalmap" in args:

        args.remove("--normalmap")
        if len(args) < 3:
            print("用法: --normalmap <文件.mrl> <材质下标> <贴图路径> [输出] [槽位=0]")
            sys.exit(2)
        src, mi, nmp = args[0], int(args[1]), args[2]
        dst = args[3] if len(args) > 3 else None
        slot = int(args[4]) if len(args) > 4 else 0
        raw = open(src, "rb").read()
        f = MrlFile(data=raw)
        before = f.materials[mi]
        print("源文件 %d 字节, 材质 %d 个, 贴图 %d 个" % (len(raw), len(f.materials), len(f.textures)))
        print("  材质 %d: flag=0x%03X (%s) 参数块 %d 字节, 原来 %d 张同族贴图"
              % (mi, before.flag, before.level_name(), before.size, len(f.textures)))
        out = f.enable_normal_map(mi, nmp, level=4, nm_slot=slot)
        g = MrlFile(data=out)
        after = g.materials[mi]
        print("\n开启法线贴图后:")
        print("  flag 0x%03X -> 0x%03X (%s)" % (before.flag, after.flag, after.level_name()))
        print("  参数块 %d -> %d 字节 (%d -> %d float)"
              % (before.size, after.size, before.nfloat, after.nfloat))
        print("  贴图 %d -> %d 个:" % (len(f.textures), len(g.textures)))
        for t in g.textures:
            mark = "  <== 新加的法线贴图" if t["name"] == nmp else ""
            print("     [%d] %s%s" % (t["index"] + 1, t["name"], mark))
        print("  文件 %d -> %d 字节" % (len(raw), len(out)))
        if dst:
            with open(dst, "wb") as fh:
                fh.write(out)
            print("已写出 %s" % dst)
        sys.exit(0)
    elif "--anim" in args:
        args.remove("--anim")
        mfx = None
        if "--mfx" in args:
            i = args.index("--mfx")
            mfx = args[i + 1] if i + 1 < len(args) else None
            del args[i:i + 2]
        if not args:
            print("用法: python MrlEditor.py --anim <文件.mrl> [材质下标] [--mfx AppShaderPackage.mfx]")
            sys.exit(2)
        path = args[0]
        only = int(args[1]) if len(args) > 1 else None
        f = MrlFile(path)
        if not mfx:
            mfx = find_mfx(path)
        print("shader 包: %s" % (mfx or '（没找到，变量名显示成数字）'))
        n_anim = 0
        for m in f.materials:
            if only is not None and m.index != only:
                continue
            if not m.anim_size:
                continue
            blk = bytes(f.raw[m.anim_off:m.anim_off + m.anim_size])
            entries = parse_anim_block(blk)
            n_anim += len(entries)
            print("\n材质 %d  名字哈希 0x%08X  动画块 %d 字节 @0x%X  %d 段"
                  % (m.index, m.name_hash, m.anim_size, m.anim_off, len(entries)))
            for e in entries:
                print("  %-14s 帧数 %-3d flags %08X  cb %s"
                      % (anim_name_of(e['name']), e['frames'], e['flags'],
                         [anim_track_label(mfx, c, 0)[0] for c in e['cbs']]))
                for t in e['tracks']:
                    cb, var = anim_track_label(mfx, t['cb'], t['var'])
                    print("      %s.%s  kind %02X  %d 帧  keys %s"
                          % (cb, var, t['kind'], len(t['keys']),
                             [(k[0],) + tuple(round(x, 3) for x in k[1:])
                              for k in t['keys']]))
        if not n_anim:
            print("这个 .mrl 里没有材质动画（所有材质的 w12/w14 都是 0）")
        sys.exit(0)

    elif "--anim-copy" in args:
        args.remove("--anim-copy")
        if len(args) < 3:
            print("用法: python MrlEditor.py --anim-copy <文件.mrl> <源材质> <目标材质> [输出.mrl]")
            sys.exit(2)
        path, si, di = args[0], int(args[1]), int(args[2])
        dst = args[3] if len(args) > 3 else None
        f = MrlFile(path)
        n = f.copy_animation(si, di)
        print("已把材质 %d 的动画块复制给材质 %d（文件 %d 字节）" % (si, di, n))
        g = MrlFile(data=f.patch_bytes())
        m = g.materials[di]
        print("  材质 %d: 动画块 %d 字节 @0x%X" % (di, m.anim_size, m.anim_off))
        if dst:
            with open(dst, "wb") as fh:
                fh.write(f.patch_bytes())
            print("已写出 %s" % dst)
        sys.exit(0)

    elif "--anim-import" in args:
        args.remove("--anim-import")
        if len(args) < 4:
            print("用法: python MrlEditor.py --anim-import <源.mrl> <源材质> "
                  "<目标.mrl> <目标材质/all> [输出.mrl]")
            sys.exit(2)
        src_mrl, si, dst_mrl = args[0], int(args[1]), args[2]
        targets = args[3]
        out = args[4] if len(args) > 4 else None
        s = MrlFile(src_mrl)
        d = MrlFile(dst_mrl)
        idxs = (list(range(len(d.materials))) if targets.lower() == "all"
                else [int(x) for x in targets.split(",") if x.strip()])
        n = d.copy_animation_from(s, si, idxs)
        print("已把 %s 材质 %d 的动画块（%d 字节）复制给 %d 个材质"
              % (os.path.basename(src_mrl), si, s.materials[si].anim_size, n))
        for i in idxs:
            m = d.materials[i]
            print("   材质 %d: 动画 %d 字节 @0x%X" % (i, m.anim_size, m.anim_off))
        if out:
            d.save(out)
            print("已写出 %s（%d 字节）" % (out, len(d.raw)))
        sys.exit(0)

    elif "--anim-speed" in args:
        args.remove("--anim-speed")
        if len(args) < 3:
            print("用法: --anim-speed <文件.mrl> <材质下标|all> <倍速> [输出.mrl]")
            sys.exit(2)
        src, which, sp = args[0], args[1], float(args[2])
        out = args[3] if len(args) > 3 else None
        f = MrlFile(src)
        idxs = (list(range(len(f.materials))) if which.lower() == "all"
                else [int(x) for x in which.split(",") if x.strip()])
        for i in idxs:
            m = f.materials[i]
            if not m.anim_size:
                continue
            ents = parse_anim_block(bytes(f.raw[m.anim_off:m.anim_off + m.anim_size]))
            if not ents:
                continue
            anim_set_speed(ents[0], sp)
            f.set_animation(i, serialize_anim_block(ents))
            print("材质 %d -> %d 帧 (×%g)" % (i, ents[0]["frames"], sp))
        if out:
            f.save(out)
            print("已写出", out)
        sys.exit(0)

    elif "--mat-template" in args:
        args.remove("--mat-template")
        if len(args) < 2:
            print("用法: --mat-template <文件.mrl> <材质下标|all> [输出.mrl] [模板序号]")
            print("模板: " + ", ".join("%d=%s" % (i, m["name"])
                                       for i, m in enumerate(MAT_TEMPLATES)))
            sys.exit(2)
        src, which = args[0], args[1]
        out = args[2] if len(args) > 2 else None
        ti = int(args[3]) if len(args) > 3 else 0
        f = MrlFile(src)
        blob = base64.b64decode(MAT_TEMPLATES[ti]["blob"])
        idxs = (list(range(len(f.materials))) if which.lower() == "all"
                else [int(x) for x in which.split(",") if x.strip()])
        for i in idxs:
            f.apply_material_template(i, blob)
        print("已套用「%s」到 %d 个材质" % (MAT_TEMPLATES[ti]["name"], len(idxs)))
        if out:
            f.save(out)
            print("已写出", out)
        sys.exit(0)

    elif "--scan-anims" in args:
        args.remove("--scan-anims")
        if not args:
            print("用法: --scan-anims <arc根目录> [输出.json]")
            sys.exit(2)
        root = args[0]
        out = args[1] if len(args) > 1 else None
        recs = scan_animation_library(root, progress=lambda s: print("  " + s))
        print("共 %d 条动画" % len(recs))
        if out:
            import json as _json
            with open(out, "w", encoding="utf-8") as fh:
                _json.dump(recs, fh, ensure_ascii=False)
            print("已写出", out)
        sys.exit(0)

    elif "--anim-import-arc" in args:
        args.remove("--anim-import-arc")
        if len(args) < 4:
            print("用法: --anim-import-arc <源.arc> <源材质> <目标.mrl> <目标材质|all> [输出.mrl]")
            sys.exit(2)
        src_arc, si, dst_mrl = args[0], int(args[1]), args[2]
        targets = args[3]
        out = args[4] if len(args) > 4 else None
        mb = mrl_from_arc(src_arc)
        if not mb:
            print("源 arc 里没有 mrl")
            sys.exit(1)
        blk = animation_block(mb, si)
        if not blk:
            print("源材质 %d 没有动画" % si)
            sys.exit(1)
        d = MrlFile(dst_mrl)
        idxs = (list(range(len(d.materials))) if targets.lower() == "all"
                else [int(x) for x in targets.split(",") if x.strip()])
        n = d.add_animation_block(blk, idxs)
        print("把 %s 材质 %d 的动画（%d 字节）挂到 %d 个材质"
              % (os.path.basename(src_arc), si, len(blk), n))
        if out:
            d.save(out)
            print("已写出 %s" % out)
        sys.exit(0)

    elif "--check" in args:
        args.remove("--check")
        if len(args) < 2:
            print("用法: python MrlEditor.py --check <文件.mrl> <文件.mod>")
            sys.exit(2)
        mrl_path, mod_path = args[0], args[1]
        r = check_link(open(mrl_path, "rb").read(), open(mod_path, "rb").read())
        if r is None:
            print("这个 .mod 不是 MHGU(v0xD4)，跳过")
            sys.exit(1)
        print("材质名 → mrl 条目（crc32^~0）:")
        for row in r["rows"]:
            print("   [%d] %-36s %08X  %s"
                  % (row["index"], row["name"], row["hash"],
                     "OK" if row["ok"] else "缺失"))
        print("网格 → 材质: %s" % r["mesh_mats"])
        if r["missing"]:
            print("\n[X] %d 个材质名在 mrl 里找不到 —— 这些网格在游戏里不会显示:"
                  % len(r["missing"]))
            for row in r["missing"]:
                print("   %s (0x%08X)" % (row["name"], row["hash"]))
            print("   受影响网格: %s" % r["dead_meshes"])
            sys.exit(1)
        print("\n[OK] %d 个材质名全部能在 mrl 里找到" % len(r["rows"]))
        sys.exit(0)

    elif "--version" in args:
        print("MrlEditor %s (built %s)" % (__version__, __build__))
        sys.exit(0)

    elif "--guitest" in args:
        gui_smoketest()
    elif "--uitest" in args:

        args.remove("--uitest")
        src = args[0] if args else None
        if not src or not os.path.isfile(src):
            import glob as _g
            cand = sorted(_g.glob("xci_out/mrl_all/*.mrl"))
            src = cand[0] if cand else None
        print("UI TEST 载入: %s" % src)
        UI_TEST = True
        sys.exit(run_gui(src if src and os.path.isfile(src) else None) or 0)
    else:
        run_gui(args[0] if args else None)
