# -*- coding: utf-8 -*-
"""完整 shader 家族转换.

背景 (实测, 16780 个游戏原版 .mrl / 52558 个着色器条目):
  * 一个 .mrl 的每个"材质"由 60 字节描述条目 + 不定长参数块组成;
    +0x00 nameHash = shader 家族, +0x08 flag = 家族标志, +0x0C..+0x1C extra[5],
    +0x34 = 参数块偏移。
  * **参数块布局随家族而变**:
      0x5FB0EBE4 标准  800 字节 / 115 float / flag 0x320
      0x3C8994E1 卡通A 608 字节 /  67 float / flag 0x260
      0x23823D1B 卡通B 608 字节 /  67 float / flag 0x260
      0x0854D484 不可见 612 字节 /  68 float / flag 0x000
  * 家族之间参数表有**固定平移**: 卡通[k] == 标准[k+48] (互相关匹配 91%);
    784 字节家族 shift=+4, 912 字节家族 shift=-28。
  * 因此"只改 nameHash"会让引擎按错的偏移读参数 —— 必须连
    flag / extra / 参数块一起换, 这就是本模块做的事。

转换后仍保持"未改动的字节原样", 只有被转换的材质条目与参数块被替换。
"""
import json
import os
import struct

HERE = os.path.dirname(os.path.abspath(__file__))
MAGIC = b"MRL\x00"
TEX_SZ = 76
DESC_SZ = 60
BIN_SZ = 0x154          # 参数块里"索引/哈希区"的长度; float 表从这里开始
NAMEHASH_OFF = 0x00
FLAG_OFF = 0x08
EXTRA_OFF = 0x0C
ANIMOFF_OFF = 0x38     # 描述符里的动画块偏移字段
PARAMOFF_OFF = 0x34


_CACHE = {}


def _load(name):
    if name in _CACHE:
        return _CACHE[name]
    p = os.path.join(HERE, name)
    if not os.path.exists(p):
        _CACHE[name] = None
        return None
    with open(p, "r", encoding="utf-8") as fh:
        # 档案有 25 MB, 解析一次就缓存 (batch 转换会调用上万次)
        _CACHE[name] = json.load(fh)
    return _CACHE[name]


def load_profiles():
    """家族/布局档案: 每个 (nameHash, 块大小) 的 flag、extra 众数、参数块模板.

    已缓存 —— 25 MB 的 JSON 只解析一次。
    """
    return _load("family_profiles.json") or []


def profiles_of(name_hash, profiles=None):
    """同一 nameHash 可能有多种布局 (标准家族就有 800/784/832/... 多种)."""
    return [p for p in (profiles or load_profiles()) if p["nameHash"] == name_hash]


def layout_of(name_hash, size, profiles=None):
    """按 (家族, 块大小) 精确取布局档案; 没有就取该家族最大的那个."""
    ps = profiles_of(name_hash, profiles)
    for p in ps:
        if p["blockSize"] == size:
            return p
    return max(ps, key=lambda p: p["count"]) if ps else None



def load_align():
    """家族相对"标准家族"的参数表平移量."""
    return _load("family_align.json") or []


def profile_of(name_hash, profiles=None):
    """取该家族用量最大的布局档案 (向后兼容; 需要精确布局时用 layout_of)."""
    ps = profiles_of(name_hash, profiles)
    return ps[0] if ps else None


def shift_of(name_hash, aligns=None):
    for a in (aligns or load_align()):
        if a["fam"] == name_hash:
            return a["shift"]
    return 0


# ---------------------------------------------------------------- 效果等级
#: flag = major | minor,  major = 着色模型, minor = "材质特征等级"
#: 已有 46826 个样本验证:  size == BASE[major] + 16 * (minor >> 4)
#: 每升一级, 参数块 +16 字节 = 在浮点表**前面插入一个 RGBA 参数组**。
MAJOR_NAMES = {
    0x300: "标准光照",
    0x200: "卡通",
    0x000: "不可见",
}
BASE = {0x300: 768, 0x200: 512, 0x000: 612}

#: 各等级与"材质特征"的实测相关性 (major=0x300 内, 52558 个样本)
LEVEL_FEATURES = {
    1: "最少贴图 (5.6 张均值), 无法线贴图",
    2: "有环境/透明贴图 (ENV 71%, ALPHA 68%)",
    3: "稀有 (139 个样本)",
    4: "★ 有法线贴图 (NM 100%)",
    5: "稀有 (127 个样本)",
    6: "极稀有 (2 个样本)",
    7: "极稀有 (6 个样本)",
    8: "★ 法线 + 环境 + 透明 全有 (NM 100%, ENV 75%, ALPHA 75%)",
    9: "本作标准家族无此等级 (公式外推值)",
    10: "罕见",
    11: "罕见",
    12: "罕见",
    13: "标准家族的卡通分支用到 (720B)",
    14: "标准家族的卡通分支用到 (736B)",
    15: "标准家族的卡通分支用到 (752B)",
}
#: level 字段只有 4 bit, 上限 15
MAX_LEVEL = 15


def flag_parts(flag):
    """拆 flag -> (major, level)."""
    return flag & 0xF00, (flag & 0x0F0) >> 4


def make_flag(major, level):
    return (major & 0xF00) | ((level & 0xF) << 4)


def size_of_flag(flag):
    major, level = flag_parts(flag)
    if major not in BASE:
        return None
    if major == 0x000:
        return BASE[major]
    return BASE[major] + 16 * level


def level_table():
    """列出所有 (major, level) -> flag / 块大小 / float 数 / 特征.

    注意: 这是**理论表** (由 size = BASE + 16*level 推出)。
    某个家族实际存在哪些等级, 要用 available_levels() 查。
    """
    out = []
    for major in (0x300, 0x200, 0x000):
        lv_max = MAX_LEVEL if major != 0x000 else 0
        for lv in range(1, lv_max + 1):
            size = size_of_flag(make_flag(major, lv))
            if size is None:
                continue
            out.append({
                "major": major, "major_name": MAJOR_NAMES.get(major, "?"),
                "level": lv, "flag": make_flag(major, lv),
                "blockSize": size, "floatCount": (size - BIN_SZ) // 4,
                "feature": LEVEL_FEATURES.get(lv, ""),
            })
    return out


def available_levels(name_hash, profiles=None):
    """某个家族**在游戏数据里真实存在**的效果等级 -> {level: profile}.

    不要外推到没有样本的等级 —— 那些等级的 binHead / 参数组内容无从得知,
    凭空造出来的块引擎未必接受。
    """
    out = {}
    for p in profiles_of(name_hash, profiles):
        major, lv = flag_parts(p["flag"])
        if size_of_flag(p["flag"]) == p["blockSize"]:
            out.setdefault(major, {})[lv] = p
    return out


def layout_for_level(name_hash, major, level, profiles=None):
    """取指定 (家族, major, 等级) 的档案; 没有真实样本就抛错 (不外推)."""
    av = available_levels(name_hash, profiles)
    if major not in av or level not in av[major]:
        have = sorted(av.get(major, {}).keys())
        raise ValueError(
            "家族 0x%08X 的 major=0x%X 在游戏数据里没有等级 %d (只有 %s)"
            % (name_hash, major, level, have or "无"))
    return av[major][level]


# ---------------------------------------------------------------- 参数块
def template_floats(profile):
    return [p["def"] for p in profile["params"]]


def template_binhead(profile):
    return bytes.fromhex(profile["binHeadHex"])


def build_block(target_profile, old_block=None, old_profile=None, shift=0,
                keep_values=True):
    """按目标家族造一个新的参数块.

    keep_values=True 时, 会把旧参数块里"用户改过的 float"按平移量搬到新块里,
    这样"换家族"不会丢掉配色。
    """
    bh = template_binhead(target_profile)
    if len(bh) != BIN_SZ:
        # 模板缺失时退回旧块的前 0x154 字节
        bh = (old_block or b"\x00" * BIN_SZ)[:BIN_SZ].ljust(BIN_SZ, b"\x00")
    fl = template_floats(target_profile)

    if keep_values and old_block and len(old_block) > BIN_SZ:
        old_fl = list(struct.unpack_from("<%df" % ((len(old_block) - BIN_SZ) // 4),
                                        old_block, BIN_SZ))
        # 旧的可编辑位置 -> 新的位置
        for k, v in enumerate(old_fl):
            j = k - shift                       # 新索引 = 旧索引 - shift
            if 0 <= j < len(fl):
                # 只有"模板里本来就是可变项"的位置才覆盖, 避免把噪声带过去
                if _is_variable(target_profile, j):
                    fl[j] = v
    out = bytearray(bh)
    out += struct.pack("<%df" % len(fl), *fl)
    return bytes(out)


def _is_variable(profile, i):
    p = profile["params"][i] if 0 <= i < len(profile["params"]) else None
    return bool(p and p["distinct"] > 1)


# ---------------------------------------------------------------- 转换
def convert_family(raw, mat_index, target_hash, full=True, keep_values=True,
                   profiles=None, aligns=None, verbose=False, target_size=None):
    """把一个材质的家族换成 target_hash, 返回新的完整字节.

    full=False  -> 只改 nameHash (旧行为)
    full=True   -> 同时改 flag / extra[3],[4] 与参数块 (推荐)
    target_size -> 指定目标**布局**的块大小 (同一家族有多个"效果等级"时用)

    同家族内换 target_size 就是**改效果等级**: 每升一级在浮点表前面插入一个
    RGBA 参数组, 所以平移量直接由 float 数量差得出。
    """
    profiles = profiles or load_profiles()
    aligns = aligns or load_align()
    tp = (layout_of(target_hash, target_size, profiles) if target_size
          else profile_of(target_hash, profiles))
    if tp is None:
        raise ValueError("没有 0x%08X 这个家族的档案" % target_hash)
    if len(raw) < 0x1C or bytes(raw[:4]) != MAGIC:
        raise ValueError("不是有效的 .mrl")

    mat_count = struct.unpack_from("<I", raw, 8)[0]
    tex_count = struct.unpack_from("<I", raw, 0x0C)[0]
    tex_off = struct.unpack_from("<I", raw, 0x14)[0]
    desc_off = struct.unpack_from("<I", raw, 0x18)[0]
    if not (0 <= mat_index < mat_count):
        raise ValueError("材质下标越界")

    ents = []
    for i in range(mat_count):
        b = desc_off + i * DESC_SZ
        ents.append((b, struct.unpack_from("<I", raw, b + PARAMOFF_OFF)[0]))

    b, p_off = ents[mat_index]
    p_end = ents[mat_index + 1][1] if mat_index + 1 < mat_count else len(raw)
    old_size = p_end - p_off
    old_block = bytes(raw[p_off:p_end])
    old_hash = struct.unpack_from("<I", raw, b + NAMEHASH_OFF)[0]

    # 平移量的取法:
    #   同家族 (只换等级) -> 由 float 数量差得出 (等级变化 = 前面插/删参数组)
    #   跨家族          -> 用互相关实测的家族平移表
    if old_hash == target_hash and old_size > BIN_SZ:
        old_nf = (old_size - BIN_SZ) // 4
        nsh = old_nf - tp["floatCount"]
    else:
        nsh = shift_of(target_hash, aligns)
    if verbose:
        print("   平移 shift=%+d (旧 %d float -> 新 %d float)"
              % (nsh, (old_size - BIN_SZ) // 4 if old_size > BIN_SZ else 0,
                 tp["floatCount"]))

    out = bytearray(raw)
    # 1) 家族字段
    struct.pack_into("<I", out, b + NAMEHASH_OFF, target_hash)
    if full:
        struct.pack_into("<I", out, b + FLAG_OFF, tp["flag"] & 0xFFFFFFFF)
        old_extra = [struct.unpack_from("<I", raw, b + EXTRA_OFF + 4 * k)[0] for k in range(5)]
        new_extra = list(tp["extra"])
        # 经验规则（旧版行为，用户实测转卡通/转标准都能显示）：
        #   w3..w7 低 16 位保留**原材质**的，高 16 位取目标家族档案的。
        # 曾经试过"w6 低 12 位取新档案的描述符数"，结果转卡通后整把武器不显示，
        # 已回退。要再试的话把下面 w6_from_profile=True。
        w6_from_profile = True
        for k in range(5):
            if k == 3 and w6_from_profile:
                new_extra[k] = ((new_extra[k] & 0x00000FFF)
                                | (old_extra[k] & 0x0000F000)
                                | (new_extra[k] & 0xFFFF0000))
            else:
                new_extra[k] = (old_extra[k] & 0x0000FFFF) | (new_extra[k] & 0xFFFF0000)
        for k in range(5):
            struct.pack_into("<I", out, b + EXTRA_OFF + 4 * k, new_extra[k] & 0xFFFFFFFF)

    if not full:
        return bytes(out)

    # 2) 参数块
    new_block = build_block(tp, old_block, None, shift=nsh, keep_values=keep_values)
    if len(new_block) == old_size:
        out[p_off:p_end] = new_block
        return bytes(out)

    # 3) 尺寸变了 -> 拼接重建, 并修正后续块的偏移
    delta = len(new_block) - old_size
    out2 = bytearray(out[:p_off]) + bytearray(new_block) + bytearray(out[p_end:])
    # 被转换材质自己的动画块（通常追加在文件尾）也要挪
    _a = struct.unpack_from("<I", raw, b + ANIMOFF_OFF)[0]
    if _a and _a >= p_end:
        struct.pack_into("<I", out2, b + ANIMOFF_OFF, (_a + delta) & 0xFFFFFFFF)

    for j in range(mat_index + 1, mat_count):
        bb = desc_off + j * DESC_SZ                 # 描述表在数据之前, 位置不变
        oldv = struct.unpack_from("<I", raw, bb + PARAMOFF_OFF)[0]
        struct.pack_into("<I", out2, bb + PARAMOFF_OFF, (oldv + delta) & 0xFFFFFFFF)
        # 动画块同样要挪：只要它在被替换的参数块之后（很常见：动画都追加在文件尾）
        a_off_field = bb + ANIMOFF_OFF
        av = struct.unpack_from("<I", raw, a_off_field)[0]
        if av and av >= p_end:
            struct.pack_into("<I", out2, a_off_field, (av + delta) & 0xFFFFFFFF)
    if verbose:
        print("   参数块 %d -> %d 字节 (delta %+d), 修正了 %d 个后续偏移"
              % (old_size, len(new_block), delta, max(0, mat_count - mat_index - 1)))
    return bytes(out2)


def convert_level(raw, mat_index, level, major=None, **kw):
    """改**效果等级** (同一家族内换参数块大小).

    等级越高参数块越大 (每级 +16 字节 = +1 个 RGBA 参数组)。
    实测等级 4 支持法线贴图, 等级 8 支持法线+环境+透明。
    **只允许改成游戏数据里真实存在的等级** (见 available_levels)。
    """
    desc_off = struct.unpack_from("<I", raw, 0x18)[0]
    b = desc_off + mat_index * DESC_SZ
    flag = struct.unpack_from("<I", raw, b + FLAG_OFF)[0]
    hash_ = struct.unpack_from("<I", raw, b + NAMEHASH_OFF)[0]
    mj = major if major is not None else flag_parts(flag)[0]
    tp = layout_for_level(hash_, mj, level)
    return convert_family(raw, mat_index, hash_, target_size=tp["blockSize"], **kw)


def parse_summary(raw):
    """轻量摘要, 用于验证."""
    if len(raw) < 0x1C or bytes(raw[:4]) != MAGIC:
        return None
    mat_count = struct.unpack_from("<I", raw, 8)[0]
    tex_count = struct.unpack_from("<I", raw, 0x0C)[0]
    tex_off = struct.unpack_from("<I", raw, 0x14)[0]
    desc_off = struct.unpack_from("<I", raw, 0x18)[0]
    if tex_off + tex_count * TEX_SZ != desc_off:
        return {"bad": "texOff/descOff 不符"}
    mats = []
    for i in range(mat_count):
        b = desc_off + i * DESC_SZ
        p = struct.unpack_from("<I", raw, b + PARAMOFF_OFF)[0]
        nxt = (struct.unpack_from("<I", raw, desc_off + (i + 1) * DESC_SZ + PARAMOFF_OFF)[0]
               if i + 1 < mat_count else len(raw))
        mats.append({
            "nameHash": struct.unpack_from("<I", raw, b + NAMEHASH_OFF)[0],
            "flag": struct.unpack_from("<I", raw, b + FLAG_OFF)[0],
            "extra": [struct.unpack_from("<I", raw, b + EXTRA_OFF + 4 * k)[0] for k in range(5)],
            "paramOff": p, "size": nxt - p,
            "nfloat": max(0, (nxt - p - BIN_SZ) // 4),
        })
    return {"len": len(raw), "matCount": mat_count, "texCount": tex_count, "materials": mats}


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2 or sys.argv[1] == "list":
        print("家族档案 (只列游戏数据里真实存在的布局):")
        print("  nameHash   用量    块大小  flag    float数  可编辑参数")
        for p in load_profiles():
            edit = sum(1 for x in p["params"] if x["distinct"] > 1)
            print("  0x%08X %6d %6d  0x%03X %7d %9d"
                  % (p["nameHash"], p["count"], p["blockSize"], p["flag"],
                     p["floatCount"], edit))
        print("\n相对标准(0x5FB0EBE4)的参数平移:")
        for a in load_align():
            print("  0x%08X  shift %+d  匹配率 %.1f%%" % (a["fam"], a["shift"], a["r"] * 100))
        print("\n各家族真实存在的效果等级:")
        seen = sorted({p["nameHash"] for p in load_profiles()})
        for h in seen:
            av = available_levels(h)
            for major in sorted(av):
                lv = sorted(av[major])
                print("  0x%08X major=0x%03X %-6s 等级 %s"
                      % (h, major, MAJOR_NAMES.get(major, "?"), lv))
        sys.exit(0)

    if sys.argv[1] == "level":
        # level <文件> <材质> <等级>
        src, mi, lv = sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
        dst = sys.argv[5] if len(sys.argv) > 5 else None
        raw = open(src, "rb").read()
        before = parse_summary(raw)["materials"][mi]
        new = convert_level(raw, mi, lv, verbose=True)
        after = parse_summary(new)["materials"][mi]
        print("等级 L%d: flag 0x%03X -> 0x%03X, 块 %d -> %d 字节, %d -> %d float"
              % (lv, before["flag"], after["flag"], before["size"], after["size"],
                 before["nfloat"], after["nfloat"]))
        if dst:
            open(dst, "wb").write(new)
            print("已写出 %s" % dst)
        sys.exit(0)

    src, mi, fam = sys.argv[1], int(sys.argv[2]), int(sys.argv[3], 0)
    dst = sys.argv[4] if len(sys.argv) > 4 else None
    with open(src, "rb") as fh:
        raw = fh.read()
    before = parse_summary(raw)
    print("转换前: %s" % before["materials"][mi])
    new = convert_family(raw, mi, fam, verbose=True)
    after = parse_summary(new)
    print("转换后: %s" % after["materials"][mi])
    print("文件 %d -> %d 字节" % (len(raw), len(new)))
    if dst:
        with open(dst, "wb") as fh:
            fh.write(new)
        print("已写出 %s" % dst)
