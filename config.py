"""Config de Dictado App (voz a texto para Windows)."""
import json
import os
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP_DIR = Path.home() / ".dictado"
PREFS_PATH = APP_DIR / "prefs.json"
_LEGACY_DIR = Path.home() / ".dictalo"   # la app antes se llamaba "Dictalo"


def migrate_legacy_data():
    """Trae los datos de la versión anterior (vocabulario, historial, log). Si la
    carpeta vieja está en uso y no se puede mover, copia lo esencial."""
    if APP_DIR.exists() or not _LEGACY_DIR.is_dir():
        return
    try:
        _LEGACY_DIR.rename(APP_DIR)
        old_log = APP_DIR / "dictalo.log"
        if old_log.exists():
            old_log.rename(APP_DIR / "dictado.log")
    except OSError:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        for name in ("prefs.json", "history.json"):
            try:
                shutil.copy2(_LEGACY_DIR / name, APP_DIR / name)
            except OSError:
                pass


# Herramientas que el dueño nombra seguido y Whisper escribía mal ("hotspot" en vez de HubSpot).
_TERMS_V1 = ("HubSpot", "GoHighLevel", "GHL", "Zapier", "n8n", "Hyros", "beehiiv", "Slack", "Zoom",
             "Typeform", "ClickUp", "Gmail", "webhook", "pipeline", "opt-in", "funnel")


@dataclass
class Config:
    # Audio
    sample_rate: int = 16000
    mic_index: int = -1            # -1 = mic por defecto
    min_frames: int = 6000        # descarta clips < ~0.4s

    # Whisper local (faster-whisper / CUDA)
    whisper_model: str = "large-v3-turbo"
    whisper_device: str = "cuda"
    whisper_compute: str = "int8"
    whisper_language: str = ""    # "" = auto

    # Vocabulario propio: nombres/términos que usás, para que Whisper no los erre.
    # Editable en Ajustes. Se aplica en vivo (sin reiniciar).
    vocabulary: str = ("Claude, Claude Code, Anthropic, ChatGPT, OpenAI, Gemini, Cursor, "
                       "GitHub, VS Code, Visual Studio Code, Python, JavaScript, TypeScript, "
                       "React, Node, npm, Docker, Git, API, Whisper, Wispr Flow, PowerShell, Linux, "
                       + ", ".join(_TERMS_V1))
    vocab_v: int = 1               # 1 = ya se sumaron _TERMS_V1 al vocabulario guardado (ver _load)

    # Limpieza IA (opcional, off por defecto)
    cleanup_enabled: bool = False
    gemini_api_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", ""))
    gemini_model: str = "gemini-2.5-flash-lite"

    # Hotkey (pynput GlobalHotKeys, modo toggle)
    hotkey: str = "<f9>"
    hotkey_display: str = "F9"
    open_hotkey: str = "ctrl+f1"   # abre Ajustes con el historial arriba (ver globalkey.OPTIONS)
    copy_hotkey: str = "alt+f1"    # copia el último dictado al portapapeles, sin abrir nada
    ai_hotkey: str = "f10"         # dictar con IA (ver ai.py); el dueño usa F8
    snip_hotkey: str = "ctrl+alt+s"   # abre la captura de Windows (como Win+Shift+S): el teclado del dueño no tiene tecla Windows
    ai_model: str = "gemini-3.1-flash-lite"   # modelo de Gemini del modo IA (ai.MODELS, se elige en Ajustes)
    ai_model_v: int = 1            # 1 = ya pasó al modelo rápido (v1.3.7); ver _load

    # Ventanita flotante: estilo elegido (id de preset, "custom" o "mine:<nombre>"),
    # el personalizado en edición y los guardados por el usuario (ver looks.py)
    overlay_preset: str = "aurora"
    overlay_custom: dict = field(default_factory=dict)
    overlay_mine: list = field(default_factory=list)
    bar_intensity: float = 0.8     # cuánto se exagera el movimiento de las barras (0-1, solo visual)

    # Sonidos: pack elegido (ver sounds.PACKS)
    sound_pack: str = "suave"
    start_sound: bool = False      # sonido al empezar a grabar (el de fin, al pegar, suena siempre)

    # Busca versiones nuevas en GitHub y se instala sola cuando no estás dictando (updater.py)
    auto_update: bool = True

    # Dos PCs con Cruce (remote.py): "auto" (con NVIDIA = principal; sin NVIDIA y con Cruce
    # conectado = usa la principal; si no, dicta sola) | "off" | "main" | "terminal"
    pc_role: str = "auto"

    def __post_init__(self):
        self._load()

    def _load(self):
        if not PREFS_PATH.exists():
            return
        try:
            data = json.loads(PREFS_PATH.read_text(encoding="utf-8"))
            for k, v in data.items():
                if hasattr(self, k) and k != "gemini_api_key":
                    setattr(self, k, v)
            if "copy_hotkey" not in data and self.open_hotkey == self.copy_hotkey:
                self.open_hotkey = "ctrl+f1"   # antes de v1.2.13 Alt+F1 solo podía abrir Ajustes
            if "ai_model_v" not in data:
                # v1.3.7: el dueño pidió "el más barato y el más rápido"; quien tenía el de antes
                # (3.8 Flash, ~3-5 s) pasa una vez al nuevo. Después manda lo que elija en Ajustes.
                self.ai_model = type(self).ai_model
            if "vocab_v" not in data:
                # v1.3.12: se suman una vez (solo los que falten) a tu vocabulario guardado
                have = {t.strip().lower() for t in self.vocabulary.split(",")}
                extra = [t for t in _TERMS_V1 if t.lower() not in have]
                if extra:
                    self.vocabulary = ", ".join([self.vocabulary.strip(" ,")] + extra).strip(" ,")
            if "pc_role" not in data and data.get("remote_role") in ("main", "terminal"):
                self.pc_role = data["remote_role"]   # v1.2.15-16: "off" era solo el default, pasa a auto
        except Exception:
            pass

    def save(self):
        APP_DIR.mkdir(parents=True, exist_ok=True)
        data = asdict(self)
        data.pop("gemini_api_key", None)
        PREFS_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
