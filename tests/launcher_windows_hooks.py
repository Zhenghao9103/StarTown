"""Drive the real Tk chooser and record Windows browser opens in an isolated process."""

import json
import os
from pathlib import Path
import sys
import tkinter as tk
from tkinter import ttk


def record(event, **fields):
    with Path(os.environ["H3_TEST_EVENTS"]).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"event": event, "pid": os.getpid(), **fields}) + "\n")


def install():
    if "--desktop-result" in sys.argv or "--auto-start-result" in sys.argv:
        record("child")
    original = tk.Tk.mainloop

    def mainloop(root, *args, **kwargs):
        if root.title() != "H3 ComfyUI 状态栏":
            return original(root, *args, **kwargs)

        def select():
            if not root.winfo_viewable():
                root.after(30, select)
                return
            buttons = {widget.cget("text"): widget for widget in root.winfo_children()
                       if isinstance(widget, ttk.Button)}
            record("chooser", buttons=sorted(buttons))
            label = os.environ["H3_TEST_CHOICE"]
            if label == "close":
                root.tk.call(root.protocol("WM_DELETE_WINDOW"))
            else:
                buttons[label].invoke()

        root.after(30, select)
        return original(root, *args, **kwargs)

    tk.Tk.mainloop = mainloop
    os.startfile = lambda url: record("browser", url=url)
