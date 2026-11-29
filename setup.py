#!/usr/bin/env python3
"""Frankenstein setup guide: a step-by-step terminal wizard for every machine in the cluster.

  Windows:        setup.cmd                 (works even where PowerShell scripts are blocked)
  macOS / Linux:  ./setup.sh   or   python3 setup.py

  python setup.py                         interactive guide (arrow keys + Enter; numbers also work)
  python setup.py --answers FILE          replay a saved setup without questions (reproducible installs)
  python setup.py --answers FILE --dry-run   show what would happen, change nothing
  python setup.py --plain                 numbered menus only (no arrow keys / colours)
  python setup.py --yes                   accept every "run this command?" question

What it does, depending on the role you pick:
  main laptop   coordinator model (Gemma etc.), n8n, dispatcher + job board; writes config/devices.json, makes the
                keys, builds and imports the n8n workflow, writes a start script
  device        the model services this machine serves (text, summaries, code, reasoning, embeddings, OCR, images);
                writes a start script and a "device card" to copy to the main laptop
  all-in-one    both on one computer: the easiest way to try Frankenstein

Every choice is saved to setup-answers.json (no keys in it), so the same setup can be replayed on another machine.
Standard library only; Python 3.9+.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(ROOT, "config")
SECRETS = os.path.join(ROOT, "secrets")
GEN = os.path.join(ROOT, "scripts", "generated")
CARDS = os.path.join(CONFIG, "device-cards")

# ---------------------------------------------------------------------------------------------------------- catalog
# Every entry was checked on Hugging Face (repo + quantisation exist). size_gb = download / RAM for the weights.
M = lambda key, label, hf, size, note, rec=False: {  # noqa: E731
    "key": key, "label": label, "hf": hf, "size_gb": size, "note": note, "recommended": rec}
CATALOG = {
    "coordinate": [
        M("gemma4-e2b-q4km", "Gemma 4 E2B (Q4_K_M)", "unsloth/gemma-4-E2B-it-GGUF:Q4_K_M", 3.1,
          "plans, reviews and writes the answer; fits next to n8n with ~6 GB free", True),
        M("gemma4-e2b-q40", "Gemma 4 E2B (Q4_0, smaller)", "ggml-org/gemma-4-E2B-it-GGUF:Q4_0", 2.8,
          "same model, a little smaller and faster on CPU"),
        M("gemma4-e4b-q4km", "Gemma 4 E4B (Q4_K_M)", "unsloth/gemma-4-E4B-it-GGUF:Q4_K_M", 5.0,
          "better answers; needs ~8 GB free RAM"),
        M("qwen25-3b", "Qwen2.5 3B Instruct", "Qwen/Qwen2.5-3B-Instruct-GGUF:q4_k_m", 2.1,
          "smallest option for low-RAM main laptops"),
    ],
    "text": [
        M("qwen25-1.5b", "Qwen2.5 1.5B Instruct", "Qwen/Qwen2.5-1.5B-Instruct-GGUF:q4_k_m", 1.1,
          "reads files and extracts facts; reliable JSON", True),
        M("llama32-1b", "Llama 3.2 1B Instruct", "bartowski/Llama-3.2-1B-Instruct-GGUF:Q4_K_M", 0.8, "for 2-4 GB devices"),
        M("qwen25-0.5b", "Qwen2.5 0.5B Instruct", "Qwen/Qwen2.5-0.5B-Instruct-GGUF:q4_k_m", 0.5, "tiny; weakest"),
        M("llama32-3b", "Llama 3.2 3B Instruct", "bartowski/Llama-3.2-3B-Instruct-GGUF:Q4_K_M", 2.0, "better, for 8 GB+"),
    ],
    "summarize": [
        M("lfm25-1.2b", "LFM2.5 1.2B Instruct", "LiquidAI/LFM2.5-1.2B-Instruct-GGUF:Q4_K_M", 0.7,
          "fast writing and summaries on weak CPUs", True),
        M("qwen25-1.5b", "Qwen2.5 1.5B Instruct", "Qwen/Qwen2.5-1.5B-Instruct-GGUF:q4_k_m", 1.1, "all-rounder"),
        M("llama32-1b", "Llama 3.2 1B Instruct", "bartowski/Llama-3.2-1B-Instruct-GGUF:Q4_K_M", 0.8, "small"),
    ],
    "code": [
        M("qwen25-coder-1.5b", "Qwen2.5 Coder 1.5B", "Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF:q4_k_m", 1.1,
          "writes programs, scripts and formulas", True),
        M("qwen25-coder-3b", "Qwen2.5 Coder 3B", "Qwen/Qwen2.5-Coder-3B-Instruct-GGUF:q4_k_m", 2.1, "better code, 8 GB+"),
        M("qwen25-coder-0.5b", "Qwen2.5 Coder 0.5B", "Qwen/Qwen2.5-Coder-0.5B-Instruct-GGUF:q4_k_m", 0.5, "tiny"),
    ],
    "check": [
        M("lfm25-thinking", "LFM2.5 1.2B Thinking", "LiquidAI/LFM2.5-1.2B-Thinking-GGUF:Q4_K_M", 0.7,
          "step-by-step math and rechecks", True),
        M("qwen3-1.7b", "Qwen3 1.7B (thinking)", "unsloth/Qwen3-1.7B-GGUF:Q4_K_M", 1.1, "stronger reasoning, slower"),
    ],
    "embed": [
        M("minilm", "all-MiniLM-L6-v2", "second-state/All-MiniLM-L6-v2-Embedding-GGUF:Q8_0", 0.03,
          "picks the relevant passages; tiny", True),
        M("nomic-embed", "nomic-embed-text v1.5", "nomic-ai/nomic-embed-text-v1.5-GGUF:Q8_0", 0.15, "better retrieval"),
        M("embeddinggemma", "EmbeddingGemma 300M", "ggml-org/embeddinggemma-300M-GGUF:Q8_0", 0.33, "multilingual"),
    ],
    "ocr": [M("ppocrv6-tiny", "PP-OCRv6 tiny (ONNX Runtime)", "PaddlePaddle/PP-OCRv6_tiny_{det,rec}_onnx", 0.01,
              "reads scanned pages in ~0.2 s; Python + ONNX Runtime, no GPU", True)],
    "illustrate": [M("sd-turbo", "SD-Turbo (OpenVINO)", "rupeshs/sd-turbo-openvino", 2.6,
                     "one picture in seconds on a CPU; needs 8 GB+ RAM", True)],
}
CAP_INFO = {  # capability: (what it does, default port, service kind)
    "text": ("Information: read files, extract and answer facts", 8080, "llama_chat"),
    "summarize": ("Writing: summaries, emails, announcements", 8080, "llama_chat"),
    "code": ("Code: programs, scripts, formulas", 8080, "llama_chat"),
    "check": ("Reasoning: math and step-by-step checks", 8080, "llama_chat"),
    "embed": ("Retrieval: picks relevant passages (embeddings)", 8081, "embed"),
    "ocr": ("OCR: reads scanned pages and photos of text", 8070, "ppocr"),
    "illustrate": ("Images: draws one picture from a prompt", 8060, "sd"),
}
OS_CHOICES = [("windows", "Windows 10 / 11"), ("macos", "macOS"), ("linux", "Linux (Debian, Ubuntu, ...)"),
              ("raspberrypi", "Raspberry Pi OS")]

# ---------------------------------------------------------------------------------------------------------- terminal UI
def read(prompt: str) -> str:
    """input() without surprises: a byte-order mark from a piped file is dropped; end of input stops cleanly."""
    try:
        return input(prompt).replace("﻿", "").strip()
    except EOFError:
        raise KeyboardInterrupt


class UI:
    def __init__(self, plain: bool):
        self.plain = plain or not sys.stdin.isatty() or not sys.stdout.isatty() or os.environ.get("FRANK_SETUP_PLAIN")
        self.color = not self.plain and self._enable_vt()

    @staticmethod
    def _enable_vt() -> bool:
        if os.name != "nt":
            return True
        try:  # turn on ANSI escape codes in the Windows console
            k = ctypes.windll.kernel32
            h = k.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if k.GetConsoleMode(h, ctypes.byref(mode)):
                return bool(k.SetConsoleMode(h, mode.value | 0x0004))
        except Exception:
            pass
        return False

    def c(self, s, code):
        return f"\x1b[{code}m{s}\x1b[0m" if self.color else s

    def title(self, step, total, text):
        print()
        print(self.c(f"  Step {step} of {total}", "2") + "  " + self.c(text, "1"))
        print(self.c("  " + "─" * 60, "2"))

    def info(self, s=""):
        print("  " + s)

    def ok(self, s):
        print("  " + self.c("✓ ", "32") + s)

    def warn(self, s):
        print("  " + self.c("! ", "33") + s)

    def err(self, s):
        print("  " + self.c("✗ ", "31") + s)

    # -- input
    def _key(self):
        if os.name == "nt":
            import msvcrt
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                return {"H": "up", "P": "down"}.get(msvcrt.getwch(), "")
            return {"\r": "enter", " ": "space", "\x03": "quit", "\x1b": "quit"}.get(ch, ch)
        import termios
        import tty
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            ch = sys.stdin.read(1)
            if ch == "\x1b":
                seq = sys.stdin.read(2)
                return {"[A": "up", "[B": "down"}.get(seq, "quit")
            return {"\r": "enter", "\n": "enter", " ": "space", "\x03": "quit"}.get(ch, ch)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)

    def choose(self, question, options, default=0, multi=False, preselect=()):
        """options: list of (value, label, hint). Returns a value (or a list of values when multi)."""
        print("  " + self.c(question, "1"))
        if self.plain:
            for i, (_, label, hint) in enumerate(options, 1):
                mark = "*" if (i - 1 == default and not multi) or (multi and options[i - 1][0] in preselect) else " "
                print(f"   {mark} {i}) {label}" + (f"  - {hint}" if hint else ""))
            while True:
                prompt = "numbers separated by commas" if multi else "number"
                dflt = ",".join(str(i + 1) for i, o in enumerate(options) if o[0] in preselect) if multi else str(default + 1)
                raw = read(f"    Choose ({prompt}) [{dflt}]: ") or dflt
                try:
                    idx = [int(x) - 1 for x in raw.replace(" ", "").split(",") if x]
                    if idx and all(0 <= i < len(options) for i in idx) and (multi or len(idx) == 1):
                        return [options[i][0] for i in idx] if multi else options[idx[0]][0]
                except ValueError:
                    pass
                print("    Please enter a valid choice.")
        pos, sel = default, {o[0] for o in options if o[0] in preselect}
        hint = "↑/↓ move · Space select · Enter done" if multi else "↑/↓ move · Enter choose"
        lines = len(options) + 1
        first = True
        while True:
            if not first:
                sys.stdout.write(f"\x1b[{lines}A")
            first = False
            for i, (val, label, h) in enumerate(options):
                cur = i == pos
                box = ("[x] " if val in sel else "[ ] ") if multi else ""
                row = f"  {'›' if cur else ' '} {box}{label}"
                row = self.c(row, "36;1") if cur else row
                sys.stdout.write("\x1b[2K" + row + (self.c(f"  {h}", "2") if h else "") + "\n")
            sys.stdout.write("\x1b[2K" + self.c(f"    {hint}", "2") + "\n")
            sys.stdout.flush()
            k = self._key()
            if k == "up":
                pos = (pos - 1) % len(options)
            elif k == "down":
                pos = (pos + 1) % len(options)
            elif k.isdigit() and 0 < int(k) <= len(options):
                pos = int(k) - 1
                if not multi:
                    return options[pos][0]
            elif k == "space" and multi:
                sel ^= {options[pos][0]}
            elif k == "enter":
                if multi:
                    return [o[0] for o in options if o[0] in sel]
                return options[pos][0]
            elif k == "quit":
                raise KeyboardInterrupt

    def ask(self, question, default="", check=None):
        while True:
            raw = read("  " + self.c(question, "1") + (f" [{default}]" if default != "" else "") + ": ")
            val = raw or str(default)
            err = check(val) if check else None
            if not err:
                return val
            self.err(err)

    def confirm(self, question, default=True):
        d = "Y/n" if default else "y/N"
        raw = read("  " + self.c(question, "1") + f" [{d}]: ").lower()
        return default if not raw else raw.startswith("y")


# ---------------------------------------------------------------------------------------------------------- answers
class Answers:
    """Every decision goes through here: from the saved answers file when replaying, otherwise asked."""

    def __init__(self, ui: UI, preset: dict | None, assume_yes: bool):
        self.ui, self.preset, self.yes = ui, preset, assume_yes
        self.data: dict = {}

    def get(self, key, ask):
        if self.preset is not None:
            if key not in self.preset:
                raise SystemExit(f"answers file has no '{key}': run the guide interactively once to create it")
            val = self.preset[key]
        else:
            val = ask()
        self.data[key] = val
        return val

    def run_ok(self, what, cmd_text):
        if self.yes or self.preset is not None:
            return True
        self.ui.info(self.ui.c("$ " + cmd_text, "2"))
        return self.ui.confirm(f"Run this now ({what})?", True)


# ---------------------------------------------------------------------------------------------------------- detection
def detect_os() -> str:
    s = platform.system().lower()
    if s == "windows":
        return "windows"
    if s == "darwin":
        return "macos"
    try:
        if "raspberry pi" in open("/proc/device-tree/model", encoding="utf-8", errors="ignore").read().lower():
            return "raspberrypi"
    except OSError:
        pass
    return "linux"


def ram_gb() -> tuple[float, float]:
    """(total, available) in GB; (0, 0) when unknown."""
    try:
        if os.name == "nt":
            class MS(ctypes.Structure):
                _fields_ = [("l", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                            ("avail", ctypes.c_ulonglong), ("tp", ctypes.c_ulonglong), ("ap", ctypes.c_ulonglong),
                            ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong), ("x", ctypes.c_ulonglong)]
            m = MS()
            m.l = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.total / 2 ** 30, m.avail / 2 ** 30
        if sys.platform == "darwin":
            total = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"])) / 2 ** 30
            return total, total * 0.5  # macOS does not expose "available" simply; assume half
        info = dict(line.split(":", 1) for line in open("/proc/meminfo"))
        kb = lambda k: int(info[k].strip().split()[0]) / 2 ** 20  # noqa: E731
        return kb("MemTotal"), kb("MemAvailable")
    except Exception:
        return 0.0, 0.0


def lan_ip() -> str:
    try:  # no packet is sent: this only asks the OS which interface would route to that address
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def which(*names):
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def tool_version(cmd) -> str:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        return (out.stdout or out.stderr).strip().splitlines()[0] if (out.stdout or out.stderr).strip() else ""
    except Exception:
        return ""


def llama_server_path(os_name) -> str | None:
    p = which("llama-server", "llama-server.exe")
    if p or os_name != "windows":
        return p
    base = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages")
    if os.path.isdir(base):  # winget installs llama.cpp without always putting it on PATH for older shells
        for d in os.listdir(base):
            if d.lower().startswith("ggml.llamacpp"):
                exe = os.path.join(base, d, "llama-server.exe")
                if os.path.exists(exe):
                    return exe
    return None


def port_busy(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


# ---------------------------------------------------------------------------------------------------------- helpers
def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", s.lower()).strip("-")[:32] or "device"


def model_file_stem(m: dict) -> str:
    repo, _, quant = m["hf"].partition(":")
    return f"{repo.split('/')[-1].replace('-GGUF', '')}-{quant}".lower()


def recommend(cap: str, free_gb: float) -> int:
    opts = CATALOG[cap]
    rec = next((i for i, m in enumerate(opts) if m["recommended"]), 0)
    if free_gb and opts[rec]["size_gb"] * 1.6 > free_gb:  # weights + context + OS headroom
        fits = [i for i, m in enumerate(opts) if m["size_gb"] * 1.6 <= free_gb]
        if fits:
            return min(fits, key=lambda i: -opts[i]["size_gb"])
    return rec


def model_options(cap, free_gb):
    r = recommend(cap, free_gb)
    opts = []
    for i, m in enumerate(CATALOG[cap]):
        tag = "recommended · " if i == r else ""
        tight = free_gb and m["size_gb"] * 1.6 > free_gb
        opts.append((m["key"], f"{m['label']}  ({m['size_gb']:g} GB)",
                     tag + m["note"] + ("  · may not fit in free RAM" if tight else "")))
    return opts, r


def find_model(cap, key):
    return next(m for m in CATALOG[cap] if m["key"] == key)


def write_json(path, obj, dry):
    if dry:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path) and not path.endswith("setup-answers.json"):
        shutil.copy2(path, path + time.strftime(".bak-%Y%m%d-%H%M%S"))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2)
        f.write("\n")


def run(ui, ans, what, cmd, dry, cwd=ROOT, env=None) -> bool:
    text = " ".join(f'"{c}"' if " " in str(c) else str(c) for c in cmd)
    if dry:
        ui.info(ui.c("would run: " + text, "2"))
        return True
    if not ans.run_ok(what, text):
        ui.warn(f"skipped: {what}. Run it later yourself:  {text}")
        return False
    r = subprocess.run(cmd, cwd=cwd, env={**os.environ, **(env or {})})
    if r.returncode == 0:
        ui.ok(what)
        return True
    ui.err(f"{what} failed (exit {r.returncode})")
    return False


# ---------------------------------------------------------------------------------------------------------- services
def llama_args(svc: dict, key_file: str, local_only: bool, cpu_only: bool, threads: int) -> list[str]:
    a = ["-hf", svc["hf"], "--host", "127.0.0.1" if local_only else "0.0.0.0", "--port", str(svc["port"]),
         "--api-key-file", key_file]
    if svc["kind"] == "embed":
        a += ["--embeddings", "--pooling", "mean", "-c", "512"]
    else:
        a += ["-c", str(svc.get("ctx", 4096)), "--jinja"]
    if threads:
        a += ["-t", str(threads)]
    if cpu_only:
        a += ["-ngl", "0", "--device", "none"]
    return a


def service_command(svc, key_file, os_name, llama, py, cpu_only, threads, local_only=False) -> list[str]:
    if svc["kind"] in ("llama_chat", "embed"):
        return [llama or "llama-server"] + llama_args(svc, key_file, local_only, cpu_only, threads)
    host = ["--host", "127.0.0.1"] if local_only else []
    if svc["kind"] == "ppocr":
        return [py, "-m", "services.ocr_server", *host, "--port", str(svc["port"]), "--key-file", key_file]
    if svc["kind"] == "sd":
        return [py, "-m", "services.sd_turbo_server", "--backend", "optimum", "--model", "rupeshs/sd-turbo-openvino",
                *host, "--port", str(svc["port"]), "--key-file", key_file]
    raise ValueError(svc["kind"])


def q(arg: str, os_name: str) -> str:
    if os_name == "windows":
        return f'"{arg}"' if (" " in arg or not arg) else arg
    if arg.startswith("$HOME/") and not re.search(r"[^\w@%+=:,./-]", arg[6:]):
        return f'"{arg}"'  # keep $HOME expandable
    return "'" + arg.replace("'", "'\\''") + "'" if re.search(r"[^\w@%+=:,./-]", arg) else arg


def write_start_script(name, title, lines, os_name, dry) -> str:
    """lines: list of (window title, argv, env dict). Each long-running service gets its own window / process."""
    if os_name == "windows":
        path = os.path.join(GEN, f"{name}.cmd")
        body = ["@echo off", f"rem {title} (generated by setup.py; re-run setup.py to change it)", "setlocal",
                'cd /d "%~dp0..\\.."']
        for k, v in {k: v for _, _, env in lines for k, v in (env or {}).items()}.items():
            body.append(f'set "{k}={v}"')  # inherited by the windows started below
        for wt, argv, env in lines:  # cmd /k ""exe" args": the outer quotes are stripped, inner ones survive
            body.append(f'start "{wt}" cmd /k "{" ".join(q(a, os_name) for a in argv)}"')
        body.append(f"echo Started {len(lines)} window(s). Close a window (or press Ctrl+C in it) to stop that service.")
    else:
        path = os.path.join(GEN, f"{name}.sh")
        body = ["#!/usr/bin/env sh", f"# {title} (generated by setup.py; re-run setup.py to change it)",
                'cd "$(dirname "$0")/../.."', "trap 'kill 0' INT TERM"]
        for wt, argv, env in lines:
            envs = " ".join(f"{k}={q(str(v), os_name)}" for k, v in (env or {}).items())
            body.append(f'echo "starting {wt}"; {envs + " " if envs else ""}{" ".join(q(a, os_name) for a in argv)} &')
        body += ['echo "All services started. Press Ctrl+C to stop them."', "wait"]
    if not dry:
        os.makedirs(GEN, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\r\n" if os_name == "windows" else "\n") as f:
            f.write("\n".join(body) + "\n")
        if os_name != "windows":
            os.chmod(path, 0o755)
    return os.path.relpath(path, ROOT)


# ---------------------------------------------------------------------------------------------------------- installs
def install_llama(ui, ans, os_name, dry):
    cmds = {"windows": ["winget", "install", "--id", "ggml.llamacpp", "-e", "--accept-source-agreements"],
            "macos": ["brew", "install", "llama.cpp"]}
    if os_name in cmds and which(cmds[os_name][0]):
        return run(ui, ans, "install llama.cpp", cmds[os_name], dry)
    ui.warn("Install llama.cpp yourself, then run this guide again:")
    if os_name in ("linux", "raspberrypi"):
        ui.info("  sudo apt install -y git cmake build-essential libcurl4-openssl-dev")
        ui.info("  git clone https://github.com/ggml-org/llama.cpp && cd llama.cpp")
        ui.info("  cmake -B build -DLLAMA_CURL=ON && cmake --build build -j --target llama-server")
        ui.info("  sudo cp build/bin/llama-server /usr/local/bin/")
    else:
        ui.info("  https://github.com/ggml-org/llama.cpp/releases (pick the CPU build for your system)")
    return False


def venv_python(name, os_name) -> str:
    base = (os.path.join(os.environ.get("LOCALAPPDATA", ROOT), "frankenstein-" + name) if os_name == "windows"
            else os.path.join(os.path.expanduser("~"), ".frankenstein", name))  # short path: onnxruntime DLL limits
    return os.path.join(base, "venv", "Scripts" if os_name == "windows" else "bin",
                        "python.exe" if os_name == "windows" else "python")


def setup_python_service(ui, ans, name, packages, os_name, dry) -> str:
    py = venv_python(name, os_name)
    venv = os.path.dirname(os.path.dirname(py))
    if not os.path.exists(py):
        run(ui, ans, f"create the {name} Python environment", [sys.executable, "-m", "venv", venv], dry)
    run(ui, ans, f"install the {name} packages", [py, "-m", "pip", "install", "--only-binary", ":all:", *packages], dry)
    return py


def fetch_ocr_weights(ui, dry):
    import urllib.request
    for part in ("det", "rec"):
        d = os.path.join(ROOT, "models", "ocr", f"PP-OCRv6_tiny_{part}")
        for f in ("inference.onnx", "inference.yml"):
            p = os.path.join(d, f)
            if os.path.exists(p):
                continue
            url = f"https://huggingface.co/PaddlePaddle/PP-OCRv6_tiny_{part}_onnx/resolve/main/{f}"
            if dry:
                ui.info(ui.c(f"would download {url}", "2"))
                continue
            os.makedirs(d, exist_ok=True)
            urllib.request.urlretrieve(url, p)
    ui.ok("PP-OCRv6 weights are in models/ocr")


# ---------------------------------------------------------------------------------------------------------- the guide
def choose_services(ui, ans, prefix, free_gb, cpu_only_default, exclude_ports=()):
    caps = ans.get(prefix + "capabilities", lambda: ui.choose(
        "Which jobs should this machine do? (pick one or more)",
        [(c, CAP_INFO[c][0], "") for c in CAP_INFO], multi=True, preselect=("text",)))
    if not caps:
        raise SystemExit("no job chosen: run the guide again and pick at least one")
    services, used = [], set(exclude_ports)
    for cap in caps:
        opts, r = model_options(cap, free_gb)
        key = opts[0][0] if len(opts) == 1 else ans.get(f"{prefix}model.{cap}", lambda: ui.choose(
            f"Model for {CAP_INFO[cap][0].split(':')[0].lower()}:", opts, default=r))
        m = find_model(cap, key)
        port = CAP_INFO[cap][1]
        while port in used:
            port += 1
        used.add(port)
        svc = {"name": slug(m["key"]), "kind": CAP_INFO[cap][2], "capability": cap, "port": port,
               "model": model_file_stem(m) if ":" in m["hf"] else m["label"], "hf": m["hf"],
               "ctx": 4096 if free_gb == 0 or free_gb >= 4 else 2048}
        services.append(svc)
        ui.ok(f"{cap}: {m['label']} on port {port}")
    return services


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--answers", help="replay a saved answers file without questions")
    ap.add_argument("--save", default=os.path.join(ROOT, "setup-answers.json"), help="where to save your answers")
    ap.add_argument("--dry-run", action="store_true", help="show what would happen; write nothing, run nothing")
    ap.add_argument("--plain", action="store_true", help="numbered menus only")
    ap.add_argument("--yes", action="store_true", help="run every suggested command without asking")
    a = ap.parse_args()
    if sys.version_info < (3, 9):
        raise SystemExit("Python 3.9 or newer is needed")
    ui = UI(a.plain or bool(a.answers))
    preset = json.load(open(a.answers, encoding="utf-8")) if a.answers else None
    ans = Answers(ui, preset, a.yes)
    dry = a.dry_run
    total_gb, free_gb = ram_gb()

    print()
    print(ui.c("  Frankenstein setup", "1") + ui.c("  ·  old computers stitched into one AI cluster", "2"))
    ui.info(f"This guide sets up this machine. Detected: {platform.system()} {platform.machine()}, "
            f"{total_gb:.1f} GB RAM ({free_gb:.1f} GB free), {os.cpu_count()} CPU threads, LAN address {lan_ip()}.")
    if dry:
        ui.warn("dry run: nothing will be written or run")
    steps = 5

    # 1. OS
    ui.title(1, steps, "Operating system")
    det = detect_os()
    os_name = ans.get("os", lambda: ui.choose(
        "Which operating system is this machine running?",
        [(k, label, "detected" if k == det else "") for k, label in OS_CHOICES],
        default=[k for k, _ in OS_CHOICES].index(det)))

    # 2. role
    ui.title(2, steps, "What this machine does")
    role = ans.get("role", lambda: ui.choose("Pick this machine's role:", [
        ("allinone", "Everything on this computer", "easiest: try Frankenstein on one machine"),
        ("main", "Main laptop", "Gemma (the coordinator), n8n and the job board; the other machines serve models"),
        ("device", "Model device", "serves one or more models to the main laptop over the network"),
    ]))
    device_id = ans.get("device_id", lambda: ui.ask(
        "A short name for this machine (letters, digits, dashes)",
        "main" if role != "device" else slug(platform.node()),
        lambda v: None if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", v) else "use lowercase letters, digits and dashes"))
    label = ans.get("label", lambda: ui.ask("A label people will see on the board",
                                            f"{platform.node()} ({OS_CHOICES[[k for k, _ in OS_CHOICES].index(os_name)][1]})"))
    cpu_only = ans.get("cpu_only", lambda: ui.choose(
        "Run models on the CPU or let llama.cpp use a GPU?",
        [(True, "CPU only", "safest; works everywhere (on some laptops the GPU path crashes while loading)"),
         (False, "Use the GPU if there is one", "faster with a supported GPU")]))

    # 3. models
    ui.title(3, steps, "AI models")
    plan: dict = {"os": os_name, "role": role, "id": device_id, "label": label}
    if role in ("main", "allinone"):
        opts, r = model_options("coordinate", max(0.0, free_gb - 1.5))  # n8n + dispatcher need ~1.5 GB
        ckey = ans.get("coordinator_model", lambda: ui.choose(
            "Coordinator model (plans the work and writes the final answer):", opts, default=r))
        cm = find_model("coordinate", ckey)
        ctx = 12288 if (free_gb == 0 or free_gb - cm["size_gb"] > 4) else 8192
        plan["coordinator"] = {"name": "gemma", "kind": "llama_chat", "capability": "coordinate", "port": 8090,
                               "model": model_file_stem(cm), "hf": cm["hf"], "ctx": ctx}
        ui.ok(f"coordinator: {cm['label']}, context {ctx}")
        web = ans.get("web_search", lambda: ui.choose("Let the cluster search the web?", [
            ("duckduckgo", "Yes, with DuckDuckGo", "recommended: no account or key; your search words go to DuckDuckGo"),
            ("searxng", "Yes, with my own SearXNG", "self-hosted metasearch at http://127.0.0.1:8888 (json format on)"),
            ("brave", "Yes, with the Brave Search API", "needs an API key in secrets/brave.key"),
            ("off", "No web search", "answers come only from the models and your files")]))
        if web != "off":
            plan["web"] = {"name": "web", "kind": "web", "capability": "web", "port": 8095,
                           "model": f"web search ({web})", "backend": web}
            ui.ok(f"web search: {web}, on this laptop only (localhost:8095)")
    if role in ("device", "allinone"):
        plan["services"] = choose_services(ui, ans, "", free_gb if role == "device" else max(0.0, free_gb - 5),
                                           cpu_only, exclude_ports=(8090, 8700, 5678) if role == "allinone" else ())

    # 4. install + configure
    ui.title(4, steps, "Install and configure")
    here = os_name == detect_os() or (os_name == "linux" and detect_os() == "raspberrypi")
    if not here:  # preparing another machine's files: use the plain command names that machine will have
        ui.warn(f"This computer is not {dict(OS_CHOICES)[os_name]}: writing its files only (no installs here). "
                "Run the guide on that machine to install.")
    llama = llama_server_path(os_name) if here else ("llama-server.exe" if os_name == "windows" else "llama-server")
    py_cmd = sys.executable if here else ("py" if os_name == "windows" else "python3")
    needs_llama = role != "device" or any(s["kind"] in ("llama_chat", "embed") for s in plan.get("services", []))
    if needs_llama and here:
        if llama:
            ui.ok(f"llama.cpp: {llama}")
        elif install_llama(ui, ans, os_name, dry):
            llama = llama_server_path(os_name) or "llama-server"
    py_svc = {}
    for s in plan.get("services", []):
        if not here:
            if s["kind"] in ("ppocr", "sd"):
                name = "ocr" if s["kind"] == "ppocr" else "sd"
                py_svc[name] = (f"%LOCALAPPDATA%\\frankenstein-{name}\\venv\\Scripts\\python.exe" if os_name == "windows"
                                else f"$HOME/.frankenstein/{name}/venv/bin/python")
            continue
        if s["kind"] == "ppocr":
            py_svc["ocr"] = setup_python_service(ui, ans, "ocr", ["onnxruntime", "numpy", "opencv-python-headless",
                                                               "shapely", "pyyaml"], os_name, dry)
            fetch_ocr_weights(ui, dry)
        if s["kind"] == "sd":
            py_svc["sd"] = setup_python_service(ui, ans, "sd", ["optimum[openvino]", "diffusers", "pillow"], os_name, dry)

    n_models = sum(1 for s in plan.get("services", []) if s["kind"] in ("llama_chat", "embed")) + ("coordinator" in plan)
    threads = max(1, ((os.cpu_count() or 2) - 1) // max(1, n_models)) if here else 0  # share the CPU between models
    sep = "\\" if os_name == "windows" else "/"  # paths inside the generated script use the target OS's separator
    hw = {"os": dict(OS_CHOICES)[os_name], "arch": platform.machine().lower() if here else None,
          "ram_gb": (round(total_gb, 1) or None) if here else None, "accel": "cpu" if cpu_only else "gpu if available"}
    host = "127.0.0.1" if role != "device" else lan_ip()
    clean = lambda s: {k: v for k, v in s.items() if k not in ("hf", "ctx", "backend")}  # noqa: E731
    me = {"id": device_id, "label": label, "host": host, "hardware": hw,
          "services": ([clean(plan["coordinator"])] if "coordinator" in plan else []) +
                      ([clean(plan["web"])] if "web" in plan else []) +
                      [clean(s) for s in plan.get("services", [])]}
    key_file = f"secrets{sep}{device_id}.key"
    lines = []

    if role == "device":
        host = ans.get("device_host", lambda: ui.ask("The address the main laptop uses to reach this machine", lan_ip()))
        me["host"] = host
        card = os.path.join(CARDS, f"{device_id}.json")
        write_json(card, me, dry)
        ui.ok(f"device card: {os.path.relpath(card, ROOT)}  (copy it to the main laptop's config/device-cards/)")
        if not os.path.exists(os.path.join(ROOT, key_file)):
            ui.warn(f"{key_file} is missing: after the main laptop runs this guide, copy secrets/{device_id}.key "
                    "from it to this folder (USB stick or scp; never chat or email).")
    elif not here:
        ui.warn("config/devices.json, keys and the n8n import are left alone: run the guide on the main laptop itself.")
        n8n = None
    else:
        # devices.json: this machine + device cards from the other machines
        devices = [me]
        cards = sorted(f for f in os.listdir(CARDS) if f.endswith(".json")) if os.path.isdir(CARDS) else []
        if cards:
            use = ans.get("device_cards", lambda: ui.choose(
                "Device cards found in config/device-cards. Which machines join the cluster?",
                [(f, f[:-5], "") for f in cards], multi=True, preselect=tuple(cards)))
            for f in use:
                devices.append(json.load(open(os.path.join(CARDS, f), encoding="utf-8")))
                ui.ok(f"added device {f[:-5]}")
        elif role == "main":
            ui.warn("No device cards yet. Run this guide on each device (role: Model device), copy each card to "
                    "config/device-cards/ here, then run the guide again.")
        cfg = {"_comment": "Written by setup.py. NO SECRETS HERE: keys live in secrets/ and in n8n's credential store.",
               "relay": {"mode": "n8n", "n8n_url": "http://127.0.0.1:5678",
                         "device_call_path": "/webhook/frankenstein/device-call", "webhook_auth_header": "X-Frankenstein-Key"},
               "health_interval_s": 5, "devices": devices}
        write_json(os.path.join(CONFIG, "devices.json"), cfg, dry)
        ui.ok(f"config/devices.json: {len(devices)} machine(s), "
              f"{sum(len(d['services']) for d in devices)} service(s)")
        cl_path = os.path.join(CONFIG, "frankenstein.cluster.json")
        if os.path.exists(cl_path) and not dry:
            cl = json.load(open(cl_path, encoding="utf-8"))
            cl.setdefault("coordinator", {})["model"] = plan["coordinator"]["model"]
            write_json(cl_path, cl, dry)
        run(ui, ans, "make the keys (one per machine, never printed)", [sys.executable, "tools/make_keys.py"], dry)
        pw_set = os.path.exists(os.path.join(SECRETS, "ui-password.json"))
        if ans.preset is not None or dry:
            if not pw_set:
                ui.warn("No web UI password yet: run  python tools/set_password.py  (it is never saved in the answers file).")
        elif ui.confirm("Change the web UI password?" if pw_set else
                        "Set a password for the web UI? (without one, anyone on your network can use it)", not pw_set):
            subprocess.run([sys.executable, "tools/set_password.py"], cwd=ROOT)  # asks on this terminal, never echoed
        # credentials: keep a hand-made map only if this n8n really has those credentials
        auth = os.path.join(CONFIG, "n8n_auth.json")
        build = [sys.executable, "tools/build_n8n.py"]
        if os.path.exists(auth) and not n8n_has_credentials(auth):
            build += ["--auth", os.path.join(CONFIG, "n8n_auth.none.json")]
            ui.info("config/n8n_auth.json names credentials this n8n does not have: using the fresh ones from make_keys")
        run(ui, ans, "build the n8n workflow", build, dry)
        n8n = which("n8n.cmd", "n8n")
        node_v = tool_version(["node", "--version"])
        major = int(re.match(r"v(\d+)", node_v).group(1)) if re.match(r"v(\d+)", node_v) else 0
        if not n8n:
            if 20 <= major <= 24 and which("npm.cmd", "npm"):
                run(ui, ans, "install n8n", [which("npm.cmd", "npm"), "install", "-g", "n8n"], dry)
                n8n = which("n8n.cmd", "n8n")
            else:
                ui.warn(f"n8n needs Node.js 20-24 LTS (found: {node_v or 'none'}). Install Node 22 from nodejs.org, "
                        "then `npm install -g n8n`, then run this guide again.")
        if n8n:
            if port_busy(5678):
                ui.warn("n8n is running: stop it (Ctrl+C in its window) and run the guide again to import the workflow.")
            else:
                import_n8n(ui, ans, n8n, dry)
    if role != "device":
        lines.append(("Gemma", [llama or "llama-server"] + llama_args(plan["coordinator"], key_file, True, cpu_only, 0), {}))
        lines.append(("n8n", [n8n or ("n8n.cmd" if os_name == "windows" else "n8n"), "start"],
                      {"EXECUTIONS_DATA_SAVE_ON_SUCCESS": "none", "N8N_SECURE_COOKIE": "false"}))
        if "web" in plan:  # bound to localhost: only n8n on this laptop calls it
            lines.append(("Web search", [py_cmd, "-m", "services.web_server", "--host", "127.0.0.1", "--port", "8095",
                                         "--key-file", key_file, "--backend", plan["web"]["backend"]], {}))

    for s in plan.get("services", []):
        pyx = py_svc.get("ocr" if s["kind"] == "ppocr" else "sd", py_cmd)
        lines.append((f"{s['capability']} ({s['name']})",
                      service_command(s, key_file, os_name, llama, pyx, cpu_only, threads,
                                      local_only=(role == "allinone")), {}))
    if role != "device":
        disp = ["cmd", "/c", "scripts\\start_main.cmd"] if os_name == "windows" else \
               ["sh", "-c", 'export FRANK_CONFIG=config/frankenstein.cluster.json FRANK_DEVICES=config/devices.json '
                            'FRANK_N8N_WEBHOOK_KEY="$(cat secrets/dispatcher-webhook.key)"; exec python3 -m frankenstein.dispatcher']
        lines.append(("Dispatcher + job board", disp, {}))
    script = write_start_script(f"start_{device_id}", f"Frankenstein: {label}", lines, os_name, dry)
    ui.ok(f"start script: {script}")

    # 5. done
    ui.title(5, steps, "Done")
    if ans.preset is None and not dry:
        write_json(a.save, {**ans.data, "_comment": "Replay with: python setup.py --answers setup-answers.json"}, dry)
        ui.ok(f"answers saved to {os.path.relpath(a.save, ROOT)} (replay: python setup.py --answers "
              f"{os.path.relpath(a.save, ROOT)})")
    start = script if os_name == "windows" else "./" + script.replace(os.sep, "/")
    ui.info(ui.c("Next:", "1"))
    if role == "device":
        ui.info(f"1. Copy {os.path.join('config', 'device-cards', device_id + '.json')} to the main laptop's "
                "config/device-cards/ and run the guide there.")
        ui.info(f"2. Copy secrets/{device_id}.key from the main laptop into this folder's secrets/.")
        ui.info(f"3. Start the services: {start}   (first start downloads the models)")
        ui.info("4. Allow the ports through this machine's firewall for the main laptop's address only: " +
                ", ".join(str(s["port"]) for s in plan.get("services", [])))
    else:
        ui.info(f"1. Start everything: {start}   (first start downloads the models; wait for 'listening')")
        ui.info("2. Open http://localhost:8700/ and ask something. Machine details: http://localhost:8700/board")
        ui.info("3. Check every service:")
        ui.info("   " + ('set /p FRANK_N8N_WEBHOOK_KEY=<secrets\\dispatcher-webhook.key && py tools\\smoke_test.py'
                         if os_name == "windows" else
                         'FRANK_N8N_WEBHOOK_KEY="$(cat secrets/dispatcher-webhook.key)" python3 tools/smoke_test.py'))
        if role == "main":
            ui.info("4. Copy each device's key (secrets/<device>.key) to that device only.")
    if (os_name == "windows" and here and not dry and preset is None
            and ui.confirm("Start everything now?", False)):
        subprocess.Popen(["cmd", "/c", os.path.join(ROOT, script)], cwd=ROOT,
                         creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    print()


def n8n_has_credentials(auth_path) -> bool:
    """True when every credential named in config/n8n_auth.json exists in this machine's n8n database."""
    try:
        import sqlite3
        ids = {v["id"] for k, v in json.load(open(auth_path, encoding="utf-8")).items() if not k.startswith("_")}
        db = os.path.join(os.path.expanduser("~"), ".n8n", "database.sqlite")
        if not ids or not os.path.exists(db):
            return False
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        have = {r[0] for r in con.execute("select id from credentials_entity")}
        con.close()
        return ids <= have
    except Exception:
        return False


def import_n8n(ui, ans, n8n, dry):
    creds = os.path.join(SECRETS, "n8n-credentials.json")
    if os.path.exists(creds) or dry:
        if run(ui, ans, "import the keys into n8n's encrypted store", [n8n, "import:credentials", f"--input={creds}"], dry) \
                and not dry:
            os.remove(creds)
            ui.ok("deleted secrets/n8n-credentials.json (n8n keeps the keys encrypted)")
    try:
        listing = subprocess.run([n8n, "list:workflow"], capture_output=True, text=True, timeout=120).stdout if not dry else ""
    except Exception:
        listing = ""
    for line in listing.splitlines():
        m = re.match(r"^([^|]+)\|Frankenstein \S+ (device call|Gemma|run event packet)$", line.strip())
        if m:
            run(ui, ans, f"unpublish the old split workflow {m.group(2)}", [n8n, "unpublish:workflow", f"--id={m.group(1)}"], dry)
    run(ui, ans, "clear stale webhook registrations", [sys.executable, "tools/n8n_clear_stale_webhooks.py"], dry)
    wf = os.path.join("n8n", "frankenstein.json")
    if run(ui, ans, "import the Frankenstein workflow", [n8n, "import:workflow", f"--input={wf}"], dry):
        wid = json.load(open(os.path.join(ROOT, wf), encoding="utf-8"))["id"] if not dry else "<id>"
        run(ui, ans, "activate the workflow", [n8n, "publish:workflow", f"--id={wid}"], dry)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n  Stopped. Nothing after the last ✓ was done; run the guide again any time.")
        sys.exit(130)
