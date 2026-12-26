# -*- mode: python ; coding: utf-8 -*-
# PyInstaller recipe for Jarvis. All paths are relative to this file, so it can be built from any folder.
import os, sys
from PyInstaller.utils.hooks import collect_submodules

ROOT = os.path.abspath(SPECPATH)
UP_SRC = os.path.join(ROOT, "upstream", "open-skydive-main", "src")
sys.path.insert(0, UP_SRC)
sys.path.insert(0, os.path.join(ROOT, "app"))

hiddenimports = [
    "faster_whisper", "ctranslate2", "tokenizers", "sounddevice", "mss",
    "win32com.client", "win32crypt", "win32api", "win32con", "win32gui", "win32clipboard",
    "pythoncom", "pywintypes", "win32com.shell.shell", "win32com.shell.shellcon", "tkinter", "pystray", "pystray._win32", "six",
    "cryptography", "cryptography.hazmat.primitives.asymmetric.ed25519",
]
hiddenimports += collect_submodules("skydive_studio")
hiddenimports += collect_submodules("openskydive")
hiddenimports += ["docx", "pptx", "lxml.etree", "lxml._elementpath"]
# 1.0.36: comtypes + the UI Automation wrapper made by the build script before PyInstaller runs
try:
    hiddenimports += collect_submodules("comtypes")
except Exception:
    pass

from PyInstaller.utils.hooks import collect_data_files
datas = collect_data_files("docx") + collect_data_files("pptx")  # 1.0.56: the empty Word and slide files they start from
datas += [
    (os.path.join(ROOT, "app", "static"), "static"),
    (os.path.join(ROOT, "assets"), "assets"),
    (os.path.join(ROOT, "globe"), "globe"),
]
for name in ("tested_models.json", "update_keys.json"):
    p = os.path.join(UP_SRC, "openskydive", name)
    if os.path.isfile(p):
        datas.append((p, "openskydive"))
from PyInstaller.utils.hooks import collect_all
more_bin = []
for pkg in ("kokoro_onnx", "espeakng_loader", "phonemizer", "onnxruntime", "dlinfo"):  # the Deep voice
    d, b, h = collect_all(pkg)
    datas += d
    more_bin += b
    hiddenimports += [x for x in h if "tools" not in x and "transformers" not in x and "quantization" not in x]
models = os.path.join(ROOT, "models")
if os.path.isdir(models):
    datas.append((models, "models"))  # the Deep voice, and the listening model (tiny.en) when present

a = Analysis(
    [os.path.join(ROOT, "app", "skydive_studio", "launcher.py")],
    pathex=[os.path.join(ROOT, "app"), UP_SRC],
    binaries=more_bin, datas=datas, hiddenimports=hiddenimports,
    hookspath=[], hooksconfig={}, runtime_hooks=[], excludes=["torch", "transformers", "sympy", "onnx"], noarchive=False, optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name="Jarvis",
    debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
    console=False, disable_windowed_traceback=False, argv_emulation=False,
    target_arch=None, codesign_identity=None, entitlements_file=None,
    icon=os.path.join(ROOT, "assets", "jarvis.ico"),
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, upx_exclude=[], name="Jarvis")
