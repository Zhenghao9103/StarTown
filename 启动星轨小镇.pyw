"""Manual desktop entry point. No automatic GPU request."""
from pathlib import Path
import runpy
import sys
from tkinter import messagebox

sys.dont_write_bytecode = True
try:
    runpy.run_path(str(Path(__file__).with_name("desktop_console.py")), run_name="__main__")
except Exception as error:
    messagebox.showerror("星轨小镇", str(error))
