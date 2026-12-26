"""Run by the build script before the setup file is made (1.0.56). It changes nothing on the computer:
it loads every part, reads the list of open windows, and makes three small files in a temporary folder."""
from __future__ import annotations

import importlib
import pkgutil
import sys
import tempfile
from pathlib import Path


def main() -> int:
    import skydive_studio

    bad: list[str] = []

    def step(name: str, fn, must: bool = True) -> None:
        try:
            got = fn()
            print(f"  ok    {name}" + (f": {got}" if got else ""))
        except Exception as exc:
            if must:
                bad.append(name)
            print(f"  {'FAIL' if must else 'WARN'}  {name}: {type(exc).__name__}: {str(exc)[:200]}")

    skip = {"launcher", "selfcheck"}
    for m in pkgutil.iter_modules(skydive_studio.__path__):
        if m.name not in skip:
            try:
                importlib.import_module("skydive_studio." + m.name)
            except Exception as exc:
                bad.append(m.name)
                print(f"  FAIL  part {m.name}: {type(exc).__name__}: {str(exc)[:200]}")
    from skydive_studio import makefile, wins

    step("window list", lambda: f"{len(wins.listing())} windows")
    step("window in front", lambda: "found" if wins.front_window() else "none")
    if sys.platform == "win32":
        step("Office link", lambda: __import__("win32com.client") and __import__("pythoncom") and "")
        step("Documents folder", lambda: "found" if makefile.folder() else "")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        text = "## \u0939\u093f\u0902\u0926\u0940\n- one\n\n| a | b |\n|---|---|\n| 1 | 2 |"
        step("make an excel file", lambda: makefile.make("excel", "Check", "| a | b |\n|---|---|\n| 1 | =A2*2 |", Path(tmp))[1])
        for kind in ("word", "slides", "pdf"):
            step(f"make a {kind} file", lambda k=kind: makefile.make(k, "Check", text, Path(tmp))[1], kind != "pdf")
    from skydive_studio import butler_voice

    step("Deep voice", lambda: f"{len(butler_voice.DEEP.pcm('At your service, sir.')) / 48000:.1f} s of speech")
    print("SELF-CHECK " + ("FAILED: " + ", ".join(bad) if bad else "PASSED"))
    return 1 if bad else 0


def finished(report: str) -> int:
    """Jarvis.exe --selftest FILE : the packed program checks itself and writes what it found."""
    out, bad = [], 0

    def step(name, fn):
        nonlocal bad
        try:
            out.append(f"ok    {name}: {fn()}")
        except Exception as exc:
            bad += 1
            out.append(f"FAIL  {name}: {type(exc).__name__}: {str(exc)[:300]}")

    from skydive_studio import butler_voice, config

    def files():
        need = ["index.html", "jarvis.js", "jarvis.css", "hands.html", "hands.js", "gestures.js", "hand-reader.js", "hand/vision.js", "hand/vision_wasm_internal.wasm", "hand/hand_landmarker.bin", "fonts/cabin.woff2"]
        gone = [n for n in need if not (config.STATIC_DIR / n).is_file()]
        if gone:
            raise RuntimeError("missing: " + ", ".join(gone))
        return f"{len(need)} found"

    def page():
        import threading
        import urllib.request

        from skydive_studio.engine import Engine
        from skydive_studio.server import make_server

        eng = Engine()
        srv, port = make_server(eng, 0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as r:
            ok = b"Jarvis Console" in r.read()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/jarvis/status", timeout=10) as r:
            ok = ok and r.status == 200
        srv.shutdown()
        if not ok:
            raise RuntimeError("the screen did not answer")
        return "answers"

    step("screen files", files)
    step("Deep voice", lambda: f"{len(butler_voice.DEEP.pcm('Everything is in order, sir.')) / 48000:.1f} s of speech")
    step("ready answers", lambda: len(list((butler_voice.deep_dir() / "ready").glob("*.pcm"))))
    step("server and screen", page)
    def name_heard():
        import numpy as np

        from skydive_studio import voice, wake

        pcm = np.frombuffer(butler_voice.DEEP.pcm("Hey Jarvis, open YouTube."), dtype=np.int16).astype(np.float32) / 32768
        x = np.interp(np.arange(0, len(pcm), 1.5), np.arange(len(pcm)), pcm)
        text = voice.LocalWhisper().transcribe(np.concatenate([np.zeros(6000), x, np.zeros(6000)]), "en")
        if wake.heard(text) is None:
            raise RuntimeError(f"heard: {text}")
        return f"{text} -> {wake.heard(text)}"

    if any((config.BUNDLED_MODELS_DIR / "whisper").glob("models--*")):
        step("Hey Jarvis", name_heard)
    out.append("FINISHED PROGRAM " + ("FAILED" if bad else "PASSED"))
    if report:
        Path(report).write_text("\n".join(out), encoding="utf-8")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
