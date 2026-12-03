"""STT local con faster-whisper en CUDA."""
import os
import re
import unicodedata
import sys
import time
from pathlib import Path

import numpy as np

_WS = re.compile(r"\s+")
_TAIL_PAD_S = 0.5   # colchón de silencio al final (anti-alucinación al cortar en seco)

# Whisper, entrenado con subtítulos, alucina créditos de subtitulado sobre el
# silencio (típico al final): "Closed Captions by Red Bee Media", "Gracias por ver
# el video", etc. Esta lista negra los recorta del final. Frases DISTINTIVAS para no
# pisar texto real (p.ej. NO filtramos "subscribe" solo, que aparece en código).
_HALLU_END = re.compile(
    r"""(?ix)                         # ignorecase + verbose
    [\s.,!¡]*                         # separadores/puntuación previa
    (?:
        closed\ captions?\ by\ red\ bee\ media
      | closed\ caption(?:s|ing|ed)?(?:\ (?:provided\ )?by       # "...by." suelto o "by" + un Nombre
            (?:\ (?-i:[A-Z])[\w&.'-]*(?:\ (?-i:[A-Z])[\w&.'-]*){0,3})?)?
      | (?:www\.)?\s*[\w-]*\s*caption(?:s|ing)?\s*\.\s*(?:com|org|net)   # www.closedcaptioning.com
      | subtitl(?:es|ing)\ by\ red\ bee\ media
      | subtitles\ by\ the\ amara\.org\ community
      | subt[ií]tulos(?:\ realizados)?\ por\ la\ comunidad\ de\ amara\.org
      | thanks?\ for\ watching
      | thank\ you\ for\ watching
      | please\ subscribe(?:\ to\ [^.!¡]*)?
      | like\ and\ subscribe
      | gracias\ por\ ver(?:\ el)?(?:\ v[ií]deo)?
      | [¡!]*\s*suscr[ií]bete
    )
    [\s.,!¡]*$                        # hasta el final del texto
    """
)


# Con ruido o silencio (no llegaste a hablar), Whisper inventa una palabra suelta que describe el
# sonido: "Music.", "Cough.", "[Applause]"... Si el dictado ENTERO es eso, no es un dictado.
_NOISE_WORDS = {"music", "cough", "coughing", "applause", "laughter", "laughing", "silence", "sigh",
                "sighs", "breathing", "noise", "static", "beep", "beeping", "bell", "chime", "click",
                "clicking", "typing", "wind", "música", "tos", "aplausos", "risas", "silencio",
                "ruido", "suspiro"}


def is_noise(text: str) -> bool:
    """True si la transcripción es solo un "sonido" inventado por Whisper (Music, Cough, ♪...)."""
    t = re.sub(r"[\[\]()*♪♫.,!¡?¿\s-]+", " ", text).strip().lower()
    return not t or t in _NOISE_WORDS


# "Mayúscula" como PRIMERA o ÚLTIMA palabra del dictado = gritar: lo demás va todo en mayúsculas y
# termina con muchos signos de exclamación (pedido del dueño, en cualquier idioma, también en modo IA).
# "mayus", "mayús", "mayúscula(s)"... y como lo escucha mal Whisper ("Mascula", "Máscula",
# "Mais cula", "Ma shukula", "Mashukula"); en inglés caps / all caps / uppercase. "Más" solo NO
# (es una palabra común), "masculino" tampoco.
_WORD = (r"(?:may[uú]s(?:c?ul[ao]s?)?|"
         r"m[aá]\s?(?:i|y|ll|j)?[uú]?(?:sh|ch|s|x)h?[uú]?\s?[ckq]?[uú]?l[ao]s?|"
         r"all\s+caps|caps|uppercase)")
# Dictado de UNA palabra que empieza con "m" y no se reconoció: con una sola palabra la detección
# de idioma suele fallar (vista: "inglés" con 4% → "Mashukula") y Whisper la escribe como sea. Se
# repite SOLO ese caso en español con la palabra como pista; si da "mayúscula", vale; si no, nada
# cambia.
_CAPS_HINT = "Mayúscula. Mayúsculas. Mayús."
_CAPS_START = re.compile(r"^\s*[¡¿]?\s*" + _WORD + r"\b[\s,.:;!¡?-]*", re.I)
_CAPS_ONLY = re.compile(r"^[\s¡¿]*" + _WORD + r"[\s,.:;!¡?-]*$", re.I)
_CAPS_END = re.compile(r"[\s,.:;!¡?-]*\b" + _WORD + r"[\s.!?]*$", re.I)
# al final, "con mayúscula" / "en mayúsculas" / "in caps" es parte de la frase, no la orden
_NOT_CMD = {"en", "con", "la", "las", "una", "de", "a", "in", "with", "the", "all"}


def is_gpu_error(e) -> bool:
    s = str(e).lower()
    return "cuda" in s or "cublas" in s or "cudnn" in s


def _flat(text: str) -> str:
    return re.sub(r"[^a-z]", "", unicodedata.normalize("NFKD", text.lower()))


def _sound_key(flat: str) -> str:
    """Cómo SUENA, sin las letras que Whisper cambia al escuchar mal "mayúscula": sh/ch/ll/y/j/i
    (la "y" de mayúscula), k/q = c, h muda. "Máshukulia", "Masukulya", "Mashukula" y "mayúscula"
    quedan a 1 o 2 letras de distancia."""
    k = re.sub(r"sh|ch|ll|[yjih]", "", flat)
    k = re.sub(r"[kq]", "c", k).replace("z", "s")
    return re.sub(r"(.)\1+", r"\1", k)


def _dist(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _sounds_like_caps(text: str) -> bool:
    """Una o dos palabras que SUENAN a "mayúscula(s)", la escriba Whisper como la escriba. El dueño
    prefiere que alguna palabra parecida también cuente antes que fallar ("no me interesa si detecta
    alguna parecida"). Empieza con "ma" (así "músculo" no) y no es "Más" ni "masculino"."""
    if len(re.findall(r"[^\W\d_]+", text)) > 2:
        return False
    flat = _flat(text)
    if not flat.startswith("ma") or len(flat) < 6:
        return False
    k = _sound_key(flat)
    return min(_dist(k, "mauscula"), _dist(k, "mausculas")) <= 2


def caps_only(text: str) -> bool:
    """True si el dictado es SOLO "mayúscula" (o "mayus"...): pasar a mayúsculas lo seleccionado."""
    return bool(_CAPS_ONLY.match(text)) or _sounds_like_caps(text)


def caps_command(text: str):
    """Si el dictado empieza o termina con "mayúscula", el resto (sin esa palabra); si no, None."""
    m = _CAPS_START.match(text)
    if m:
        rest = text[m.end():]
    else:
        m = _CAPS_END.search(text)
        if not m:
            return None
        rest = text[:m.start()]
        before = re.findall(r"[^\W\d_]+", rest.lower())
        if before and before[-1] in _NOT_CMD:
            return None
    return rest.strip() or None


def shout(text: str) -> str:
    """TODO EN MAYÚSCULAS!!!!!! (con el espacio final de siempre para el próximo dictado)."""
    return re.sub(r"[\s.!¡?¿…,;:]+$", "", text.strip()).upper() + "!!!!!! "


def _strip_hallucinations(text: str) -> str:
    """Recorta del final los créditos de subtitulado que Whisper alucina sobre el
    silencio. Itera por si quedan varios apilados."""
    prev = None
    while prev != text:
        prev = text
        text = _HALLU_END.sub("", text).strip()
    return text


def _register_cuda_dlls():
    """Registra las DLLs CUDA (cuBLAS/cuDNN) de los wheels nvidia-*-cu12 en el DLL
    search path. En Windows no entran solas y ctranslate2 falla con
    'cublas64_12.dll is not found'. Funciona en dev y en .exe congelado."""
    if sys.platform != "win32":
        return
    if getattr(sys, "frozen", False):
        base = Path(sys._MEIPASS) / "nvidia"
    else:
        base = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    for sub in ("cublas", "cudnn", "cuda_nvrtc"):
        bin_dir = base / sub / "bin"
        if bin_dir.is_dir():
            os.add_dll_directory(str(bin_dir))
            os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")


_register_cuda_dlls()


def _model_path(name):
    """Ruta local del modelo (lo baja solo la 1ra vez). En Windows sin modo desarrollador
    la caché de Hugging Face a veces falla al crear un enlace (WinError 1314) y al
    reintentar anda: sin esto, en una PC recién instalada caía a CPU aunque hubiera GPU."""
    from faster_whisper.utils import download_model
    for attempt in range(3):
        try:
            return download_model(name)
        except OSError as e:
            if attempt == 2:
                raise
            print(f"  descarga del modelo falló ({e}); reintento")
            time.sleep(1)


class _EsEnOnly:
    """Envuelve el modelo de ctranslate2 para que la detección de idioma que Whisper hace
    con la MISMA pasada del codificador (multilingual=True) elija solo entre español e
    inglés. Así en CPU hay una sola pasada (~7 s) en vez de dos, sin cambiar la regla."""
    _KEEP = ("<|es|>", "<|en|>")

    def __init__(self, model):
        self._m = model

    def __getattr__(self, name):
        return getattr(self._m, name)

    def detect_language(self, encoder_output):
        return [[r for r in res if r[0] in self._KEEP] or res
                for res in self._m.detect_language(encoder_output)]


def _finalize(text: str) -> str:
    """Normaliza espacios (junta saltos/tabs/espacios dobles en uno solo — los
    segmentos de Whisper traen espacio propio y al unirlos quedan dobles), cierra
    con punto final (salvo que ya termine en un signo: ?, !, …, etc.) y deja un
    espacio al final, así dictados consecutivos quedan separados al pegar."""
    text = _WS.sub(" ", text).strip()
    if not text:
        return text
    if text[-1].isalnum():
        text += "."
    return text + " "


class Transcriber:
    def __init__(self, config):
        self.config = config
        self._model = None
        self.device = "GPU"

    def load(self, force_cpu=False):
        from faster_whisper import WhisperModel
        dev, comp = self.config.whisper_device, self.config.whisper_compute
        print(f"  STT: {self.config.whisper_model} | {dev.upper()} {comp}")
        path = _model_path(self.config.whisper_model)
        try:
            if dev != "cuda" or force_cpu:
                raise RuntimeError(f"device={'cpu' if force_cpu else dev}")
            self._model = WhisperModel(path, device=dev, compute_type=comp)
            self.device = "GPU"
            self._warm()                     # si la GPU no responde, falla acá y cae a CPU
        except Exception as e:
            # Sin NVIDIA (AMD, Intel, notebooks): CPU int8 con todos los hilos (faster-whisper
            # usa 4 por defecto; medido en un Ryzen de 6 núcleos: 12 hilos > 6 > 4).
            threads = max(4, os.cpu_count() or 4)
            print(f"  GPU no disponible ({e}); uso CPU con {threads} hilos.")
            self._model = WhisperModel(path, device="cpu", compute_type="int8", cpu_threads=threads)
            self._model.model = _EsEnOnly(self._model.model)
            self.device = "CPU"
            self._warm()

    def _warm(self):
        silence = np.zeros(self.config.sample_rate, dtype=np.float32)
        list(self._model.transcribe(silence, language=self.config.whisper_language or "es")[0])

    def healthy(self):
        """False si la placa de video dejó de responder (pasa a veces al volver de suspender:
        "CUDA failed with error unknown error" en cada dictado hasta reiniciar la app)."""
        if self.device != "GPU" or self._model is None:
            return True
        try:
            self._warm()
            return True
        except Exception as e:
            print(f"[stt] la GPU no responde: {e}")
            return not is_gpu_error(e)

    def transcribe(self, audio: np.ndarray) -> str:
        sr = self.config.sample_rate
        t0 = time.perf_counter()
        lang = self.config.whisper_language or None
        # En CPU el idioma sale de la misma pasada que transcribe (ver _EsEnOnly); en GPU,
        # una detección aparte (es rápida ahí y queda como siempre anduvo).
        single_pass = lang is None and self.device == "CPU"
        if lang is None and not single_pass:
            lang = self._detect_es_en(audio)   # restringe la detección a en/es
        t_lang = time.perf_counter() - t0
        # Colchón de silencio al final: si cortás el dictado justo al terminar de
        # hablar, el audio queda sin cierre y Whisper "completa"/alucina el final.
        # Este silencio le da un cierre limpio (y el speech_pad del VAD tiene de
        # dónde agarrarse). Es silencio → decodifica en milisegundos.
        audio = np.concatenate([audio, np.zeros(int(_TAIL_PAD_S * sr), dtype=np.float32)])
        text = self._decode(audio, lang, 0.5, single_pass)
        if not text:
            # El VAD descartó TODO el audio. Si había voz baja/entrecortada, un VAD
            # más sensible la recupera; si era silencio de verdad, sigue vacío.
            print("[stt] el VAD no encontró voz — reintento con VAD sensible")
            text = self._decode(audio, lang, 0.25, single_pass)
        text = self._maybe_caps(audio, text)
        clean = _strip_hallucinations(text)
        if clean != text:
            print("[stt] alucinación de subtítulos filtrada del final")
        print(f"[stt] proceso {time.perf_counter() - t0:.2f}s (audio {len(audio) / sr:.1f}s; "
              f"idioma {t_lang:.2f}s)")
        return _finalize(clean)

    def _maybe_caps(self, audio, text):
        words = re.findall(r"[^\W\d_]+", text)
        if not 1 <= len(words) <= 3 or not words[0].lower().startswith("m") or caps_only(text):
            return text
        # y que SUENE a "mayúscula" (termina en -cula/-kulia/-scola) o a "mayús" ("Maya S"): sin esto,
        # con la pista, "Maybe" o "My school" también salían "Mayúscula" (probado).
        flat = _flat(text)
        if not (re.search(r"[ckqgs][^aeiou]?[uo]?[^aeiou]?l[aeiouy]*s?$", flat)
                or re.fullmatch(r"ma[iy]a?[eu]?s", flat)):
            return text
        alt = self._decode(audio, "es", 0.5, hotwords=_CAPS_HINT)
        ok = caps_only(alt)
        print(f"[stt] ¿mayúscula? reintento en español: {'sí' if ok else 'no'}")
        return alt if ok else text

    def _decode(self, audio, lang, vad_threshold, single_pass=False, hotwords=None):
        segments, _ = self._model.transcribe(
            audio,
            language="es" if single_pass else lang,   # con single_pass el idioma lo pisa cada segmento
            multilingual=single_pass,
            beam_size=5,                        # precisión (mejor en palabras/nombres ambiguos)
            condition_on_previous_text=False,   # evita arrastrar contexto/repeticiones
            hotwords=(hotwords or self.config.vocabulary or None),   # sesga hacia TUS términos/nombres
            vad_filter=True,
            vad_parameters={"threshold": vad_threshold, "min_silence_duration_ms": 300},
        )
        return " ".join(s.text for s in segments).strip()

    def _detect_es_en(self, audio):
        """Detecta SOLO entre español e inglés (evita mis-detección a idiomas
        parecidos: portugués/italiano/catalán). Mismo costo que el auto-detect."""
        try:
            _, _, probs = self._model.detect_language(audio)
            p = dict(probs)
            lang = "es" if p.get("es", 0.0) >= p.get("en", 0.0) else "en"
            # Se anota para medir con dictados reales (v1.2.20 probó "≥1% de inglés = en" y en uso
            # real coincidió con un "Closed Captioning by" y 13 s de espera: se volvió atrás).
            print(f"[stt] idioma {lang} (inglés {p.get('en', 0.0) * 100:.2f}%)")
            return lang
        except Exception:
            return None
