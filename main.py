"""
Dictado App: dictado por voz para Windows
=========================================
Tap F9 → grabás (overlay flotante) → tap F9 → Whisper transcribe → pega en tu campo.
Corre en 2do plano (tray). Ajustes desde el ícono.
"""
import atexit
import ctypes
import faulthandler
import math
from ctypes import wintypes
import os
import queue
import subprocess
import sys
import threading
import time
import winsound
from datetime import datetime

from config import APP_DIR, migrate_legacy_data

# El autotest no toca los datos del usuario (ni migra ni escribe en ~/.dictado).
_SELFTEST = "--selftest-ui" in sys.argv
if not _SELFTEST:
    migrate_legacy_data()   # antes de abrir el log: la carpeta de datos puede moverse


class _Stamped:
    """Log con la hora al principio de cada línea (para saber cuándo pasó cada cosa)."""

    def __init__(self, f):
        self.f, self._bol = f, True

    def write(self, s):
        out = []
        for part in s.splitlines(keepends=True):
            if self._bol:
                out.append(time.strftime("%H:%M:%S "))
            out.append(part)
            self._bol = part.endswith("\n")
        self.f.write("".join(out))
        return len(s)

    def flush(self):
        self.f.flush()

    def fileno(self):
        return self.f.fileno()

    def __getattr__(self, name):          # isatty, encoding, etc. (algunas librerías los piden)
        return getattr(self.f, name)


def _setup_stdio():
    """Sin consola (app .exe) sys.stdout es None → cualquier print mata la app.
    Mandamos todo a un log. Append (no se trunca) para conservar evidencia entre
    reinicios — clave para diagnosticar fallas tras suspender; con un tope de
    tamaño para que no crezca sin límite."""
    if sys.stdout is None or sys.stderr is None:
        if _SELFTEST:
            import tempfile
            d, name = tempfile.gettempdir(), "dictado-selftest.log"
        else:
            d, name = str(APP_DIR), "dictado.log"
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, name)
        try:
            if os.path.getsize(p) > 2_000_000:
                os.replace(p, p + ".old")
        except OSError:
            pass
        f = open(p, "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = _Stamped(f)
        # Una caída interna (de C, no de Python) mata el proceso sin Traceback y sin consola
        # donde verlo: faulthandler escribe en el log en qué parte del código estaba cada hilo.
        faulthandler.enable(file=f, all_threads=True)
        atexit.register(lambda: print("[salida] el proceso terminó"))
    else:
        for s in (sys.stdout, sys.stderr):
            try:
                s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            except Exception:
                pass


_mutex = {"h": None}   # se suelta antes de auto-actualizar (el instalador lo espera libre)


def _already_running():
    k = ctypes.windll.kernel32
    k.CreateMutexW.restype = ctypes.c_void_p
    _mutex["h"] = k.CreateMutexW(None, False, "Global\\DictadoApp_SingleInstance")
    if k.GetLastError() == 183:   # ERROR_ALREADY_EXISTS
        return True
    # La versión anterior ("Dictalo") abierta a la vez pelearía por el mismo atajo.
    k.OpenMutexW.restype = ctypes.c_void_p
    h = k.OpenMutexW(0x00100000, False, "Global\\Dictalo_SingleInstance")   # SYNCHRONIZE
    if h:
        k.CloseHandle(ctypes.c_void_p(h))
        return True
    return False


_setup_stdio()

import numpy as np
import pystray
from pynput import keyboard as kb

import ai
import globalkey
import remote
import updater
import sounds
import history
import looks
import ui
from brand import APP_NAME, __version__, make_tray_icon
from config import APP_DIR, Config
from recorder import NBANDS, Recorder
from transcriber import Transcriber, caps_command, caps_only, is_gpu_error, is_noise, shout
from cleaner import Cleaner
from injector import Injector, capture_foreground, copy_selection, wait_modifiers
from overlay import Overlay
from splash import Splash
from settings import open_settings, toggle_settings


def _selftest_ui():
    """`DictadoApp.exe --selftest-ui`: arma Ajustes e Historial con datos de ejemplo,
    sin mostrarlos, y anota el resultado en el log. Verifica la interfaz del .exe."""
    import tkinter as tk
    import traceback
    from settings import selftest
    fg = ui.foreground()
    root = tk.Tk()
    root.withdraw()
    root.update_idletasks()
    ui.restore_foreground(fg)          # crear el root lo activa un instante
    try:
        selftest(root)
        print("[selftest] interfaz OK")
    except Exception as e:
        traceback.print_exc()
        print(f"[selftest] FALLÓ: {e}")
    finally:
        root.destroy()
        ui.restore_foreground(fg)


class _HotKeys(kb.GlobalHotKeys):
    """GlobalHotKeys que también acepta teclas inyectadas. pynput las descarta, pero así
    llegan las de Cruce (teclado de la notebook usado en esta PC, vía SendInput): sin
    esto, F9 no respondía. Nuestro propio Ctrl+V inyectado no es un atajo: no hay eco."""

    def _on_press(self, key, injected):
        for hotkey in self._hotkeys:
            hotkey.press(self.canonical(key))

    def _on_release(self, key, injected):
        for hotkey in self._hotkeys:
            hotkey.release(self.canonical(key))


_DEAD_PEAK = 1e-5   # ≈ -100 dBFS: por debajo, el mic entregó silencio digital (stream "muerto")


def main():
    if _SELFTEST:
        return _selftest_ui()
    if getattr(sys, "frozen", False) and updater.installing():
        print("[update] hay una actualización instalándose: no arranco encima")
        ctypes.windll.user32.MessageBoxW(
            None, f"{APP_NAME} se está actualizando.\nSe vuelve a abrir sola en un minuto.",
            APP_NAME, 0x40 | 0x10000 | 0x40000)   # ICONINFORMATION | SETFOREGROUND | TOPMOST
        return
    if _already_running():
        winsound.Beep(300, 200)
        return

    config = Config()
    print("=" * 40)
    print(f"  {APP_NAME} {__version__} · inicio {datetime.now():%Y-%m-%d %H:%M:%S}")
    print(f"  Atajo: {config.hotkey_display}  | Cleanup: {'ON' if config.cleanup_enabled else 'OFF'}")
    print("=" * 40)

    transcriber = Transcriber(config)
    recorder = Recorder(config)
    cleaner = Cleaner(config)
    injector = Injector()
    overlay = Overlay()
    overlay.get_bands = lambda: recorder.bands   # barras = espectro real de tu voz
    overlay.get_style = lambda: looks.current(config)   # estilo elegido en Ajustes
    overlay.get_intensity = lambda: config.bar_intensity
    sounds.set_pack(config.sound_pack)
    sounds.start_enabled = config.start_sound
    ui.init(overlay.root)

    _busy = threading.Event()
    _ready = threading.Event()
    _target = {"hwnd": 0}
    _icon_ref = {"icon": None}
    _tray = {False: make_tray_icon(False), True: make_tray_icon(True)}

    cuda = remote.has_cuda() if config.whisper_device == "cuda" else False
    role = remote.effective_role(config.pc_role, cuda)
    print(f"  Dos PCs (Cruce): {role} (elegido: {config.pc_role})")

    _pending = APP_DIR / "pending.npy"     # el dictado que no se pudo transcribir (la GPU se trabó)

    def _recover_pending():
        """Al arrancar tras el reinicio por la GPU: transcribe ese dictado y lo deja para pegar."""
        try:
            audio = np.load(_pending)
        except Exception:
            audio = None
        _pending.unlink(missing_ok=True)
        if audio is None or not len(audio):
            return
        try:
            raw = transcriber.transcribe(audio)
        except Exception as e:
            if not is_gpu_error(e):
                raise
            print("[stt] la GPU sigue sin responder después de reiniciar: sigo en CPU")
            transcriber.load(force_cpu=True)
            raw = transcriber.transcribe(audio)
        if not raw or is_noise(raw):
            return
        loud = caps_command(raw)
        text = shout(loud) if loud is not None else raw
        history.add(text)
        print("[stt] dictado recuperado tras reiniciar (quedó en Historial)")
        for _ in range(40):                  # que el ícono exista para poder avisar
            if _icon_ref["icon"]:
                break
            time.sleep(0.25)
        _notify(f"Tu dictado de recién ya está listo: pegalo con {globalkey.label(config.copy_hotkey)}.")

    def _warmup():
        if role != "terminal":             # la terminal no graba ni transcribe: no carga el modelo
            transcriber.load()
            recorder.warmup()
            if _pending.exists():
                try:
                    _recover_pending()
                except Exception as e:
                    print(f"[stt] no pude recuperar el dictado pendiente: {e}")
        history.get()          # de paso, borra lo que ya venció
        _ready.set()
        print("Listo para dictar. ✓" if role != "terminal" else "Listo: dicta con la PC principal. ✓")
        sounds.ready()
    threading.Thread(target=_warmup, daemon=True).start()

    Splash(overlay.root, _ready.is_set)   # tarjeta de carga centrada hasta que esté listo

    def set_rec_icon(v):
        ic = _icon_ref["icon"]
        if ic:
            ic.icon = _tray[v]
            ic.title = f"{APP_NAME} (grabando)" if v else APP_NAME

    def _notify(msg):
        ic = _icon_ref["icon"]
        if ic:
            try:
                ic.notify(msg, APP_NAME)
            except Exception:
                pass

    _gen = {"n": 0}   # id de grabación (para que un chequeo viejo no afecte a una nueva)

    _last_use = {"t": time.time()}

    # Dos PCs: esta PC (principal) graba y transcribe TODO, venga el F9 de acá o de la otra PC
    # ("remote"). El texto se pega en la PC que recibió el F9 DE CIERRE: con Cruce, las teclas van
    # a la PC donde está el cursor, así que es donde estás apuntando, con cualquier combinación de
    # teclado y mouse. La ventanita se ve en las dos pantallas; los sonidos, donde estás.
    # id = ms de inicio del dictado (crece aunque la app se reinicie); ai/sel = modo IA de este
    # dictado, el texto que estaba seleccionado y el aviso de que esa copia terminó (ver _enable_ai)
    _rec = {"id": 0, "away": False, "ai": False, "sel": "", "sel_ready": None}

    def _peer():
        return role == "main" and link is not None and link.connected

    # La ventanita se muestra solo en la PC donde estás (y en el monitor del cursor, ver
    # overlay._work_area), y cambia en vivo si pasás de una a otra durante la grabación:
    # Remote = el cursor está en la otra PC → acá no; Controlled = la otra PC maneja esta → acá sí.
    # Cada una con su mouse (Local en las dos, p. ej. al volver con el mouse de la notebook a la
    # notebook): gana la PC cuyo cursor se movió último; al moverse, le avisa a la otra
    # ({"t":"here"}) para que se esconda. Arranca en la PC donde se apretó F9.
    _focus = {"mine": True, "pos": None, "sent": 0.0}

    def _link_up():
        return link is not None and link.connected

    def _here():
        if role == "off":
            return True
        mode = remote.presence()[0]                  # lo empuja Cruce en cada cambio: instantáneo
        if mode == "Remote":
            return False
        pt = wintypes.POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            pos = (pt.x, pt.y)
            if _focus["pos"] is not None and pos != _focus["pos"]:
                _focus["mine"] = True
                now = time.monotonic()
                if _link_up() and now - _focus["sent"] > 0.15:
                    _focus["sent"] = now
                    remote.send({"t": "here"})
            _focus["pos"] = pos
        return mode == "Controlled" or _focus["mine"]

    def _focus_start(started_here):
        _focus["mine"], _focus["pos"] = started_here, None

    # Cruce manda los mensajes chicos por un canal ordenado y los grandes (un texto largo) por
    # otro: entre ellos no hay orden. Cada mensaje lleva "id" para que la otra PC descarte lo viejo.
    def _show(state, sound=False):
        overlay.set_state(state)
        if _peer():   # "mine": el F9 vino de la otra PC (para decidir dónde se ve la ventanita)
            remote.send({"t": "state", "s": state, "id": _rec["id"], "snd": sound, "mine": _rec["away"],
                         "ai": _rec["ai"]})

    def _fail(msg=None):
        if _rec["away"] and _peer():
            remote.send({"t": "error", "msg": msg or "", "id": _rec["id"]})
        else:
            sounds.error()
            if msg:
                _notify(msg)

    def _stream_levels(g):
        """Mientras graba, le manda el espectro a la otra PC (~10 por segundo) para su ventanita."""
        while recorder.is_recording and _gen["n"] == g:
            if _peer():
                remote.send({"t": "state", "s": "recording", "id": _rec["id"], "mine": _rec["away"],
                             "ai": _rec["ai"], "b": [round(float(b), 2) for b in recorder.bands]})
            time.sleep(0.1)

    # Teclas: F9 = dictar; la tecla del modo IA (F8) = dictar CON IA. Si ya estás grabando, F8
    # pasa ese dictado a modo IA; si ya está en modo IA, lo corta (como F9).
    # Todo lo que ves y oís va PRIMERO (ventanita y sonido al instante); el micrófono abre después
    # (tarda ~10 ms, antes de que empieces a hablar) y el texto seleccionado se copia en 2do plano
    # (puede tardar ~1 s esperando al portapapeles): al cortar, work() espera esa copia.
    def _enable_ai(origin):
        """Modo IA en el dictado en curso. Local: copia acá la selección; remoto: la manda la
        otra PC después con {"t":"sel"}."""
        ev = threading.Event()
        _rec["ai"], _rec["sel"], _rec["sel_ready"] = True, "", ev
        overlay.set_ai(True)
        if origin == "local":
            sounds.ai_on()

            def copy():
                sel = ""
                try:
                    sel = copy_selection()
                except Exception as e:
                    print(f"[ia] no pude copiar la selección: {e}")
                if _rec["sel_ready"] is ev:
                    _rec["sel"] = sel
                ev.set()
                print(f"[ia] selección: {f'{len(sel)} caracteres' if sel else 'ninguna (de cero)'}")
            threading.Thread(target=copy, daemon=True).start()
        print(f"[ia] modo IA activado ({'acá' if origin == 'local' else 'desde la otra PC'})")

    def on_toggle(origin="local", want_ai=False):
        _last_use["t"] = time.time()
        if origin == "local" and role != "off" and remote.driving_other():
            # El mouse está en la otra PC: Cruce le manda esta tecla a ella (y ella, si es la
            # terminal, nos la devuelve como "remote"). Tomarla acá también la duplicaría.
            print("[rec] tecla ignorada acá: el cursor está en la otra PC (llega por Cruce)")
            return
        if role == "terminal":
            return _toggle_on_main(want_ai)
        if not _ready.is_set():
            if origin == "remote":
                remote.send({"t": "error", "msg": "La PC principal todavía está cargando el modelo."})
            else:
                sounds.wait()
            print("[rec] aún cargando el modelo")
            return
        if want_ai and not ai.available() and not (recorder.is_recording and _rec["ai"]):
            if origin == "remote":
                remote.send({"t": "error", "msg": "El modo IA no está configurado en la PC principal."})
            else:
                sounds.error()
                _notify("El modo IA funciona con la PC principal (la del escritorio).")
            return

        if recorder.is_recording and want_ai and not _rec["ai"]:
            _enable_ai(origin)                  # F8 grabando: este dictado pasa a modo IA
            return

        if recorder.is_recording:
            away = _rec["away"] = origin == "remote"   # la tecla de cierre llegó de la otra PC: ahí se pega
            end_hwnd = 0 if away else capture_foreground()
            _show("processing")
            audio = recorder.stop()
            set_rec_icon(False)
            n = 0 if audio is None else len(audio)
            tgt = end_hwnd or _target["hwnd"]    # si al cortar no hay ventana válida, la del inicio
            print(f"[rec] stop — {n / config.sample_rate:.1f}s · pico {recorder.peak:.2e} "
                  f"rms {recorder.last_rms:.4f} · pega en={'la otra PC' if away else tgt}")
            if audio is None or n < config.min_frames:
                if not away:
                    sounds.stop()
                _show("hidden")
                return
            if recorder.peak < _DEAD_PEAK:
                # Silencio digital puro: el dispositivo (p.ej. una interfaz USB) quedó
                # "colgado" u otra app lo tomó. Reabrimos el audio y avisamos, en vez de
                # transcribir nada y quedar en silencio.
                print("[rec] el micrófono entregó silencio digital — reinicio el audio")
                recorder.refresh()
                _fail("El micrófono no captó audio. Ya lo reinicié: probá de nuevo.")
                _show("hidden")
                return
            _busy.set()

            def work():
                try:
                    raw = transcriber.transcribe(audio)
                    print(f"[stt] {raw!r}")
                    if not raw:
                        recorder.refresh()          # por si el mic quedó en mal estado
                        _fail("No se entendió nada del audio. Probá de nuevo.")
                        return
                    if is_noise(raw):
                        # no llegaste a hablar: Whisper inventó "Music." / "Cough." con el ruido
                        print("[stt] solo ruido (palabra inventada por Whisper): no se pega nada")
                        _fail("No se entendió nada del audio. Probá de nuevo.")
                        return
                    use_ai = _rec["ai"]
                    upper_sel = caps_only(raw)          # dijo SOLO "mayúscula": lo seleccionado a MAYÚSCULAS
                    loud = None if upper_sel else caps_command(raw)   # "mayúscula" + texto: gritado
                    if loud is not None:
                        raw = loud
                        print("[stt] mayúsculas: se pega gritado")
                    if upper_sel and away and not use_ai:
                        # la selección está en la otra PC: allá la copia y la pega en mayúsculas
                        if not (_peer() and remote.send({"t": "text", "text": "", "upper": True,
                                                         "id": _rec["id"]})):
                            sounds.error()
                            _notify("No se pudo llegar a la otra PC.")
                        return
                    if upper_sel:
                        if use_ai and _rec["sel_ready"] is not None:
                            _rec["sel_ready"].wait(1.5)     # en modo IA ya se estaba copiando
                        sel = _rec["sel"] if use_ai else copy_selection(strip=False)
                        if not sel.strip():
                            _fail('Seleccioná un texto antes de decir "mayúscula".')
                            return
                        text = sel.upper()
                        print(f"[stt] mayúsculas: {len(sel)} caracteres seleccionados")
                    elif use_ai:
                        # Modo IA: el dictado es el PEDIDO; se pega lo que escribe Gemini.
                        if _rec["sel_ready"] is not None:
                            _rec["sel_ready"].wait(1.5)     # la copia de la selección (2do plano)
                        if not _rec["sel"] and len(raw.split()) < 2:
                            print("[ia] pedido de una sola palabra y sin texto seleccionado: no se manda")
                            history.add(raw)
                            _fail("El pedido para la IA fue muy corto. Probá de nuevo.")
                            return
                        t0 = time.perf_counter()
                        try:
                            text = ai.generate(raw, _rec["sel"], config.ai_model)
                        except RuntimeError as e:
                            print(f"[ia] falló: {e}")
                            history.add(raw)        # el pedido queda a mano
                            _fail(f"{e} Tu pedido quedó en Ajustes → Historial.")
                            return
                        print(f"[ia] {config.ai_model} respondió en {time.perf_counter() - t0:.2f}s "
                              f"({'sobre el texto seleccionado' if _rec['sel'] else 'de cero'})")
                    else:
                        text = cleaner.clean(raw)
                    if loud is not None:
                        text = shout(text)
                    history.add(text)               # respaldo, por si no se pega en ningún lado
                    if away and _peer() and remote.send({"t": "text", "text": text, "id": _rec["id"],
                                                         "ai": use_ai}):
                        print(f"[ok] enviado a la otra PC: {text}")
                    elif away:
                        sounds.error()
                        _notify("No se pudo mandar el texto a la otra PC. Quedó en Ajustes → Historial.")
                    elif injector.inject(text, tgt):
                        sounds.ai_done() if use_ai else sounds.done()
                        print(f"[ok] {text}")
                    else:
                        sounds.error()
                        _notify("No se pudo pegar. El texto quedó en Ajustes → Historial.")
                except Exception as e:
                    print(f"[error] {e}")
                    if is_gpu_error(e) and transcriber.device == "GPU":
                        # la placa de video se trabó (pasa al volver de suspender) y no vuelve sin
                        # reiniciar: se guarda el audio, se reinicia sola y al volver lo transcribe
                        try:
                            np.save(_pending, audio)
                        except Exception as e2:
                            print(f"[error] no pude guardar el audio: {e2}")
                        _fail("La placa de video dejó de responder: Dictado App se reinicia sola y tu "
                              "dictado va a quedar listo para pegar en unos segundos.")
                        overlay.root.after(1500, lambda: _restart("la GPU dejó de responder"))
                    else:
                        _fail()
                finally:
                    _busy.clear()
                    _show("hidden")
            threading.Thread(target=work, daemon=True).start()
        else:
            if _busy.is_set():
                if origin == "remote":
                    remote.send({"t": "error", "msg": "La PC principal todavía está transcribiendo el "
                                                      "dictado anterior."})
                else:
                    sounds.wait()
                return
            away = _rec["away"] = origin == "remote"
            _rec["id"] = int(time.time() * 1000)
            _rec["ai"], _rec["sel"], _rec["sel_ready"] = False, "", None   # el modo IA vale para un dictado
            _target["hwnd"] = 0 if away else capture_foreground()
            _gen["n"] += 1
            g = _gen["n"]
            # 1) lo que ves y oís, YA
            overlay.set_ai(False)
            _focus_start(not away)
            if want_ai:
                _enable_ai(origin)                  # ventanita "súper" + sonido IA desde el arranque
            elif not away:
                sounds.start()
            _show("recording", sound=away and not want_ai)
            # 2) el micrófono (~10 ms: abre antes de que empieces a hablar)
            try:
                recorder.start()
            except Exception as e:
                print(f"[rec] no pude abrir el micrófono: {e}")
                _fail("La PC principal no pudo abrir el micrófono.")
                _show("hidden")
                return
            set_rec_icon(True)
            print(f"[rec] grabando ({'con IA, ' if want_ai else ''}tecla de {'la otra PC' if away else 'acá'}, "
                  f"mic={recorder.device_name()})")
            threading.Thread(target=_stream_levels, args=(g,), daemon=True).start()

            def _check_mic():
                # Aviso temprano: si a los 3s el mic sigue en silencio digital, que no
                # hables 20s al vacío.
                if recorder.is_recording and _gen["n"] == g and recorder.peak < _DEAD_PEAK:
                    print("[rec] 3s sin señal del micrófono — aviso")
                    _fail("El micrófono no está captando audio. Cortá (F9) y probá de nuevo.")
            t = threading.Timer(3.0, _check_mic)
            t.daemon = True
            t.start()

    # Terminal (esta PC no transcribe): las teclas le piden el dictado a la principal y lo que
    # vuelve (estados, texto) llega por _on_remote. Para que se sienta instantáneo, la ventanita y
    # el sonido salen YA acá ("optimista"), sin esperar la respuesta de la principal.
    _term = {"bands": [0.0] * NBANDS, "state": "hidden", "asked": 0.0, "id": 0, "mine": True,
             "ai": False, "optimistic": 0.0}

    def _toggle_on_main(want_ai=False):
        starting = _term["state"] == "hidden"
        enabling = want_ai and (starting or (_term["state"] == "recording" and not _term["ai"]))
        if not remote.send({"t": "toggle", "ai": want_ai}):
            sounds.error()
            _notify("No se pudo llegar a la PC principal. ¿Está prendida, con Cruce conectado y "
                    "Dictado App abierta?")
            return
        if starting:
            _term["optimistic"] = time.time()
            _term["ai"] = want_ai
            overlay.set_ai(want_ai)
            _focus_start(True)
            overlay.set_state("recording")
            sounds.ai_on() if want_ai else sounds.start()
            asked = _term["asked"] = time.time()

            def _no_answer():
                if _term["asked"] == asked and _term["state"] == "hidden":
                    print("[cruce] la PC principal no respondió")
                    overlay.set_state("hidden")
                    sounds.error()
                    _notify("La PC principal no respondió. ¿Tiene Dictado App abierta como Principal?")
            threading.Timer(3.0, _no_answer).start()
        elif enabling:
            _term["ai"] = True
            overlay.set_ai(True)
            sounds.ai_on()
        if enabling:                            # la selección se copia acá y viaja aparte
            threading.Thread(target=lambda: remote.send({"t": "sel", "sel": copy_selection()}),
                             daemon=True).start()

    def _on_remote(data):
        kind = data.get("t")
        if kind == "here":                           # el cursor se movió en la otra PC
            _focus["mine"] = False
        elif role == "main" and kind == "toggle":
            _toggles.put(("remote", bool(data.get("ai"))))
        elif role == "main" and kind == "sel":          # la selección copiada en la otra PC (modo IA)
            ev = _rec.get("sel_ready")
            if ev is not None and not ev.is_set():
                _rec["sel"] = str(data.get("sel") or "")
                ev.set()
                print(f"[ia] selección de la otra PC: {len(_rec['sel'])} caracteres")
        elif role == "terminal" and kind == "state":
            state, did = data.get("s"), data.get("id", 0)
            if state not in ("recording", "processing", "hidden") or did < _term["id"]:
                return                                  # de un dictado anterior
            new = did != _term["id"] or _term["state"] != "recording"
            recent = time.time() - _term["optimistic"] < 3      # ya sonó acá, al apretar
            if state == "recording" and new and data.get("snd") and not recent:
                sounds.start()                          # suena donde está el mouse
            if state == "recording" and did != _term["id"]:
                if not recent:
                    _focus_start(bool(data.get("mine")))   # arranca en la PC donde se apretó la tecla
                _term["ai"] = bool(data.get("ai"))
                overlay.set_ai(_term["ai"])
            if data.get("ai") and not _term["ai"]:     # activado en la principal
                _term["ai"] = True
                overlay.set_ai(True)
            if data.get("b"):
                _term["bands"] = data["b"]
            _term["id"], _term["state"], _term["mine"] = did, state, bool(data.get("mine"))
            set_rec_icon(state == "recording")
            overlay.set_state(state)
        elif role == "terminal" and kind == "text":
            text = str(data.get("text", ""))
            if data.get("id", 0) >= _term["id"]:       # un texto que llega tarde no cierra un dictado nuevo
                _term["state"] = "hidden"
                overlay.set_state("hidden")
                set_rec_icon(False)
            if data.get("upper"):                       # dijo solo "mayúscula": lo seleccionado acá
                text = copy_selection(strip=False).upper()
                if not text.strip():
                    sounds.error()
                    _notify('Seleccioná un texto antes de decir "mayúscula".')
                    return
            if not text:
                return
            history.add(text)
            if injector.inject(text, capture_foreground()):   # en el campo donde estás AHORA
                sounds.ai_done() if data.get("ai") else sounds.done()
                print(f"[ok] recibido de la PC principal: {text}")
            else:
                sounds.error()
                _notify("No se pudo pegar. El texto quedó en Ajustes → Historial.")
        elif role == "terminal" and kind == "error":
            if data.get("id", 0) < _term["id"]:
                return
            _term["state"] = "hidden"
            overlay.set_state("hidden")
            set_rec_icon(False)
            sounds.error()
            if data.get("msg"):
                _notify(data["msg"])

    if role == "terminal":
        overlay.get_bands = lambda: _term["bands"]
        overlay.get_visible = _here
    else:
        overlay.get_visible = _here

    # pynput llama al callback DENTRO del hook de teclado de Windows. Si ahí se hace
    # algo lento (abrir el mic de una interfaz USB puede tardar cientos de ms),
    # Windows da de baja el hook en silencio y F9 deja de andar; y si ahí se lanza
    # una excepción, pynput detiene el listener. Por eso el hook solo encola y un
    # hilo aparte hace el trabajo, en orden.
    _toggles = queue.Queue()

    def _toggle_worker():
        while True:
            origin, want_ai = _toggles.get()
            try:
                on_toggle(origin, want_ai)
            except Exception as e:
                print(f"[error] toggle: {e}")
                sounds.error()
                overlay.set_state("hidden")
                set_rec_icon(False)
    threading.Thread(target=_toggle_worker, daemon=True).start()

    _hk = {"listener": None}

    def _arm_hotkey():
        old = _hk["listener"]
        if old is not None:
            try:
                old.stop()
            except Exception:
                pass
        lst = _HotKeys({config.hotkey: lambda: _toggles.put(("local", False))})
        lst.daemon = True
        lst.start()
        _hk["listener"] = lst

    _arm_hotkey()
    link = remote.Link(_on_remote) if role != "off" else None   # mensajes de la otra PC (Cruce)

    def _watchdog():
        """Tras suspender/resumir, Windows da de baja el hook de teclado de pynput
        (F9 deja de responder) y el device de audio puede quedar stale. Detectamos
        el resume por el salto del reloj y re-armamos el hotkey + refrescamos audio."""
        last = time.time()
        while True:
            time.sleep(5)
            now = time.time()
            gap = now - last
            last = now
            if gap > 30:   # salto grande = la PC estuvo suspendida
                print(f"[watchdog] resume detectado (gap {gap:.0f}s) — re-armo hotkey + refresco audio")
                _arm_hotkey()
                if not recorder.is_recording:
                    recorder.refresh()
                # al volver de suspender la GPU a veces queda trabada (CUDA "unknown error" en cada
                # dictado): se prueba ya y, si no responde, se reinicia antes de que dictes
                if role != "terminal" and _ready.is_set() and not recorder.is_recording \
                        and not _busy.is_set():
                    _busy.set()
                    try:
                        ok = transcriber.healthy()
                    finally:
                        _busy.clear()
                    if not ok:
                        overlay.root.after(0, lambda: _restart("la GPU no respondía al volver de suspender"))
    threading.Thread(target=_watchdog, daemon=True).start()

    def _hotkey_changed():
        """Ajustes cambió el atajo: se re-arma en vivo, sin reiniciar."""
        _arm_hotkey()
        print(f"[hotkey] atajo ahora: {config.hotkey_display}")
        ic = _icon_ref["icon"]
        if ic:
            ic.update_menu()

    def _status():
        if not _ready.is_set():
            return ("Cargando modelo", "wait")
        if role == "terminal":
            return ("Usa la PC principal", "ok") if link and link.connected else ("Sin Cruce", "wait")
        return (f"Listo · {transcriber.device}", "ok")

    def _arm_global(hk, key, what):
        ok = hk.set(key)
        print(f"[atajo] {what}: {globalkey.label(key)} "
              f"({'activo' if ok else 'ya lo usa otra app' if ok is False else 'desactivado'})")
        if _icon_ref["icon"]:
            _icon_ref["icon"].update_menu()
        return ok

    def _set_open_hotkey(key):
        return _arm_global(open_key, key, "abrir Ajustes")

    def _set_copy_hotkey(key):
        return _arm_global(copy_key, key, "pegar el último dictado")

    def _set_ai_hotkey(key):
        return _arm_global(ai_key, key, "dictar con IA")

    def copy_last(*_):
        """Menú del ícono: el último dictado al portapapeles, sin abrir nada."""
        items = history.get()
        if not items:
            sounds.error()
            print("[copiar] no hay dictados para copiar")
            return
        from injector import _clipboard_set
        if _clipboard_set(items[0]["text"]):
            sounds.done()
            print("[copiar] último dictado copiado")
        else:
            sounds.error()
            print("[copiar] no pude usar el portapapeles")

    def paste_last():
        """Atajo (Alt+F1): pega el último dictado donde estás y lo deja también en el portapapeles."""
        items = history.get()
        if not items:
            sounds.error()
            print("[pegar] no hay dictados para pegar")
            return

        def go():
            wait_modifiers()                    # que sueltes Alt antes del Ctrl+V
            if injector.inject(items[0]["text"], capture_foreground(), keep=True):
                print("[pegar] último dictado pegado")
            else:
                sounds.error()
                _notify("No se pudo pegar. El último dictado quedó en el portapapeles: pegalo con Ctrl+V.")
        threading.Thread(target=go, daemon=True).start()

    def _idle():
        return (_ready.is_set() and not recorder.is_recording and not _busy.is_set()
                and time.time() - _last_use["t"] > updater.IDLE_S)

    def _update_soon(version, manual):
        """Antes de cerrarse para actualizar: tarjeta con cuenta atrás (5 s; 2 si lo pediste
        desde el menú). Si mientras tanto empezás a dictar, False: espera a que termines."""
        t0 = time.time()
        end = t0 + (2 if manual else 5)
        stop = {"x": False}
        overlay.root.after(0, lambda: Splash(
            overlay.root, lambda: stop["x"] or time.time() >= end,
            lambda: f"Se actualiza a la {version} en {max(1, math.ceil(end - time.time()))} s"))
        print(f"[update] aviso: se actualiza a la {version}")
        while time.time() < end:
            if _last_use["t"] > t0 or recorder.is_recording or _busy.is_set():
                stop["x"] = True
                print("[update] empezaste a dictar: la actualización espera")
                return False
            time.sleep(0.05)
        return True

    def _close_for_update():
        open_key.stop()
        copy_key.stop()
        ai_key.stop()
        snip_key.stop()
        icon.stop()

    upd = None
    if getattr(sys, "frozen", False) and config.auto_update:
        try:   # el actualizador nunca puede impedir que la app arranque
            upd = _start_updater(_notify, _idle, _close_for_update,
                                 lambda: _icon_ref["icon"] and _icon_ref["icon"].update_menu(),
                                 _update_soon)
        except Exception as e:
            print(f"[update] no pude iniciar el actualizador: {e}")

    def _set_model(name):
        """Ajustes cambió el modelo (solo se ofrece sin NVIDIA): se recarga en 2do plano
        (la 1ra vez lo baja); mientras tanto el estado dice "Cargando modelo"."""
        config.whisper_model = name
        _ready.clear()

        def reload():
            try:
                transcriber.load()
            except Exception as e:
                print(f"[stt] no pude cargar {name}: {e}")
                sounds.error()
            else:
                sounds.ready()
            finally:
                _ready.set()
        threading.Thread(target=reload, daemon=True).start()

    def _restart(why=None):
        """Se reinicia sola (cambio de papel de Dos PCs, GPU trabada). Suelta los atajos y el
        mutex ANTES de abrir la nueva, así ella los puede tomar."""
        print(f"[salida] reinicio: {why or 'cambio de Dos PCs'}")
        open_key.stop()
        copy_key.stop()
        ai_key.stop()
        snip_key.stop()
        ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(_mutex["h"]))
        args = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable,
                                                                      os.path.abspath(sys.argv[0])]
        subprocess.Popen(args, close_fds=True, creationflags=0x00000008)   # DETACHED_PROCESS
        icon.stop()
        os._exit(0)

    def _role_watch():
        """Automático sin NVIDIA: si Cruce se conecta o se desconecta de la otra PC, cambia de
        papel (se reinicia) cuando no estás dictando. Espera 1 minuto estable: un corte breve de
        Cruce no reinicia nada."""
        since = None
        while True:
            time.sleep(15)
            now = remote.effective_role(config.pc_role, cuda)
            if now == role:
                since = None
                continue
            since = since or time.time()
            idle = not recorder.is_recording and not _busy.is_set() and _term["state"] == "hidden"
            if time.time() - since >= 60 and idle:
                print(f"[cruce] cambio de papel: {role} → {now}")
                overlay.root.after(0, _restart)
                return

    if config.pc_role == "auto" and not cuda:
        threading.Thread(target=_role_watch, daemon=True).start()

    settings_kw = dict(on_hotkey=_hotkey_changed, status=_status, on_open_hotkey=_set_open_hotkey,
                       on_copy_hotkey=_set_copy_hotkey, on_ai_hotkey=_set_ai_hotkey,
                       on_role=_restart, role_now=lambda: role,
                       updates=upd, on_model=_set_model,
                       stt_device=lambda: transcriber.device if _ready.is_set() else None)

    def do_settings(icon, item):
        overlay.root.after(0, lambda: open_settings(overlay.root, config, **settings_kw))

    def _open_key_pressed():
        back = capture_foreground()
        overlay.root.after(0, lambda: toggle_settings(overlay.root, config, back_to=back,
                                                      **settings_kw))

    open_key = globalkey.GlobalHotkey(_open_key_pressed)
    _set_open_hotkey(config.open_hotkey)
    copy_key = globalkey.GlobalHotkey(paste_last)
    _set_copy_hotkey(config.copy_hotkey)
    # Tecla del modo IA: siempre activa (arranca un dictado con IA o pasa el actual a IA). Va por la
    # misma cola que F9, así nunca se pisan; el hilo del atajo solo encola (no se traba nunca).
    ai_key = globalkey.GlobalHotkey(lambda: _toggles.put(("local", True)))
    _set_ai_hotkey(config.ai_hotkey)
    # Captura de pantalla (lo mismo que Win+Shift+S): el teclado del dueño no tiene tecla Windows ni ImprPant
    snip_key = globalkey.GlobalHotkey(lambda: os.startfile("ms-screenclip:"))
    _arm_global(snip_key, config.snip_hotkey, "captura de pantalla")

    def do_quit(icon, item):
        print("[salida] Salir desde el menú del ícono")
        open_key.stop()
        copy_key.stop()
        ai_key.stop()
        snip_key.stop()
        icon.stop()
        overlay.stop()

    def _update_label(item):
        if upd is None:
            return ""
        if upd.state == "ready":
            return f"Instalar la versión {upd.version}"
        if upd.state == "checking":
            return "Buscando actualizaciones…"
        if upd.state in ("downloading", "installing"):
            return f"Bajando la versión {upd.version}…"
        return "Buscar actualizaciones"

    def do_update(icon, item):
        """Del menú del ícono: instala si ya bajó; si no, busca ya y avisa el resultado."""
        if upd.state == "ready":
            upd.install_now()
            return
        upd.check_now()

        def report():
            time.sleep(0.5)
            for _ in range(120):
                if upd.state != "checking":
                    break
                time.sleep(0.5)
            icon.update_menu()
            msg = {"uptodate": f"Ya tenés la última versión ({__version__}).",
                   "downloading": f"Hay una versión nueva ({upd.version}). La estoy bajando; "
                                  "te aviso cuando esté lista.",
                   "error": "No se pudo buscar actualizaciones (¿sin internet?)."}.get(upd.state)
            if msg:
                _notify(msg)
        threading.Thread(target=report, daemon=True).start()

    menu = pystray.Menu(
        pystray.MenuItem(f"{APP_NAME} {__version__}", None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(lambda item: f"Atajo: {config.hotkey_display}", None, enabled=False),
        pystray.MenuItem(lambda item: "Ajustes" if config.open_hotkey == "none"
                         else f"Ajustes ({globalkey.label(config.open_hotkey)})",
                         do_settings, default=True),  # doble-clic abre esto
        pystray.MenuItem("Copiar el último dictado", copy_last),
        pystray.MenuItem(_update_label, do_update, visible=upd is not None),
        pystray.MenuItem("Salir", do_quit),
    )
    icon = pystray.Icon("dictado", _tray[False], APP_NAME, menu)
    _icon_ref["icon"] = icon
    icon.run_detached()
    print("Tray arriba — cargando modelo en 2do plano...")
    overlay.run()
    print("[salida] terminó el loop principal de la interfaz")


def _start_updater(notify, is_idle, stop, refresh_menu, soon):
    """Solo en el .exe instalado: avisa si recién se actualizó y busca versiones nuevas."""
    done = updater.just_updated()
    if done:
        print(f"[update] actualizada a {done}")
        threading.Timer(5, lambda: notify(f"Se actualizó a la versión {done}.")).start()

    def install(version, how):
        if how[0] == "patch":
            # el .cmd espera a que esta app se cierre para copiar: se lanza antes de cerrar
            if not updater.run_patch(how[1], how[2], version, sys.executable, os.getpid()):
                print("[update] no pude lanzar el parche; la próxima vez va el instalador completo")
                return False
        else:
            notify(f"Actualizando a la versión {version}. Vuelve sola en un minuto.")
        stop()
        ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(_mutex["h"]))
        if how[0] == "full":
            updater.run_installer(how[1], sys.executable)
        print(f"[salida] se cierra para actualizar a {version}")
        os._exit(0)

    def ready(version):
        refresh_menu()

    return updater.Updater(is_idle, install, ready, soon)


if __name__ == "__main__":
    main()
