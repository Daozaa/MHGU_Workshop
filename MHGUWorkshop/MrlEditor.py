# -*- coding: utf-8 -*-
"""
MrlEditor —— 怪物猎人 GU / MT Framework `.mrl` 材质文件编辑器
=============================================================

独立程序 (Python 3.8+ / 仅用标准库 tkinter, 免安装第三方库)。

用法
----
    python MrlEditor.py                 # 打开图形界面
    python MrlEditor.py 文件.mrl        # 直接打开某个文件
    python MrlEditor.py --selftest      # 自检 (解析/回写/预设)
    python MrlEditor.py --anim 文件.mrl [材质] [--mfx AppShaderPackage.mfx]   # 看材质动画
    python MrlEditor.py --anim-copy 文件.mrl 源材质 目标材质 [输出.mrl]        # 复制动画块
    python MrlEditor.py --check 文件.mrl 文件.mod     # 材质名链接检查 (游戏里显示不显示)

.mrl 结构 (由 12 份实机材质逆向得到, 5 个文件全部验证)
--------------------------------------------------------
    0x00  char magic[4] "MRL\\0"
    0x04  u32 版本 (=34)
    0x08  u32 材质数
    0x0C  u32 贴图数
    0x10  u32 文件哈希
    0x14  u32 贴图区偏移
    0x18  u32 材质描述表偏移

    贴图区 (每项 76 字节): u32 哈希, u32, u32, char 名字[64]

    材质描述表 (每项 60 字节):
        +0x00 u32 名字哈希      +0x04 u32 参数集哈希 (决定用哪套 shader 参数)
        +0x08 u32 数据块大小     +0x0C..0x1C 5 个哈希
        +0x34 u32 数据块偏移

    材质数据块 (每 0x320 字节):
        前 0x154 字节 = 二进制区
        后 115 个 float = 参数区

实测结论 (重要)
----------------
* **115 个 float 在 5 个文件里几乎完全相同**, 只有 6 个会变:
    [7][8][9]   0 或 1     —— 疑似 "自发光/无光照" 开关 (三个一组)
    [79][80][81] 0 或 0.4  —— 疑似自阴影/环境遮蔽强度 (三个一组)
  其余 float 是固定默认值。
* 材质差异主要体现在 **描述表的参数集哈希** 上 (12 个材质有 12 个不同的哈希)。

因此本工具的"预设"就是一组已知的 flag 组合 + 可选的哈希替换。
**注意**: 这 6 个 float 的视觉效果我没有在游戏里逐一确认过, 只确认了
"它们是唯一会变的字段"。请先备份原文件再试。
"""

import base64
import json
import os
import struct
import sys
import zlib

__version__ = "3.10.3"
__build__ = "2026-11-14"

MAGIC = b"MRL\x00"
TEX_SZ = 76
DESC_SZ = 60
DATA_SZ = 0x320
BIN_SZ = 0x154
NFLOAT = (DATA_SZ - BIN_SZ) // 4      # 115
#: 贴图条目第 0 个 u32 的恒定值 —— 53092 个条目**全部**是它, 与槽位无关
TEX_HASH = 0x241F5DEB

#: 会变化的 float 索引
# ============================================================
# 参数槽位表
# ============================================================
#
# ★ 第五轮重大修正: 参数名**不再是推断**, 而是从 MFX 的常量缓冲定义里解出来的真名。
#
# 依据 (mrl_tool\dump_cbmaterial_full.mjs, mrl_tool\dump_all_cbs.mjs):
#   MFX 条目 [531] "CBMaterial" 定义 7 个字段, 覆盖 float[0..27], 互不重叠
#   (与该条目头部记录的字段数 0x07 吻合):
#       fDiffuseColor(3)@0  fTransparency(1)@3  fReflectiveColor(3)@4
#       fTransparencyVolume(1)@7  fUVTransform(4)@8
#       fUVTransform2(4)@16  fUVTransform3(4)@24
#   与 MRL 参数块前 28 个 float **按下标直接对应**, 已在 L2 材质上验证:
#       MRL[3] = 1.0 (72% 的材质)  -> fTransparency 不透明 ✔
#       MRL[4..6] = (1,1,1)        -> fReflectiveColor ✔
#       MRL[16..19] = MRL[24..27] = (1,0,0,1) -> UV 变换未启用时的单位值 ✔
#
# ⚠ 修正记录 (2026-11): 早期版本按"连续变化的下标会合并成一段"来猜分组, 得到
#   「颜色A = [3,4,5]」「自发光 = [7,8,9]」——**都是错的**, 它们各自横跨了两个
#   互不相关的字段 (实测 corr([7],[8]) = 0.003, corr([7],[9]) = 0.000)。
#   用户当时在游戏里看到的"=1 过曝泛光", 实际是把 fTransparencyVolume 和
#   fUVTransform 一起写坏了, 不是存在什么"自发光开关"。
#
# 列格式: (起始下标, 个数, 名字, 类型, 真实取值范围, 游戏内取值种数, 证据)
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
    # ---- float[28] 之后: MFX 里 CBMaterial 只覆盖到 27, 后面还没对上真名 ----
    (36, 3, "未命名[36..38]", "color", (0.0, 1.0), 74,
     "游戏里会变 (1.0/0.9/0.8), 但尚未在 MFX 里对上名字"),
    (63, 3, "未命名[63..65]", "color", (0.0, 1.0), 91, "同上 (0.5/0.2/0.6)"),
    (76, 3, "未命名[76..78]", "color", (0.0, 1.0), 3, "同上 (1/0/0.7)"),
    (79, 3, "未命名[79..81]", "color", (0.0, 1.0), 72,
     "同上 (0.4/0/0.2); 你之前验证过 =0 后仍有自阴影, 所以不是自阴影开关"),
    (82, 1, "未命名[82]", "scalar", (0.0, 100.0), 14, "同上 (16/0.1/100)"),
    (83, 3, "未命名[83..85]", "color", (0.0, 1.0), 130, "同上 (0/0.5/1)"),
]

#: 真名所对应的 flag 等级。CBMaterial 的字段布局只在这个等级上验证过。
#: 实测 (locate_cb_joint.mjs, 各等级 4000~6000 个样本, 四个语义锚点全中率):
#:     L1 (111 float): 最佳偏移 S=4, 但锚点只中 2/4 -> 布局不同
#:     L2 (115 float): 最佳偏移 S=0, 四锚点全中 72.6%  ✔ 就是这个
#:     L4 (123 float): 最佳偏移 S=8, 锚点只中 2/4 -> 布局不同
#: 原因: 等级本身就是"着色器排列", 不同排列的材质常量缓冲布局不同。
PARAM_SLOTS_LEVEL = 2

#: 老名字, 保留兼容 (⚠ 这两个定义是错的, 仅为不破坏旧调用而留着)
IDX_UNLIT = (7, 8, 9)
IDX_SHADOW = (79, 80, 81)


def slot_names_reliable(flag):
    """该材质的参数槽位名是否可信 (只对 PARAM_SLOTS_LEVEL 成立)."""
    return ((flag & 0xF00) == 0x300) and (((flag & 0x0F0) >> 4) == PARAM_SLOTS_LEVEL)



# ============================================================
# 解析 / 回写
# ============================================================


# ---------------- 统一配色 ----------------
PALETTE = dict(bg="#1f1f24", panel="#26262c", fg="#e6e6ea",
               field="#33333a", sel="#4b3a78", dim="#9aa0aa")


def set_palette(pal):
    """由工坊/主题切换调用。"""
    if pal:
        for k in ("bg", "panel", "fg", "field", "sel"):
            if k in pal and pal[k]:
                PALETTE[k] = pal[k]


def paint(widget):
    """把 tk.* 控件（tk 没有全局样式）刷成深色。ttk 交给全局 style。"""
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




# 当前正在编辑的 MrlFile（工坊回读时用）
ACTIVE_FILE = None


# 备份策略：'single'=单个 .bak | 'none' | 'stamp'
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
        #: 参数区原始字节 + 被改动的下标.
        #: 必须记录"脏"下标: 参数区里有 NaN, 把读出的 nan 重新 pack 回去会变成
        #: 另一种 NaN 位模式, 导致"打开后直接保存"与源文件不一致。
        self.raw_floats = b""
        self.dirty_floats = set()
        #: 描述表里的 flag (= major | 等级<<4) 与后续字段; 由 MrlFile._parse 填
        self.flag = 0
        #: 材质动画块: w12 = 块大小, w14 = 块偏移 (0 = 没有动画)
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
    """解析 / 修改 / 原样回写 .mrl.

    修改采用**原地打补丁**方式: 保存时从原始字节出发, 只覆盖被改动的字段,
    因此"打开后直接保存"与源文件**逐字节相同**, 不会破坏未知数据。
    """

    def __init__(self, path=None, data=None):
        if data is None:
            with open(path, "rb") as fh:
                data = fh.read()
        self.raw = bytearray(data)
        self.path = path
        #: {材质下标: (槽号, 贴图哈希)} —— 贴图绑定改动（save 时写回）
        self.texbind_edits = {}
        #: 参数块二进制被改过的材质下标（patch_bytes 时整块写回）
        self.binary_dirty = set()
        self._parse()

    # ---------------- 解析 ----------------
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

    # ---------------- 回写 ----------------
    # ---------------- 贴图绑定 (v1.7.0 新增) ----------------
    #
    # 实测 (620 防具, 3 材质 / 2 贴图):
    #   材质0 +0x7C=1 +0xA0=0x171DD572
    #   材质1 +0x7C=2 +0xA0=0x8E54A573
    #   材质2 +0x7C=1 +0xA0=0x171DD572
    # ⇒ 贴图区里的 path 只是标签（hash 恒为 0x241F5DEB、a/b 恒为 0），
    #   引擎按参数块的「槽号 + 贴图哈希」绑定。改路径字符串不会改变游戏里用的贴图。
    TEX_SLOT_OFF = 0x7C
    TEX_HASH_OFF = 0xA0

    def set_texture_name(self, index, name):
        """改贴图条目的路径（会标记 dirty，保存时写入）。"""
        if not (0 <= index < len(self.textures)):
            raise ValueError("贴图下标越界")
        t = self.textures[index]
        t["name"] = str(name)
        t["dirty"] = True
        return t["name"]

    def material_tex_slot(self, index):
        """材质用的贴图槽（1 基；0 = 无）。"""
        b = self.materials[index].binary
        return b[self.TEX_SLOT_OFF] if len(b) > self.TEX_SLOT_OFF else 0

    def material_tex_hash(self, index):
        b = self.materials[index].binary
        if len(b) < self.TEX_HASH_OFF + 4:
            return 0
        return struct.unpack_from("<I", b, self.TEX_HASH_OFF)[0]

    def set_material_tex_slot(self, index, slot):
        """把材质 index 的贴图引用改成第 slot 个贴图条目（1 基，0 = 不引用）。

        2026-11-14 更正：只改参数块 +0x7C 的槽号。**不动 +0xA0** ——
        +0xA0 不是"贴图哈希"，而是透明着色器函数字（FTransparency /
        FTransparencyAlpha，全库 226 个 800B 材质只有这两个值），
        以前从别的材质"借哈希"会顺带改掉透明函数，是误伤。
        """
        slot = int(slot)
        if not (0 <= slot <= 64):
            raise ValueError("槽号应在 0~64（1 起，0 = 不引用贴图）")
        if slot > self.tex_count:
            raise ValueError("贴图只有 %d 个，槽号最大 %d（要新增请先「＋ 贴图条目」）"
                             % (self.tex_count, self.tex_count))
        m = self.materials[index]
        b = bytearray(m.binary)
        if len(b) <= self.TEX_SLOT_OFF:
            raise ValueError("材质 %d 参数块太短，没有贴图槽字段" % index)
        b[self.TEX_SLOT_OFF] = slot
        m.binary = bytes(b)
        self.texbind_edits[index] = (slot, None)
        return slot

    def used_tex_slots(self):
        """当前文件里材质用到的贴图槽号 → [(材质下标, 贴图哈希)]。"""
        out = {}
        for m in self.materials:
            if len(m.binary) <= self.TEX_SLOT_OFF:
                continue
            slot = m.binary[self.TEX_SLOT_OFF]
            if not slot:
                continue
            h = struct.unpack_from("<I", m.binary, self.TEX_HASH_OFF)[0] \
                if len(m.binary) >= self.TEX_HASH_OFF + 4 else 0
            out.setdefault(slot, []).append((m.index, h))
        return out

    # ---------------- 贴图表增删 (v1.10.2, 2026-11-14) ----------------
    def add_texture_entry(self, path, index=None):
        """在贴图表里插入一条贴图（默认追加到末尾），返回新下标。

        贴图表紧跟在文件头后、描述表之前：插一条 76B 后，描述表整体后移 76B，
        所有材质的「参数块偏移 / 动画偏移」（绝对偏移）一起 +76。
        """
        path = (path or "").strip()
        if not path:
            raise ValueError("贴图路径不能为空")
        if len(path) > 63:
            raise ValueError("路径最长 63 字节（arc 条目名，不带扩展名）")
        n = self.tex_count
        idx = n if index is None else int(index)
        if not (0 <= idx <= n):
            raise ValueError("插入位置应在 0~%d" % n)
        ent = bytearray(TEX_SZ)
        struct.pack_into("<I", ent, 0, TEX_HASH)
        p = path.encode("ascii", "replace")[:63]
        ent[12:12 + len(p)] = p
        ins = self.tex_off + TEX_SZ * idx
        d = bytearray(self.raw)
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
        # 插在中间时，原来指向后面条目的材质槽号要 +1（槽号 1 基）
        if idx < n:
            for i in range(self.mat_count):
                b = desc_off + i * DESC_SZ
                doff = struct.unpack_from("<I", d, b + 0x34)[0]
                if not (0 < doff < len(d) - self.TEX_HASH_OFF):
                    continue
                s = d[doff + self.TEX_SLOT_OFF]
                if s and s > idx:
                    d[doff + self.TEX_SLOT_OFF] = s + 1
        self.raw = d
        self._parse()
        return idx

    def delete_texture_entry(self, index):
        """删掉贴图表里的第 index 条（0 基），返回剩余贴图数。

        引用了这一条的材质槽号改成 0（不引用），指向后面条目的槽号 -1。
        """
        if not (0 <= index < self.tex_count):
            raise ValueError("贴图下标越界")
        start = self.tex_off + TEX_SZ * index
        d = bytearray(self.raw)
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
            if not (0 < doff < len(d) - self.TEX_HASH_OFF):
                continue
            s = d[doff + self.TEX_SLOT_OFF]
            if s == index + 1:
                d[doff + self.TEX_SLOT_OFF] = 0
            elif s > index + 1:
                d[doff + self.TEX_SLOT_OFF] = s - 1
        self.raw = d
        self._parse()
        return self.tex_count

    # ---------------- 材质效果复制 (v1.10.1 / fmt3) ----------------
    #
    # 2026-11-14 起「效果」= 材质**看得见的表现**（颜色/透明/发光/UV/混合方式）+ 动画：
    #   * 115 个 float 参数（fDiffuseColor / fTransparency / ...）
    #   * 描述表 extra[0] 混合状态（BSSolid / BSBlendAlpha / BSAddAlpha）
    #     extra[2] 光栅状态（RSMesh / RSMeshBias12）、extra[4] 特性位
    #   * 0x154 参数块里的着色器函数字：+0x58 FBump / +0x64 FAlbedoMap(±ColorOnly) /
    #     +0xA0 FTransparency / FTransparencyAlpha ...
    #   * 动画块（整段）
    #
    # **不复制**（这些是部件自身的结构状态，不是"效果"，照抄会引入别人的问题）：
    #   * +0x7C 贴图槽号（1 基，指向 .mrl 贴图表）
    #   * +0x100 材质类型 id（与 +0xF4 配对）
    #   * +0x10C IAFilter（顶点输入装配，跟网格格式绑定）
    #   * desc extra[1] 深度状态（DSZTest / DSZTestWrite）
    #   * desc extra[3] IA 蒙皮字（IASkinTB2wt 变体）
    #
    # 依据（2026-11-14，weapon/w01/131.arc）：只复制 float 时目标材质仍是不透明
    # （BSSolid + FTransparency），透明呼吸动画只能看到"变黑"；把 extra[0]/extra[2]/
    # extra[4] + +0x64/+0xA0 一起复制后，目标材质与原材质一样透明呼吸（实机 D 包）。
    # 5.5.1 的黑屏是整块照抄时连贴图槽/材质 id 一起抄导致的，这里一并排除。
    EFFECT_FMT = 3
    EFFECT_FIELDS = ("floats", "size", "extras", "binary", "anim")
    #: 复制效果时保留目标自己的参数块字节：(偏移, 长度)
    EFFECT_KEEP_RANGES = ((0x7C, 1), (0x100, 4), (0x10C, 4))
    #: 复制效果时保留目标自己的 desc extra 下标（1=深度状态、3=IA 蒙皮字）
    EFFECT_KEEP_EXTRAS = (1, 3)

    def material_effect(self, index):
        """取材质 index 的“效果”（参数 + 渲染状态 + 动画，可 JSON 化）。"""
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
        """把 material_effect() 的效果套到材质 index（贴图引用保留目标自己的）。

        fmt3：写 float、extra[0/2/4]、0x154 参数块（跳过 +0x7C/+0x100/+0x10C）、动画块；
        extra[1]（深度状态）和 extra[3]（IA 蒙皮字）保留目标自己的。
        旧预设（fmt<=2，只有 floats+size）仍然可用，只写 float。
        目标参数块大小必须与源一致（同 shader 家族/等级）。
        """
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
            nb = bytearray(m.binary)
            for k in range(len(nb)):
                nb[k] = blob[k]
            for off, ln in self.EFFECT_KEEP_RANGES:
                for k in range(off, min(off + ln, len(nb))):
                    nb[k] = m.binary[k]
            m.binary = bytes(nb)
            self.binary_dirty.add(index)
        a64 = effect.get("anim") or ""
        if a64:
            self.set_animation(index, base64.b64decode(a64))
        return n

    def apply_material_states(self, index, extras=None, words=None):
        """只改渲染状态：extras = {下标: 值}（0..4），words = {参数块偏移: 值}。"""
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
        """返回打补丁后的完整字节 (未改动的部分原封不动)."""
        out = bytearray(self.raw)
        for m in self.materials:
            # 描述表
            struct.pack_into("<I", out, m.desc_off + 0x00, m.name_hash & 0xFFFFFFFF)
            struct.pack_into("<I", out, m.desc_off + 0x04, m.param_hash & 0xFFFFFFFF)
            for k in range(5):
                struct.pack_into("<I", out, m.desc_off + 0x0C + k * 4,
                                 m.extra_hashes[k] & 0xFFFFFFFF)
            # 贴图引用：只写 +0x7C 槽号(1 基)；+0xA0 是透明函数字，不动
            if m.index in self.texbind_edits:
                _slot = self.texbind_edits[m.index][0]
                if 0x7C < len(out) - m.data_off:
                    out[m.data_off + 0x7C] = _slot & 0xFF
            # float 参数区: 只写真正被改过的下标, 其余保留原始字节
            # (参数区含 NaN, 重新 pack nan 会改变位模式)
            base = m.data_off + BIN_SZ
            for k in sorted(m.dirty_floats):
                if 0 <= k < len(m.floats):
                    struct.pack_into("<f", out, base + k * 4, float(m.floats[k]))
            # 参数块二进制：只有 set_material_states()/apply_material_effect() 改过的才写
            if m.index in self.binary_dirty:
                nb = bytes(m.binary)
                out[m.data_off:m.data_off + len(nb)] = nb
        # 贴图名字 (只有被编辑过的才写)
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

    # ---------------- 材质动画块 (v1.8.0 新增) ----------------
    def animations(self, index):
        """某个材质的动画段列表（没有动画就是空表）。"""
        m = self.materials[index]
        if not m.anim_size:
            return []
        return parse_anim_block(bytes(self.raw[m.anim_off:m.anim_off + m.anim_size]))

    def validate(self):
        """检查明显坏掉的地方（目前只查动画块偏移）。返回问题列表。"""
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
        """把越界的动画块直接清掉（size/off 置 0），返回修了几个。"""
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
        """复制一个材质（参数块 + 可选动画），换新名字哈希，返回新材质下标。

        做法：在**描述表末尾原位插入** 60 字节（表后面的所有参数/动画块整体后移 60），
        并把它们的绝对偏移一起 +60 —— 这样文件布局仍然是"表在前、数据在后"的标准形态，
        MrlFamily.convert_family 之类的老代码不会错位。
        """
        if not (0 <= src_index < len(self.materials)):
            raise ValueError("源材质下标越界")
        if not name:
            raise ValueError("必须给个名字（要和 .mod 里的材质名一致）")
        src = self.materials[src_index]
        d = self.raw
        ins = self.desc_off + DESC_SZ * len(self.materials)

        # 1) 新参数块（先追加到文件尾）
        param_len = src.size
        param = bytes(d[src.data_off:src.data_off + param_len])
        p_off = len(d)
        d += param
        # 2) 动画块（可选）
        a_off, a_size = 0, 0
        if copy_anim and src.anim_size:
            blk = bytes(d[src.anim_off:src.anim_off + src.anim_size])
            a_off, a_size = len(d), len(blk)
            d += blk
        # 追加的块会被"插入 60 字节"整体后移
        p_off += DESC_SZ
        if a_off:
            a_off += DESC_SZ

        # 3) 新描述（复制源描述，改名字哈希 / 参数偏移 / 动画偏移）
        desc = bytearray(d[src.desc_off:src.desc_off + DESC_SZ])
        struct.pack_into("<I", desc, 0x04, name_hash(name))
        try:
            register_name(name)          # 让列表/详情能显示名字
        except Exception:
            pass
        struct.pack_into("<I", desc, 0x08, param_len)
        struct.pack_into("<I", desc, 0x34, p_off)
        struct.pack_into("<I", desc, 0x30, a_size)
        struct.pack_into("<I", desc, 0x38, a_off)

        # 4) 原位插入
        d[ins:ins] = desc

        # 5) 修正"位于插入点之后"的所有绝对偏移：每个材质的 参数偏移/动画偏移
        for m in self.materials:
            for field in (0x34, 0x38):
                o = m.desc_off + field
                if m.desc_off < ins:
                    v = struct.unpack_from("<I", d, o)[0]
                    if v >= ins:
                        struct.pack_into("<I", d, o, v + DESC_SZ)
        # 表本身也在插入点之后的部分（新描述里的偏移已经算好了）

        struct.pack_into("<I", d, 0x08, len(self.materials) + 1)
        # 贴图表若在插入点之后，也要挪
        tex_off = struct.unpack_from("<I", d, 0x14)[0]
        if tex_off >= ins:
            struct.pack_into("<I", d, 0x14, tex_off + DESC_SZ)

        self.raw = d
        self._parse()
        return len(self.materials) - 1

    def copy_animation(self, src_index, dst_index):
        """把源材质的动画块整块复制给目标材质（追加到文件尾并改 w12/w14）。

        目标材质原来的动画块不会被删（变成孤儿数据），文件会变大 —— 无害，但要知道。
        """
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

    # ---------------- 法线贴图 (v1.6.0 新增) ----------------
    def copy_animation_from(self, other, src_index, dst_indexes):
        """从另一个 mrl 的某个材质，把动画块复制给本文件的若干材质。"""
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
        """删除一条材质：整份 mrl 重建（描述表、参数块、动画块全部重排）。"""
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
        """用给定的 [(帧, u, v), ...] 生成一段 UV 流动动画（替换原有动画）。"""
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
        """给材质加一段 UV 流动（2 个关键帧）。du/dv = 一整个循环的 UV 位移。"""
        if not (0 <= index < len(self.materials)):
            raise ValueError("材质下标越界")
        # 用内置「流水」预设当模板，保证 cb/var/kind/flags 都是游戏认可的值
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
        """把一段动画块挂到若干材质上（追加到文件尾，改 w12/w14）。"""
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
        """把某个材质的动画块换成 blk（None = 删掉动画）。"""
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
        """把模板材质（desc 60B + 参数块）套到指定材质，**保留名字哈希**。

        keep_tex_slot=True 时还会保留原材质的"贴图序号"（参数块 +0x7C）——
        模板里的这个字节是捐献者的贴图序号，直接照抄会导致用错贴图
        （比如身体用成 skin 贴图）。
        """
        if not (0 <= index < len(self.materials)):
            raise ValueError("材质下标越界")
        desc = bytes(blob[:DESC_SZ])
        param = bytearray(blob[DESC_SZ:])
        if len(desc) != DESC_SZ or not param:
            raise ValueError("模板数据不对")
        m0 = self.materials[index]
        if keep_tex_slot and len(m0.binary) > 0xA4 and len(param) > 0xA4:
            slot = m0.binary[self.TEX_SLOT_OFF]              # 槽号(1 基)
            tex_hash = struct.unpack_from("<I", m0.binary, 0xA0)[0]
            param[self.TEX_SLOT_OFF] = slot
            struct.pack_into("<I", param, 0xA0, tex_hash)     # 贴图哈希
            # 模板自己的索引字段（0x58）也写成同一个槽号
            if len(param) > 0x5C:
                struct.pack_into("<I", param, 0x58, slot)
        param = bytes(param)
        d = self.materials[index].desc_off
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
        """给一个材质**开启法线贴图**, 返回新的完整字节.

        实测依据 (6564 个游戏原版 .mrl / 17093 个着色器条目):
          * L4 (flag=0x340) 的材质 **100%** 带 _NM 贴图 (157/157); L1 是 0% (0/3609)
          * L4 里最常见的槽位模式是 ``NM BM +A`` (91 例), _NM 有 74% 落在槽位 0
          * 顶点格式**不需要切线属性** —— 77 个 FVF 的能力标记里只有 U/N/S, 没有 T
            (切线基由着色器自己算), 所以模型导出格式不用改

        做法:
          1. 把 _NM 贴图条目写到槽位 nm_slot (默认 0)
          2. 若贴图数不变, 就地替换; 若需要新增, 描述表与参数块整体后移并逐个修正偏移
          3. 把该材质升到 L4 (flag 与参数块布局一起换)

        nm_path 用 .mrl 里的写法, 例如 ``player\\mod\\f\\pl001\\f_body001_NM``
        (不含扩展名, 对应 .tex 的实际文件名)。
        """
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

        # ---- 新 _NM 条目: hash 恒为 TEX_HASH, a/b 恒为 0 (53092 个条目已验证) ----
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
            # 已经有同名的 _NM -> 就地替换; 否则**插入**, 保住原有贴图不丢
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
        sh_off_new = hdr_end + new_tex_count * TEX_SZ          # 描述表新位置
        desc_delta = sh_off_new - sh_off_old

        # ---- 拆出现有块 ----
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

        # ---- 先把目标材质升到 L4, 复用已验证的 convert_level ----
        converted = _MF.convert_level(raw, index, level, verbose=False)
        csum = _MF.parse_summary(converted)
        cm = csum["materials"][index]
        old_len = len(blocks[index]["data"])
        new_len = cm["size"]
        blocks[index]["data"] = bytes(
            converted[cm["paramOff"]:cm["paramOff"] + new_len])

        # ---- 拼装 ----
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
                # 参数块长度若变了, 只影响**后续**块
            out += d
            if i == index:
                run += new_len - old_len
        out += b"\x00" * pad
        for blk in blocks:
            out += blk["data"]
        return bytes(out)

    # ---------------- 完整家族转换 (v1.3.0 新增) ----------------
    def name_hash_of(self, index):
        return self.materials[index].param_hash

    def set_material_name(self, index, name):
        """把材质 index 的名字哈希改成 crc32(名字)^~0（和 .mod 里的名字对上）。"""
        h = name_hash(name)
        try:
            register_name(name)
        except Exception:
            pass
        struct.pack_into("<I", self.raw, self.materials[index].desc_off + 0x04, h)
        self.materials[index].param_hash = h
        return h

    def set_family_hash(self, index, family_hash):
        """只换家族哈希（旧版 MrlEditor 的做法，参数块原样不动）。"""
        m = self.materials[index]
        struct.pack_into("<I", self.raw, m.desc_off + 0x00, family_hash & 0xFFFFFFFF)
        m.name_hash = family_hash & 0xFFFFFFFF
        return m.name_hash

    def convert_family_full(self, index, target_hash, keep_values=True):
        """把一个材质**完整**转换成目标 shader 家族, 并重建 self.

        `apply_shader_family` 只改 nameHash —— 实测那是不够的:
        参数块布局随家族而变 (标准 800B/115 float, 卡通 608B/67 float),
        只改 nameHash 会让引擎按错的偏移读参数。

        这里按 MrlFamily 的家族档案一并换掉 flag / extra / 参数块,
        未转换的材质保持原字节, 后续块的偏移自动修正。
        """
        import MrlFamily as _MF
        new_bytes = _MF.convert_family(bytes(self.raw), index, target_hash,
                                       full=True, keep_values=keep_values,
                                       verbose=False)
        self.raw = bytearray(new_bytes)
        self._parse()
        return len(new_bytes)

    def family_info(self):
        """列出本文件每个材质的家族与**精确布局**档案比对结果.

        注意: 同一 nameHash 可能有多种布局 (标准家族就有 218 种 (大小,flag) 组合),
        所以必须按实际块大小去查, 不能只按 nameHash。
        """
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


    # ---------------- 参数读写 (v1.4.0: 带名字的槽位) ----------------
    def list_params(self, index, only_variable=True):
        """列出某个材质可编辑的参数槽位.

        only_variable=True 时只列"游戏里真的会变"的槽位 (见 PARAM_SLOTS)。

        ⚠ 名字只在等级 2 (flag=0x320) 上验证过 —— 等级本身就是"着色器排列",
        不同排列的常量缓冲布局不同。非等级 2 时仍会列出槽位, 但把名字标成
        "(位置未验证)", 避免用错名字去改参数。
        """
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
        """按槽位名或下标写参数。values 可以是数 (标量) 或序列 (颜色).

        slot 可以带 "(位置未验证...)" 后缀, 会先剥掉再匹配。
        """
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



#: MHGU 全部 shader 家族 (nameHash), 只改家族不动额外哈希
#: MHGU 全部 shader 家族 (nameHash), 只改家族不动额外哈希
#: MHGU 全部 shader 家族 (nameHash)。实测 (2026-11 进游戏验证):
#:   0x3C8994E1 / 0x23823D1B / 0x11B2E584 = 卡通: 基础色贴图, 无阴影无高光
#:   0x5FB0EBE4 / 0x29149B32            = 标准光照
#:   0x0854D484                          = 不可见 (Null/Dummy)
FAMILY_PRESETS = [
    ("卡通·无阴影无高光", 0x3C8994E1),
    ("卡通·同1", 0x23823D1B),
    ("卡通·同1", 0x11B2E584),
    ("标准光照(默认)", 0x5FB0EBE4),
    ("标准·同默认", 0x29149B32),
    ("不可见", 0x0854D484),
]






# ============================================================
# 预设
# ============================================================
#
# ⚠ 实测反馈 (2026-10, 用户进游戏验证):
#   * [7][8][9] = 1  ->  **过曝泛白发光, 而且仍有自阴影**。
#                        所以这组是"自发光/泛光"开关, **不是** unlit。
#   * [79][80][81] = 0 -> **仍然有自阴影**。
#                        所以这组**不是**自阴影开关 (可能只是阴影强度/环境色)。
#
# 结论: 想要"只显示基础色贴图、无阴影无光照的卡通感", **不能靠这 6 个 float**。
# 真正的 unlit / 无阴影 极可能由 **描述表里的哈希 (参数集 / shader 选择)** 决定,
# 而那 12 个哈希各自对应什么外观目前未知 —— 需要对一份"已知是平面无阴影"的
# .mrl 做对比才能定位。见 README「已知限制」。





# ============================================================
# 材质动画块（描述表 w12 = 大小 / w14 = 偏移）—— v1.8.0
# ============================================================
# 块布局（MH4U v0x20 / MHGU v0x22 相同，2026-10-29 在 180 天彗大剑 mrl 上验证）:
#   block   u32 count, u32 entry 偏移[count]                （偏移从块起点算）
#   entry   u32 frames, u32 flags, u32 cb表偏移, u32 动画名哈希
#           u32 track偏移[ntracks]   ntracks = (cb表偏移 - entry偏移 - 16) / 4
#           flags 低16 = (ntracks<<2) | 循环位; 高16 = cb 表字节数
#   cb表    u32 常量缓冲状态字（数量 = 高16 / 4）
#   track   u32 cb状态字, u8 kind, u8 关键帧数, u16 0, u32 变量字
#           关键帧: {u32 frame, f32 v[n]},  n = {0:1, 1:4, 3:1, 6:5}[kind & 0xF]
#   变量字 = (cb记录 << 22) | (float 偏移 << 12) | (列-1)<<10 | (行-1)<<8 | 1
ANIM_KIND_FLOATS = {0: 1, 1: 4, 3: 1, 6: 5}

#: 动画名（crc32^~0）→ 可读名；来自 4U/GU 的技巧动作表，覆盖不了的显示成哈希
ANIM_NAMES = ['Solid', 'Liquid', 'Gas', 'Sol_to_Liq', 'Liq_to_Sol', 'Liq_to_Gas',
              'Gas_to_Liq', 'Sol_to_Gas', 'Gas_to_Sol', 'Small', 'SmalltoLarge',
              'LargetoSmall', 'Large',
              'Light_On', 'Light_Off', 'Light_OnToOff', 'Light_OffToOn',
              'Light_Loop', 'Light_Start', 'Light_End']
ANIM_NAME_HASH = {}


def _fmt_float(v, nd=4):
    """参数显示：接近 0 的浮点噪声显示 0，其余去掉多余的 0。"""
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
    """从 .mod 字节里读材质名并登记。"""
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
    """读 .mod 的材质名表并登记到名字缓存，返回名字列表。"""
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
    """查缓存：哈希 -> 材质名（没见过就返回空串）。"""
    return _load_cache().get(int(h) & 0xFFFFFFFF, "")


def register_name(name):
    """记住「名字 -> 哈希」，返回哈希。"""
    h = name_hash(name)
    d = _load_cache()
    if d.get(h) != name:
        d[h] = name
        _save_cache(d)
    return h


def name_hash(name):
    """MRL 用的名字哈希：反射 CRC32、初值 0xFFFFFFFF、无终值异或。"""
    return (zlib.crc32(name.encode('ascii', 'replace')) ^ 0xFFFFFFFF) & 0xFFFFFFFF


for _n in ANIM_NAMES:
    ANIM_NAME_HASH[name_hash(_n)] = _n


def anim_name_of(h):
    return ANIM_NAME_HASH.get(h, '0x%08X' % h)


def parse_anim_block(blk):
    """解析一个材质动画块，返回 [entry, ...]。"""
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


# ---------------------------------------------------------------- 着色器包（可选）
_MFX_CACHE = {}


def _mfx_read(path):
    """读 shader 包，返回 (数据, 名字表偏移, 条目偏移表位置, 条目数)；GU 与 4U 的布局不同。"""
    if path in _MFX_CACHE:
        return _MFX_CACHE[path]
    d = open(path, 'rb').read()
    magic = d[:4]
    if magic == b'MFX\x00':                      # GU
        stroff_at, offs_at = 0x10, 0x18
    elif magic == b'LFX\x00':                    # 4U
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
    """状态字 → 记录名（BS*/DS*/RS*），没有 shader 包时返回 None。"""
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
    """常量缓冲 → {变量名: (float 偏移, 行, 列)}，没有 shader 包时返回 {}。"""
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
    """(cb 名, 变量名)。没有 shader 包时退化成数字。"""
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
    """在 mrl 附近找 shader 包（可选，只是为了把哈希翻译成名字）。"""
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


# ---------------------------------------------------------------- .mod 材质名
def read_mod_materials(mod_bytes):
    """MHGU(v0xD4) .mod → dict(names, mesh_mats)；不支持的版本返回 None。"""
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
    """改 .mod 里某个网格用的材质下标（mesh 头 data0 的 bits 12-23）。"""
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
    """把 arc 里第一条 magic 匹配的条目换成 new_body，重打包并返回新字节。

    规则（照官方 arc）：
      * 条目表每条 80B：name[64] + hash + csz + flag + offset
      * flag = 0x40000000 | 解压后大小   ← 关键：压缩位必须写
      * 数据区从 0x8000 开始（官方如此），每条 8 字节对齐
    """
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
        # 保持原来的数据起点（官方是 0x8000）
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
    """返回 flag 和实际压缩状态不一致的条目列表 [(name, flag, 实际压缩)]。"""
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
    """读出 .mod 里的材质名列表。"""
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
    """给 .mod 追加一个材质名（网格 MatId 可以用它了），返回新字节。

    材质名数组每条 128 字节，插在数组末尾；数组之后的**所有指针** +128。
    """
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
    """删掉 .mod 的第 index 个材质名（用它做撤销/纠错）。"""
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
    """材质名链接检查：.mod 的材质名哈希必须出现在 .mrl 的描述表里。"""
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


# ============================================================
# 动画库（v1.9.0）：扫游戏 arc，挑一条材质动画套到当前材质
# ============================================================
#: 内置动画预设（从游戏 arc 里原样抽出的动画块，base64）
#: 内置动画预设（只保留实测有效的三条）
#: 内置动画预设（只保留实测有效的三条）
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


#: 用户自己保存的动画预设（存在脚本旁边，跟内置预设分开）
#: 宿主（工坊）可以塞一个「按贴图名取 .tex 字节」的函数进来，UV 拖拽窗口用它当底图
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
    """把一段动画块存成用户预设（同名覆盖）。返回 (总数, 是否覆盖)。"""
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


# ---------------- 材质效果预设 (v1.9.0) ----------------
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
    """parse_anim_block 的逆运算：重算所有偏移，写回字节（已有块逐字节一致）。"""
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
    """按比例把关键帧时间轴缩放到 new_frames（末帧对齐）。"""
    old = entry["frames"] or 1
    new = max(1, int(new_frames))
    for tr in entry["tracks"]:
        keys = []
        for k in tr["keys"]:
            f = int(round(k[0] * new / float(old)))
            keys.append([f] + list(k[1:]))
        # 去重 / 排序 / 末帧对齐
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
    """按倍速缩放整段动画：speed>1 变快（帧数变少），<1 变慢。"""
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


#: 可打帧的属性：名字 / 常量缓冲 / cb 字 / 变量字 / kind / 每帧浮点数 / 说明
#: （从游戏 7160 个 mrl 的动画轨道里统计出来的真实取值）
#: 可 K 帧的属性：名字 / 常量缓冲 / cb 字 / 变量字 / kind（含高位）/ 每帧浮点数 / 说明
#: kind 的高 4 位不能丢 —— 真实轨道是 0x11 / 0x10 / 0x16 这种，丢了引擎可能不认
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


#: 下拉框里的顺序：卡通/常用属性放前面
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
    """从内置预设里找一段同属性的轨道，抄它的 flags 低位 / 动画名哈希。

    （实测：合成块 flags 写成 0x...05 时游戏不播，原装块是 0x...07）
    """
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
    """按属性表造一条轨道。keys = [(帧, v1..vn), ...]"""
    return dict(cb=prop["cbword"], kind=prop["kind"], var=prop["var"],
                keys=[[int(k[0])] + [float(x) for x in k[1:]] for k in keys])


def new_anim_block(frames=90, loop=True, tracks=None, hint=None):
    """从零造一段动画块（可空）。hint 来自 anim_structure_hint()。"""
    tracks = list(tracks or [])
    cbs = []
    for tr in tracks:
        if tr["cb"] not in cbs:
            cbs.append(tr["cb"])
    flags = (((len(tracks) << 2) & 0xFFFC)
             | (3 if loop else 2)            # 低 2 位：3=循环，2=不循环（游戏里就这么写的）
             | ((len(cbs) * 4) << 16))
    name = (zlib.crc32(b"Solid") ^ 0xFFFFFFFF) & 0xFFFFFFFF
    if hint:
        flags = (flags & 0xFFFF0000) | (hint["flags"] & 0xFFFC) | (flags & 0x3)
        name = hint.get("name", name)
    entry = dict(frames=int(frames), flags=flags, name=name, cbs=cbs, tracks=tracks)
    return serialize_anim_block([entry])


# ---------------- 透明呼吸（2026-11-14） ----------------
# 实测（weapon/w01/131.arc 材质 2）：只把动画搬过去，目标材质还是不透明 —— 只能看到
# 自发光"变黑"。要看见"变透明↔不透明"，材质的渲染状态必须同时是：
#   extra[0] = BSBlendAlpha、extra[2] = RSMeshBias12、extra[4] = 0x918C0000
#   参数块 +0x64 = FAlbedoMap、+0xA0 = FTransparencyAlpha
TRANS_EXTRAS = {0: 0x23BAF188, 2: 0x5342A1CE, 4: 0x918C0000}
TRANS_WORDS = {0x64: 0xA826A57E, 0xA0: 0x8E54A573}
TRANS_ANIM_NAME = 0xF05CF980


def make_transparency_anim(frames=120, low=0.35):
    """造一段"透明度呼吸"动画块（low ↔ 1.0 循环）。"""
    prop = prop_by_name("fTransparency")
    if prop is None:
        return b""
    frames = max(4, int(frames))
    keys = [(0, low), (frames // 2, 1.0), (frames, low)]
    tr = make_anim_track(prop, keys)
    return new_anim_block(frames=frames, loop=True, tracks=[tr],
                          hint=dict(flags=0x00040007, name=TRANS_ANIM_NAME,
                                    frames=frames))


def apply_transparency(f, index, frames=120, low=0.35):
    """给材质 index 开透明混合 + 透明函数，并挂上透明呼吸动画。"""
    m = f.materials[index]
    if m.size != 800:
        raise ValueError("透明呼吸只支持 800B 标准材质（当前 %d B）" % m.size)
    f.apply_material_states(index, TRANS_EXTRAS, TRANS_WORDS)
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
    """往 entry 里打一帧（同属性的轨道不存在就建，同帧号就覆盖）。"""
    var = prop["var"]
    # 名字用游戏里真实存在的（自己编的 'Solid' 引擎可能不认）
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





#: 材质模板：描述符 60 字节 + 参数块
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
]


def _arc_table(data):
    """只读 arc 表，不解压。返回 [(name, hash, csz, flag, off)]。"""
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
    """从一个 .arc 里取出 .mrl 字节（只解压小条目）。"""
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
    """取某个材质的动画块（没有就 None）。"""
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
    """一句话描述这条动画（给列表用）。"""
    bits = []
    for tr in rec['tracks'][:3]:
        k = tr['keys']
        if not k:
            continue
        first, last = k[0][1:], k[-1][1:]
        bits.append('%s %s→%s' % (tr['var'], first, last))
    return '; '.join(bits)[:120]


def scan_animation_library(arc_root, progress=None):
    """扫 arc_root 下所有 .arc，返回 [{arc, mat, frames, size, tracks, label}]。"""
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
    """把一份 .mrl 的**全部字段**导出成可逐项对比的形式.

    用途: 拿一份"已知外观"的 .mrl (例如游戏里表现就是平面无阴影的材质)
    和普通材质对比, 逐项找出真正控制 shader 的字段。
    """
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
    """扫描一个文件夹里所有 .mrl, 统计出现的哈希.

    这是找"另一种 shader"的正确工具: 把所有能拿到的 .mrl 扫一遍,
    看描述表第一个 dword (疑似 shader/类型哈希) 一共出现过几种值。
    如果某种材质在游戏里表现完全不同 (例如平面无阴影), 它的这个值很可能不同。
    """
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
    """把文件夹里所有 .mrl 的材质按**完整 shader 签名**分组。

    shader 签名 = name_hash (描述表 +0x00) + 5 个 extra_hashes (+0x0C..+0x1C)。
    实测 name_hash 全场常量 0x5FB0EBE4, 而 extra_hashes 里有两个会随材质微变,
    所以 shader/参数集由「name_hash + extra_hashes」共同决定。

    这是找"另一种 shader"(例如平面无阴影的卡通材质) 的正确工具:
    把整个 romfs 里解出来的 .mrl 全扫一遍, 看一共出现过几种签名,
    每种签名挑一个样本, 用 --apply / copy_shader_from_file 套到目标材质上,
    进游戏逐个验证哪个是你要的效果。
    """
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


# ============================================================
# 自检
# ============================================================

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
        # preset must change bytes in a controlled way
        before = f.patch_bytes()
        apply_shader_family(f, [0], 0x3C8994E1)
        after = f.patch_bytes()
        diff = [i for i in range(min(len(before), len(after)))
                if before[i] != after[i]]
        print("      family '卡通' on mat0 -> %d bytes changed" % len(diff))
    print("SELFTEST:", "ALL OK" if ok else "FAILED")
    return ok


# ============================================================
# 图形界面
# ============================================================


def apply_shader_family(file, indices, name_hash):
    """只改 nameHash (shader 家族), 不动 extra hashes / paramHash。"""
    n = 0
    for i in indices:
        if not (0 <= i < len(file.materials)):
            continue
        file.materials[i].name_hash = name_hash
        n += 1
    return n


def batch_apply_family(folder, name_hash, recursive=True, dry_run=False,
                       backup=True, verbose=True):
    """批量把文件夹里所有 .mrl 的 nameHash 改成指定 shader 家族。

    返回 (改动的文件数, 改动的材质数, 跳过的文件数)。
    默认先给原文件做 .bak 备份 (已存在则不覆盖)。
    """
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
    """批量做**完整**家族转换 (nameHash + flag + extra + 参数块).

    与 `batch_apply_family` 的区别: 那个只改 nameHash, 参数块布局不变 ——
    实测那会让引擎按错的偏移读参数。这里换成完整转换。

    返回 (改动文件数, 改动材质数, 跳过数)。
    """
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
    """把家族参数解析成 nameHash。支持 序号(0起) / 名字 / 0x十六进制 / 十进制。"""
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
    """让 Windows 按真实 DPI 渲染 —— 不做的话高分屏上整个窗口被系统拉伸，又糊又显示不全。"""
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def run_gui(initial=None, parent=None):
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

    # 窗口按屏幕大小自适应（小屏也不会超出屏幕）
    _sw, _sh = root.winfo_screenwidth(), root.winfo_screenheight()
    try:
        _k = float(root.tk.call("tk", "scaling")) / (96.0 / 72.0)   # 1.0 = 100%
    except Exception:
        _k = 1.0
    _k = max(1.0, min(3.0, _k))
    _w = min(int(1240 * _k), int(_sw * 0.94))
    _h = min(int(880 * _k), int(_sh * 0.92))
    if not _embed:
        root.geometry("%dx%d+%d+%d" % (_w, _h, max(0, (_sw - _w) // 2), max(0, (_sh - _h) // 2)))
    if not _embed:
        root.minsize(min(int(900 * _k), _w), min(int(560 * _k), _h))

    # 统一外观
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

    # ---- 标题栏 ----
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

    # ---- 左：材质列表（带滚动条） ----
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

    # ---- 右：可滚动内容区（内容比窗口高时能滚，不会被截断） ----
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
        # 只有指针在右栏范围内才滚，别抢左边列表/其它窗口的滚轮
        px, py = _canvas.winfo_pointerxy()
        x0, y0 = _canvas.winfo_rootx(), _canvas.winfo_rooty()
        if x0 <= px <= x0 + _canvas.winfo_width() and y0 <= py <= y0 + _canvas.winfo_height():
            _canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")
    _canvas.bind_all("<MouseWheel>", _on_wheel)
    right = inner

    # ---- 贴图区 ----
    tex_frame = ttk.LabelFrame(right, text=" 贴图（路径 = 实际加载的文件名） ", padding=4)
    tex_frame.pack(fill="x", pady=(2, 6))
    tex_box = ttk.Frame(tex_frame)
    tex_box.pack(fill="x")
    tex_entries = []

    # ---- 贴图表增删（2026-11-14）：加一条 arc 条目路径，材质用槽号指过去 ----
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
        except Exception as exc:                        # noqa: BLE001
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
        except Exception as exc:                        # noqa: BLE001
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

    # ---- 参数区 ----
    par_frame = ttk.LabelFrame(right, text=" 材质参数（只列出会变的几个 float） ", padding=4)
    par_frame.pack(fill="x", pady=(0, 6))
    grid = ttk.Frame(par_frame)
    grid.pack(fill="x")
    float_vars = {}
    slot_rows = []          # [(slot_dict, [StringVar,...]), ...]

    # ---- 先声明回调 (按钮回调要引用它们, 所以放在建控件之前) ----
    def _apply_slot(slot, vars_):
        """整槽写入 (带范围钳制)."""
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
        """弹系统取色器, 把 RGB 写进这个颜色槽."""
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

    # ---- 参数表 ----
    show_unnamed = tk.BooleanVar(value=False)
    show_raw = tk.BooleanVar(value=False)
    opts = ttk.Frame(par_frame)
    opts.pack(fill="x", pady=(0, 2), before=grid)
    ttk.Label(opts, text="参数", font=("", 9, "bold")).pack(side="left")
    ttk.Checkbutton(opts, text="显示未命名槽位", variable=show_unnamed,
                    command=lambda: _toggle_rows()).pack(side="right")
    ttk.Checkbutton(opts, text="显示底层字段", variable=show_raw,
                    command=lambda: _toggle_raw()).pack(side="right", padx=8)
    # 半透明模板（整块替换）。套用时会保留原材质的贴图序号，不会再用错贴图。
    for _ti, _tpl in enumerate(MAT_TEMPLATES):
        ttk.Button(opts, text=_tpl["name"], width=11,
                   command=(lambda i=_ti: _apply_template(i))
                   ).pack(side="right", padx=(0, 6))

    # ---- 材质效果：复制 / 粘贴 / 用户预设（v1.9.0） ----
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
        except Exception as exc:                        # noqa: BLE001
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
        except Exception as exc:                        # noqa: BLE001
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
        except Exception as exc:                        # noqa: BLE001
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
        except Exception as exc:                        # noqa: BLE001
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
    def _fx_trans():
        f, i = _fx_sel()
        if f is None:
            return
        try:
            n = apply_transparency(f, i, 120)
        except Exception as exc:                        # noqa: BLE001
            messagebox.showerror("透明呼吸", str(exc))
            return
        _refresh_list()
        mat_list.selection_clear(0, tk.END)
        mat_list.selection_set(i)
        _refresh_detail()
        status_lbl.config(
            text="材质 %d 已设为透明呼吸（混合+透明函数，动画 %d 字节）" % (i, n),
            foreground="#2d6cdf")

    ttk.Button(fxbar, text="透明呼吸", width=8, command=_fx_trans).pack(side="left", padx=(10, 2))
    ttk.Label(fxbar, text="（复制/粘贴=参数+外观状态+动画；贴图槽/材质id/深度·IA状态保留目标自己的）",
              foreground="#9aa3ae").pack(side="left", padx=(8, 0))
    _fx_refresh_combo()

    # ---- 贴图引用槽号（材质参数块 +0x7C 的 1 基槽号） ----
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
        except Exception as exc:                        # noqa: BLE001
            messagebox.showerror("贴图引用槽号", str(exc))
            return
        _refresh_detail()
        status_lbl.config(
            text="材质 %d 贴图引用的第 %d 条（只改 +0x7C，不动透明函数）——按「另存为」/ 回读保存"
                 % (i, slot), foreground="#2d6cdf")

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
                "「%s」是把材质**整块替换**（含贴图槽位 / 状态字），\n"
                "等于换成捐献者的材质布局。\n\n"
                "⚠ 贴图可能会错乱或消失（槽位含义变了）。\n"
                "建议先保存一次 arc（会自动留备份）再套。\n\n"
                "继续吗？" % MAT_TEMPLATES[ti]["name"]):
            return
        blob = base64.b64decode(MAT_TEMPLATES[ti]["blob"])
        try:
            n = f.apply_material_template(sel[0], blob)
        except Exception as exc:
            messagebox.showerror("材质模板", str(exc))
            return
        _refresh_list()
        mat_list.selection_clear(0, tk.END)
        mat_list.selection_set(sel[0])
        _refresh_detail()
        messagebox.showinfo("材质模板",
                            "已把「%s」套到材质 %d（参数块 %d 字节）\n\n"
                            "布局已换成模板的（如 608 = 卡通）。\n"
                            "如果进游戏发现贴图错乱，用 arc 的 .bak_ 备份还原。"
                            % (MAT_TEMPLATES[ti]["name"], sel[0], n))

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

    # ---- 材质动画（按属性 K 帧） ----
    anim_box = ttk.LabelFrame(right, text=" 材质动画（选属性 → 填帧和值 → K 帧） ", padding=4)
    # 动画编辑已移到工坊「动画」页 + 时间轴，这里不再显示
    # （控件仍创建，只是不 pack，_refresh_detail 里的引用才不会炸）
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

    # ---- 动画库（独立窗口） ----
    def _open_lib_window():
        win = tk.Toplevel(root)
        _tops.append(win)
        win.title("动画库 — 挑一段材质动画套到当前材质")
        _sw3, _sh3 = root.winfo_screenwidth(), root.winfo_screenheight()
        # 大小在内容建好后按需要自适应（见函数末尾 fit_window）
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

    def _show_meshmap(mod_path):
        """弹窗：每个网格用哪个材质、能不能在 mrl 里找到；可以改并另存 .mod。"""
        f = state["file"]
        if not f or not mod_path:
            return None
        try:
            with open(mod_path, "rb") as fh:
                mod_bytes = fh.read()
        except Exception as exc:
            messagebox.showerror("网格 → 材质", str(exc))
            return None
        info = read_mod_materials(mod_bytes)
        if info is None:
            messagebox.showinfo("网格 → 材质", "这个 .mod 不是 MHGU(v0xD4)")
            return None
        state["modbytes"] = mod_bytes
        state["modpath"] = mod_path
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
        win.title("网格 → 材质  ·  %s" % os.path.basename(mod_path))
        _sw2, _sh2 = root.winfo_screenwidth(), root.winfo_screenheight()
        win.geometry("%dx%d" % (min(1060, int(_sw2 * 0.72)),
                                min(620, int(_sh2 * 0.64))))
        win.after(30, lambda w=win: paint(w))
        ttk.Label(win, foreground="#666",
                  text="编号 = Blender 里 Mesh_00N 的 N。顺序：① 主窗口「＋ 复制材质」（mrl 侧）→ ② 这里「＋ 加材质名」加同名（.mod 侧）→ ③ 选网格 + 选材质 + 套用 → ④ 保存 .mod。红色 = mrl 里找不到这个材质名"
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

        # ---- 编辑区：两行，避免窄窗口把按钮挤出去 ----
        edit = ttk.Frame(win)
        edit.pack(fill="x", padx=6, pady=(2, 0))
        row1 = ttk.Frame(edit)
        row1.pack(fill="x")
        ttk.Label(row1, text="改选中网格的材质：").pack(side="left")
        pick_var = tk.StringVar()
        pick = ttk.Combobox(row1, textvariable=pick_var, state="readonly", width=40)
        pick["values"] = ["%d — %s" % (i, n) for i, n in enumerate(info["names"])]
        pick.pack(side="left", padx=4)

        def _apply_mat():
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
                new_bytes = mod_set_mesh_material(state["modbytes"], mesh_i, vi)
            except Exception as exc:
                messagebox.showerror("网格 → 材质", str(exc))
                return
            state["modbytes"] = new_bytes
            nmat = read_mod_materials(new_bytes)
            info["meshes"] = nmat["meshes"]
            info["mesh_mats"] = nmat["mesh_mats"]
            _fill()
            status.config(text="网格 %d 已改为材质 %d「%s」（记得「保存 .mod」）"
                          % (mesh_i + 1, vi, _mat_name(vi)), foreground="#2d6cdf")

        ttk.Button(row1, text="套用", width=6, command=_apply_mat).pack(side="left")

        row2 = ttk.Frame(edit)
        row2.pack(fill="x", pady=(4, 0))

        def _add_mat_name():
            nm = _ask_string(
                "给 .mod 加材质名",
                "新材质名（要和 mrl 里新材质的名字一模一样）:",
                initial="mat_new")
            if not nm:
                return
            try:
                state["modbytes"] = mod_add_material_name(state["modbytes"], nm.strip())
            except Exception as exc:
                messagebox.showerror("加材质名", str(exc))
                return
            info["names"] = mod_material_names(state["modbytes"])
            pick["values"] = ["%d — %s" % (i, n) for i, n in enumerate(info["names"])]
            # 自动把这个名字绑到"还没有名字的 mrl 材质"上，否则网格选了也拿不到材质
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

        ttk.Button(row2, text="＋ 加材质名", width=11,
                   command=_add_mat_name).pack(side="left", padx=(6, 0))

        def _align_names():
            """按序号把 .mod 的名字写回 mrl 材质（材质0←名字0，材质1←名字1…）。"""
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

        ttk.Button(row2, text="对齐材质名", width=11,
                   command=_align_names).pack(side="left", padx=(6, 0))

        def _save_mod():
            p = filedialog.asksaveasfilename(
                title="保存 .mod", defaultextension=".mod",
                initialfile=os.path.splitext(os.path.basename(state["modpath"]))[0] + "_改.mod",
                filetypes=[("MT Framework model", "*.mod"), ("所有文件", "*.*")])
            if not p:
                return
            try:
                with open(p, "wb") as fh:
                    fh.write(state["modbytes"])
            except Exception as exc:
                messagebox.showerror("保存失败", str(exc))
                return
            status.config(text="已保存 %s" % p, foreground="#008800")

        ttk.Button(row2, text="保存 .mod…", width=13,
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
                    f.convert_family_full(k, name_hash)      # 换家族 + 换参数块布局
                else:
                    f.set_family_hash(k, name_hash)          # 只换家族哈希（旧版做法）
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

    # ---- 按钮区 ----
    bar = ttk.Frame(root, padding=(6, 2))
    bar.pack(fill="x")
    ttk.Button(bar, text="打开 .mrl", command=do_open).pack(side="left")
    ttk.Button(bar, text="另存为", command=do_save).pack(side="left", padx=4)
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
        status_lbl.config(text="材质 %d 已改名为「%s」——记得「回读 mrl 到 arc」再保存"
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

        # 底图：从宿主要当前材质用到的贴图
        tex_bytes = None
        tex_name = ""
        try:
            m = f.materials[mi]
            names = [tx["name"] for tx in f.textures]
            for nm in names[:3]:
                if TEX_PROVIDER:
                    tex_bytes = TEX_PROVIDER(nm)
                    if tex_bytes:
                        tex_name = nm
                        break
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

    if initial and os.path.isfile(initial):
        try:
            f = MrlFile(initial)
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
        # 无人值守: 完整构建一遍控件树, 刷新一次, 然后关闭。
        # 用于验证参数表等新增控件真的能建起来 (老 smoketest 只建空窗口, 测不到)。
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


def _walk(w):
    """遍历 tkinter 控件树."""
    yield w
    for c in w.winfo_children():
        for x in _walk(c):
            yield x


#: 由 --uitest 置位: 构建完整控件树后立即关闭 (无人值守验证用)
UI_TEST = False

# ============================================================
def fit_window(win, min_w=820, min_h=420, slack_w=0.94, slack_h=0.92):
    """按内容需要调整窗口大小（DPI 感知），保证没有控件被挤出可视区。"""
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
    """弹输入框；MHGU_TEST_ANSWER 有值时直接返回它（供 --uitest 无头跑）。"""
    auto = os.environ.get("MHGU_TEST_ANSWER")
    if auto is not None:
        return auto
    from tkinter import simpledialog
    return simpledialog.askstring(title, prompt, initialvalue=initial)


def gui_smoketest():
    """检查 tkinter 可用 (无人值守验证)."""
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
        DIRP = (args[0] if args else
                r"C:\Users\20243\Documents\怪物猎人工具\怪物猎人GU mod制作夹"
                r"\工作空间\测试空间\mrl样本")
        import glob
        files = sorted(glob.glob(os.path.join(DIRP, "*.mrl")))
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
        # 改贴图引用路径: --texture <文件> <贴图下标> <新路径> [输出]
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
        # 改材质贴图绑定: --texbind <文件> <材质下标> <槽号1基> [输出]
        args.remove("--texbind")
        if len(args) < 3:
            print("用法: python MrlEditor.py --texbind <文件.mrl> <材质下标> <槽号1起> [输出.mrl]")
            print("说明: 材质按参数块 +0x7C 的槽号取第 N 个贴图条目（1 基），条目里的路径就是实际加载的文件。")
            print("      只改 +0x7C；+0xA0 是透明函数字（FTransparency[Alpha]），不动。")
            sys.exit(2)
        _src, _idx, _slot = args[0], int(args[1]), int(args[2])
        _out = args[3] if len(args) > 3 else (
            os.path.splitext(_src)[0] + ".texbind.mrl")
        _f = MrlFile(_src)
        try:
            _from = _f.set_material_tex_slot(_idx, _slot)
        except ValueError as e:
            print("错误:", e)
            sys.exit(1)
        _old = _f.material_tex_slot(_idx)
        _f.save(_out)
        print("材质 %d: 贴图槽 %d -> %d" % (_idx, _old, _slot))
        print("已写入:", _out)
    elif "--params" in args:
        # 列出某个 .mrl 的可编辑参数槽位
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
        # 改参数: --set <文件> <材质> <槽位> <值[,值,值]> [输出]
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
        # 完整家族转换: --cfamily <文件> <材质> <目标hash> [输出]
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
        # --normalmap <文件> <材质> <法线贴图路径> [输出] [槽位]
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
        # 真实构建控件树 (含参数表), 无人值守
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

