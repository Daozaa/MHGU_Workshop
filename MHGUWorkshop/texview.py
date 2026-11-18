# -*- coding: utf-8 -*-
"""纯 Python 的 .tex 预览解码（不依赖 numpy / Pillow）。

给工坊用：选中 arc 里的 .tex 时直接出图；UV 拖拽窗口也用它当底图。

接口：
    info = parse_tex(data)                     # 头信息
    w, h, rgba = decode_preview(data, 256)     # 缩到 <=256 的 RGBA bytes
    png = rgba_to_png(w, h, rgba)              # bytes（PNG）
    img = photo_image(tk_master, data, 256)    # tk.PhotoImage，失败返回 None

支持格式：0x07 RGBA8 / 0x13 DXT1 / 0x17 DXT5 / 0x19 ATI1 / 0x1F ATI2
（和插件里 MTframework_MHGU_tex 的格式表一致）
"""
import struct
import zlib

MAGIC = b"TEX\x00"
VERSION_MHGU = 160

#: 格式 -> (名字, 块宽, 块高, 每块字节)
FORMATS = {
    0x07: ("RGBA8", 1, 1, 4),
    0x13: ("DXT1", 4, 4, 8),
    0x17: ("DXT5", 4, 4, 16),
    0x19: ("ATI1", 4, 4, 8),
    0x1F: ("ATI2", 4, 4, 16),
}

GOB_PATTERNS = {16: "rcrrc", 8: "crcrrc", 4: "ccrcrrc"}


class TexInfo(object):
    __slots__ = ("version", "width", "height", "format_id", "mip_count",
                 "header_size", "mips", "overall")

    @property
    def format_name(self):
        return FORMATS.get(self.format_id, ("?0x%02X" % self.format_id,))[0]

    def __str__(self):
        return "%dx%d %s mip=%d" % (self.width, self.height,
                                    self.format_name, self.mip_count)


def parse_tex(data):
    if len(data) < 20 or data[:4] != MAGIC:
        raise ValueError("不是 .tex 文件")
    v1, v2, v3, overall = struct.unpack_from("<IIII", data, 4)
    info = TexInfo()
    info.version = v1 & 0xFFF
    info.mip_count = v2 & 0x3F
    info.width = (v2 >> 6) & 0x1FFF
    info.height = (v2 >> 19) & 0x1FFF
    info.format_id = (v3 >> 8) & 0xFF
    info.overall = overall
    info.header_size = 20 + 4 * info.mip_count
    if info.format_id not in FORMATS:
        raise ValueError("未知像素格式 0x%02X" % info.format_id)
    if info.mip_count < 1:
        raise ValueError("mipCount=0")
    offs = list(struct.unpack_from("<%dI" % info.mip_count, data, 20))
    info.mips = []
    for i, off in enumerate(offs):
        nxt = offs[i + 1] if i + 1 < info.mip_count else info.overall
        start = info.header_size + off
        size = max(0, nxt - off)
        info.mips.append((max(1, info.width >> i), max(1, info.height >> i),
                          data[start:start + size]))
    return info


# ---------------- GOB 反 swizzle ----------------

def _gob_dims(bpb):
    """一个 GOB 覆盖多少块（照插件：64/bpb × 8）。"""
    if 64 % bpb:
        raise ValueError("bytes_per_block=%d 不能整除 64" % bpb)
    return 64 // bpb, 8


def _gob_local(pattern, iny, inx):
    """GOB 内部 (iny, inx) -> 局部序号（位序按 pattern：r=行位, c=列位）。"""
    val = 0
    ri = ci = 0
    for pos, ch in enumerate(pattern):
        if ch == "r":
            bit = (iny >> ri) & 1
            ri += 1
        else:
            bit = (inx >> ci) & 1
            ci += 1
        val |= bit << pos
    return val


def _swizzle_k(padded_by):
    """每列 GOB 数 -> 交错位数 k（上限 4，实测 2048 贴图用 k=4）。"""
    gobs = max(1, padded_by // 8)
    k = gobs.bit_length() - 1
    if (1 << k) != gobs:
        raise ValueError("GOB 行数 %d 不是 2 的幂（高度不合规）" % gobs)
    return min(k, 4)


def _padded_blocks(w, h, bw, bh, bpb):
    gw, gh = _gob_dims(bpb)
    bx = max(1, (w + bw - 1) // bw)
    by = max(1, (h + bh - 1) // bh)
    bx = (bx + gw - 1) // gw * gw
    by = (by + gh - 1) // gh * gh
    return bx, by


def deswizzle(raw, w, h, bw, bh, bpb):
    """原始字节 -> 块网格 rows[by][bx]，每格 bpb 字节（只保留有效块）。"""
    pbx, pby = _padded_blocks(w, h, bw, bh, bpb)
    need = pbx * pby * bpb
    if len(raw) < need:
        raise ValueError("数据不足：需要 %d，实际 %d" % (need, len(raw)))
    gw, gh = _gob_dims(bpb)
    pattern = GOB_PATTERNS[bpb]
    k = _swizzle_k(pby)
    gx_n = pbx // gw

    bx_n = max(1, (w + bw - 1) // bw)
    by_n = max(1, (h + bh - 1) // bh)

    rows = []
    for y in range(by_n):
        gy, iny = divmod(y, gh)
        row = []
        for x in range(bx_n):
            gx, inx = divmod(x, gw)
            gob_seq = ((gy >> k) * (gx_n << k) + gx * (1 << k) +
                       (gy & ((1 << k) - 1)))
            idx = gob_seq * (gw * gh) + _gob_local(pattern, iny, inx)
            off = idx * bpb
            row.append(raw[off:off + bpb])
        rows.append(row)
    return rows


# ---------------- 块解码 ----------------

def _rgb565(c):
    r = ((c >> 11) & 0x1F) * 255 // 31
    g = ((c >> 5) & 0x3F) * 255 // 63
    b = (c & 0x1F) * 255 // 31
    return r, g, b


def _bc1_colors(block):
    c0, c1 = struct.unpack_from("<HH", block, 0)
    bits = struct.unpack_from("<I", block, 4)[0]
    r0, g0, b0 = _rgb565(c0)
    r1, g1, b1 = _rgb565(c1)
    if c0 > c1:
        palette = [(r0, g0, b0), (r1, g1, b1),
                   ((2 * r0 + r1) // 3, (2 * g0 + g1) // 3, (2 * b0 + b1) // 3),
                   ((r0 + 2 * r1) // 3, (g0 + 2 * g1) // 3, (b0 + 2 * b1) // 3)]
    else:
        palette = [(r0, g0, b0), (r1, g1, b1),
                   ((r0 + r1) // 2, (g0 + g1) // 2, (b0 + b1) // 2), (0, 0, 0)]
    return palette, bits


def _bc1_pixels(block):
    palette, bits = _bc1_colors(block)
    out = []
    for i in range(16):
        c = palette[(bits >> (2 * i)) & 3]
        out.append((c[0], c[1], c[2], 255))
    return out


def _bc4_channel(block):
    a0, a1 = block[0], block[1]
    bits = block[2] | (block[3] << 8) | (block[4] << 16) | \
        (block[5] << 24) | (block[6] << 32) | (block[7] << 40)
    vals = [a0, a1]
    if a0 > a1:
        for i in range(1, 7):
            vals.append(((7 - i) * a0 + i * a1) // 7)
    else:
        for i in range(1, 5):
            vals.append(((5 - i) * a0 + i * a1) // 5)
        vals += [0, 255]
    out = []
    for i in range(16):
        out.append(vals[(bits >> (3 * i)) & 7])
    return out


def decode_blocks_reduced(flat_rows, fmt_id, bx, by, bw, bh):
    """把块网格解码成 (bx*bw) x (by*bh) 的 RGBA 行列表（每行 bytearray）。"""
    name = FORMATS[fmt_id][0]
    W = bx * bw
    rows = [bytearray(W * 4 * bh) for _ in range(by)]
    for r in range(by):
        base = r * bh
        for c in range(bx):
            block = flat_rows[r][c]
            if name == "RGBA8":
                px = [(block[2], block[1], block[0], block[3])]
                for yy in range(bh):
                    off = (base + yy) * 4
                    off = yy * W * 4 + c * 4
                    rows[r][off:off + 4] = bytes(px[0])
                continue
            if name == "DXT1":
                px = _bc1_pixels(block)
            elif name == "DXT5":
                alphas = _bc4_channel(block[:8])
                px = [(p[0], p[1], p[2], alphas[i])
                      for i, p in enumerate(_bc1_pixels(block[8:16]))]
            elif name == "ATI1":
                vals = _bc4_channel(block)
                px = [(v, v, v, 255) for v in vals]
            elif name == "ATI2":
                rx = _bc4_channel(block[:8])
                gx = _bc4_channel(block[8:16])
                px = [(rx[i], gx[i], 0, 255) for i in range(16)]
            else:
                return None
            for yy in range(bh):
                prow = rows[r]
                for xx in range(bw):
                    p = px[yy * bw + xx]
                    off = (yy * W + c * bw + xx) * 4
                    prow[off] = p[0]
                    prow[off + 1] = p[1]
                    prow[off + 2] = p[2]
                    prow[off + 3] = p[3]
    return rows, W, by * bh


def decode_preview(data, max_side=256):
    """解码第 1 个 mip，按整数步长缩到 <= max_side，返回 (w, h, rgba)。"""
    info = parse_tex(data)
    name, bw, bh, bpb = FORMATS[info.format_id]
    mw, mh, raw = info.mips[0]
    if mw > max_side * 2 or mh > max_side * 2:
        # 只解需要的块：跳到第 step 块
        step_b = max(1, mw // max_side)
        step_w = step_b * bw
        sub_w = max(bw, (mw // step_w) * bw)
        sub_h = max(bh, (mh // step_b) * bh)
        grid = deswizzle(raw, mw, mh, bw, bh, bpb)
        gx = sub_w // bw
        gy = sub_h // bh
        pick = [row[:gx] for row in grid[:gy]]
        rows, W, H = decode_blocks_reduced(pick, info.format_id,
                                           gx, gy, bw, bh)
        return W, H, b"".join(bytes(r) for r in rows)
    grid = deswizzle(raw, mw, mh, bw, bh, bpb)
    bx = (mw + bw - 1) // bw
    by = (mh + bh - 1) // bh
    rows, W, H = decode_blocks_reduced([row[:bx] for row in grid[:by]],
                                       info.format_id, bx, by, bw, bh)
    out = b"".join(bytes(r) for r in rows)
    if W <= max_side and H <= max_side:
        return W, H, out
    # 最近邻缩小
    step = max(1, (W + max_side - 1) // max_side)
    sw, sh = W // step, H // step
    buf = bytearray(sw * sh * 4)
    for y in range(sh):
        src = (y * step) * W * 4
        for x in range(sw):
            s = src + (x * step) * 4
            d = (y * sw + x) * 4
            buf[d:d + 4] = out[s:s + 4]
    return sw, sh, bytes(buf)


# ---------------- PNG ----------------

def rgba_to_png(w, h, rgba):
    """把 RGBA bytes 编码成 PNG（自带 zlib，不依赖 Pillow）。"""
    raw = bytearray()
    stride = w * 4
    for y in range(h):
        raw.append(0)
        raw += rgba[y * stride:(y + 1) * stride]

    def chunk(tag, payload):
        return (struct.pack(">I", len(payload)) + tag + payload +
                struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(raw), 6))
    png += chunk(b"IEND", b"")
    return png


def nearest_resize(rgba, w, h, tw, th):
    """最近邻缩放（源驱动铺块，够快）。"""
    tw, th = max(1, int(tw)), max(1, int(th))
    if (w, h) == (tw, th):
        return rgba
    out = bytearray(tw * th * 4)
    for sy in range(h):
        y0 = sy * th // h
        y1 = max(y0 + 1, (sy + 1) * th // h)
        srow = rgba[sy * w * 4:(sy + 1) * w * 4]
        if tw == w:
            row = srow
        else:
            row = bytearray(tw * 4)
            for sx in range(w):
                x0 = sx * tw // w
                x1 = max(x0 + 1, (sx + 1) * tw // w)
                row[x0 * 4:x1 * 4] = srow[sx * 4:sx * 4 + 4] * (x1 - x0)
        for y in range(y0, y1):
            o = y * tw * 4
            out[o:o + tw * 4] = row
    return bytes(out)


def photo_image(master, data, max_side=256):
    """返回 tk.PhotoImage；保证长边 <= max_side（大贴图不会只显示一角）。"""
    import base64
    import tkinter as tk
    w, h, rgba = decode_preview(data, max_side * 2)
    if max(w, h) > max_side:
        k = (max(w, h) + max_side - 1) // max_side
        nw, nh = max(1, w // k), max(1, h // k)
        rgba = nearest_resize(rgba, w, h, nw, nh)
        w, h = nw, nh
    png = rgba_to_png(w, h, rgba)
    return tk.PhotoImage(master=master, data=base64.b64encode(png).decode("ascii"))


def checker_rgba(w=64, h=64):
    buf = bytearray(w * h * 4)
    for y in range(h):
        for x in range(w):
            v = 200 if ((x // 8) + (y // 8)) % 2 else 120
            o = (y * w + x) * 4
            buf[o] = buf[o + 1] = buf[o + 2] = v
            buf[o + 3] = 255
    return w, h, bytes(buf)


# ---------------- DXT5 编码（纯 Python） ----------------

def _block_pixels(rgba, w, h, bx, by, bw=4, bh=4):
    """取一个块的像素（越界用边缘像素补）。"""
    out = []
    for y in range(by, by + bh):
        yy = min(h - 1, y)
        row = yy * w * 4
        for x in range(bx, bx + bw):
            xx = min(w - 1, x)
            o = row + xx * 4
            out.append((rgba[o], rgba[o + 1], rgba[o + 2], rgba[o + 3]))
    return out


def _encode_alpha_block(alphas):
    """8 字节：a0,a1 + 48 位索引（8 插值模式）。"""
    a0 = max(alphas)
    a1 = min(alphas)
    if a0 == a1:
        return bytes([a0, a1, 0, 0, 0, 0, 0, 0])
    # a0 > a1 时用 8 值插值
    if a0 <= a1:
        a0, a1 = a1, a0
    table = [a0, a1]
    for i in range(1, 7):
        table.append(((7 - i) * a0 + i * a1) // 7)
    bits = 0
    for i, a in enumerate(alphas):
        best, bd = 0, 999
        for k, v in enumerate(table):
            d = abs(int(a) - int(v))
            if d < bd:
                bd, best = d, k
        bits |= best << (3 * i)
    return bytes([a0, a1]) + bits.to_bytes(6, "little")


def _encode_color_block(px):
    """8 字节：c0,c1（RGB565）+ 32 位 2bit 索引。"""
    cols = [(p[0], p[1], p[2]) for p in px]
    avg = tuple(sum(c[i] for c in cols) // len(cols) for i in range(3))
    # 用最大最小亮度方向做端点
    lum = [0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2] for c in cols]
    i_hi = max(range(len(cols)), key=lambda k: lum[k])
    i_lo = min(range(len(cols)), key=lambda k: lum[k])
    hi, lo = cols[i_hi], cols[i_lo]
    if hi == lo:
        hi = tuple(min(255, v + 8) for v in avg)
        lo = tuple(max(0, v - 8) for v in avg)

    def to565(c):
        return ((c[0] >> 3) << 11) | ((c[1] >> 2) << 5) | (c[2] >> 3)

    c0, c1 = to565(hi), to565(lo)
    if c0 < c1:
        c0, c1 = c1, c0
        hi, lo = lo, hi
    r0, g0, b0 = _rgb565(c0)
    r1, g1, b1 = _rgb565(c1)
    table = [(r0, g0, b0), (r1, g1, b1),
             ((2 * r0 + r1) // 3, (2 * g0 + g1) // 3, (2 * b0 + b1) // 3),
             ((r0 + 2 * r1) // 3, (g0 + 2 * g1) // 3, (b0 + 2 * b1) // 3)]
    bits = 0
    for i, c in enumerate(cols):
        best, bd = 0, 1 << 30
        for k, v in enumerate(table):
            d = ((c[0] - v[0]) ** 2 + (c[1] - v[1]) ** 2 + (c[2] - v[2]) ** 2)
            if d < bd:
                bd, best = d, k
        bits |= best << (2 * i)
    return struct.pack("<HH", c0, c1) + bits.to_bytes(4, "little")


def encode_dxt5(rgba, w, h):
    """RGBA bytes -> DXT5 块数据（w/h 必须是 4 的倍数）。"""
    bw = (w + 3) // 4
    bh = (h + 3) // 4
    out = bytearray()
    for by in range(bh):
        for bx in range(bw):
            px = _block_pixels(rgba, w, h, bx * 4, by * 4)
            out += _encode_alpha_block([p[3] for p in px])
            out += _encode_color_block(px)
    return bytes(out)


def downsample_rgba(rgba, w, h):
    """2x2 盒式平均，返回 (w//2, h//2, rgba)。"""
    nw, nh = max(1, w // 2), max(1, h // 2)
    out = bytearray(nw * nh * 4)
    for y in range(nh):
        for x in range(nw):
            acc = [0, 0, 0, 0]
            cnt = 0
            for dy in (0, 1):
                yy = min(h - 1, y * 2 + dy)
                for dx in (0, 1):
                    xx = min(w - 1, x * 2 + dx)
                    o = (yy * w + xx) * 4
                    for i in range(4):
                        acc[i] += rgba[o + i]
                    cnt += 1
            o2 = (y * nw + x) * 4
            for i in range(4):
                out[o2 + i] = acc[i] // cnt
    return nw, nh, bytes(out)


def swizzle_blocks(block_list, w, h, bpb):
    """block_list = 行主序的块列表（每块 bpb 字节）-> GOB swizzle 后的字节流。"""
    bw = (w + 3) // 4
    bh = (h + 3) // 4
    pbx, pby = _padded_blocks(w, h, 4, 4, bpb)
    gw, gh = _gob_dims(bpb)
    pattern = GOB_PATTERNS[bpb]
    k = _swizzle_k(pby)
    gx_n = pbx // gw
    buf = bytearray(pbx * pby * bpb)
    for y in range(bh):
        gy, iny = divmod(y, gh)
        for x in range(bw):
            gx, inx = divmod(x, gw)
            gob_seq = ((gy >> k) * (gx_n << k) + gx * (1 << k) +
                       (gy & ((1 << k) - 1)))
            idx = gob_seq * (gw * gh) + _gob_local(pattern, iny, inx)
            off = idx * bpb
            src = (y * bw + x) * bpb
            buf[off:off + bpb] = block_list[src:src + bpb]
    return bytes(buf)


def encode_tex_like(template, rgba):
    """按模板（尺寸/格式/mip 数/头部常量）重新编码整张贴图。

    目前只实现 DXT5 路径（最常见的武器/防具贴图）。
    """
    info = parse_tex(template)
    if info.format_name != "DXT5":
        raise ValueError("目前只能按模板重编码 DXT5（这张是 %s）" % info.format_name)
    w, h = info.width, info.height
    if len(rgba) != w * h * 4:
        # 尺寸不一致：就近缩放
        raise ValueError("像素尺寸不对：需要 %dx%d，收到 %d 字节" % (w, h, len(rgba)))

    payload = bytearray()
    offsets = []
    cur_w, cur_h, cur = w, h, rgba
    for i in range(info.mip_count):
        if i:
            cur_w, cur_h, cur = downsample_rgba(cur, cur_w, cur_h)
        # 编码时按 4 对齐补边
        pad_w = ((cur_w + 3) // 4) * 4
        pad_h = ((cur_h + 3) // 4) * 4
        if pad_w != cur_w or pad_h != cur_h:
            padded = bytearray(pad_w * pad_h * 4)
            for y in range(pad_h):
                sy = min(cur_h - 1, y)
                for x in range(pad_w):
                    sx = min(cur_w - 1, x)
                    so = (sy * cur_w + sx) * 4
                    do = (y * pad_w + x) * 4
                    padded[do:do + 4] = cur[so:so + 4]
            data = encode_dxt5(bytes(padded), pad_w, pad_h)
        else:
            data = encode_dxt5(cur, cur_w, cur_h)
        offsets.append(len(payload))
        payload += swizzle_blocks(data, cur_w, cur_h, 16)

    v1, v2, v3 = struct.unpack_from("<III", template, 4)
    header = bytearray(template[:info.header_size])
    struct.pack_into("<%dI" % info.mip_count, header, 20, *offsets)
    body = bytes(header) + bytes(payload)
    # 更新 overall 大小
    header_only = bytearray(body)
    struct.pack_into("<I", header_only, 16, len(payload))
    return bytes(header_only)

