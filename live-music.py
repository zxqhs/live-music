#!/usr/bin/env python3
"""live-music: системный EQ + реверб поверх всего звука (PipeWire, без своего DSP).

Стек: Python 3 + Tkinter (stdlib) -> pw-cli/pw-metadata -> два PipeWire
smart-filter из libpipewire-module-filter-chain:
  1) живые biquads справки `bq_peaking` (10 полос, контролы в Props ноды);
  2) LV2 Calf Reverb (`amount`/`room_size`/`decay_time` — тоже живые Props).
У builtin-конвольвера контролов нет (gain/filename только в конфиге), поэтому
размер комнаты у него меняется лишь перезапуском; Calf взят именно из-за
живых портов.

Маршрутизация: WirePlumber Smart Filters. Железо остаётся default sink,
WirePlumber сам вставляет цепочку EQ -> Reverb -> железный выход перед любым
потоком на этот выход. Default sink никто не меняет, потоки не двигаются
вручную. Если цепочка мертва — WirePlumber линкует поток напрямую на железо:
тишины не бывает (fail-open).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

BAND_FREQS = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
BAND_Q = 1.41
GAIN_MIN, GAIN_MAX = -12.0, 12.0
CALF_URI = "http://calf.sourceforge.net/plugins/Reverb"

EQ_IN = "effect_input.live-music-eq"          # capture-нода EQ (Audio/Sink)
VERB_IN = "effect_input.live-music-reverb"    # capture-нода ревербера
OUR_NODES = {EQ_IN, VERB_IN,
             "effect_output.live-music-eq", "effect_output.live-music-reverb"}
UNIT = "live-music-chain"                     # transient systemd --user unit
MARKER = "live-music"                         # маркер нашего фрагмента

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
FRAG_PATH = CONFIG_DIR / "pipewire" / "filter-chain.conf.d" / "live-music.conf"
STATE_DIR = CONFIG_DIR / "live-music"
STATE_PATH = STATE_DIR / "state.json"
MODE_PATH = STATE_DIR / "chain-mode"
LOG_PATH = STATE_DIR / "chain.log"

DEFAULTS = {"gains": [0.0] * 10, "amount_pct": 25.0, "room_pct": 40.0}


class ChainError(Exception):
    pass


def _num(v: float) -> str:
    """Число для SPA-JSON/pw-cli: всегда с десятичной точкой."""
    s = f"{float(v):.3f}".rstrip("0")
    if s.endswith("."):
        s += "0"
    return "0.0" if s.strip("-") == "0.0" or s == "-0.0" else s


def _q(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def room_params(pct: float) -> tuple[float, float]:
    """Ползунок «размер комнаты» 0..100% -> (room_size 0..5, decay_time c)."""
    t = min(100.0, max(0.0, pct)) / 100.0
    return 5.0 * t, 0.4 + 5.6 * t


def room_pct_from_decay(decay: float) -> float:
    return min(100.0, max(0.0, (decay - 0.4) / 5.6 * 100.0))


# --------------------------------------------------------------------------- #
# pw-dump: разбор (формы JSON меняются между версиями — парсер не падает)    #
# --------------------------------------------------------------------------- #

def flatten_controls(obj, out: dict | None = None) -> dict:
    """Собрать {имя_контрола: float} из дерева params.Props любой формы."""
    if out is None:
        out = {}
    if isinstance(obj, dict):
        name = obj.get("name")
        val = obj.get("value")
        if isinstance(name, str) and isinstance(val, (int, float)) and not isinstance(val, bool):
            out[name] = float(val)
        for k, v in obj.items():
            if isinstance(v, dict) and isinstance(v.get("value"), (int, float)) \
                    and not isinstance(v.get("value"), bool):
                out[k] = float(v["value"])
            elif isinstance(v, (int, float)) and not isinstance(v, bool):
                out.setdefault(k, float(v))
            flatten_controls(v, out)
    elif isinstance(obj, list):
        for item in obj:
            flatten_controls(item, out)
    return out


def parse_dump(objects) -> dict:
    """Ноды по node.name, линки и порты — одним проходом по pw-dump."""
    nodes, ports_by_id = {}, {}
    for o in objects or []:
        if not isinstance(o, dict):
            continue
        info = o.get("info") if isinstance(o.get("info"), dict) else {}
        props = info.get("props") if isinstance(info.get("props"), dict) else {}
        if o.get("type") == "PipeWire:Interface:Node":
            name = props.get("node.name")
            if name:
                nodes[name] = {"id": o.get("id"), "info": info, "props": props}
        elif o.get("type") == "PipeWire:Interface:Port":
            ports_by_id[o.get("id")] = (props.get("node.id"), props.get("port.name") or "")
    node_name_by_id = {v["id"]: n for n, v in nodes.items()}

    links = []
    for o in objects or []:
        if not isinstance(o, dict) or o.get("type") != "PipeWire:Interface:Link":
            continue
        li = o.get("info") if isinstance(o.get("info"), dict) else {}
        def _end(node_key, port_key):
            nid = li.get(node_key)
            pid = li.get(port_key)
            pname = ports_by_id.get(pid, (None, ""))[1]
            return f"{node_name_by_id.get(nid, nid)}:{pname}" if pname else str(node_name_by_id.get(nid, nid))
        links.append((_end("output-node-id", "output-port-id"),
                      _end("input-node-id", "input-port-id")))
    return {"nodes": nodes, "links": links, "raw": objects}


def controls_of(node: dict) -> dict:
    params = node["info"].get("params") or {}
    return flatten_controls(params.get("Props"))


def smart_target_of(node: dict):
    """Найти node.name цели smart-фильтра в props ноды (любой вложенности)."""
    found = []

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if "filter.smart.target" in str(k):
                    if isinstance(v, dict) and v.get("node.name"):
                        found.append(v["node.name"])
                    elif isinstance(v, str):
                        m = re.search(r"node\.name\D*([A-Za-z0-9_.\-]+)", v)
                        if m:
                            found.append(m.group(1))
                walk(v)
        elif isinstance(o, list):
            for i in o:
                walk(i)

    walk(node["props"])
    return found[0] if found else None


# --------------------------------------------------------------------------- #
# Внешние команды                                                             #
# --------------------------------------------------------------------------- #

def run(cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def dump_objects():
    r = run(["pw-dump"], timeout=15)
    if r is None or r.returncode != 0:
        raise ChainError("pw-dump не работает (PipeWire запущен? запустите его из своей сессии).")
    try:
        data = json.loads(r.stdout)
    except ValueError:
        raise ChainError("pw-dump вернул не-JSON.")
    return data if isinstance(data, list) else []


def default_sink_from_dump(objects) -> str | None:
    for o in objects:
        if not isinstance(o, dict) or o.get("type") != "PipeWire:Interface:Metadata":
            continue
        info = o.get("info") or {}
        if (info.get("props") or {}).get("metadata.name") != "default":
            continue
        meta = info.get("metadata") or {}
        for key in ("default.audio.sink", "default.configured.audio.sink"):
            v = meta.get(key)
            if isinstance(v, dict) and v.get("name"):
                return v["name"]
            if isinstance(v, str):
                m = re.search(r'"name"\s*:\s*"([^"]+)"', v) or re.search(r"node\.name\D*([A-Za-z0-9_.\-]+)", v)
                if m:
                    return m.group(1)
    return None


def get_default_sink(objects=None) -> str | None:
    r = run(["pactl", "get-default-sink"])
    if r is not None and r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip()
    return default_sink_from_dump(objects or [])


# --------------------------------------------------------------------------- #
# Фрагмент filter-chain                                                       #
# --------------------------------------------------------------------------- #

def build_fragment(target: str, gains, amount_pct: float, room_pct: float) -> str:
    room_size, decay = room_params(room_pct)
    amount = min(100.0, max(0.0, amount_pct)) / 100.0  # Calf amount 0..2, dry=1
    lines = [
        f"# {MARKER}: generated by live-music.py (removed on --stop). Do not edit.",
        "context.modules = [",
        "{ name = libpipewire-module-filter-chain",
        "  args = {",
        '    node.description = "Live Music EQ"',
        '    media.name = "Live Music EQ"',
        "    filter.graph = {",
        "      nodes = [",
    ]
    for i, (freq, g) in enumerate(zip(BAND_FREQS, gains), start=1):
        lines.append(
            f'        {{ type = builtin name = b{i} label = bq_peaking '
            f'control = {{ "Freq" = {_num(freq)} "Q" = {_num(BAND_Q)} "Gain" = {_num(g)} }} }}')
    lines.append("      ]")
    lines.append("      links = [")
    for i in range(1, 10):
        lines.append(f'        {{ output = "b{i}:Out" input = "b{i + 1}:In" }}')
    lines += [
        "      ]",
        "    }",
        "    audio.channels = 2",
        "    audio.position = [ FL FR ]",
        "    capture.props = {",
        f"      node.name = {_q(EQ_IN)}",
        "      media.class = Audio/Sink",
        "      filter.smart = true",
        '      filter.smart.name = "live-music-eq"',
        f"      filter.smart.target = {{ node.name = {_q(target)} }}",
        '      filter.smart.after = [ "live-music-reverb" ]',
        "    }",
        "    playback.props = {",
        '      node.name = "effect_output.live-music-eq"',
        "      node.passive = true",
        "    }",
        "  }",
        "}",
        "{ name = libpipewire-module-filter-chain",
        "  args = {",
        '    node.description = "Live Music Reverb"',
        '    media.name = "Live Music Reverb"',
        "    filter.graph = {",
        "      nodes = [",
        # Единственный узел графа -> links/inputs/outputs опущены, порты
        # in_l/in_r/out_l/out_r берёт сам filter-chain. Так надёжнее, чем
        # смешивать в одном графе моно-biquad и стерео-LV2 (известный грабля).
        f'        {{ type = lv2 name = verb plugin = {_q(CALF_URI)}',
        f'          control = {{ "amount" = {_num(amount)} "dry" = 1.0 '
        f'"room_size" = {_num(room_size)} "decay_time" = {_num(decay)} }} }}',
        "      ]",
        "    }",
        "    audio.channels = 2",
        "    audio.position = [ FL FR ]",
        "    capture.props = {",
        f"      node.name = {_q(VERB_IN)}",
        "      media.class = Audio/Sink",
        "      filter.smart = true",
        '      filter.smart.name = "live-music-reverb"',
        f"      filter.smart.target = {{ node.name = {_q(target)} }}",
        '      filter.smart.before = [ "live-music-eq" ]',
        "    }",
        "    playback.props = {",
        '      node.name = "effect_output.live-music-reverb"',
        "      node.passive = true",
        "    }",
        "  }",
        "}",
        "]",
        "",
    ]
    return "\n".join(lines)


def fragment_target() -> str | None:
    try:
        text = FRAG_PATH.read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r'filter\.smart\.target\s*=\s*\{\s*node\.name\s*=\s*"([^"]+)"', text)
    return m.group(1) if m else None


# --------------------------------------------------------------------------- #
# Состояние                                                                   #
# --------------------------------------------------------------------------- #

def load_state() -> dict:
    state = {"gains": list(DEFAULTS["gains"]), "amount_pct": DEFAULTS["amount_pct"],
             "room_pct": DEFAULTS["room_pct"]}
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(data.get("gains"), list) and len(data["gains"]) == 10:
            state["gains"] = [float(g) for g in data["gains"]]
        for k in ("amount_pct", "room_pct"):
            if isinstance(data.get(k), (int, float)):
                state[k] = float(data[k])
    except (OSError, ValueError, TypeError):
        pass
    return state


def save_state(state: dict) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        pass


# --------------------------------------------------------------------------- #
# Предпроверка                                                                #
# --------------------------------------------------------------------------- #

def preflight() -> tuple[list[str], list[str]]:
    """(проблемы, предупреждения). Ничего не трогает."""
    problems, warnings = [], []
    missing = [t for t in ("pipewire", "pw-dump", "pw-cli", "pw-metadata")
               if shutil.which(t) is None]
    if missing:
        problems.append(f"не найдены инструменты: {', '.join(missing)} "
                        "(нужен PipeWire из вашей сессии)")
    if not (Path("/usr/lib/lv2/calf.lv2/Reverb.ttl").exists()
            or list(Path("/usr/lib/lv2").glob("*/Reverb.ttl"))
            or list(Path("/usr/local/lib/lv2").glob("*/Reverb.ttl"))):
        problems.append("не найден LV2-плагин Calf Reverb (/usr/lib/lv2/calf.lv2/Reverb.ttl). "
                        "Установка (только после вашего подтверждения): sudo pacman -S calf")
    loaders = (list(Path("/usr/lib").glob("spa-*/filter-graph/*lv2*"))
               + list(Path("/usr/lib64").glob("spa-*/filter-graph/*lv2*")))
    if not loaders:
        warnings.append("не виден LV2-загрузчик PipeWire (spa-*/filter-graph/libspa-filter-graph-plugin-lv2.so); "
                        "если цепочка не поднимется — обновите пакет pipewire")
    if shutil.which("wpctl") is None:
        warnings.append("нет wpctl: smart-фильтрам нужен WirePlumber >= 0.5")
    return problems, warnings


# --------------------------------------------------------------------------- #
# Управление цепочкой                                                         #
# --------------------------------------------------------------------------- #

class Chain:
    def __init__(self):
        self.eq_id = self.verb_id = None
        self.target = None
        self.popen = None

    # -- живые контролы ---------------------------------------------------- #
    def set_params(self, node_id, pairs) -> bool:
        body = " ".join(f"{_q(k)} {_num(v)}" for k, v in pairs)
        r = run(["pw-cli", "set-param", str(node_id), "Props", "{ params = [ " + body + " ] }"])
        return r is not None and r.returncode == 0

    def set_bypass(self, bypass: bool) -> bool:
        ok = True
        for nid in (self.eq_id, self.verb_id):
            if nid is None:
                continue
            r = run(["pw-metadata", "-n", "filters", str(nid), "filter.smart.disabled",
                     "true" if bypass else "false", "Spa:String:JSON"])
            ok = ok and r is not None and r.returncode == 0
        return ok

    def read_bypass(self) -> bool:
        if self.eq_id is None:
            return False
        r = run(["pw-metadata", "-n", "filters", str(self.eq_id)])
        if r is None:
            return False
        for line in r.stdout.splitlines():
            if "filter.smart.disabled" in line:
                return "true" in line.lower()
        return False

    def _enum_has(self, node_id, keys) -> bool:
        r = run(["pw-cli", "enum-params", str(node_id), "Props"])
        return r is not None and all(k in r.stdout for k in keys)

    _EQ_KEYS = [f"b{i}:Gain" for i in range(1, 11)]
    _VB_KEYS = ["verb:amount", "verb:room_size", "verb:decay_time"]

    def _controls_ok(self, eq_node, verb_node, allow_enum: bool) -> bool:
        if all(k in controls_of(eq_node) for k in self._EQ_KEYS) and \
                all(k in controls_of(verb_node) for k in self._VB_KEYS):
            return True
        # Форма Props в pw-dump могла отличаться — сверяемся текстом enum-params,
        # но не чаще, чем раз в поллинг-цикл с троттлингом вызывающего.
        return allow_enum and self._enum_has(eq_node["id"], self._EQ_KEYS) \
            and self._enum_has(verb_node["id"], self._VB_KEYS)

    # -- запуск / переподключение ------------------------------------------ #
    def _write_mode(self, mode: str):
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            MODE_PATH.write_text(mode, encoding="utf-8")
        except OSError:
            pass

    def _read_mode(self) -> str:
        try:
            return MODE_PATH.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _spawn(self) -> str:
        """Вернуть mode: shipped | transient | setsid:<pid>."""
        r = run(["systemctl", "--user", "is-active", "--quiet", "filter-chain.service"])
        if r is not None and r.returncode == 0:
            run(["systemctl", "--user", "restart", "filter-chain.service"])
            return "shipped"
        if shutil.which("systemd-run"):
            run(["systemctl", "--user", "stop", UNIT])          # остатки прошлого
            run(["systemctl", "--user", "reset-failed", UNIT])
            r = run(["systemd-run", "--user", "--collect", f"--unit={UNIT}",
                     "pipewire", "-c", "filter-chain.conf"])
            if r is not None and r.returncode == 0:
                return "transient"
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        log = open(LOG_PATH, "ab")
        self.popen = subprocess.Popen(["pipewire", "-c", "filter-chain.conf"],
                                      stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                      start_new_session=True)
        return f"setsid:{self.popen.pid}"

    def ensure(self, state: dict) -> dict:
        """Подключиться к живой цепочке или поднять новую. Вернуть значения для GUI."""
        objects = dump_objects()
        parsed = parse_dump(objects)
        eq, verb = parsed["nodes"].get(EQ_IN), parsed["nodes"].get(VERB_IN)

        if eq and verb:
            self.eq_id, self.verb_id = eq["id"], verb["id"]
            desired = get_default_sink(objects)
            if desired in OUR_NODES or desired is None:
                desired = fragment_target() or smart_target_of(eq) or smart_target_of(verb)
            self.target = desired
            old = fragment_target()
            if desired and old and desired != old:
                self._retarget(desired, old)
            values = dict(state)
            ec, vc = controls_of(eq), controls_of(verb)
            values["gains"] = [ec.get(f"b{i}:Gain", state["gains"][i - 1]) for i in range(1, 11)]
            if "verb:amount" in vc:
                values["amount_pct"] = vc["verb:amount"] * 100.0
            if "verb:decay_time" in vc:
                values["room_pct"] = room_pct_from_decay(vc["verb:decay_time"])
            return values

        target = get_default_sink(objects)
        if not target or target in OUR_NODES:
            raise ChainError("не смог определить текущий выход звука (default sink). "
                             "Звук не тронут.")
        if FRAG_PATH.exists() and MARKER not in FRAG_PATH.read_text(encoding="utf-8", errors="ignore"):
            raise ChainError(f"{FRAG_PATH} уже существует и не мой — не перезаписываю.")
        FRAG_PATH.parent.mkdir(parents=True, exist_ok=True)
        FRAG_PATH.write_text(build_fragment(target, state["gains"],
                                            state["amount_pct"], state["room_pct"]),
                             encoding="utf-8")
        self.target = target
        self._write_mode(self._spawn())

        deadline = time.time() + 6.0
        last_enum = 0.0
        while time.time() < deadline:
            time.sleep(0.3)
            try:
                parsed = parse_dump(dump_objects())
            except ChainError:
                continue
            eq, verb = parsed["nodes"].get(EQ_IN), parsed["nodes"].get(VERB_IN)
            allow_enum = time.time() - last_enum > 1.5
            if eq and verb and self._controls_ok(eq, verb, allow_enum):
                self.eq_id, self.verb_id = eq["id"], verb["id"]
                return dict(state)
            if allow_enum:
                last_enum = time.time()
        self.stop()
        raise ChainError("цепочка не поднялась (узлы/контролы не появились). Звук не тронут: "
                         "smart-фильтр не активен — играет обычный выход. Проверьте calf "
                         f"и журнал: journalctl --user -u {UNIT} (или {LOG_PATH}).")

    def _retarget(self, new: str, old: str):
        for nid in (self.eq_id, self.verb_id):
            run(["pw-metadata", "-n", "filters", str(nid), "filter.smart.target",
                 json.dumps({"node.name": new}), "Spa:String:JSON"])
        try:
            FRAG_PATH.write_text(FRAG_PATH.read_text(encoding="utf-8").replace(_q(old), _q(new)),
                                 encoding="utf-8")
        except OSError:
            pass
        self.target = new

    # -- остановка (штатная; после kill -9 GUI то же делает --stop) -------- #
    def stop(self):
        if self.popen is not None and self.popen.poll() is None:
            self.popen.terminate()
        mode = self._read_mode()
        if mode.startswith("setsid:"):
            try:
                os.kill(int(mode.split(":", 1)[1]), signal.SIGTERM)
            except (ValueError, ProcessLookupError, PermissionError):
                pass
        elif mode != "shipped":
            run(["systemctl", "--user", "stop", UNIT])
        try:
            if MARKER in FRAG_PATH.read_text(encoding="utf-8", errors="ignore"):
                FRAG_PATH.unlink()
        except OSError:
            pass
        if mode == "shipped":
            run(["systemctl", "--user", "restart", "filter-chain.service"])
        try:
            MODE_PATH.unlink()
        except OSError:
            pass
        self.eq_id = self.verb_id = None


# --------------------------------------------------------------------------- #
# CLI: --check / --stop / --print-fragment                                    #
# --------------------------------------------------------------------------- #

def cmd_check() -> int:
    problems, warnings = preflight()
    for w in warnings:
        print(f"[предупреждение] {w}")
    for p in problems:
        print(f"[нет] {p}")
    ok = not problems
    try:
        objects = dump_objects()
    except ChainError as e:
        print(f"[нет] {e}")
        return 1
    parsed = parse_dump(objects)
    default = get_default_sink(objects)
    print(f"default sink: {default or 'не определён'}")
    eq, verb = parsed["nodes"].get(EQ_IN), parsed["nodes"].get(VERB_IN)
    if eq and verb:
        print(f"цепочка работает: EQ id={eq['id']}, Reverb id={verb['id']}")
        print(f"  smart.target EQ: {smart_target_of(eq) or fragment_target() or '?'}")
        print(f"  smart.target Reverb: {smart_target_of(verb) or '?'}")
        print(f"  контролы biquad: {[k for k in controls_of(eq) if ':Gain' in k]}")
        print(f"  контролы reverb: {[k for k in controls_of(verb) if k.startswith('verb:')]}")
        ch = Chain()
        ch.eq_id, ch.verb_id = eq["id"], verb["id"]
        print(f"  bypass (disabled): {ch.read_bypass()}")
        ours = [f"{a} -> {b}" for a, b in parsed["links"]
                if a.split(":")[0] in OUR_NODES or b.split(":")[0] in OUR_NODES]
        if ours:
            print("  активные линки цепочки:")
            for link in ours:
                print(f"    {link}")
        else:
            print("  активных линков пока нет: включите музыку и запустите --check ещё раз.")
    else:
        print("цепочка не запущена (узлов live-music нет) — это нормально до первого запуска GUI.")
    print("ИТОГ:", "ок" if ok else "есть проблемы выше")
    return 0 if ok else 1


def cmd_stop() -> int:
    Chain().stop()
    print("Цепочка остановлена, фрагмент убран. Звук идёт напрямую через прежний выход.")
    return 0


# --------------------------------------------------------------------------- #
# GUI (Tkinter, только stdlib)                                                #
# --------------------------------------------------------------------------- #

def gui(chain: Chain, values: dict) -> int:
    try:
        import tkinter as tk
        from tkinter import messagebox
    except ImportError:
        raise ChainError("нет tkinter (Arch: sudo pacman -S tk).")

    root = tk.Tk()
    root.title("live-music — EQ + реверб")
    root.resizable(False, False)
    init = {"on": True}
    pending: dict[str, str] = {}

    status = tk.Label(root, text="", anchor="w")
    status.pack(fill="x", padx=10, pady=(8, 0))

    def say(msg, err=False):
        status.config(text=msg, fg="crimson" if err else "black")

    def debounce(key, fn):
        if key in pending:
            root.after_cancel(pending[key])
        pending[key] = root.after(60, fn)

    # --- 10 полос EQ ------------------------------------------------------- #
    eq_frame = tk.Frame(root)
    eq_frame.pack(padx=10, pady=6)
    scales, val_labels = [], []
    for i, freq in enumerate(BAND_FREQS):
        cell = tk.Frame(eq_frame)
        cell.grid(row=0, column=i, padx=2)
        vl = tk.Label(cell, text=f"{values['gains'][i]:+.1f}")
        vl.pack()
        sc = tk.Scale(cell, from_=GAIN_MAX, to=GAIN_MIN, orient="vertical",
                      length=210, width=14, resolution=0.1, showvalue=False,
                      highlightthickness=0)
        sc.set(values["gains"][i])
        sc.pack()
        tk.Label(cell, text=("16K" if freq == 16000 else str(freq))).pack()
        scales.append(sc)
        val_labels.append(vl)

    def send_gain(i):
        v = scales[i].get()
        if chain.set_params(chain.eq_id, [(f"b{i + 1}:Gain", v)]):
            say(f"полоса {BAND_FREQS[i]} Гц: {v:+.1f} дБ → применено")
        else:
            say("pw-cli set-param не сработал (см. --check)", err=True)

    def on_gain(i, _s):
        if init["on"]:
            return
        v = scales[i].get()
        val_labels[i].config(text=f"{v:+.1f}")
        debounce(f"g{i}", lambda: send_gain(i))

    for i, sc in enumerate(scales):
        sc.config(command=lambda _v, i=i: on_gain(i, _v))

    # --- Реверб -------------------------------------------------------------- #
    rb = tk.Frame(root)
    rb.pack(padx=10, pady=2, fill="x")
    tk.Label(rb, text="Реверб, количество").pack(side="left")
    amount = tk.Scale(rb, from_=0, to=100, orient="horizontal", length=330,
                      resolution=1, showvalue=True, highlightthickness=0)
    amount.set(values["amount_pct"])
    amount.pack(side="left", padx=6)

    rb2 = tk.Frame(root)
    rb2.pack(padx=10, pady=2, fill="x")
    tk.Label(rb2, text="Реверб, размер комнаты").pack(side="left")
    room = tk.Scale(rb2, from_=0, to=100, orient="horizontal", length=330,
                    resolution=1, showvalue=True, highlightthickness=0)
    room.set(values["room_pct"])
    room.pack(side="left", padx=6)

    def send_amount():
        if chain.set_params(chain.verb_id, [("verb:amount", amount.get() / 100.0)]):
            say(f"реверб amount={amount.get():.0f}% → применено")
        else:
            say("pw-cli set-param не сработал (см. --check)", err=True)

    def send_room():
        if chain.set_params(chain.verb_id,
                            [("verb:room_size", room_params(room.get())[0]),
                             ("verb:decay_time", room_params(room.get())[1])]):
            say(f"реверб room={room.get():.0f}% → применено")
        else:
            say("pw-cli set-param не сработал (см. --check)", err=True)

    amount.config(command=lambda _v: None if init["on"] else debounce("amt", send_amount))
    room.config(command=lambda _v: None if init["on"] else debounce("room", send_room))

    # --- Bypass + выход ------------------------------------------------------ #
    bypass_var = tk.BooleanVar(value=chain.read_bypass())
    bottom = tk.Frame(root)
    bottom.pack(padx=10, pady=(4, 10), fill="x")

    def on_bypass():
        if chain.set_bypass(bypass_var.get()):
            say("Bypass: оригинал напрямую на выход" if bypass_var.get()
                else "Bypass выкл: EQ + реверб активны")
        else:
            say("pw-metadata не сработал — bypass не переключился", err=True)
            bypass_var.set(not bypass_var.get())

    tk.Checkbutton(bottom, text="Bypass (оригинал)", variable=bypass_var,
                   command=on_bypass).pack(side="left")

    def close_clean():
        save_state({"gains": [s.get() for s in scales],
                    "amount_pct": float(amount.get()), "room_pct": float(room.get())})
        chain.stop()
        root.destroy()

    tk.Button(bottom, text="Стоп и закрыть", command=close_clean).pack(side="right")
    root.protocol("WM_DELETE_WINDOW", close_clean)

    init["on"] = False
    say(f"Цель: {chain.target or fragment_target() or '?'} · EQ → реверб → выход")
    root.mainloop()
    return 0


# --------------------------------------------------------------------------- #

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="live-music",
                                 description="EQ + реверб для всего системного звука (PipeWire smart filters)")
    ap.add_argument("--check", action="store_true", help="проверить инструменты и маршрутизацию, ничего не менять")
    ap.add_argument("--stop", action="store_true", help="остановить цепочку и убрать фрагмент")
    ap.add_argument("--print-fragment", metavar="SINK",
                    help="напечатать генерируемый фрагмент filter-chain для указанного sink")
    args = ap.parse_args(argv)

    if args.print_fragment:
        st = load_state()
        print(build_fragment(args.print_fragment, st["gains"], st["amount_pct"], st["room_pct"]))
        return 0
    if args.stop:
        return cmd_stop()
    if args.check:
        return cmd_check()

    problems, warnings = preflight()
    for w in warnings:
        print(f"[предупреждение] {w}", file=sys.stderr)
    if problems:
        for p in problems:
            print(p, file=sys.stderr)
        return 2
    chain = Chain()
    try:
        values = chain.ensure(load_state())
        return gui(chain, values)
    except ChainError as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 1
    except Exception as e:  # Tk без дисплея и т.п. — без трейсбэка наружу
        print(f"Ошибка запуска GUI: {e} (нужен DISPLAY/XWayland; на niri включите xwayland-satellite)",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
