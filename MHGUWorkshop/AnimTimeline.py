# -*- coding: utf-8 -*-
"""材质动画时间轴（内嵌面板版）

作为 ttk.Frame 直接放进工坊「动画」页；也可以被 Toplevel 包一层单独开窗。

能力：
  * 轨道列表 + 时间轴（关键帧可拖、双击加、右键删、播放头、播放）
  * 选中关键帧后改数值 / 取色
  * 「＋ 属性…」：从游戏里抓到的真实动画属性里挑一条加上（不用先套预设）
  * UV 编辑器：导入底图 + UV 图，拖紫框改 U/V 并自动 K 帧，滚轮改缩放
  * 保存：写回材质（on_apply）与落盘（on_save）
"""
import base64
import json
import os
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk

import MrlEditor as ME
import texview

MFX = None
CATALOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "anim_tracks.json")
_CATALOG = None
#: 「复制动画 / 粘贴动画」的剪贴板（跨材质切换保留；只存字节）
_ANIM_CLIP = {}


def catalog():
    global _CATALOG
    if _CATALOG is None:
        try:
            with open(CATALOG_PATH, encoding="utf-8") as fh:
                _CATALOG = json.load(fh)
        except Exception:
            _CATALOG = []
    return _CATALOG



def cn_of(label):
    """把 CBMaterial.fUVTransform 这种名字翻成中文。"""
    short = label.split(".")[-1]
    for it in catalog():
        if it.get("label", "").split(".")[-1] == short and it.get("cn"):
            return it["cn"]
    return ""

def _label_of(tr):
    raw = None
    if MFX and os.path.exists(MFX):
        try:
            cb, var = ME.anim_track_label(MFX, tr["cb"], tr["var"])
            raw = cb + "." + var
        except Exception:
            raw = None
    if raw is None:
        # 拿 var 去目录里反查（MFX 缺失也能显示中文）
        for it in catalog():
            if it.get("var") == tr.get("var"):
                raw = it["label"]
                break
    if raw is None:
        raw = "cb:%08X.f%d" % (tr["cb"], (tr["var"] >> 12) & 0xFF)
    cn = cn_of(raw)
    return ("%s  (%s)" % (cn, raw.split(".")[-1])) if cn else raw


class TimelinePanel(ttk.Frame):
    ROW_H = 24
    MARGIN_L = 150
    MARGIN_T = 26
    UV_SIZE = 400

    def __init__(self, parent, mrlfile, mat_index, on_save=None,
                 tex_provider=None, on_apply=None, palette=None):
        ttk.Frame.__init__(self, parent)
        self.pal = palette or {}
        self.f = mrlfile
        self.mi = mat_index
        self.on_save = on_save
        self.on_apply = on_apply
        self.tex_provider = tex_provider
        self.base_photo = None
        self.uv_photo = None
        self.zoom = 6.0
        self.sel = None
        self.drag = None
        self.uvd = None
        self.playhead = 0
        self.playing = False
        self.entries = []
        self.rows = []
        self.uv_size = 420
        self.uv_alpha = 1.0
        self.base_src = None
        self.uv_src = None
        self.base_items = []
        self.uv_item = None
        self._tile = None
        self._tile_size = (0, 0)
        self._uv_photo_cache = {}
        self.uv_pending = None
        self._drag_uv = None
        self._img_cache = {}
        self.load()
        self._build()

    # ---------------- 数据 ----------------
    def load(self):
        m = self.f.materials[self.mi]
        self.entries = []
        if m.anim_size:
            try:
                self.entries = ME.parse_anim_block(
                    bytes(self.f.raw[m.anim_off:m.anim_off + m.anim_size]))
            except Exception:
                self.entries = []
        if not self.entries:
            self.entries = [dict(name=0xF05CF980, frames=90, flags=0x40007,
                                 off=8, cbs=[], tracks=[])]
        self.rows = []
        for ei, en in enumerate(self.entries):
            for ti, tr in enumerate(en["tracks"]):
                self.rows.append((ei, ti, _label_of(tr)))
        self.max_frame = max([en.get("frames", 0) for en in self.entries] + [90])

    # ---------------- UI ----------------
    def _build(self):
        bar1 = ttk.Frame(self)
        bar1.pack(fill="x")
        try:
            _slot = self.f.material_tex_slot(self.mi)
        except Exception:
            _slot = 0
        ttk.Label(bar1, text="材质 %d（贴图槽 %d）" % (self.mi, _slot),
                  font=("", 10, "bold")).pack(side="left")
        ttk.Label(bar1, text="  总帧数").pack(side="left")
        self.frames_var = tk.StringVar(value=str(self.max_frame))
        ttk.Entry(bar1, textvariable=self.frames_var, width=6).pack(side="left", padx=4)
        ttk.Button(bar1, text="应用帧数", command=self.apply_frames).pack(side="left")
        ttk.Label(bar1, text="   预设").pack(side="left")
        try:
            self._presets = list(ME.ANIM_PRESETS) + list(ME.load_user_presets())
        except Exception:
            self._presets = list(ME.ANIM_PRESETS)
        names = [p["name"] for p in self._presets]
        self.preset_var = tk.StringVar(value=names[0] if names else "")
        ttk.Combobox(bar1, textvariable=self.preset_var, width=14, state="readonly",
                     values=names).pack(side="left", padx=4)
        ttk.Button(bar1, text="载入", command=self.load_preset).pack(side="left")
        ttk.Button(bar1, text="复制动画", width=8,
                   command=self.copy_anim).pack(side="left", padx=(10, 2))
        ttk.Button(bar1, text="粘贴动画", width=8,
                   command=self.paste_anim).pack(side="left", padx=(2, 0))
        ttk.Button(bar1, text="保存 arc", command=self.save_all).pack(side="right", padx=(6, 0))
        ttk.Button(bar1, text="应用到材质", command=self.apply).pack(side="right")

        bar2 = ttk.Frame(self)
        bar2.pack(fill="x", pady=(4, 0))
        ttk.Button(bar2, text="▶ 播放", command=self.toggle_play).pack(side="left")
        self.time_lbl = ttk.Label(bar2, text="帧 0", width=7, foreground="#2d6cdf")
        self.time_lbl.pack(side="left", padx=4)
        ttk.Button(bar2, text="＋ 关键帧", command=self.add_key).pack(side="left", padx=(6, 0))
        ttk.Button(bar2, text="－ 关键帧", command=self.del_key).pack(side="left", padx=4)
        ttk.Button(bar2, text="铺满总帧数", command=self.stretch_to_total).pack(
            side="left", padx=(10, 4))
        ttk.Button(bar2, text="逐帧平滑", command=self.smooth_tracks).pack(
            side="left", padx=(4, 0))
        ttk.Button(bar2, text="转 UV2（平滑）", command=self.convert_uv2).pack(
            side="left", padx=(4, 0))
        ttk.Button(bar2, text="＋ 属性…", command=self.add_property).pack(side="left", padx=(10, 4))
        ttk.Button(bar2, text="删属性", command=self.del_property).pack(side="left")
        ttk.Button(bar2, text="存预设", command=self.save_preset).pack(side="left", padx=(10, 4))
        ttk.Button(bar2, text="全览", command=lambda: self.fit_view()).pack(side="left", padx=(10, 0))
        self.uv_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar2, text="UV 编辑器", variable=self.uv_var,
                        command=self._toggle_uv).pack(side="left", padx=(10, 0))
        self.autok_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar2, text="拖动即 K 帧", variable=self.autok_var
                        ).pack(side="left", padx=6)

        # ---- 上下可拖：上 = UV 编辑器，下 = 时间轴 ----
        self.vsplit = ttk.PanedWindow(self, orient="vertical")
        self.vsplit.pack(fill="both", expand=True, pady=(6, 0))

        uvbox = ttk.Frame(self.vsplit)
        bottom = ttk.Frame(self.vsplit)
        self._uvbox = uvbox
        self.vsplit.add(uvbox, weight=2)
        uvbox.bind("<Configure>", self._on_uvbox_resize)
        self.vsplit.add(bottom, weight=3)

        # UV 区：整体居中
        uvcenter = ttk.Frame(uvbox)
        uvcenter.pack(expand=True)
        left = ttk.Frame(uvcenter)
        left.pack(side="left")
        self.uv_canvas = tk.Canvas(left, width=self.uv_size, height=self.uv_size,
                                   background="#2b2b2b", highlightthickness=1,
                                   highlightbackground="#555")
        self.uv_canvas.pack()
        self.uv_canvas.bind("<Button-1>", self.uv_down)
        self.uv_canvas.bind("<B1-Motion>", self.uv_move)
        self.uv_canvas.bind("<ButtonRelease-1>", self._uv_release)
        self.uv_canvas.bind("<MouseWheel>", lambda e: self.uv_wheel(e.delta))

        uvbar = ttk.Frame(uvbox)
        uvbar.pack(side="bottom", fill="x", pady=(2, 4))
        self.uv_now = ttk.Label(uvbar,
                                text="U +0.000   V +0.000   缩放 1.00,1.00",
                                foreground="#2d6cdf")
        self.uv_now.pack(side="left")
        self.k_btn = ttk.Button(uvbar, text="K 帧", width=6,
                                command=self.k_frame)
        self.k_btn.pack(side="right")
        self.uv_state = ttk.Label(uvbar, text="", foreground="#888")
        self.uv_state.pack(side="right", padx=(0, 8))

        side = ttk.Frame(uvcenter)
        side.pack(side="left", anchor="n", padx=(12, 0))
        ttk.Label(side, text="UV 编辑器", font=("", 10, "bold")).pack(anchor="w")
        ttk.Label(side, foreground="#888",
                  text="拖 = 改 U/V（Shift 锁直线）\n"
                       "滚轮 = 改 UV 缩放（数值同步）\n"
                       "底图跟着 UV 走，UV 图固定不动").pack(anchor="w", pady=(2, 8))
        ttk.Button(side, text="导入底图…", command=self.pick_image).pack(anchor="w")
        ttk.Button(side, text="导入 UV 图…", command=self.pick_uv_image
                   ).pack(anchor="w", pady=4)
        ttk.Button(side, text="清空图片", command=self.clear_images).pack(anchor="w")
        ttk.Button(side, text="重置 U/V 与缩放", command=self.reset_uv
                   ).pack(anchor="w", pady=(4, 0))
        ttk.Label(side, text="UV 图透明度").pack(anchor="w", pady=(10, 0))
        self.alpha_var = tk.DoubleVar(value=100.0)
        ttk.Scale(side, from_=0, to=100, variable=self.alpha_var, length=150,
                  command=lambda v: self.set_uv_alpha(float(v))).pack(anchor="w")
        self.uv_zoom_lbl = ttk.Label(side, text="滚轮：改 UV 缩放", foreground="#2d6cdf")
        self.uv_zoom_lbl.pack(anchor="w", pady=(6, 0))
        self.uv_info = ttk.Label(side, text="", foreground="#888")
        self.uv_info.pack(anchor="w", pady=(4, 0))

        # ---- 下：轨道 + 时间轴 ----
        left2 = ttk.Frame(bottom, width=210)
        left2.pack(side="left", fill="y")
        left2.pack_propagate(False)
        ttk.Label(left2, text="轨道", foreground="#888").pack(anchor="w", padx=4)
        self.track_lb = tk.Listbox(left2, exportselection=False, borderwidth=0,
                                   highlightthickness=0, activestyle="none")
        self.track_lb.pack(fill="both", expand=True, padx=4, pady=2)
        self.track_lb.bind("<<ListboxSelect>>", lambda e: self.redraw())

        rightcol = ttk.Frame(bottom)
        rightcol.pack(side="left", fill="both", expand=True)
        self.canvas = tk.Canvas(rightcol, background="#1f1f24", highlightthickness=0)
        self.canvas.pack(side="top", fill="both", expand=True)
        self.canvas.bind("<Button-1>", self.on_down)
        self.canvas.bind("<B1-Motion>", self.on_move)
        self.canvas.bind("<ButtonRelease-1>", self.on_up)
        self.canvas.bind("<Double-Button-1>", self.on_double)
        self.canvas.bind("<Button-3>", self._ctx_menu)
        self.canvas.bind("<Configure>", lambda e: self._on_canvas_resize())
        self.canvas.bind("<MouseWheel>", lambda e: self._on_wheel(e))
        self.canvas.bind("<Shift-MouseWheel>", lambda e: self.zoom_at(e.delta))

        self.hbar = ttk.Scrollbar(rightcol, orient="horizontal",
                                  command=self.canvas.xview)
        self.hbar.pack(side="bottom", fill="x")
        self.canvas.configure(xscrollcommand=self.hbar.set)

        ed = ttk.Frame(self)
        ed.pack(fill="x", pady=(4, 0))
        ttk.Label(ed, text="关键帧：").pack(side="left")
        self.key_lbl = ttk.Label(ed, text="（未选）", foreground="#2d6cdf")
        self.key_lbl.pack(side="left")
        self.vars = []
        self.entries_w = []
        for _i in range(8):
            var = tk.StringVar()
            ent = ttk.Entry(ed, textvariable=var, width=7)
            self.vars.append(var)
            self.entries_w.append(ent)
        self.pick_btn = ttk.Button(ed, text="取色", command=self.pick_color)
        ttk.Button(ed, text="应用数值", command=self.commit_values).pack(side="left", padx=6)

        self._fill_tracks()
        self.apply_palette(self.pal)
        self.bind_all("<Control-c>", lambda e: self.copy_key(), add="+")
        self.bind_all("<Control-v>", lambda e: self.paste_key(), add="+")
        self.after(80, self.fit_view)
        self.after(200, self._init_sash)

        self.redraw()

    def _rebuild_rows(self):
        self.rows = []
        for ei, en in enumerate(self.entries):
            for ti, tr in enumerate(en["tracks"]):
                self.rows.append((ei, ti, _label_of(tr)))
        self.max_frame = max([en.get("frames", 0) for en in self.entries] + [90])

    def _init_sash(self):
        try:
            h = self.winfo_height()
            if h < 300:
                return
            self.vsplit.sashpos(0, max(260, min(int(h * 0.52), h - 240)))
        except Exception:
            pass

    def _fill_tracks(self):
        self.track_lb.delete(0, "end")
        if not self.rows:
            self.track_lb.insert("end", "（还没有轨道 → 点「＋ 属性…」或载入预设）")
            return
        for _ei, _ti, label in self.rows:
            self.track_lb.insert("end", label)

    def _toggle_uv(self):
        try:
            if self.uv_var.get():
                if str(self._uvbox) not in self.vsplit.panes():
                    self.vsplit.insert(0, self._uvbox, weight=2)
            else:
                self.vsplit.forget(self._uvbox)
        except Exception:
            pass
        self.redraw()

    # ---------------- 轨道 ----------------
    def _selected_row(self):
        sel = self.track_lb.curselection()
        if sel and sel[0] < len(self.rows):
            return sel[0]
        return 0 if self.rows else None

    def add_property(self):
        items = catalog()
        if not items:
            messagebox.showinfo("加属性", "找不到属性目录 anim_tracks.json")
            return
        dlg = tk.Toplevel(self)
        dlg.title("加一条动画属性")
        dlg.geometry("720x460")
        ttk.Label(dlg, text="选一条动画属性（中文名在左，来源 arc 在右）：",
                  foreground="#666").pack(anchor="w", padx=8, pady=4)
        lb = tk.Listbox(dlg)
        lb.pack(fill="both", expand=True, padx=8)
        for it in items:
            src = (it.get("src") or "").replace("\\", "/").split("/")[-1]
            lb.insert("end", "%-22s %-5s ← %s"
                      % (it.get("cn") or it["label"],
                         it.get("kind_cn", ""), src))

        def ok():
            sel = lb.curselection()
            if not sel:
                return
            self._add_track(items[sel[0]])
            dlg.destroy()

        row = ttk.Frame(dlg)
        row.pack(fill="x", padx=8, pady=6)
        ttk.Button(row, text="加上", command=ok).pack(side="right")
        ttk.Button(row, text="取消", command=dlg.destroy).pack(side="right", padx=6)
        lb.bind("<Double-Button-1>", lambda e: ok())

    def _add_track(self, it):
        en = self.entries[0]
        vals = list(it.get("values") or [])
        kind = it["kind"]
        if kind in (1, 17, 33):
            vals = (vals + [1.0, 1.0, 1.0])[:3]
        elif kind in (16, 32):
            vals = [(vals[0] if vals else 1.0)]
        elif not vals:
            vals = [0.0]
        rows = [[0] + [float(v) for v in vals],
                [int(self.max_frame)] + [float(v) for v in vals]]
        en["tracks"].append(dict(cb=it["cb"], var=it["var"], kind=kind,
                                 off=0, keys=rows))
        if not en.get("cbs"):
            en["cbs"] = [it["cb"]]
        self._rebuild_rows()
        self._fill_tracks()
        self.track_lb.selection_clear(0, "end")
        self.track_lb.selection_set(len(self.rows) - 1)
        self.redraw()

    def del_property(self):
        row = self._selected_row()
        if row is None or not self.rows:
            return
        ei, ti, label = self.rows[row]
        if not messagebox.askyesno("删属性", "删除轨道 %s？" % label):
            return
        del self.entries[ei]["tracks"][ti]
        self.sel = None
        self._rebuild_rows()
        self._fill_tracks()
        self.redraw()

    def load_preset(self):
        name = self.preset_var.get()
        for p in getattr(self, "_presets", ME.ANIM_PRESETS):
            if p["name"] == name:
                try:
                    self.entries = ME.parse_anim_block(base64.b64decode(p["blk"]))
                except Exception as exc:
                    messagebox.showerror("载入预设", str(exc))
                    return
                self._rebuild_rows()
                self._fill_tracks()
                self.sel = None
                self.redraw()
                return

    def save_preset(self):
        blk = ME.serialize_anim_block(self.entries)
        nm = ME._ask_string("存为预设", "预设名字：", "我的动画")
        if not nm:
            return
        total, rep = ME.add_user_preset(nm.strip(), "%d 帧（时间轴）" % self.max_frame, blk)
        messagebox.showinfo("存为预设", "%s「%s」，共 %d 条"
                            % ("覆盖" if rep else "新增", nm.strip(), total))

    # ---------------- 复制 / 粘贴动画（2026-11-14） ----------------
    def copy_anim(self):
        try:
            self.apply(silent=True)
        except Exception:
            pass
        m = self.f.materials[self.mi]
        if not m.anim_size:
            messagebox.showinfo("复制动画", "材质 %d 没有动画块" % self.mi)
            return
        _ANIM_CLIP["blk"] = bytes(self.f.raw[m.anim_off:m.anim_off + m.anim_size])
        _ANIM_CLIP["mi"] = self.mi
        messagebox.showinfo("复制动画",
                            "已复制材质 %d 的动画（%d 字节），切到目标材质后点「粘贴动画」"
                            % (self.mi, len(_ANIM_CLIP["blk"])))

    def paste_anim(self):
        blk = _ANIM_CLIP.get("blk")
        if not blk:
            messagebox.showinfo("粘贴动画", "先在一个材质上点「复制动画」")
            return
        try:
            self.f.add_animation_block(blk, [self.mi])
        except Exception as exc:                        # noqa: BLE001
            messagebox.showerror("粘贴动画", str(exc))
            return
        self.load()
        self._rebuild_rows()
        self._fill_tracks()
        self.sel = None
        self.redraw()
        if self.on_apply:
            try:
                self.on_apply()
            except Exception:
                pass
        messagebox.showinfo("粘贴动画", "已把材质 %s 的动画贴到材质 %d（%d 字节）"
                            % (_ANIM_CLIP.get("mi", "?"), self.mi, len(blk)))

    # ---------------- 主题 / 自适应 ----------------
    def apply_palette(self, pal):
        self.pal = pal or {}
        bg = self.pal.get("bg", "#1f1f24")
        panel = self.pal.get("panel", "#26262c")
        fg = self.pal.get("fg", "#e6e6ea")
        field = self.pal.get("field", "#33333a")
        sel = self.pal.get("sel", "#5a4b8a")
        try:
            self.track_lb.configure(background=field, foreground=fg,
                                    selectbackground=sel, selectforeground="#ffffff")
            self.canvas.configure(background=bg)
            self.uv_canvas.configure(background=panel)
        except Exception:
            pass

    def reset_uv(self):
        """把当前帧的 U/V 归零、缩放回 1。"""
        ur = self._ensure_uv_track()
        if ur is None:
            return
        ei, ti, _ = ur
        ki = self._ensure_key(ei, ti)
        if ki is None:
            return
        key = self.entries[ei]["tracks"][ti]["keys"][ki]
        while len(key) < 5:
            key.append(1.0)
        key[1] = 0.0
        key[2] = 0.0
        key[3] = 1.0
        key[4] = 1.0
        self._tile = None
        self._rebuild_base_tiles()
        self.redraw_uv_fast()
        self.update_editor()

    def clear_images(self):
        self.base_photo = None
        self.uv_photo = None
        self._cache_key = None
        self._cache_img = None
        self.redraw()

    def _on_canvas_resize(self):
        if getattr(self, "_fit_pending", False) or not self.rows:
            self.redraw()
            return
        if not getattr(self, "_user_zoom", False):
            self.fit_view(redraw=False)
        self.redraw()

    def fit_view(self, redraw=True):
        """让整段帧范围刚好放进画布。"""
        w = max(self.canvas.winfo_width(), 200)
        span = max(1, self.max_frame)
        self.zoom = max(0.05, (w - self.MARGIN_L - 30) / span)
        self.playhead = self.playhead
        if redraw:
            self.redraw()

    def _on_wheel(self, ev):
        if ev.state & 0x0004:          # Ctrl
            self.zoom_at(ev.delta)
        else:
            self.canvas.xview_scroll(-1 if ev.delta > 0 else 1, "units")

    # ---------------- 绘制 ----------------
    def redraw(self):
        c = self.canvas
        c.delete("all")
        W = max(c.winfo_width(), 400)
        H = max(c.winfo_height(), 200)
        span = max(1, self.max_frame)
        total_w = self.MARGIN_L + span * self.zoom + 40
        c.configure(scrollregion=(0, 0, max(total_w, W), H))

        # 标尺：主刻度（带数字）+ 次刻度
        major = 10
        while major * self.zoom < 46:
            major *= 5
        minor = max(1, major // 5)
        for fr in range(0, span + 1, minor):
            x = self.MARGIN_L + fr * self.zoom
            if x > max(total_w, W):
                break
            is_major = (fr % major == 0)
            c.create_line(x, 0 if is_major else 12, x, 18 if is_major else 16,
                          fill="#555" if is_major else "#3a3a42")
            if is_major:
                c.create_text(x, 6, text=str(fr), fill="#9aa")
        c.create_line(0, 18, max(total_w, W), 18, fill="#40404a")

        # 轨道行
        for i, (ei, ti, label) in enumerate(self.rows):
            y = self.MARGIN_T + i * self.ROW_H + self.ROW_H // 2
            if i % 2 == 0:
                c.create_rectangle(0, y - self.ROW_H // 2, max(total_w, W),
                                   y + self.ROW_H // 2, fill="#232329", outline="")
            c.create_text(6, y, text=label, anchor="w", fill="#cfd3dd")
            c.create_line(0, y + self.ROW_H // 2, max(total_w, W),
                          y + self.ROW_H // 2, fill="#2a2a30")
            tr = self.entries[ei]["tracks"][ti]
            for ki, key in enumerate(tr["keys"]):
                x = self.MARGIN_L + key[0] * self.zoom
                sel = (self.sel == (i, ki))
                c.create_polygon(x, y - 7, x + 7, y, x, y + 7, x - 7, y,
                                 fill="#e0533d" if sel else "#8b5cf6",
                                 outline="#ffffff" if sel else "#1a1a1f")

        # 播放头
        px = self.MARGIN_L + self.playhead * self.zoom
        c.create_line(px, 0, px, H, fill="#f5c542", width=2)
        c.create_text(px + 6, H - 10, text="帧 %d" % self.playhead, fill="#f5c542")

        if self.uv_var.get():
            self.draw_uv()

    # ---------------- UV 编辑器 ----------------
    def _scale_block(self, rgba, sw, sh, tw, th):
        """源驱动最近邻缩放（按源像素整块铺，比逐目标像素快很多）。"""
        tw, th = max(1, int(tw)), max(1, int(th))
        out = bytearray(tw * th * 4)
        for sy in range(sh):
            y0 = sy * th // sh
            y1 = max(y0 + 1, (sy + 1) * th // sh)
            srow = rgba[sy * sw * 4:(sy + 1) * sw * 4]
            if tw == sw:
                row = srow
            else:
                row = bytearray(tw * 4)
                for sx in range(sw):
                    x0 = sx * tw // sw
                    x1 = max(x0 + 1, (sx + 1) * tw // sw)
                    px = srow[sx * 4:sx * 4 + 4]
                    row[x0 * 4:x1 * 4] = px * (x1 - x0)
            for y in range(y0, y1):
                o = y * tw * 4
                out[o:o + tw * 4] = row
        return bytes(out)

    def _resample(self, rgba, w, h, tw, th):
        """最近邻缩放。"""
        if (w, h) == (tw, th):
            return rgba
        out = bytearray(tw * th * 4)
        for y in range(th):
            sy = min(h - 1, y * h // th)
            srow = sy * w * 4
            drow = y * tw * 4
            for x in range(tw):
                sx = min(w - 1, x * w // tw)
                so = srow + sx * 4
                do = drow + x * 4
                out[do:do + 4] = rgba[so:so + 4]
        return bytes(out)

    def _photo_from_rgba(self, rgba, w, h):
        png = texview.rgba_to_png(w, h, rgba)
        return tk.PhotoImage(master=self, data=base64.b64encode(png).decode("ascii"))

    def _photo_with_alpha(self, rgba, w, h, alpha):
        """把 alpha 通道按比例压一遍（UV 图透明度用）。"""
        if alpha >= 0.999:
            return self._photo_from_rgba(rgba, w, h)
        buf = bytearray(rgba)
        a8 = int(max(0.0, min(1.0, alpha)) * 255)
        for i in range(3, len(buf), 4):
            buf[i] = buf[i] * a8 // 255
        return self._photo_from_rgba(bytes(buf), w, h)

    def _read_image(self, path):
        img = tk.PhotoImage(master=self, file=path)
        w, h = img.width(), img.height()
        buf = bytearray(w * h * 4)
        for y in range(h):
            row = y * w * 4
            for x in range(w):
                s = img.get(x, y)
                if isinstance(s, (tuple, list)):
                    r, g, b = int(s[0]), int(s[1]), int(s[2])
                else:
                    r, g, b = (int(v) for v in str(s).split())
                o = row + x * 4
                buf[o], buf[o + 1], buf[o + 2] = r, g, b
                try:
                    buf[o + 3] = 0 if img.transparency_get(x, y) else 255
                except Exception:
                    buf[o + 3] = 255
        return w, h, bytes(buf)

    def _uv_canvas_size(self):
        try:
            box = self._uvbox
            w = box.winfo_width() - 250      # 右边说明栏
            h = box.winfo_height() - 56
            if w < 60 or h < 60:
                return getattr(self, "uv_size", 320)
            return int(max(180, min(w, h, 720)))
        except Exception:
            return getattr(self, "uv_size", 320)

    def _on_uvbox_resize(self, _ev=None):
        if getattr(self, "_resizing", False):
            return
        size = self._uv_canvas_size()
        if abs(size - getattr(self, "uv_size", 0)) < 12:
            return
        self._resizing = True
        self.uv_size = size
        self.uv_canvas.configure(width=size, height=size)
        self._tile = None
        self._rebuild_base_tiles()
        self.redraw_uv_fast()
        self._resizing = False

    # ---------- 图片导入 ----------
    def _set_base(self, path):
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            w, h, rgba = self._read_image(path)
            self.base_src = (w, h, rgba)
            self.base_norm = None
        finally:
            self.config(cursor="")
        self._tile = None
        self.uv_info.config(text="底图 %dx%d" % (w, h))
        self._rebuild_base_tiles()
        self.redraw_uv_fast()

    def _set_uv(self, path):
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            w, h, rgba = self._read_image(path)
            self.uv_src = (w, h, rgba)
            self.uv_norm = self._resample(rgba, w, h, self.uv_size, self.uv_size)
        finally:
            self.config(cursor="")
        self._uv_photo_cache = {}
        self.uv_info.config(text="UV 图 %dx%d" % (w, h))
        self.redraw_uv_fast()

    def pick_image(self):
        p = filedialog.askopenfilename(
            parent=self, title="选底图（跟着 UV 动的那张贴图）",
            filetypes=[("图片", "*.png;*.jpg;*.jpeg;*.gif;*.bmp"), ("所有", "*.*")])
        if p:
            self._set_base(p)

    def pick_uv_image(self):
        p = filedialog.askopenfilename(
            parent=self, title="选 UV 图（固定不动，可调透明度）",
            filetypes=[("图片", "*.png;*.jpg;*.jpeg;*.gif;*.bmp"), ("所有", "*.*")])
        if p:
            self._set_uv(p)

    def clear_images(self):
        self.base_src = None
        self.base_norm = None
        self.uv_src = None
        self.uv_norm = None
        self._tile = None
        self._uv_photo_cache = {}
        self.base_items = []
        self.uv_item = None
        self._tile_size = (0, 0)
        try:
            self.uv_info.config(text="图片已清空")
        except Exception:
            pass
        self.uv_canvas.delete("all")
        self.redraw_uv_fast()
        self.redraw()

    def set_uv_alpha(self, val):
        self.uv_alpha = max(0.0, min(100.0, float(val))) / 100.0
        self._uv_photo_cache = {}
        self.redraw_uv_fast()

    # ---------- 当前 UV 值 ----------

    def _uv_display(self):
        """显示用数值：有"待定值"就先用待定值。"""
        vals = self._uv_values()
        if self.uv_pending is not None:
            pu, pv, psu, psv = self.uv_pending
            if vals:
                return (vals[0], vals[1], vals[2], pu, pv, psu, psv)
            return (None, None, None, pu, pv, psu, psv)
        return vals

    def _update_uv_now(self):
        if getattr(self, "uv_now", None) is None:
            return
        v = self._uv_display()
        if not v:
            self.uv_now.config(text="U +0.000   V +0.000   缩放 1.00,1.00")
            self.uv_state.config(text="没有 UV 轨道", foreground="#888")
            return
        self.uv_now.config(text="U %+.3f   V %+.3f   缩放 %.2f,%.2f"
                                % (v[3], v[4], v[5], v[6]))
        if self.uv_pending is not None:
            self.uv_state.config(text="待定（点 K 帧写入第 %d 帧）" % self.playhead,
                                 foreground="#e0533d")
        elif v[2] is not None:
            self.uv_state.config(text="该帧已有关键帧", foreground="#2f9e44")
        else:
            self.uv_state.config(text="该帧无关键帧（拖完点 K 帧）",
                                 foreground="#888")

    def k_frame(self):
        """把当前显示值写成第 playhead 帧的关键帧。"""
        ur = self._ensure_uv_track()
        if ur is None:
            return
        ei, ti, _ = ur
        v = self._uv_display()
        if not v:
            return
        tr = self.entries[ei]["tracks"][ti]
        ki = self._key_at(ei, ti, self.playhead)
        if ki is None:
            arity = len(tr["keys"][0]) if tr["keys"] else 6
            row = [int(self.playhead), v[3], v[4], v[5], v[6]]
            while len(row) < arity:
                row.append(0.0)
            tr["keys"].append(row)
            tr["keys"].sort(key=lambda k: k[0])
        else:
            key = tr["keys"][ki]
            while len(key) < 5:
                key.append(1.0)
            key[1], key[2], key[3], key[4] = v[3], v[4], v[5], v[6]
        self.uv_pending = None
        self._tile = None
        self._rebuild_base_tiles()
        self.redraw_uv_fast()
        self.redraw()
        self._update_uv_now()

    def _uv_values(self):
        ur = self._uv_row()
        if ur is None:
            return None
        ei, ti, _ = self.rows[ur]
        tr = self.entries[ei]["tracks"][ti]
        ki = self._key_at(ei, ti, self.playhead)
        vals = (list(tr["keys"][ki][1:]) if ki is not None
                else self._values_at(tr, self.playhead))
        u = float(vals[0]) if len(vals) > 0 else 0.0
        v = float(vals[1]) if len(vals) > 1 else 0.0
        su = float(vals[2]) if len(vals) > 2 else 1.0
        sv = float(vals[3]) if len(vals) > 3 else 1.0
        return (ei, ti, ki, u, v, su, sv)

    # ---------- 底图瓦片（只在“尺寸/缩放/换图”时重建）----------
    MAX_BUILD = 768
    MAX_FINAL = 2048

    def _make_tile(self, tw, th):
        """生成瓦片：先压到 MAX_FINAL 以内，超过 MAX_BUILD 用 zoom 放大（C 实现）。"""
        w, h, rgba = self.base_src
        tw = max(4, int(tw))
        th = max(4, int(th))
        big = max(tw, th)
        self._zoom_clamped = big > self.MAX_FINAL
        if big > self.MAX_FINAL:
            f = self.MAX_FINAL / float(big)
            tw = max(4, int(tw * f))
            th = max(4, int(th * f))
            big = max(tw, th)
        if big <= self.MAX_BUILD:
            scaled = self._scale_block(rgba, w, h, tw, th)
            self._tile_actual = (tw, th)
            return self._photo_from_rgba(scaled, tw, th)
        k = (big + self.MAX_BUILD - 1) // self.MAX_BUILD
        tw2, th2 = max(4, tw // k), max(4, th // k)
        scaled = self._scale_block(rgba, w, h, tw2, th2)
        base = self._photo_from_rgba(scaled, tw2, th2)
        photo = base.zoom(k, k)
        self._tile_actual = (tw2 * k, th2 * k)
        return photo

    def _rebuild_base_tiles(self):
        cv = self.uv_canvas
        cv.delete("base")
        self.base_items = []
        if not getattr(self, "base_src", None):
            self._tile = None
            return
        vals = self._uv_values()
        su = vals[5] if vals else 1.0
        sv = vals[6] if vals else 1.0
        size = self.uv_size
        tw = max(8, int(size * abs(su)))
        th = max(8, int(size * abs(sv)))
        if not getattr(self, "_tile", None) or self._tile_size != (tw, th):
            self._tile = self._make_tile(tw, th)
            self._tile_size = getattr(self, "_tile_actual", (tw, th))
        tw, th = self._tile_size
        nx = (size + tw - 1) // tw + 2
        ny = (size + th - 1) // th + 2
        for i in range(-1, nx):
            for j in range(-1, ny):
                self.base_items.append(cv.create_image(i * tw, j * th,
                                                       image=self._tile,
                                                       anchor="nw", tags="base"))
        self._layer_order()

    def _layer_order(self):
        """顺序：网格 < 底图 < UV 图 < 文字。"""
        cv = self.uv_canvas
        try:
            cv.tag_lower("grid")
            if getattr(self, "uv_item", None):
                cv.tag_raise(self.uv_item)
            cv.tag_raise("label")
            cv.tag_raise("hint")
        except Exception:
            pass

    # ---------- 绘制 ----------
    def draw_uv(self):
        self.redraw_uv_fast()

    def redraw_uv_fast(self):
        cv = self.uv_canvas
        size = self.uv_size
        # 背景网格（只在尺寸变化时重建）
        if getattr(self, "_grid_size", None) != size:
            cv.delete("grid")
            for i in range(0, size, 32):
                for j in range(0, size, 32):
                    if ((i // 32) + (j // 32)) % 2 == 0:
                        cv.create_rectangle(i, j, i + 32, j + 32, fill="#33333a",
                                            outline="", tags="grid")
            cv.tag_lower("grid")
            self._grid_size = size

        if not self.base_items:
            cv.delete("hint")
            cv.create_text(size // 2, 20, text="「导入底图…」= 跟着 UV 动的贴图",
                           fill="#ccc", tags="hint")
        else:
            cv.delete("hint")

        # UV 图 + 透明度
        vals = self._uv_display()
        if getattr(self, "uv_src", None):
            key = round(getattr(self, "uv_alpha", 1.0), 2)
            cache = getattr(self, "_uv_photo_cache", None)
            if cache is None:
                cache = self._uv_photo_cache = {}
            if key not in cache:
                cache[key] = self._photo_with_alpha(self.uv_norm, size, size, key)
                if len(cache) > 12:
                    cache.clear()
                    cache[key] = self._photo_with_alpha(self.uv_norm, size, size, key)
            photo = cache[key]
            if getattr(self, "uv_item", None):
                cv.itemconfigure(self.uv_item, image=photo)
            else:
                self.uv_item = cv.create_image(0, 0, image=photo, anchor="nw",
                                               tags="uvi")
        elif getattr(self, "uv_item", None):
            cv.delete(self.uv_item)
            self.uv_item = None

        self._place_tiles()

        # 底部数值（只更新文字，不重建）
        if vals:
            text = ("U%+.3f V%+.3f  缩放 %.3f,%.3f  %s%s"
                    % (vals[3], vals[4], vals[5], vals[6],
                       "关键帧" if vals[2] is not None else "插值",
                       "  (显示已达上限)" if getattr(self, "_zoom_clamped", False) else ""))
            color = "#fff"
        else:
            text = "拖一下 → 自动建 UV 轨道"
            color = "#f5c542"
        if not getattr(self, "_label_item", None):
            self._label_item = cv.create_text(6, size - 10, anchor="w",
                                              fill=color, text=text, tags="label")
        else:
            cv.itemconfigure(self._label_item, text=text, fill=color,
                             state="normal")
            try:
                cv.coords(self._label_item, 6, size - 10)
            except Exception:
                pass
        self._layer_order()

    def _move_tiles_by(self, ddx, ddy):
        """按像素平移底图瓦片；越界的瓦片按一个周期回卷（图案是无缝重复的）。"""
        if not self.base_items or not ddx and not ddy:
            return
        cv = self.uv_canvas
        tw, th = self._tile_size
        size = self.uv_size
        for it in self.base_items:
            x, y = cv.coords(it)
            x += ddx
            y += ddy
            while x < -tw:
                x += tw
            while x > size:
                x -= tw
            while y < -th:
                y += th
            while y > size:
                y -= th
            cv.coords(it, x, y)

    def _place_tiles(self):
        if not self.base_items:
            return
        vals = self._uv_values()
        u = vals[3] if vals else 0.0
        v = vals[4] if vals else 0.0
        size = self.uv_size
        tw, th = self._tile_size
        # 偏移要按瓦片自身的周期取模，否则缩放后跨过 0 会跳一格
        dx = (u * size) % tw
        dy = (v * size) % th
        n = 0
        nx = (size + tw - 1) // tw + 2
        ny = (size + th - 1) // th + 2
        for i in range(-1, nx):
            for j in range(-1, ny):
                if n >= len(self.base_items):
                    return
                self.uv_canvas.coords(self.base_items[n], dx + i * tw, dy + j * th)
                n += 1

    def _rebuild_soon(self):
        """滚轮连点时只重建一次瓦片（防抖）。"""
        job = getattr(self, "_rebuild_job", None)
        if job:
            try:
                self.after_cancel(job)
            except Exception:
                pass
        self._rebuild_job = self.after(45, self._do_rebuild)

    def _do_rebuild(self):
        self._rebuild_job = None
        self._tile = None
        self._rebuild_base_tiles()
        self.redraw_uv_fast()

    def _refresh_uv_text(self):
        """不重建任何 item，只改文字。"""
        vals = self._uv_values()
        if not vals or not getattr(self, "_label_item", None):
            return
        self.uv_canvas.itemconfigure(
            self._label_item,
            text="U%+.3f V%+.3f  缩放 %.3f,%.3f  %s"
                 % (vals[3], vals[4], vals[5], vals[6],
                    "关键帧" if vals[2] is not None else "插值"),
            fill="#fff")

    def _sync_entries_silently(self, u, v):
        """把 U/V 同步到下面的数值框（不 pack/forget，避免闪烁）。"""
        if not self.sel:
            return
        try:
            if len(self.vars) > 1:
                self.vars[1].set(self._fmt(u))
            if len(self.vars) > 2:
                self.vars[2].set(self._fmt(v))
        except Exception:
            pass

    def _uv_release(self, _ev=None):
        self.uvd = None
        self._drag_uv = None

    # ---------- 拖动 ----------
    def uv_down(self, ev):
        ur = self._ensure_uv_track()
        if ur is None:
            return
        vals = self._uv_values()
        if not vals:
            return
        self.uvd = (ev.x, ev.y, vals[3], vals[4])
        self._drag_uv = (vals[3], vals[4])

    def uv_move(self, ev):
        if not self.uvd:
            return
        vals = self._uv_values()
        if not vals:
            return
        ei, ti, ki, u0, v0, su, sv = vals
        x0, y0, uu, vv = self.uvd
        dx = ev.x - x0
        dy = ev.y - y0
        if getattr(ev, "state", 0) & 0x0001:      # Shift 锁直线
            if abs(dx) >= abs(dy):
                dy = 0
            else:
                dx = 0
        size = float(self.uv_size)
        u = uu + dx / size
        v = vv + dy / size
        pu, pv = getattr(self, "_drag_uv", (u, v))
        ddx = (u - pu) * size
        ddy = (v - pv) * size
        self._drag_uv = (u, v)

        ki = self._key_at(ei, ti, self.playhead)
        if ki is None and self.autok_var.get():
            ki = self._ensure_key(ei, ti)
        if ki is None:
            # 没有关键帧：先存待定值，点「K 帧」才写入
            base = self.uv_pending or (su or 1.0, sv or 1.0)
            self.uv_pending = (round(u, 4), round(v, 4),
                               float(base[0]), float(base[1]))
            self._move_tiles_by(ddx, ddy)
            self._refresh_uv_text()
            self._sync_entries_silently(u, v)
            self._update_uv_now()
            return
        key = self.entries[ei]["tracks"][ti]["keys"][ki]
        while len(key) < 5:
            key.append(1.0)
        key[1] = round(u, 4)
        key[2] = round(v, 4)
        self._move_tiles_by(ddx, ddy)
        self._refresh_uv_text()
        self._sync_entries_silently(u, v)
        self._update_uv_now()

    def uv_wheel(self, delta):
        """滚轮改 UV 缩放（su/sv）；没关键帧时改待定值。"""
        ur = self._ensure_uv_track()
        if ur is None:
            return
        vals = self._uv_values()
        if not vals:
            return
        ei, ti, _ki, _u, _v, su, sv = vals
        f = 1.1 if delta > 0 else 1 / 1.1
        ki = self._key_at(ei, ti, self.playhead)
        if ki is None:
            base = self.uv_pending or (0.0, 0.0, su or 1.0, sv or 1.0)
            self.uv_pending = (base[0], base[1],
                               round(max(0.05, min(20.0, float(base[2]) * f)), 3),
                               round(max(0.05, min(20.0, float(base[3]) * f)), 3))
            self._update_uv_now()
            self._rebuild_soon()
            return
        key = self.entries[ei]["tracks"][ti]["keys"][ki]
        while len(key) < 5:
            key.append(1.0)
        key[3] = round(max(0.05, min(20.0, float(key[3]) * f)), 3)
        key[4] = round(max(0.05, min(20.0, float(key[4]) * f)), 3)
        self.update_editor()
        self._update_uv_now()
        self._rebuild_soon()

    def copy_key(self):
        if not self.sel:
            return
        i, ki = self.sel
        ei, ti, _ = self.rows[i]
        key = list(self.entries[ei]["tracks"][ti]["keys"][ki])
        self.clip = (ti, key)
        try:
            self.master.config(cursor="")
        except Exception:
            pass

    def paste_key(self):
        clip = getattr(self, "clip", None)
        row = self._selected_row()
        if not clip or row is None:
            messagebox.showinfo("粘贴", "先复制一个关键帧，并选中一条轨道")
            return
        _, key = clip
        ei, ti, _ = self.rows[row]
        tr = self.entries[ei]["tracks"][ti]
        new_key = list(key)
        new_key[0] = int(self.playhead)
        for k in tr["keys"]:
            if int(k[0]) == int(self.playhead):
                k[1:] = new_key[1:]
                break
        else:
            tr["keys"].append(new_key)
        tr["keys"].sort(key=lambda k: k[0])
        self.update_editor()
        self.redraw()

    def move_key_to_playhead(self):
        if not self.sel:
            return
        i, ki = self.sel
        ei, ti, _ = self.rows[i]
        tr = self.entries[ei]["tracks"][ti]
        tgt = int(self.playhead)
        for j, k in enumerate(tr["keys"]):
            if j != ki and int(k[0]) == tgt:
                messagebox.showinfo("时间轴", "第 %d 帧已有关键帧" % tgt)
                return
        tr["keys"][ki][0] = tgt
        tr["keys"].sort(key=lambda k: k[0])
        for j, k in enumerate(tr["keys"]):
            if int(k[0]) == int(self.playhead):
                self.sel = (i, j)
        self.update_editor()
        self.redraw()

    def _ctx_menu(self, ev):
        hit = self._pick_at(ev.x, ev.y)
        if hit:
            self.sel = hit
            self.update_editor()
            self.redraw()
        m = tk.Menu(self, tearoff=0)
        m.add_command(label="复制关键帧  Ctrl+C", command=self.copy_key)
        m.add_command(label="粘贴到播放头  Ctrl+V", command=self.paste_key)
        m.add_separator()
        m.add_command(label="移到播放头", command=self.move_key_to_playhead)
        m.add_command(label="删除关键帧  Del", command=self.del_key)
        m.add_separator()
        m.add_command(label="全览（缩放到全部帧）", command=lambda: self.fit_view())
        try:
            m.tk_popup(ev.x_root, ev.y_root)
        finally:
            m.grab_release()

    # ---------------- 播放头 ----------------
    def set_playhead(self, fr):
        self.playhead = max(0, min(self.max_frame, int(fr)))
        try:
            self.time_lbl.config(text="帧 %d" % self.playhead)
        except Exception:
            pass
        self.redraw()

    def toggle_play(self):
        self.playing = not self.playing
        if self.playing:
            self._tick()

    def _tick(self):
        if not self.playing:
            return
        self.set_playhead((self.playhead + 1) % (self.max_frame + 1))
        self.after(16, self._tick)

    def _values_at(self, tr, frame):
        keys = sorted(tr["keys"], key=lambda k: k[0])
        if not keys:
            return []
        if frame <= keys[0][0]:
            return list(keys[0][1:])
        if frame >= keys[-1][0]:
            return list(keys[-1][1:])
        for a, b in zip(keys, keys[1:]):
            if a[0] <= frame <= b[0]:
                span = max(1e-6, b[0] - a[0])
                t01 = (frame - a[0]) / span
                return [float(a[i + 1]) + (float(b[i + 1]) - float(a[i + 1])) * t01
                        for i in range(min(len(a), len(b)) - 1)]
        return list(keys[-1][1:])

    def _uv_var(self):
        cand = next((x for x in catalog() if x["label"].endswith("fUVTransform")), None)
        return cand["var"] if cand else None

    def _uv_row(self):
        """找 UV 轨道：先看名字，再看 var（避免 MFX 缺失时认不出来而重复加轨道）。"""
        var = self._uv_var()
        for i, (ei, ti, label) in enumerate(self.rows):
            if "UVTransform" in label:
                return i
            try:
                if var is not None and self.entries[ei]["tracks"][ti]["var"] == var:
                    return i
            except Exception:
                pass
        return None

    def _ensure_uv_track(self):
        row = self._uv_row()
        if row is not None:
            return self.rows[row]
        cand = next((x for x in catalog() if x["label"].endswith("fUVTransform")), None)
        if not cand:
            return None
        # 已经有同 var 的轨道（只是名字认不出来）就不再重复加
        for ei, en in enumerate(self.entries):
            for ti, tr in enumerate(en["tracks"]):
                if tr.get("var") == cand["var"]:
                    self._rebuild_rows()
                    row = self._uv_row()
                    return self.rows[row] if row is not None else None
        self._add_track(cand)
        row = self._uv_row()
        return self.rows[row] if row is not None else None

    def _key_at(self, ei, ti, frame):
        tr = self.entries[ei]["tracks"][ti]
        for ki, k in enumerate(tr["keys"]):
            if int(k[0]) == int(frame):
                return ki
        return None

    def _ensure_key(self, ei, ti, frame=None):
        frame = self.playhead if frame is None else frame
        tr = self.entries[ei]["tracks"][ti]
        ki = self._key_at(ei, ti, frame)
        if ki is not None:
            return ki
        if not self.autok_var.get():
            return None
        vals = self._values_at(tr, frame)
        arity = len(tr["keys"][0]) if tr["keys"] else 2
        row = [int(frame)] + (vals + [1.0] * arity)[:arity - 1]
        tr["keys"].append(row)
        tr["keys"].sort(key=lambda k: k[0])
        return self._key_at(ei, ti, frame)

    # ---------------- UV ----------------
    def _pick_at(self, x, y):
        row = int((y - self.MARGIN_T) // self.ROW_H)
        if not (0 <= row < len(self.rows)):
            return None
        fr = (x - self.MARGIN_L) / max(self.zoom, 1e-6)
        ei, ti, _ = self.rows[row]
        for ki, key in enumerate(self.entries[ei]["tracks"][ti]["keys"]):
            if abs(key[0] - fr) * self.zoom <= 8:
                return (row, ki)
        return None

    def on_down(self, ev):
        if ev.y < self.MARGIN_T:
            self.set_playhead((ev.x - self.MARGIN_L) / max(self.zoom, 1e-6))
            return
        hit = self._pick_at(ev.x, ev.y)
        if hit:
            self.sel = hit
            ei, ti, _ = self.rows[hit[0]]
            self.drag = (hit, ev.x,
                         self.entries[ei]["tracks"][ti]["keys"][hit[1]][0])
            self.update_editor()
            self.redraw()
        else:
            self.sel = None
            self.update_editor()
            self.redraw()

    def on_move(self, ev):
        if not self.drag:
            return
        (row, ki), x0, f0 = self.drag
        ei, ti, _ = self.rows[row]
        tr = self.entries[ei]["tracks"][ti]
        nf = int(round(f0 + (ev.x - x0) / max(self.zoom, 1e-6)))
        nf = max(0, min(self.max_frame, nf))
        # 目标帧已被别的关键帧占用 → 停在前一个位置，避免重复帧
        for j, k in enumerate(tr["keys"]):
            if j != ki and int(k[0]) == nf:
                return
        tr["keys"][ki][0] = nf
        tr["keys"].sort(key=lambda k: k[0])
        for j, k in enumerate(tr["keys"]):
            if int(k[0]) == nf:
                self.sel = (row, j)
        self.update_editor()
        self.redraw()

    def on_up(self, _ev):
        self.drag = None

    def on_double(self, ev):
        row = int((ev.y - self.MARGIN_T) // self.ROW_H)
        if not (0 <= row < len(self.rows)):
            return
        fr = max(0, min(self.max_frame,
                        int(round((ev.x - self.MARGIN_L) / max(self.zoom, 1e-6)))))
        ei, ti, _ = self.rows[row]
        tr = self.entries[ei]["tracks"][ti]
        arity = len(tr["keys"][0]) if tr["keys"] else 2
        if self._key_at(ei, ti, fr) is None:
            vals = self._values_at(tr, fr)
            rowvals = [int(fr)] + [float(v) for v in vals]
            while len(rowvals) < arity:
                rowvals.append(0.0)
            tr["keys"].append(rowvals[:arity])
            tr["keys"].sort(key=lambda k: k[0])
        self.track_lb.selection_clear(0, "end")
        self.track_lb.selection_set(row)
        for j, k in enumerate(tr["keys"]):
            if int(k[0]) == fr:
                self.sel = (row, j)
        self.update_editor()
        self.redraw()

    def on_right(self, ev):
        hit = self._pick_at(ev.x, ev.y)
        if not hit:
            return
        row, ki = hit
        ei, ti, _ = self.rows[row]
        tr = self.entries[ei]["tracks"][ti]
        if len(tr["keys"]) <= 1:
            messagebox.showinfo("时间轴", "至少保留一个关键帧")
            return
        del tr["keys"][ki]
        self.sel = None
        self.update_editor()
        self.redraw()

    def zoom_at(self, delta):
        self._user_zoom = True
        self.zoom = max(0.5, min(40, self.zoom * (1.15 if delta > 0 else 1 / 1.15)))
        self.redraw()

    # ---------------- 数值编辑 ----------------
    def update_editor(self):
        for wgt in self.entries_w:
            wgt.pack_forget()
        self.pick_btn.pack_forget()
        if not self.sel:
            self.key_lbl.config(text="（未选）")
            return
        i, ki = self.sel
        ei, ti, label = self.rows[i]
        key = self.entries[ei]["tracks"][ti]["keys"][ki]
        self.key_lbl.config(text="%s  第 %d 帧" % (label, key[0]))
        self.vars[0].set(str(key[0]))
        n = min(len(key) - 1, len(self.vars) - 1)
        for j in range(n):
            self.vars[j + 1].set(self._fmt(key[j + 1]))
        for j in range(n):
            self.entries_w[j].pack(side="left", padx=2)
        if n >= 3:
            self.pick_btn.pack(side="left", padx=4)

    @staticmethod
    def _fmt(v):
        try:
            return ("%.3f" % float(v)).rstrip("0").rstrip(".")
        except Exception:
            return str(v)

    def commit_values(self):
        if not self.sel:
            return
        i, ki = self.sel
        ei, ti, _ = self.rows[i]
        key = self.entries[ei]["tracks"][ti]["keys"][ki]
        try:
            newf = int(float(self.vars[0].get()))
            for j, k in enumerate(self.entries[ei]["tracks"][ti]["keys"]):
                if j != ki and int(k[0]) == newf:
                    messagebox.showinfo("时间轴", "第 %d 帧已有关键帧，换个帧号" % newf)
                    return
            key[0] = newf
            for j in range(len(key) - 1):
                if j + 1 < len(self.vars):
                    key[j + 1] = float(self.vars[j + 1].get())
        except Exception as exc:
            messagebox.showerror("时间轴", "数值不合法：%s" % exc)
            return
        tr2 = self.entries[ei]["tracks"][ti]
        tr2["keys"].sort(key=lambda k: k[0])
        for j, k in enumerate(tr2["keys"]):
            if int(k[0]) == int(key[0]):
                self.sel = (i, j)
                break
        self.update_editor()
        self.redraw()

    def pick_color(self):
        if not self.sel:
            return
        i, ki = self.sel
        ei, ti, _ = self.rows[i]
        key = self.entries[ei]["tracks"][ti]["keys"][ki]
        init = "#%02x%02x%02x" % tuple(
            max(0, min(255, int(float(v) * 255))) for v in key[1:4])
        rgb, _ = colorchooser.askcolor(init, parent=self, title="选颜色")
        if not rgb:
            return
        for j in range(3):
            key[j + 1] = round(rgb[j] / 255.0, 4)
        self.update_editor()
        self.redraw()

    def add_key(self):
        row = self._selected_row()
        if row is None:
            messagebox.showinfo("时间轴", "先加一条属性")
            return
        ei, ti, _ = self.rows[row]
        tr = self.entries[ei]["tracks"][ti]
        arity = len(tr["keys"][0]) if tr["keys"] else 2
        frame = min(self.max_frame, self.playhead)
        exist = self._key_at(ei, ti, frame)
        if exist is not None:
            # 这一帧已经有钥匙了：不重复插，直接选中
            self.sel = (row, exist)
            self.track_lb.selection_clear(0, "end")
            self.track_lb.selection_set(row)
            self.update_editor()
            self.redraw()
            return
        vals = self._values_at(tr, frame)          # 按当前帧插值取值
        rowvals = [int(frame)] + [float(v) for v in vals]
        while len(rowvals) < arity:
            rowvals.append(0.0)
        tr["keys"].append(rowvals[:arity])
        tr["keys"].sort(key=lambda k: k[0])
        for j, k in enumerate(tr["keys"]):
            if int(k[0]) == int(frame):
                self.sel = (row, j)
        self.track_lb.selection_clear(0, "end")
        self.track_lb.selection_set(row)
        self.update_editor()
        self.redraw()

    def del_key(self):
        if not self.sel:
            return
        i, ki = self.sel
        ei, ti, _ = self.rows[i]
        tr = self.entries[ei]["tracks"][ti]
        if len(tr["keys"]) <= 1:
            messagebox.showinfo("时间轴", "至少保留一个关键帧")
            return
        del tr["keys"][ki]
        self.sel = None
        self.update_editor()
        self.redraw()

    def convert_uv2(self):
        """把 UV变换1（kind 0x06，游戏里常只取首尾）转成 UV变换2（0x16，官方流动都用它）。"""
        n = 0
        for en in self.entries:
            for tr in en["tracks"]:
                if (tr["kind"] & 0x0F) == 0x06:
                    tr["kind"] = (tr["kind"] & 0xF0) | 0x06
                    tr["kind"] = 0x16
                    tr["var"] = 0x85010D01
                    n += 1
        if n:
            self._rebuild_rows()
            self._fill_tracks()
            self.redraw()
        messagebox.showinfo("时间轴", "已转换 %d 条 UV 轨道为 UV2（平滑）" % n)

    def stretch_to_total(self):
        """把每条轨道的关键帧按比例铺满当前总帧数（不会增加帧数，只改间距）。"""
        try:
            total = max(1, int(float(self.frames_var.get())))
        except Exception:
            return
        self.max_frame = total
        for en in self.entries:
            en["frames"] = total
            for tr in en["tracks"]:
                keys = sorted(tr["keys"], key=lambda k: k[0])
                if len(keys) < 2:
                    continue
                src_last = max(1, int(keys[-1][0]))
                factor = total / float(src_last)
                tr["keys"] = [[max(0, min(total, int(round(k[0] * factor))))]
                              + list(k[1:]) for k in keys]
        self.sel = None
        self.update_editor()
        self.redraw()
        messagebox.showinfo("时间轴", "关键帧已铺满到 %d 帧" % total)

    def smooth_tracks(self):
        """逐帧重采样：即使引擎按离散关键帧播放，也会变成连续运动。"""
        total = self.max_frame
        step = max(1, (total + 1999) // 2000)     # 最多 2000 个关键帧
        n = 0
        for en in self.entries:
            en["frames"] = total
            for tr in en["tracks"]:
                keys = sorted(tr["keys"], key=lambda k: k[0])
                if len(keys) < 2:
                    continue
                arity = len(keys[0])
                frames = list(range(0, total + 1, step))
                if frames[-1] != total:
                    frames.append(total)
                new_keys = []
                for fr in frames:
                    vals = self._values_at(tr, fr)
                    row = [int(fr)] + [float(v) for v in vals]
                    while len(row) < arity:
                        row.append(0.0)
                    new_keys.append(row[:arity])
                tr["keys"] = new_keys
                n += 1
        self.sel = None
        self.update_editor()
        self.redraw()
        messagebox.showinfo("时间轴", "已逐帧平滑 %d 条轨道（步长 %d 帧）" % (n, step))

    def apply_frames(self):
        try:
            new_max = max(1, int(float(self.frames_var.get())))
        except Exception:
            return
        old_max = max(1, int(self.max_frame))
        if new_max != old_max:
            # 改总帧数 = 按比例拉伸/压缩全部关键帧，避免"动画在旧帧数就结束"
            factor = new_max / float(old_max)
            for en in self.entries:
                for tr in en["tracks"]:
                    tr["keys"] = [[max(0, min(new_max, int(round(k[0] * factor))))]
                                  + list(k[1:]) for k in tr["keys"]]
        self.max_frame = new_max
        for en in self.entries:
            en["frames"] = self.max_frame
            for tr in en["tracks"]:
                seen = set()
                fixed = []
                for k in sorted(tr["keys"], key=lambda k: k[0]):
                    f = max(0, min(self.max_frame, int(k[0])))
                    k[0] = f
                    if f in seen:
                        continue
                    seen.add(f)
                    fixed.append(k)
                tr["keys"] = fixed
        self.sel = None
        self.update_editor()
        self.redraw()

    # ---------------- 保存 ----------------
    def apply(self, silent=False):
        self.apply_frames()
        blk = ME.serialize_anim_block(self.entries)
        self.f.add_animation_block(blk, [self.mi])
        if self.on_apply:
            try:
                self.on_apply()
            except Exception:
                pass
        if not silent:
            messagebox.showinfo("时间轴", "已写入材质 %d（%d 字节）" % (self.mi, len(blk)))

    def save_all(self):
        try:
            self.apply(silent=True)
        except Exception as exc:
            messagebox.showerror("保存", str(exc))
            return
        if self.on_save:
            try:
                self.on_save()
                messagebox.showinfo("保存", "已写入 arc 并保存到磁盘")
            except Exception as exc:
                messagebox.showerror("保存", str(exc))


class TimelineWindow(object):
    """兼容旧接口：单独开一个窗（内部还是 TimelinePanel）。"""

    def __init__(self, master, mrlfile, mat_index, on_apply=None,
                 tex_provider=None, title_extra="", on_save=None):
        self.win = tk.Toplevel(master)
        self.win.title("材质动画时间轴  ·  材质 %d%s" % (mat_index, title_extra))
        self.win.geometry("1180x720")
        self.panel = TimelinePanel(self.win, mrlfile, mat_index,
                                   on_save=on_save, tex_provider=tex_provider,
                                   on_apply=on_apply)
        self.panel.pack(fill="both", expand=True, padx=6, pady=6)


def open_timeline(master, mrlfile, mat_index, on_apply=None, tex_provider=None,
                  on_save=None):
    return TimelineWindow(master, mrlfile, mat_index, on_apply=on_apply,
                          tex_provider=tex_provider, on_save=on_save)
