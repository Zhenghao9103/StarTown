"""Windows desktop controls for MiniMax H3 Colab ComfyUI."""

import argparse
import ctypes
from datetime import datetime
import json
import math
import os
from pathlib import Path
from queue import Empty, Queue
import re
from threading import Event, Thread
import tkinter as tk
from tkinter import font as tkfont, messagebox, ttk

import h3_comfyui_ctl as ctl

try:
    from PIL import Image, ImageTk
except ImportError:  # The mascot falls back to the drawn one without Pillow.
    Image = ImageTk = None


TITLE = "MiniMax H3 · Colab ComfyUI 状态栏"
PRESET_LABELS = {"official": "官方原版"}
FONT = "Microsoft YaHei UI"
MONO = "Consolas"
BACKGROUND = "#FDF3F8"
CARD = "#FFFFFF"
CARD_EDGE = "#F3D5E4"
INK = "#3A2D46"
MUTED = "#7C6E8C"
ACCENT = "#D93B74"
SOFT = "#FFE3EE"
MINT = "#DDF7E8"
MINT_INK = "#12704A"
NUMBERED_STEPS = ("①", "②", "③", "④", "⑤")
PILL = {
    "待机": ("#EFE9F6", "#5B4B75"),
    "抢卡中": ("#FFE1EC", "#C2265F"),
    "部署中": ("#E7E4FF", "#4B3BB8"),
    "上传中": ("#DDF0FF", "#1A5FA8"),
    "运行中": (MINT, MINT_INK),
    "已取消": ("#FFF1D9", "#8A5A12"),
    "异常": ("#FFE4E4", "#B4232B"),
}
BUTTON_STYLES = {
    "primary": {"fill": "#E0487F", "base": "#A32556", "fg": "#FFFFFF", "edge": "#C22E64"},
    "danger": {"fill": "#FFFFFF", "base": "#E79AA6", "fg": "#C2263A", "edge": "#F0A9B0"},
    "plain": {"fill": "#FFFFFF", "base": "#D9BED0", "fg": INK, "edge": "#E7CFE0"},
}
DISABLED_BUTTON = {"fill": "#F4EDF2", "base": "#E2D6DE", "fg": "#9C8DA4", "edge": "#E6D9E2"}

# MiniMax Code 章鱼娘（minimax-tako）立绘图集，MiniMax 官方素材，MIT 许可，授权文本见 assets/minimax-tako/LICENSE。
SPRITE_DIR = Path(__file__).resolve().parents[1] / "web" / "assets" / "minimax-tako"
SPRITE_CELL = (192, 208)
SPRITE_ROWS = {"待机": 0, "抢卡中": 1, "部署中": 7, "上传中": 3, "运行中": 8, "已取消": 6, "异常": 5}


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--auto-start", choices=ctl.START_GPUS)
    result.add_argument("--preset", choices=ctl.PRESETS, default=ctl.DEFAULT_PRESET)
    result.add_argument("--until-stopped", action="store_true")
    result.add_argument("--wait-minutes", type=ctl.nonnegative_integer)
    result.add_argument("--retry-interval", type=ctl.retry_seconds, default=ctl.DEFAULT_RETRY_INTERVAL)
    result.add_argument("--port", type=ctl.local_port, default=ctl.DEFAULT_PORT)
    result.add_argument("--no-open-browser", action="store_true")
    result.add_argument("--smoke-test", action="store_true")
    return result


def unlimited_default(args):
    return args.until_stopped or args.wait_minutes is None


def loopback_url(value):
    match = re.fullmatch(r"http://127\.0\.0\.1:([0-9]{1,5})/", value) if isinstance(value, str) else None
    return value if match and 1 <= int(match[1]) <= 65535 else None


def drive_folder_url(value):
    if isinstance(value, str) and re.fullmatch(r"https://drive\.google\.com/drive/folders/[A-Za-z0-9_-]{10,128}", value):
        return value
    return None


def duration(seconds):
    minutes, seconds = divmod(max(0, seconds), 60)
    return f"{minutes:02d}:{seconds:02d}"


def status_text(snapshot):
    status = snapshot.get("status")
    if status == "running" and snapshot.get("action") == "upload-outputs":
        return "上传中"
    if status == "running" and snapshot.get("action") != "check":
        return "抢卡中" if snapshot.get("action") == "start" and snapshot.get("stage_index", 1) <= 2 else "部署中"
    return {"ready": "运行中", "cancelled": "已取消", "error": "异常"}.get(status, "待机")


def telemetry(snapshot, age=0):
    status, stage = snapshot.get("status"), snapshot.get("stage_index")
    gpu = (snapshot.get("gpu") or "").upper()
    if status == "ready":
        return f"{gpu} · ComfyUI {snapshot.get('comfyui_version') or ''}  {snapshot.get('comfyui_url') or ''}".strip()
    if status == "cancelled":
        return {
            "PENDING": "已取消。原申请仍未决，记录已保留，可刷新状态。",
            "GPU_ALLOCATED": f"已取消。{gpu} 已分配，可继续部署，或释放 GPU。",
        }.get(snapshot.get("last_reason"), "等待已取消。")
    if status == "error":
        return f"{snapshot.get('stage_label', '操作')}异常 · {snapshot.get('last_reason', '请刷新状态')}"
    if status != "running":
        return "已有 GPU 归属记录，可刷新或重连。" if snapshot.get("runtime_id") else "选择 GPU 开始。"
    if snapshot.get("action") == "upload-outputs":
        return "正在同步成品到 Google Drive…"
    if stage == 2 and snapshot.get("action") == "start":
        wait = "不限时" if snapshot.get("unlimited") else f"剩余 {duration((snapshot.get('wait_remaining_sec') or 0) - age)}"
        parts = []
        if snapshot.get("gpu_mode") == ctl.AUTO_GPU:
            parts.append("先L4后A100")
            if gpu:
                parts.append(f"当前 {gpu}")
        parts.extend([f"第 {snapshot.get('attempt') or 0} 次", duration(snapshot.get("elapsed_sec", 0) + age), wait])
        if snapshot.get("next_retry_in_sec"):
            parts.append(f"距下次申请 {max(0, snapshot['next_retry_in_sec'] - age)}s")
        if snapshot.get("last_reason"):
            parts.append(snapshot["last_reason"])
        return " · ".join(parts)
    if stage == 4:
        weight = f"权重 {snapshot.get('weights_done', 0)}/{snapshot.get('weights_total', 5)}"
        partial = snapshot.get("partial_gb")
        return f"{weight} · 当前已下载 {partial:.2f} GB" if partial is not None else weight
    return snapshot.get("stage_label", "正在查询资格和运行状态…")


def read_progress(path):
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return result if isinstance(result, dict) else {}


def snapshot_age(snapshot):
    try:
        elapsed = datetime.now().astimezone() - datetime.fromisoformat(snapshot["updated_at"])
        return max(0, int(elapsed.total_seconds()))
    except (KeyError, TypeError, ValueError):
        return 0


def recover_tunnel(state, result):
    owned = result.get("owned_session") or {}
    if not (state and state.runtime_id == owned.get("runtime_id") and owned.get("live") and state.local_port
            and state.ssh_pid and state.ssh_creation_time):
        return {}
    try:
        if not ctl.ssh_process(state.ssh_pid, expected_creation=state.ssh_creation_time):
            return {}
        version = ctl.verify_comfyui(state.local_port, state.gpu, preset=state.preset)
    except (ctl.ControlError, OSError) as exc:
        return {"status": "error", "error": ctl.command_error(exc), "runtime_id": state.runtime_id,
                "last_reason": exc.reason if isinstance(exc, ctl.ControlError) else "OPERATION_ERROR"}
    return {
        "status": "ready", "gpu": state.gpu, "runtime_id": state.runtime_id, "stage_index": 5,
        "progress_pct": 100, "comfyui_version": version if ctl.VERSION.fullmatch(version) else None,
        "comfyui_url": f"http://127.0.0.1:{state.local_port}/",
    }


def enable_dpi_awareness():
    if os.name == "nt":
        user32 = ctypes.windll.user32
        try:
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return
        except AttributeError:
            pass
        user32.SetProcessDPIAware()


def rounded_rect(canvas, x1, y1, x2, y2, radius, **options):
    radius = max(2, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    points = (x1 + radius, y1, x2 - radius, y1, x2, y1, x2, y1 + radius,
              x2, y2 - radius, x2, y2, x2 - radius, y2, x1 + radius, y2,
              x1, y2, x1, y2 - radius, x1, y1 + radius, x1, y1)
    return canvas.create_polygon(points, smooth=True, **options)


def _channels(color):
    value = color.lstrip("#")
    return tuple(int(value[index:index + 2], 16) for index in (0, 2, 4))


def mix(first, second, ratio):
    a, b = _channels(first), _channels(second)
    return "#%02X%02X%02X" % tuple(round(a[i] + (b[i] - a[i]) * ratio) for i in range(3))


def _stop_color(stops, position):
    for (start, first), (end, second) in zip(stops, stops[1:]):
        if position <= end:
            return mix(first, second, 0 if end == start else (position - start) / (end - start))
    return stops[-1][1]


def _row_span(row, x1, y1, x2, y2, radius):
    if radius <= 0:
        return x1, x2
    if row < y1 + radius:
        distance = y1 + radius - row
    elif row > y2 - radius:
        distance = row - (y2 - radius)
    else:
        return x1, x2
    distance = min(distance, radius)
    inset = radius - math.sqrt(max(0.0, radius * radius - distance * distance))
    return x1 + inset, x2 - inset


def gradient_rounded(canvas, x1, y1, x2, y2, radius, stops, tags=()):
    """Fill a rounded rectangle with a vertical gradient, one line per pixel row."""
    height = max(1.0, y2 - y1)
    for row in range(int(y1), int(y2)):
        left, right = _row_span(row + 0.5, x1, y1, x2, y2, radius)
        if right - left >= 1:
            canvas.create_line(left, row, right, row, fill=_stop_color(stops, (row - y1) / height), tags=tags)


def gradient_oval(canvas, cx, cy, rx, ry, stops, tags=()):
    height = max(1.0, 2 * ry)
    for row in range(int(cy - ry), int(cy + ry)):
        offset = (row + 0.5 - cy) / ry
        if abs(offset) >= 1:
            continue
        half = rx * math.sqrt(1 - offset * offset)
        canvas.create_line(cx - half, row, cx + half, row,
                           fill=_stop_color(stops, (row - (cy - ry)) / height), tags=tags)


def soft_shadow(canvas, x1, y1, x2, y2, radius, background, offset=4, layers=3, strength=0.16, tags=()):
    """Fake a soft drop shadow by stacking offset rounded shapes that fade into the background."""
    for layer in range(layers, 0, -1):
        spread = layer * 1.2
        color = mix(background, "#6B3A5E", strength * (layers - layer + 1) / layers)
        rounded_rect(canvas, x1 - spread + 1, y1 + offset - spread + 1, x2 + spread - 1,
                     y2 + offset + spread - 1, radius + spread, fill=color, outline="", tags=tags)


_FONT_CACHE = {}


def text_width(text, font):
    cached = _FONT_CACHE.get(font)
    if cached is not None:
        try:
            return cached.measure(text)
        except tk.TclError:
            # A cached font belongs to a destroyed interpreter; drop it and measure afresh.
            _FONT_CACHE.pop(font, None)
    _FONT_CACHE[font] = tkfont.Font(font=font)
    return _FONT_CACHE[font].measure(text)


class Card(tk.Canvas):
    """Rounded card with a soft drop shadow, a gradient face and a frame for its content."""

    def __init__(self, master, background=BACKGROUND, fill=CARD, edge=CARD_EDGE, radius=16, pad=(14, 11),
                 scale=1, tint=None, shadow=5, gloss=True, shadow_strength=0.16):
        radius, pad = round(radius * scale), (round(pad[0] * scale), round(pad[1] * scale))
        super().__init__(master, width=1, height=1, highlightthickness=0, bd=0, bg=background)
        self._fill, self._edge, self._radius, self._pad = fill, edge, radius, pad
        self._background, self._tint, self._shadow = background, tint, round(shadow * scale)
        self._gloss, self._shadow_strength = gloss, shadow_strength
        self.body = tk.Frame(self, bg=fill)
        self.bind("<Configure>", self._draw)

    def fit(self, height=None):
        self.body.update_idletasks()
        if height is None:
            height = self.body.winfo_reqheight() + 2 * self._pad[1] + self._shadow
        self.configure(height=height)
        self._draw()

    def _draw(self, event=None):
        width, height = self.winfo_width(), self.winfo_height()
        if width < 12 or height < 12:
            return
        self.delete("all")
        x1, y1, x2, y2 = 2, 2, width - 3, height - 2 - self._shadow
        if self._shadow:
            soft_shadow(self, x1, y1, x2, y2, self._radius, self._background, offset=self._shadow,
                        strength=self._shadow_strength)
        top = mix(self._fill, self._tint, 0.55) if self._tint else mix(self._fill, "#FFFFFF", 0.35 if self._gloss else 0.1)
        gradient_rounded(self, x1, y1, x2, y2, self._radius,
                         [(0.0, top), (0.55, self._fill), (1.0, mix(self._fill, self._edge, 0.45))])
        rounded_rect(self, x1, y1, x2, y2, self._radius, fill="", outline=self._edge, width=1)
        if self._gloss:
            rounded_rect(self, x1 + 1, y1 + 1, x2 - 1, y1 + max(3, self._radius * 0.7), max(2, self._radius - 2),
                         fill=mix(top, "#FFFFFF", 0.6), outline="")
        pad_x, pad_y = self._pad
        self.body.place(x=x1 + pad_x, y=y1 + pad_y, width=x2 - x1 - 2 * pad_x, height=y2 - y1 - 2 * pad_y)


class PillButton(tk.Canvas):
    """Raised rounded button with a thick base, a glossy face and a pressed state.

    It keeps the ttk.Button calls the window relies on: configure(state=...), ["state"], invoke().
    """

    DEPTH = 4

    def __init__(self, master, text, command=None, kind="plain", state="disabled", background=CARD, height=34,
                 scale=1):
        height = round(height * scale)
        self._text, self._command, self._kind, self._state = text, command, kind, state
        self._hover = self._pressing = False
        self._depth = max(2, round(self.DEPTH * scale))
        self._font = (FONT, 9, "bold") if kind == "primary" else (FONT, 9)
        super().__init__(master, width=text_width(text, self._font) + round(28 * scale), height=height,
                         highlightthickness=0, bd=0, bg=background)
        self._background = background
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Configure>", lambda event: self._draw())
        self._draw()

    def _draw(self):
        self.delete("all")
        width = self.winfo_width() or int(self["width"])
        height = self.winfo_height() or int(self["height"])
        if width < 12 or height < 12:
            return
        enabled = self._state == "normal"
        colors = BUTTON_STYLES[self._kind] if enabled else DISABLED_BUTTON
        base = mix(colors["fill"], "#FFFFFF", 0.12) if enabled and self._hover else colors["fill"]
        if enabled and not self._pressing:
            soft_shadow(self, 2, 2, width - 3, height - 2 - self._depth, 11, self._background,
                        offset=self._depth + 1, layers=2, strength=0.14)
        rounded_rect(self, 2, 2, width - 3, height - 2, 11, fill=colors["base"], outline="")
        shift = round(self._depth * 0.75) if self._pressing else 0
        top, bottom = 2 + shift, height - 2 - (self._depth - shift)
        gradient_rounded(self, 2, top, width - 3, bottom, 11,
                         [(0.0, mix(base, "#FFFFFF", 0.62)), (0.42, mix(base, "#FFFFFF", 0.18)), (1.0, base)])
        rounded_rect(self, 2, top, width - 3, bottom, 11, fill="", outline=colors["edge"], width=1)
        if enabled:
            rounded_rect(self, 5, top + 2, width - 6, top + (bottom - top) * 0.46, 8,
                         fill=mix(base, "#FFFFFF", 0.34), outline="")
        center = (top + bottom) / 2
        if enabled and colors["fg"] == "#FFFFFF":
            self.create_text(width / 2, center + 1, text=self._text, fill=colors["base"], font=self._font)
        self.create_text(width / 2, center, text=self._text, fill=colors["fg"], font=self._font)

    def _enter(self, event):
        self._hover = True
        self._draw()

    def _leave(self, event):
        self._hover = self._pressing = False
        self._draw()

    def _press(self, event):
        if self._state == "normal":
            self._pressing = True
            self._draw()

    def _release(self, event):
        was_pressing, self._pressing = self._pressing, False
        self._draw()
        inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()
        if was_pressing and inside:
            self.invoke()

    def configure(self, cnf=None, **kwargs):
        if isinstance(cnf, dict):
            kwargs = {**cnf, **kwargs}
        redraw = False
        for key in ("state", "text", "command"):
            if key in kwargs:
                setattr(self, "_" + key, kwargs.pop(key))
                redraw = True
        if kwargs:
            super().configure(**kwargs)
        if redraw:
            self._draw()

    def __getitem__(self, key):
        if key in ("state", "text", "command"):
            return getattr(self, "_" + key)
        return super().__getitem__(key)

    def invoke(self):
        if self._state == "normal" and self._command:
            return self._command()
        return None


class Chip(tk.Canvas):
    """Glossy rounded label used for the status badge and the five stage steps."""

    def __init__(self, master, text, fill="#F5EFF6", fg=MUTED, background=CARD, font=None, padx=11, height=26,
                 scale=1):
        self._text, self._fill, self._fg = text, fill, fg
        self._font = font or (FONT, 8, "bold")
        self._padx = round(padx * scale)
        height = round(height * scale)
        super().__init__(master, width=text_width(text, self._font) + 2 * self._padx, height=height,
                         highlightthickness=0, bd=0, bg=background)
        self._background = background
        self.bind("<Configure>", lambda event: self._draw())
        self._draw()

    def _draw(self):
        width = self.winfo_width() or int(self["width"])
        height = self.winfo_height() or int(self["height"])
        if width < 12 or height < 12:
            return
        self.delete("all")
        radius = height / 2 - 2
        soft_shadow(self, 2, 2, width - 3, height - 4, radius, self._background, offset=2, layers=2, strength=0.12)
        rounded_rect(self, 2, 3, width - 3, height - 2, radius, fill=mix(self._fill, "#6B3A5E", 0.2), outline="")
        gradient_rounded(self, 2, 2, width - 3, height - 4, radius,
                         [(0.0, mix(self._fill, "#FFFFFF", 0.7)), (0.5, self._fill),
                          (1.0, mix(self._fill, "#6B3A5E", 0.1))])
        self.create_text(width / 2, (height - 2) / 2, text=self._text, fill=self._fg, font=self._font)

    def configure(self, cnf=None, **kwargs):
        if isinstance(cnf, dict):
            kwargs = {**cnf, **kwargs}
        redraw = False
        for key, attribute in (("text", "_text"), ("bg", "_fill"), ("fill", "_fill"), ("fg", "_fg")):
            if key in kwargs:
                setattr(self, attribute, kwargs.pop(key))
                redraw = True
        if kwargs:
            super().configure(**kwargs)
        if redraw:
            super().configure(width=text_width(self._text, self._font) + 2 * self._padx)
            self._draw()

    def __getitem__(self, key):
        if key in ("text", "bg", "fg"):
            return getattr(self, {"bg": "_fill", "fg": "_fg"}.get(key, "_" + key))
        return super().__getitem__(key)


class RoundedBar(tk.Canvas):
    """Recessed progress track with a glossy gradient fill."""

    def __init__(self, master, background=CARD, height=14, scale=1):
        self._value = 0
        height = round(height * scale)
        super().__init__(master, width=1, height=height, highlightthickness=0, bd=0, bg=background)
        self.bind("<Configure>", lambda event: self._draw())
        self._draw()

    def _draw(self):
        width = self.winfo_width() or int(self["width"])
        height = self.winfo_height() or int(self["height"])
        if width < 12 or height < 8:
            return
        self.delete("all")
        radius = height / 2 - 1
        gradient_rounded(self, 1, 1, width - 2, height - 1, radius,
                         [(0.0, "#EBD3E0"), (0.45, "#F6E7EF"), (1.0, "#FDF4F8")])
        rounded_rect(self, 1, 1, width - 2, height - 1, radius, fill="", outline="#E7C9D8", width=1)
        if self._value > 0:
            filled = max(height, (width - 4) * min(100, self._value) / 100)
            end = min(width - 2, 2 + filled)
            gradient_rounded(self, 2, 2, end, height - 2, radius - 1,
                             [(0.0, "#FF9DC2"), (0.45, "#F0598F"), (1.0, "#D93B74")])
            rounded_rect(self, 4, 3, max(6, end - 2), 2 + (height - 4) * 0.42, max(2, radius - 3),
                         fill=mix("#FF9DC2", "#FFFFFF", 0.45), outline="")

    def configure(self, cnf=None, **kwargs):
        if isinstance(cnf, dict):
            kwargs = {**cnf, **kwargs}
        redraw = False
        if "value" in kwargs:
            self._value = kwargs.pop("value") or 0
            redraw = True
        if kwargs:
            super().configure(**kwargs)
        if redraw:
            self._draw()

    def __getitem__(self, key):
        return self._value if key == "value" else super().__getitem__(key)


class Mascot(tk.Canvas):
    """A small original round creature with shaded volume whose face follows the run state."""

    def __init__(self, master, background=CARD, size=66):
        self.SIZE = size
        super().__init__(master, width=size, height=size, highlightthickness=0, bd=0, bg=background)
        self._background = background
        self._state = "待机"
        self._draw()

    def set_state(self, state):
        if state != self._state:
            self._state = state
            self._draw()

    def _draw(self):
        self.delete("all")
        size = self.SIZE
        cx, cy, r = size / 2, size / 2 + size * 0.02, size * 0.32
        edge = "#D9739C"
        self.create_oval(cx - r * 0.95, cy + r * 0.78, cx + r * 0.95, cy + r * 1.08,
                         fill=mix(self._background, "#6B3A5E", 0.16), outline="")
        for side in (-1, 1):
            self.create_polygon(cx + side * r * 0.95, cy - r * 0.3, cx + side * r * 0.62, cy - r * 1.3,
                                cx + side * r * 0.12, cy - r * 0.86, fill="#FFD0E2", outline=edge, width=1.5,
                                smooth=False)
            self.create_polygon(cx + side * r * 0.74, cy - r * 0.52, cx + side * r * 0.6, cy - r * 1.05,
                                cx + side * r * 0.3, cy - r * 0.82, fill="#FFE9F2", outline="")
        gradient_oval(self, cx, cy, r, r * 0.92,
                      [(0.0, "#FFFFFF"), (0.55, "#FFF3F8"), (1.0, "#FFD6E6")])
        self.create_oval(cx - r, cy - r * 0.92, cx + r, cy + r * 0.92, outline=edge, width=2)
        self.create_oval(cx - r * 0.62, cy - r * 0.72, cx - r * 0.2, cy - r * 0.42,
                         fill=mix("#FFFFFF", "#FFF3F8", 0.3), outline="")
        for side in (-1, 1):
            self.create_oval(cx + side * r * 0.72 - r * 0.2, cy + r * 0.14, cx + side * r * 0.72 + r * 0.2,
                             cy + r * 0.4, fill="#FFC9DC", outline="")
        eye_y, eye_dx = cy - r * 0.12, r * 0.38
        state = self._state
        if state in ("运行中", "上传中"):
            for side in (-1, 1):
                self.create_arc(cx + side * eye_dx - r * 0.17, eye_y - r * 0.12, cx + side * eye_dx + r * 0.17,
                                eye_y + r * 0.22, start=200, extent=140, style="arc", outline=INK, width=2)
        elif state == "待机":
            for side in (-1, 1):
                self.create_arc(cx + side * eye_dx - r * 0.17, eye_y - r * 0.2, cx + side * eye_dx + r * 0.17,
                                eye_y + r * 0.14, start=20, extent=140, style="arc", outline=INK, width=2)
        elif state == "异常":
            for side in (-1, 1):
                x = cx + side * eye_dx
                self.create_line(x - r * 0.14, eye_y - r * 0.14, x + r * 0.14, eye_y + r * 0.14, fill=INK, width=2)
                self.create_line(x - r * 0.14, eye_y + r * 0.14, x + r * 0.14, eye_y - r * 0.14, fill=INK, width=2)
        elif state == "已取消":
            for side in (-1, 1):
                x = cx + side * eye_dx
                self.create_line(x - r * 0.16, eye_y, x + r * 0.16, eye_y, fill=INK, width=2)
        else:
            for side in (-1, 1):
                x = cx + side * eye_dx
                self.create_oval(x - r * 0.13, eye_y - r * 0.19, x + r * 0.13, eye_y + r * 0.19,
                                 fill=INK, outline="")
                self.create_oval(x + r * 0.02, eye_y - r * 0.15, x + r * 0.09, eye_y - r * 0.07,
                                 fill="#FFFFFF", outline="")
        mouth_y = cy + r * 0.34
        if state in ("运行中", "上传中"):
            self.create_arc(cx - r * 0.2, mouth_y - r * 0.22, cx + r * 0.2, mouth_y + r * 0.14,
                            start=200, extent=140, style="arc", outline=INK, width=2)
        elif state == "异常":
            self.create_line(cx - r * 0.16, mouth_y, cx - r * 0.05, mouth_y - r * 0.08,
                             cx + r * 0.05, mouth_y + r * 0.06, cx + r * 0.16, mouth_y - r * 0.04,
                             fill=INK, width=2)
        elif state == "抢卡中":
            self.create_oval(cx - r * 0.09, mouth_y - r * 0.08, cx + r * 0.09, mouth_y + r * 0.1,
                             fill="#F28BAE", outline="")
        else:
            self.create_arc(cx - r * 0.14, mouth_y - r * 0.16, cx + r * 0.14, mouth_y + r * 0.06,
                            start=200, extent=140, style="arc", outline=INK, width=2)
        if state == "待机":
            self.create_text(cx + r * 1.05, cy - r * 1.0, text="z", font=(FONT, 8, "bold"), fill="#A48CF5")
        elif state == "抢卡中":
            self.create_text(cx + r * 1.1, cy - r * 0.95, text="✦", font=(FONT, 9, "bold"), fill="#F2A33A")
        elif state in ("部署中", "已取消"):
            self.create_polygon(cx + r * 1.0, cy - r * 0.75, cx + r * 0.84, cy - r * 0.38,
                                cx + r * 1.16, cy - r * 0.38, fill="#8FC7F5", outline="#5AA5E0")
        elif state == "上传中":
            self.create_text(cx + r * 1.1, cy - r * 0.9, text="↑", font=(FONT, 10, "bold"), fill="#4C9BE0")
        elif state == "异常":
            self.create_text(cx + r * 1.1, cy - r * 0.95, text="!", font=(FONT, 10, "bold"), fill="#D94848")


def sprite_available():
    return ImageTk is not None and (SPRITE_DIR / "spritesheet.png").is_file()


def sprite_image(state, size):
    """Cut the state's first frame out of the atlas and scale it to the mascot box."""
    row = SPRITE_ROWS.get(state, 0)
    with Image.open(SPRITE_DIR / "spritesheet.png") as atlas:
        cell = atlas.crop((0, row * SPRITE_CELL[1], SPRITE_CELL[0], (row + 1) * SPRITE_CELL[1]))
        return ImageTk.PhotoImage(cell.resize((round(size * SPRITE_CELL[0] / SPRITE_CELL[1]), size), Image.LANCZOS))


class SpriteMascot(tk.Canvas):
    """Shows the official MiniMax Code octopus girl, one pose per run state."""

    def __init__(self, master, background=CARD, size=66):
        super().__init__(master, width=size, height=size, highlightthickness=0, bd=0, bg=background)
        self.SIZE = size
        self._state = None
        self._image = None

    def set_state(self, state):
        if state != self._state:
            self._state = state
            self._draw()

    def _draw(self):
        self.delete("all")
        try:
            image = sprite_image(self._state or "待机", self.SIZE)
        except (OSError, tk.TclError):
            return
        self._image = image
        self.create_image(self.SIZE / 2, self.SIZE / 2, image=image)


class StatusWindow:
    def __init__(self, root, args, store):
        self.root, self.args, self.store = root, args, store
        self.results = Queue()
        self.snapshot = {}
        self.eligibility = None
        self.checked_owned = None
        self.ready = {}
        self.owned = None
        self.action = None
        self.previous_run = None
        self.grabbing = False
        self.cancel = None
        self.cancelling = False
        self.closing = False
        self.notice = ""
        self.last_logs = ()
        self.unlimited = tk.BooleanVar(root, value=unlimited_default(args))
        self.topmost = tk.BooleanVar(root)
        self.minutes = tk.StringVar(root, value=str(20 if args.wait_minutes is None else args.wait_minutes))
        self.interval = tk.StringVar(root, value=f"{args.retry_interval}秒")
        self.preset = tk.StringVar(root, value=PRESET_LABELS[args.preset])
        self.build()

    def build(self):
        root = self.root
        root.title(TITLE)
        root.configure(bg=BACKGROUND)
        scale = max(1, root.winfo_fpixels("1i") / 96)
        width, height = round(530 * scale), round(640 * scale)
        root.geometry(f"{width}x{height}")
        root.minsize(width, height)
        root.option_add("*Font", (FONT, 9))
        root.protocol("WM_DELETE_WINDOW", self.close)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", font=(FONT, 9))
        style.configure("H3.TCheckbutton", background=CARD, foreground=INK)
        style.configure("H3.TSpinbox", fieldbackground="#FFFFFF", background="#FFFFFF", foreground=INK,
                        bordercolor=CARD_EDGE, arrowcolor=ACCENT, padding=3)
        style.configure("H3.TCombobox", fieldbackground="#FFFFFF", background="#FFFFFF", foreground=INK,
                        bordercolor=CARD_EDGE, arrowcolor=ACCENT, padding=3)
        style.map("H3.TCombobox", fieldbackground=[("readonly", "#FFFFFF")], foreground=[("readonly", INK)])
        panel = tk.Frame(root, bg=BACKGROUND, padx=round(14 * scale), pady=round(12 * scale))
        panel.pack(fill="both", expand=True)
        text_width_px = width - round(76 * scale)

        header = Card(panel, scale=scale, tint="#FFE3EE")
        header.pack(fill="x")
        mascot_class = SpriteMascot if sprite_available() else Mascot
        self.mascot = mascot_class(header.body, size=round(92 * scale))
        self.mascot.pack(side="left", padx=(0, round(10 * scale)))
        titles = tk.Frame(header.body, bg=CARD)
        titles.pack(side="left", fill="x", expand=True)
        tk.Label(titles, text="MiniMax H3 · Colab ComfyUI", font=(FONT, 12, "bold"), bg=CARD, fg=INK,
                 anchor="w").pack(fill="x")
        tk.Label(titles, text="云端抢卡 · 自动部署 · 桌面控制台", font=(FONT, 8), bg=CARD, fg=MUTED,
                 anchor="w").pack(fill="x")
        right = tk.Frame(header.body, bg=CARD)
        right.pack(side="right")
        ttk.Checkbutton(right, text="置顶", variable=self.topmost, style="H3.TCheckbutton",
                        command=lambda: root.attributes("-topmost", self.topmost.get())).pack(side="right")
        self.pill = Chip(right, "待机", fill=PILL["待机"][0], fg=PILL["待机"][1], font=(FONT, 9, "bold"),
                         scale=scale)
        self.pill.pack(side="right", padx=(0, round(8 * scale)))
        header.fit()

        config_card = Card(panel, scale=scale)
        config_card.pack(fill="x", pady=(round(10 * scale), 0))
        config = config_card.body
        ttk.Checkbutton(config, text="不限时一直抢", variable=self.unlimited, style="H3.TCheckbutton",
                        command=self.set_minutes_state).pack(side="left")
        self.wait = ttk.Spinbox(config, from_=0, to=max(1440, self.args.wait_minutes or 0),
                                textvariable=self.minutes, width=5, style="H3.TSpinbox")
        self.wait.pack(side="left", padx=(5, 3))
        tk.Label(config, text="分钟", bg=CARD, fg=INK).pack(side="left")
        tk.Label(config, text="重试间隔", bg=CARD, fg=INK).pack(side="left", padx=(14, 5))
        intervals = sorted({5, 15, 30, 60, self.args.retry_interval})
        ttk.Combobox(config, state="readonly", textvariable=self.interval, width=6, style="H3.TCombobox",
                     values=[f"{seconds}秒" for seconds in intervals]).pack(side="left")
        tk.Label(config, text="预设", bg=CARD, fg=INK).pack(side="left", padx=(12, 4))
        self.preset_selector = ttk.Combobox(config, state="readonly", textvariable=self.preset, width=9,
                                            style="H3.TCombobox", values=list(PRESET_LABELS.values()))
        self.preset_selector.pack(side="left")
        self.set_minutes_state()
        config_card.fit()

        status_card = Card(panel, scale=scale)
        status_card.pack(fill="x", pady=(round(10 * scale), 0))
        body = status_card.body
        self.qualifications = tk.Label(body, text="正在查询 L4 / A100 资格…", bg=CARD, fg=MUTED, anchor="w",
                                       justify="left", wraplength=text_width_px)
        self.qualifications.pack(fill="x")
        steps = tk.Frame(body, bg=CARD)
        steps.pack(fill="x", pady=(round(8 * scale), 0))
        self.steps = []
        for i, (number, stage) in enumerate(zip(NUMBERED_STEPS, ctl.STAGES)):
            steps.columnconfigure(i, weight=1, uniform="stage")
            label = Chip(steps, f"{number} {stage}", background=CARD, scale=scale)
            label.grid(row=0, column=i, sticky="ew", padx=(0, round(4 * scale) if i < 4 else 0))
            self.steps.append(label)
        self.bar = RoundedBar(body, background=CARD, scale=scale)
        self.bar.pack(fill="x", pady=(round(9 * scale), round(5 * scale)))
        self.metrics = tk.Label(body, text="正在查询…", bg=CARD, fg=INK, anchor="nw", height=2,
                                justify="left", wraplength=text_width_px)
        self.metrics.pack(fill="x")
        self.feedback = tk.Label(body, text="", bg=CARD, fg=ACCENT, anchor="nw", height=2,
                                 justify="left", wraplength=text_width_px)
        self.feedback.pack(fill="x")
        status_card.fit()

        actions_card = Card(panel, scale=scale)
        actions_card.pack(fill="x", pady=(round(10 * scale), 0))
        actions = actions_card.body
        buttons = (
            ("auto", "先L4后A100", lambda: self.grab("auto"), "primary"),
            ("l4", "抢 L4", lambda: self.grab("l4"), "primary"),
            ("a100", "抢 A100", lambda: self.grab("a100"), "primary"),
            ("open", "打开界面", self.open_interface, "plain"),
            ("upload", "传成品到Drive", self.upload_outputs, "plain"),
            ("reconnect", "重连隧道", self.reconnect, "plain"),
            ("cancel", "停止等待", self.stop_waiting, "danger"),
            ("release", "释放 GPU", self.release, "danger"),
            ("check", "刷新状态", self.refresh, "plain"),
        )
        self.buttons = {}
        for i, (key, text, callback, kind) in enumerate(buttons):
            actions.columnconfigure(i % 3, weight=1, uniform="action")
            button = PillButton(actions, text, callback, kind=kind, state="disabled", background=CARD,
                                scale=scale)
            button.grid(row=i // 3, column=i % 3, sticky="ew", padx=round(3 * scale), pady=round(3 * scale))
            self.buttons[key] = button
        actions_card.fit()

        log_card = Card(panel, pad=(10, 8), scale=scale, fill="#2A2238", edge="#1E1830", gloss=False,
                         shadow_strength=0.08)
        log_card.pack(fill="both", expand=True, pady=(round(10 * scale), 0))
        self.logs = tk.Text(log_card.body, height=5, width=1, bg="#2A2238", fg="#EFE7F7", wrap="char",
                            font=(MONO, 8), padx=8, pady=6, relief="flat", state="disabled",
                            highlightthickness=0, insertbackground="#EFE7F7")
        self.logs.pack(fill="both", expand=True)
        log_card.fit(height=round(138 * scale))

    def set_minutes_state(self):
        self.wait.configure(state="disabled" if self.unlimited.get() else "normal")

    def start(self):
        self.tick()
        self.refresh()

    def read_owned(self):
        try:
            return self.store.read()
        except (ctl.ControlError, OSError):
            return None

    def start_command(self, argv):
        if self.action or self.closing:
            return
        args = ctl.parser().parse_args(argv)
        self.previous_run = read_progress(self.store.progress_path).get("run_id")
        self.action = args.command
        self.cancel = Event()
        self.notice = ""
        self.grabbing = args.command == "start"
        self.render(True)

        def work():
            try:
                code, result = ctl.run_command(args, ctl.ColabAPI(), self.store, cancel_event=self.cancel)
            except Exception:
                code, result = 1, {"error": "发生本地异常，请刷新状态。"}
            self.results.put((args.command, code, result))
            if args.command == "check" and code == 0 and not self.args.auto_start:
                # Eligibility and ownership can render while loopback verification runs.
                verification = recover_tunnel(self.read_owned(), result)
                if verification:
                    self.results.put(("tunnel", int(verification["status"] == "error"), verification))

        Thread(target=work, daemon=args.command == "check").start()

    def grab(self, gpu):
        preset = next(key for key, label in PRESET_LABELS.items() if label == self.preset.get())
        argv = ["start", "--gpu", gpu, "--port", str(self.args.port), "--no-open-browser",
                "--retry-interval", self.interval.get().removesuffix("秒"), "--preset", preset]
        if self.unlimited.get():
            argv.append("--until-stopped")
        else:
            try:
                minutes = ctl.nonnegative_integer(self.minutes.get())
            except (ValueError, argparse.ArgumentTypeError):
                self.notice = "请输入非负整数分钟。"
                return
            argv.extend(["--wait-minutes", str(minutes)])
        self.start_command(argv)

    def refresh(self):
        self.start_command(["check", "--json"])

    def stop_waiting(self):
        if self.cancelling:
            return
        if self.action == "start":
            self.cancel.set()
        elif self.grabbing:
            try:
                self.store.cancel_path.touch()
            except OSError:
                self.notice = "无法写入取消标记，请从发起申请的窗口停止。"
                return
        else:
            return
        self.cancelling = True
        self.notice = "正在停止等待并核对本次申请结果…"

    def upload_outputs(self):
        self.start_command(["upload-outputs", "--no-open-browser"])

    def reconnect(self):
        self.start_command(["reconnect", "--port", str(self.args.port), "--no-open-browser"])

    def release(self):
        state = self.read_owned()
        if state and messagebox.askyesno(
            "确认释放 GPU", f"释放 {state.gpu.upper()}（{state.runtime_id}）？\n"
                            "如果运行时在线，Colab 会删除它，未保存的会话数据会丢失。",
            parent=self.root, default=messagebox.NO,
        ):
            self.start_command(["stop", "--runtime-id", state.runtime_id])

    def ready_url(self):
        state = self.owned
        url = loopback_url(self.ready.get("comfyui_url"))
        if state and url == f"http://127.0.0.1:{state.local_port}/" and (
            state.runtime_id == self.ready.get("runtime_id") and state.ssh_pid and state.ssh_creation_time
        ):
            try:
                ssh = ctl.ssh_process(state.ssh_pid, expected_creation=state.ssh_creation_time)
            except (ctl.ControlError, OSError):
                return None
            if ssh and ctl.port_reachable(state.local_port):
                return url
        return None

    def open_interface(self):
        url = self.ready_url()
        if url:
            try:
                os.startfile(url)
            except OSError:
                self.notice = f"Windows 无法打开浏览器。请访问 {url}"
        else:
            self.notice = "本地隧道未就绪，可重连隧道。"

    def finish(self, action, code, result):
        if action == "tunnel":
            if not self.action:
                self.ready = {} if code else result
                if code:
                    self.notice = result["error"]
            return
        self.notice = ""
        self.action = None
        self.cancelling = False
        self.owned = self.read_owned()
        if action == "check" and code == 0:
            self.eligibility = result["gpu_eligibility"]
            self.checked_owned = result["owned_session"]
        if action == "upload-outputs" and code == 0:
            uploaded, skipped = result["uploaded_count"], result["skipped_count"]
            self.notice = "云端 output 目录暂无成品文件。"
            if uploaded + skipped:
                self.notice = f"已同步成品到 Drive：上传 {uploaded} 个，跳过 {skipped} 个，现可释放 GPU。"
                url = drive_folder_url(result.get("folder_url"))
                if url and not self.args.no_open_browser and not self.closing:
                    try:
                        os.startfile(url)
                    except OSError:
                        self.notice += " Windows 未能打开 Drive 文件夹。"
            return
        if action != "upload-outputs" and result.get("status") == "ready":
            self.ready = result
            if not self.closing:
                import winsound

                try:
                    winsound.MessageBeep()
                except RuntimeError:
                    pass
                if not self.args.no_open_browser:
                    self.open_interface()
        if code == 1:
            if action in ("start", "reconnect"):
                self.ready = {}
            self.notice = result.get("error", "操作失败，请刷新状态。").splitlines()[0]
        if action == "check" and self.args.auto_start and not self.closing:
            gpu, self.args.auto_start = self.args.auto_start, None
            if code == 0:
                self.grab(gpu)

    def controller_busy(self, snapshot):
        if snapshot.get("status") != "running" or snapshot.get("action") == "check":
            return False
        try:
            with self.store.lock():
                return False
        except (ctl.ControlError, OSError):
            return True

    def tick(self):
        try:
            while True:
                self.finish(*self.results.get_nowait())
        except Empty:
            pass
        disk = read_progress(self.store.progress_path)
        if disk.get("status") == "ready":
            self.ready = disk
        elif disk.get("status") == "error" and disk.get("action") in ("start", "reconnect"):
            self.ready = {}
        if disk and (disk.get("action") != "check" or not self.snapshot or self.snapshot.get("action") == "check"
                     or disk.get("status") == "error"):
            self.snapshot = disk
        self.owned = self.read_owned()
        remote_busy = self.controller_busy(disk) if not self.action else False
        busy = bool(self.action or remote_busy)
        self.grabbing = self.is_grabbing(disk, remote_busy)
        if self.grabbing and (self.action == "start" and disk.get("run_id") == self.previous_run):
            self.snapshot = {"status": "running", "action": "start", "stage_index": 1, "stage_label": "准备申请…"}
        if self.closing and not busy:
            self.root.destroy()
            return
        if not busy:
            self.cancelling = False
        self.render(busy)
        self.root.after(1000, self.tick)

    def is_grabbing(self, disk, remote_busy=False):
        if self.action == "start":
            if disk.get("run_id") == self.previous_run or disk.get("pid") != os.getpid():
                return True
        elif not (remote_busy and disk.get("action") == "start"):
            return False
        return disk.get("status") == "running" and disk.get("stage_index", 1) <= 2

    def render(self, busy):
        snapshot = self.snapshot
        url = None if busy else self.ready_url()
        if self.action == "upload-outputs" and (
            snapshot.get("action") != self.action or snapshot.get("run_id") == self.previous_run
        ):
            snapshot = {"status": "running", "action": self.action}
        if url and snapshot.get("status") not in ("cancelled", "error"):
            snapshot = self.ready
        elif snapshot.get("status") == "ready" or (snapshot.get("status") == "running" and not busy):
            snapshot = {"runtime_id": self.owned.runtime_id if self.owned else None}
        state = status_text(snapshot)
        background, foreground = PILL[state]
        self.pill.configure(text=state, bg=background, fg=foreground)
        self.mascot.set_state(state)
        qualifications = "L4 / A100 资格待查"
        if self.eligibility is not None:
            def shape(gpu):
                options = self.eligibility[gpu]
                return " / ".join(label for key, label in (("standard", "标准"), ("highmem", "高内存"))
                                  if options[key]) or "不可申请"

            qualifications = f"L4 {shape('L4')}   ·   A100 {shape('A100')}"
        if self.owned:
            confirmed = self.checked_owned or {}
            label = "申请待确认" if self.owned.request_id else "已有归属"
            if confirmed.get("runtime_id") == self.owned.runtime_id and confirmed.get("live"):
                label = "在线"
            qualifications += f"   ·   {self.owned.gpu.upper()} {label}"
        self.qualifications.configure(text=qualifications)
        self.metrics.configure(text=telemetry(snapshot, snapshot_age(snapshot)), foreground=foreground)
        self.feedback.configure(text=self.notice[:170])
        stage = snapshot.get("stage_index", 0)
        self.bar.configure(value=snapshot.get("progress_pct", 0))
        for i, label in enumerate(self.steps, 1):
            colors = (ACCENT, "#FFFFFF") if i == stage else (MINT, MINT_INK) if i < stage else ("#F5EFF6", MUTED)
            label.configure(bg=colors[0], fg=colors[1])
        enabled = {
            "auto": not busy,
            "l4": not busy, "a100": not busy, "check": not busy, "cancel": self.grabbing and not self.cancelling,
            "open": bool(url), "reconnect": not busy and self.owned is not None,
            "upload": not busy and self.owned is not None and not self.owned.request_id,
            "release": not busy and self.owned is not None,
        }
        for name, button in self.buttons.items():
            button.configure(state="normal" if enabled[name] else "disabled")
        recent = tuple(self.snapshot.get("recent_logs", [])[-12:])
        if recent != self.last_logs:
            self.logs.configure(state="normal")
            self.logs.delete("1.0", "end")
            self.logs.insert("1.0", "\n".join(recent))
            self.logs.see("end")
            self.logs.configure(state="disabled")
            self.last_logs = recent

    def close(self):
        if self.closing:
            return
        state = self.read_owned()
        disk = read_progress(self.store.progress_path)
        external = not self.action and self.controller_busy(disk)
        if (state or self.grabbing or self.action in ("start", "reconnect", "stop", "upload-outputs") or external) and not (
            messagebox.askyesno("关闭状态栏", "关闭不会释放 Colab GPU，本窗口启动的 SSH 隧道可能断开。\n"
                                 "正在申请时会先停止等待并核对结果。确定关闭？",
                                 parent=self.root, default=messagebox.NO)
        ):
            return
        self.grabbing = self.is_grabbing(disk, external)
        if self.grabbing:
            self.closing = True
            self.stop_waiting()
        elif self.action and self.action != "check":
            self.closing = True
            self.root.withdraw()
        else:
            self.root.destroy()


def main(argv=None):
    args = parser().parse_args(argv)
    enable_dpi_awareness()
    root = tk.Tk()
    root.withdraw()
    store = ctl.StateStore()
    if args.smoke_test:
        try:
            StatusWindow(root, args, store)
            root.update_idletasks()
        finally:
            root.destroy()
        return 0
    guard = ctl.StateStore(store.path.with_name("h3-desktop.json"))
    try:
        with guard.lock():
            window = StatusWindow(root, args, store)
            root.deiconify()
            window.start()
            root.mainloop()
    except (ctl.ControlError, OSError):
        try:
            messagebox.showinfo(TITLE, "状态栏已打开，或本机无法获得窗口锁。请检查现有窗口。", parent=root)
        finally:
            root.destroy()
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
