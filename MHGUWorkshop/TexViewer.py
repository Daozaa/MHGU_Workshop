import os
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

import texview

def photo_to_rgba(img):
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
            buf[o] = r
            buf[o + 1] = g
            buf[o + 2] = b
            try:
                buf[o + 3] = 0 if img.transparency_get(x, y) else 255
            except Exception:
                buf[o + 3] = 255
    return w, h, bytes(buf)

def fit_nearest(rgba, w, h, nw, nh):
    if (w, h) == (nw, nh):
        return rgba
    out = bytearray(nw * nh * 4)
    for y in range(nh):
        sy = min(h - 1, y * h // nh)
        srow = sy * w * 4
        drow = y * nw * 4
        for x in range(nw):
            sx = min(w - 1, x * w // nw)
            so = srow + sx * 4
            do = drow + x * 4
            out[do:do + 4] = rgba[so:so + 4]
    return bytes(out)

class TexViewer(tk.Toplevel):
    def __init__(self, master, tex_bytes, on_replace=None, name=""):
        tk.Toplevel.__init__(self, master)
        self.title("贴图查看  ·  %s" % (name or "tex"))
        self.geometry("760x700")
        self.data = tex_bytes
        self.on_replace = on_replace
        self.zoom = 1.0
        self.pan = (0, 0)
        self.drag = None
        self.photo = None
        self.info = texview.parse_tex(tex_bytes)

        bar = ttk.Frame(self, padding=6)
        bar.pack(fill="x")
        ttk.Label(bar, text=str(self.info), font=("", 10, "bold")).pack(side="left")
        ttk.Button(bar, text="用 PNG 替换…", command=self.replace
                   ).pack(side="right")
        ttk.Button(bar, text="导出 PNG…", command=self.export_png
                   ).pack(side="right", padx=6)
        if self.on_replace and self.info.format_id == 0x17:
            ttk.Button(bar, text="缩放 Alpha…", command=self.scale_alpha
                       ).pack(side="right")
        ttk.Button(bar, text="适应窗口", command=self.fit
                   ).pack(side="right", padx=6)
        ttk.Label(bar, text="滚轮缩放｜拖动平移", foreground="#888").pack(
            side="right", padx=10)

        self.canvas = tk.Canvas(self, background="#1b1b20", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<MouseWheel>", self.on_wheel)
        self.canvas.bind("<Button-1>", self.on_down)
        self.canvas.bind("<B1-Motion>", self.on_move)
        self.canvas.bind("<ButtonRelease-1>", lambda e: setattr(self, "drag", None))
        self.canvas.bind("<Configure>", lambda e: self.redraw())

        self._load_photo()
        self.after(150, self.fit)

    def _load_photo(self):
        self._cache_key = self._cache_img = None
        try:
            self.photo = texview.photo_image(self, self.data, 1024)
        except Exception as exc:
            self.photo = None
            messagebox.showerror("贴图", "解码失败：%s" % exc)

    def _shown(self):
        if not self.photo:
            return None
        z = self.zoom
        if z >= 1:
            k = max(1, int(round(z)))
            key = ("z", k)
            if getattr(self, "_cache_key", None) == key and getattr(self, "_cache_img", None):
                return self._cache_img
            try:
                img = self.photo.zoom(k, k)
            except Exception:
                img = self.photo
        else:
            k = max(1, int(round(1 / max(z, 0.01))))
            key = ("s", k)
            if getattr(self, "_cache_key", None) == key and getattr(self, "_cache_img", None):
                return self._cache_img
            try:
                img = self.photo.subsample(k, k)
            except Exception:
                img = self.photo
        self._cache_key = key
        self._cache_img = img
        return img

    def fit(self):
        if not self.photo:
            return
        cw = max(self.canvas.winfo_width(), 120)
        ch = max(self.canvas.winfo_height(), 120)
        if cw <= 120:
            self.after(120, self.fit)
            return
        self.zoom = max(0.05, min(1.0, cw / self.photo.width(),
                                  ch / self.photo.height()))
        self.pan = (cw // 2, ch // 2)
        self.redraw()

    def redraw(self):
        c = self.canvas
        c.delete("all")
        if not self.photo:
            c.create_text(20, 20, anchor="nw", text="没有图像", fill="#ddd")
            return
        img = self._shown()
        if not img:
            return
        px, py = self.pan
        c.create_image(px, py, image=img, anchor="center")
        w, h = img.width(), img.height()
        c.create_rectangle(px - w / 2, py - h / 2, px + w / 2, py + h / 2,
                           outline="#f5c542")
        c.create_text(8, 8, anchor="nw", fill="#cfd3dd",
                      text="%dx%d  显示 %dx%d" % (self.info.width, self.info.height,
                                                  w, h))

    def on_wheel(self, ev):
        self.zoom = max(0.1, min(16.0, self.zoom * (1.15 if ev.delta > 0 else 1 / 1.15)))
        self.redraw()

    def on_down(self, ev):
        self.drag = (ev.x, ev.y, self.pan[0], self.pan[1])

    def on_move(self, ev):
        if not self.drag:
            return
        x0, y0, px, py = self.drag
        self.pan = (px + ev.x - x0, py + ev.y - y0)
        self.redraw()

    def _apply_replacement(self, new_tex):
        self.data = new_tex
        self.info = texview.parse_tex(new_tex)
        self._load_photo()
        self.fit()
        self.on_replace(new_tex)

    def scale_alpha(self):
        percent = simpledialog.askinteger(
            "缩放贴图 Alpha", "保留原 Alpha 的百分比。50 表示减半。\n"
            "引用这张贴图的材质会一起生效。",
            parent=self, minvalue=0, maxvalue=100, initialvalue=50)
        if percent is None or percent == 100:
            return
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            new_tex = texview.scale_dxt5_alpha(self.data, percent)
        except ValueError as exc:
            messagebox.showerror("缩放 Alpha", str(exc), parent=self)
            return
        finally:
            self.config(cursor="")
        self._apply_replacement(new_tex)

    def export_png(self):
        p = filedialog.asksaveasfilename(
            parent=self, title="导出 PNG", defaultextension=".png",
            filetypes=[("PNG", "*.png")])
        if not p:
            return
        try:
            w, h, rgba = texview.decode_preview(self.data, 4096)
            open(p, "wb").write(texview.rgba_to_png(w, h, rgba))
            messagebox.showinfo("导出", "已导出 %s（%dx%d）" % (p, w, h))
        except Exception as exc:
            messagebox.showerror("导出", str(exc))

    def replace(self):
        if not self.on_replace:
            return
        p = filedialog.askopenfilename(
            parent=self, title="选一张 PNG/JPG 替换这张贴图",
            filetypes=[("图片", "*.png;*.jpg;*.jpeg;*.bmp"), ("所有", "*.*")])
        if not p:
            return
        try:
            img = tk.PhotoImage(master=self, file=p)
        except Exception as exc:
            messagebox.showerror("替换", "读不了这张图：%s" % exc)
            return
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            w, h, rgba = photo_to_rgba(img)
            tw, th = self.info.width, self.info.height
            rgba = fit_nearest(rgba, w, h, tw, th)
            new_tex = texview.encode_tex_like(self.data, rgba)
        except Exception as exc:
            self.config(cursor="")
            messagebox.showerror("替换", str(exc))
            return
        self.config(cursor="")
        self._apply_replacement(new_tex)
        messagebox.showinfo("替换", "已替换（%d 字节）\n\n记得在工坊里「原地保存」写回 arc。"
                            % len(new_tex))

def open_viewer(master, tex_bytes, on_replace=None, name=""):
    return TexViewer(master, tex_bytes, on_replace=on_replace, name=name)
