# Dictado App: guía del proyecto

App de dictado por voz para Windows (clon de Wispr Flow). 100% Python. Local, privado, gratis.
El dueño (Ivo) escribe en español → **respondé siempre en español**.

> **Para retomar:** este archivo se carga solo al abrir la carpeta. Leé todo antes de tocar nada.
> La app **se llamaba "Dictalo"** hasta la v1.0.0; en la v1.1.0 pasó a **"Dictado App"** (nombre, ícono,
> repo `ivorojas/dictado-app`). La carpeta local sigue llamándose `Dictalo` (solo el nombre de la carpeta).
> Es 100% autónoma: su propio `.venv`, su propio repo git y todo el código acá.

## Qué hace
Tap **F9** → grabás (aparece un overlay flotante con el espectro de tu voz) → tap **F9** de nuevo →
Whisper transcribe local en GPU → **pega el texto en el campo donde estás al cortar** (cualquier app). Corre
siempre en 2do plano (ícono en la barra), arranca con Windows.

## Comandos
- **Correr en dev (con consola/logs):** `.venv\Scripts\python.exe main.py`
- **Compilar el .exe:** `.venv\Scripts\pyinstaller.exe dictado.spec --noconfirm` → `dist\DictadoApp\`
- **Autotest de la interfaz del .exe:** `dist\DictadoApp\DictadoApp.exe --selftest-ui` → escribe
  `[selftest] interfaz OK` en `%TEMP%\dictado-selftest.log` (arma Ajustes/Historial sin mostrarlos; no toca datos).
- **Instalador:** `"%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" installer.iss` → `Output\DictadoApp-Setup.exe`
- **Parche del release (v1.3.5+):** después de compilar, `.venv\Scripts\python.exe tools\make_patch.py` (baja
  el manifiesto del último release con gh) → `Output\DictadoApp-manifest.json` + `Output\DictadoApp-patch.zip`.
  SUBIR LOS TRES al release (`gh release create vX Output\DictadoApp-Setup.exe Output\DictadoApp-manifest.json
  Output\DictadoApp-patch.zip`). Sin el manifiesto, el release siguiente no puede tener parche.
- **Actualizar la instalada sin reinstalar:** cerrar la app y `cp -rf dist/DictadoApp/* "%LOCALAPPDATA%\Programs\Dictado App\"`
- **Íconos / imágenes del README:** `assets\render_icon.py` (icono.ico + icon.png), `assets\render.py` (overlay),
  `assets\capture_ui.py` (capturas reales de Ajustes/Historial con datos de ejemplo).
- **Versión:** está en `brand.py` (`__version__`) y en `installer.iss` (`AppVersion`): mantenerlas iguales.
- Cerrar la app: ícono en la barra → Salir.
- ⚠️ **ABRIR LA APP SIEMPRE VÍA EXPLORER** después de instalar/probar: `explorer.exe "%LOCALAPPDATA%\Programs\Dictado App\DictadoApp.exe"`.
  Si se abre con `Start-Process` desde la consola de Claude, queda como descendiente de claude.exe y cuando
  Claude se reinicia o se actualiza (pasa seguido) MATA ese árbol de procesos → la app "se cierra sola" sin
  dejar rastro en el log. Confirmado 2 veces (cierres a las 16:07 y 01:07 = reinicios de Claude). En la
  notebook no pasa (la abren Windows o el actualizador).

> ⚠️ **El venv propio vive en `.venv`** (tiene faster-whisper, CUDA libs, pyinstaller). Está gitignoreado.
> Si se borra/corrompe, recrearlo: `py -3.14 -m venv .venv && .venv\Scripts\python.exe -m pip install -r requirements.txt`
> (baja ~2-3GB). El modelo Whisper se cachea aparte en `~/.cache/huggingface` (compartido, no se baja de nuevo).

## Arquitectura (archivos)
```
main.py        entry point. Tray (pystray) + state machine + hotkey + wiring. Hilo principal corre
               el overlay (tkinter mainloop); tray en run_detached(); listener pynput y worker STT en hilos.
brand.py       nombre (APP_NAME), versión e ícono dibujado con PIL (3 barras pixel-perfect <40px, 5 barras >=40).
config.py      Config dataclass. Datos en ~/.dictado (prefs.json). Migra ~/.dictalo (versión vieja) al arrancar.
recorder.py    captura mic 16kHz (sounddevice). Nivel + espectro FFT en vivo para el overlay; pico/RMS por dictado.
transcriber.py STT faster-whisper large-v3-turbo en CUDA int8 (fallback CPU). Idioma acotado a en/es.
               Colchón de silencio al final, filtro de alucinaciones de subtítulos, punto final + espacio.
injector.py    pega el texto: foco a la ventana destino + clipboard + Ctrl+V (con scan codes).
cleaner.py     limpieza opcional con Gemini (OFF; el dueño NO usa IA; oculta en Ajustes pero sigue en config).
overlay.py     ventanita flotante = ventana en capas Win32 (UpdateLayeredWindow, alpha por píxel), topmost,
               click-through, NOACTIVATE. Dibuja cada cuadro con looks.render() (~6 ms). Tk root invisible.
looks.py       estilos de la ventanita: DEFAULT + 12 PRESETS, resolve() (valida prefs), render() con PIL.
splash.py      tarjeta de carga centrada mientras carga el modelo (se cierra sola al estar listo).
ui.py          kit de interfaz: tema, fuentes Segoe UI Variable + íconos Segoe Fluent, formas suavizadas
               (PIL 4x → PhotoImage), Card/Button/Chip/Tag/TagCloud/Field/Select/ScrollArea, barra de título DWM.
settings.py    ventanas de Ajustes, Historial y Apariencia (galería de estilos + Personalizar + Mis estilos).
globalkey.py   atajo global para abrir Ajustes (Ctrl+F1 por defecto, config.open_hotkey). RegisterHotKey en
               su propio hilo (no hook): consume la combinación y devuelve False si otra app ya la tiene.
               La misma tecla abre y cierra (si está abierta, aunque sea detrás de otra ventana, la cierra).
               En Ajustes, Enter copia el último dictado, cierra y devuelve el foco a donde estabas; Esc cierra.
               Segundo atajo global (v1.2.13): `config.copy_hotkey`, Alt+F1 por defecto. Desde v1.3.5 PEGA el
               último dictado donde estás (`main.paste_last`: `injector.wait_modifiers` espera que sueltes
               Alt y manda vkE8 para que la app no active su menú; pega y lo deja en el portapapeles). El
               menú del ícono solo copia (`copy_last`). Ajustes no deja poner el mismo atajo en los dos. Prefs viejos con
               open_hotkey=alt+f1 y sin copy_hotkey → open pasa a ctrl+f1 (config._load).
updater.py     auto-actualización (solo en el .exe): cada 10 min consulta el último release de GitHub. v1.3.5:
               si el release trae DictadoApp-patch.zip "from" = esta versión, baja SOLO lo que cambió (~17 MB:
               DictadoApp.exe + base_library.zip; PyInstaller copia igual el resto), verifica sha256 y, con 30 s
               sin dictar, muestra la tarjeta (splash.Splash) "Se actualiza a la X en 5 s" (si dictás en ese
               rato, espera), lanza ~/.dictado/update/apply.cmd (espera a que el proceso muera, copia guardando
               respaldo, si algo falla vuelve atrás, actualiza DisplayVersion y reabre la app) y se cierra.
               Probado: copia y vuelta atrás. Si no hay parche para tu versión o ya falló una vez (pending.txt
               = esa versión), instalador completo /VERYSILENT (~1-2 min: descomprimir 2.2 GB). Al volver avisa.
               => PUBLICAR UN RELEASE = ACTUALIZAR TODAS LAS PCs (escritorio y notebook). No publicar nada roto.
history.py     dictados con fecha en ~/.dictado/history.json; se borran solos a los 3 días (RETENTION_DAYS).
sounds.py      sonidos sintetizados (numpy+sounddevice) en packs: Suave, Burbuja, Digital, Campana, Silencio.
dictado.spec   build PyInstaller (windowed, bundlea faster-whisper + DLLs nvidia, ficha de versión del .exe).
installer.iss  Inno Setup: instala en %LOCALAPPDATA%\Programs\Dictado App, accesos, inicio con Windows.
icono.ico      ícono (degradé cian→violeta con barras de onda), generado por assets\render_icon.py.
```

## Decisiones técnicas y gotchas (CRÍTICO, leer antes de tocar injector/overlay/ui)
- **EL BUG QUE COSTÓ TODO, `SendInput` fallaba en silencio**: la estructura `INPUT` debe medir **40 bytes
  en x64**. La `union` tenía solo `KEYBDINPUT` (32 bytes) → `SendInput` rechazaba la llamada (devolvía 0) y
  NO inyectaba nada, nunca, en ningún lado. El fix: incluir `MOUSEINPUT` en la union (el miembro más grande)
  para que mida 40. **Verificar siempre `ctypes.sizeof(_INPUT) == 40`.** Esto explicó semanas de "no pega".
- **Inyección = clipboard + Ctrl+V con SCAN CODES**: las apps Chromium/Electron (Claude, Slack, navegador)
  **ignoran teclas sintéticas sin scan code**. `_ki()` setea `wScan = MapVirtualKey(vk)`. El texto se mete al
  clipboard, se manda Ctrl+V, y el clipboard se restaura **en 2do plano** (para no demorar el sonido/overlay).
- **Foco / destino del pegado**: se pega en la ventana en foco **al CORTAR** (F9 final), no la del inicio
  (el dueño lo pidió: clic en otro campo durante el dictado → pega ahí). La del inicio es solo fallback.
  `capture_foreground()` excluye ventanas propias y escritorio/barra de tareas. `_focus_window()` solo actúa si
  el foco cambió durante la transcripción (`ForegroundLockTimeout=0` + ALT-tap + `AttachThreadInput`).
- **Hotkey = hook LL de Windows**: pynput llama al callback DENTRO del hook. Nada lento ahí (abrir el mic de
  la interfaz USB tarda) ni excepciones: Windows da de baja el hook en silencio / pynput frena el listener →
  F9 muerto. Por eso el hook solo hace `_toggles.put()` y `_toggle_worker` procesa en otro hilo. Cambiar el
  atajo desde Ajustes re-arma el listener en vivo (`_hotkey_changed`).
- **Teclas inyectadas (Cruce)**: el dueño usa "Cruce" (su alternativa a Mouse Without Borders, otra app/sesión)
  para manejar el escritorio con el teclado de la notebook. Esas teclas llegan por SendInput con LLKHF_INJECTED
  y pynput GlobalHotKeys las DESCARTA → F9 muerto. `main._HotKeys` las acepta (v1.2.14; probado con la
  forma exacta de Cruce: wVk=0 + KEYEVENTF_SCANCODE + dwExtraInfo 0x43525543).
- **Dos PCs con Cruce (remote.py)**. REGLA DEL DUEÑO (la repitió muchas veces, no cambiarla): el MOTOR es
  SIEMPRE el escritorio (NVIDIA), apriete F9 donde lo apriete y con cualquier combinación de teclado/mouse
  de las dos PCs; el texto se pega en la PC donde está al TERMINAR = la que recibe el F9 de cierre (con
  Cruce las teclas van a la PC del cursor). `config.pc_role` (v1.2.17) = "auto" por defecto:
  `remote.effective_role` → con NVIDIA "main" (sin opción en Ajustes); sin NVIDIA y Cruce conectado a la
  otra PC "terminal" (NO carga modelo ni mic; F9 manda {"t":"toggle"}; muestra la ventanita con los estados
  que llegan y pega el texto); si no, "off". En la notebook Ajustes muestra solo "Dónde se transcribe": En el
  escritorio (auto) / En esta PC (off). `_role_watch` reinicia la app si Cruce se conecta/desconecta (1 min
  estable, sin dictar). Sonidos: donde estás.
  VENTANITA (v1.2.18): solo en la PC donde estás y en el MONITOR del cursor, en vivo mientras grabás
  (overlay._work_area por cuadro + overlay.get_visible → main._here: Remote = no; Controlled = sí; Local en
  las dos (cada una con su mouse, p. ej. al volver con el mouse de la notebook a la notebook) = la PC cuyo
  cursor se movió último: al moverse manda {"t":"here"} y la otra se esconde; arranca donde se apretó F9). Dónde está el cursor: `remote.presence()` sale de la suscripción "_state" de la API
  de Cruce (push, instantáneo). OJO: Cruce 1.19 dejó de escribir el registro Presence; queda de respaldo. Error de la
  v1.2.16: la notebook quedaba en "off" hasta elegir a mano → por eso ahora es automático. Regla de F9
  en ambas: si Cruce dice Mode=Remote (esta PC maneja la otra), se ignora acá. Dónde está el cursor:
  registro HKCU\Software\Cruce\Presence (Mode/Peer/Pid, ya existe en Cruce). Mensajes: named pipe
  `\\.\pipe\Cruce.Api` con state/send/subscribe (JSON por línea), implementado en Cruce 1.17 (probado contra
  el real: state con "version", suscripción, send al peer en ~3 ms). Cruce manda los mensajes chicos
  (<~1000 B) por un canal ordenado y los grandes por TCP: SIN orden entre ellos → cada mensaje lleva
  "id" = ms de inicio del dictado y la terminal descarta lo viejo. Extra de Cruce: subscribe "_state" empuja
  cambios de modo. Con un suscriptor a "dictado", Cruce deja de retener F9. `tools\fake_cruce.py` lo simula. Cambiar el
  papel reinicia la app (`main._restart`). La sección de Ajustes solo aparece si Cruce está instalado.
- **Mic = interfaz USB Focusrite** ("Analogue 1 + 2"): a veces entrega **silencio digital** (tras suspender,
  si otra app toma el dispositivo). Síntoma en el log: `[stt] proceso 0.01s` con audio de varios segundos y
  `[stt] ''`. Ahora: `pico < 1e-5` → refresh de PortAudio + sonido de error + notificación; aviso a los 3s si
  sigue muerto; si el VAD descarta todo, reintento con VAD sensible (threshold 0.25).
- **Sonidos (v1.3.9)**: van por MME (`sd.play`, como siempre) con latency="low" (búfer 91 ms en vez de 180;
  el sonido es idéntico). La v1.3.8 los mandó por WASAPI (22 ms) y con los auriculares Bluetooth del dueño se
  escuchaban "raros, lejos", aun con volumen al máximo (los sonidos son mono): VUELTA ATRÁS, no repetir. El
  dueño aceptó que no sea instantáneo (Bluetooth suma su demora). El sonido de fin es al PEGAR (al apretar F9
  para cortar no suena nada): lo quiere así.
  v1.3.10: el sonido de EMPEZAR viene APAGADO (`config.start_sound`, `sounds.start_enabled`; Ajustes → Sonido al
  empezar a grabar): "me molesta que suena a destiempo". El de fin y el de modo IA (F8) siguen.
- **Portapapeles**: `OpenClipboard` se reintenta (otra app puede tenerlo tomado); si falla, no se pega y se
  avisa (el texto queda en Historial). Se restaura a 1s (apps lentas leían tarde y pegaban lo viejo).
- **ctypes 64-bit**: TODA llamada Win32 que devuelve/recibe HANDLE/puntero lleva `restype`/`argtypes`
  explícitos. `ui.py` usa su propia `ctypes.WinDLL("user32")` para no pisar los prototipos de injector.py.
- **tkinter, nombres prohibidos en subclases de widgets**: `self._w` (es el path interno del widget) y
  `self._register` (lo usa `after()`). Pisarlos rompe todo con errores rarísimos. Ya pasó con los dos.
- **Tk no suaviza bordes**: toda forma redondeada se renderiza con PIL a 4× → `ui.shape()` (cacheada; cada
  widget guarda su PhotoImage para que el caché pueda vaciarse sin borrar nada en pantalla).
- **Barra de título**: `ui.style_window` pinta la barra nativa del color de la ventana vía DWM (atributos 20,
  34, 35, 36; Windows 11). Se muestra con alpha 0 → estilo → alpha 1, así no hay parpadeo blanco.
- **Previsualizar la UI sin molestar al dueño**: fuera de pantalla Windows NO pinta frames/canvas de Tk (salen
  negros). Lo que funciona (ver `assets/capture_ui.py`): ventana en pantalla con alpha 0 + click-through +
  NOACTIVATE, foto con `PrintWindow(PW_RENDERFULLCONTENT)`. Al mapearse Windows la activa ~25 ms (el lock de
  foco está en 0 por la app): se devuelve el foco en el acto. **Nunca usar datos reales del dueño** en capturas.
- **pythonw / stdout**: en el .exe (sin consola) `sys.stdout` es None → cualquier print mata la app.
  `main._setup_stdio()` redirige a `~/.dictado/dictado.log` (append, tope 2MB). **Para diagnosticar: ese log.**
  Desde v1.2.12 cada línea lleva la hora, `faulthandler` escribe ahí las caídas internas (C: access
  violation, abort) con el lugar de cada hilo, y al cerrar queda `[salida] ...` (Salir del menú / fin del loop /
  el proceso terminó). Si la app "desaparece" y no hay NADA de eso, la mataron desde afuera.
  Ojo al leerlo: tiene los dictados del dueño; filtrar/ocultar líneas `[stt]` y `[ok]`.
- **Migración Dictalo → Dictado App**: al arrancar, `config.migrate_legacy_data()` renombra `~/.dictalo` a
  `~/.dictado` (si está en uso, copia prefs/history). OJO: importar `main.py` la dispara; en pruebas no
  importarlo con la app vieja abierta. `~/.dictado-app` son restos de la app ANTERIOR a Dictalo (no usar).
- **Instalador**: mantiene el `AppId` de Dictalo (`{{D1C7A10E-...-DICTALOAPP001}}`, tal cual) para
  ACTUALIZAR la instalación vieja; `[InstallDelete]` borra su carpeta y accesos; `AppMutex` pide cerrarla.
- **Instancia única**: mutex `Global\DictadoApp_SingleInstance`; además no arranca si está abierta la vieja
  (`Global\Dictalo_SingleInstance`), porque pelearían por el atajo.
- **Overlay (v1.2)**: ya no es Tk. Es una ventana en capas Win32 propia (`overlay.LayeredWindow`): clase con
  `DefWindowProcW` como procedimiento (sin callbacks de Python; sus mensajes los despacha el mainloop de Tk,
  mismo hilo), `WS_EX_LAYERED|TRANSPARENT|TOPMOST|TOOLWINDOW|NOACTIVATE`, se muestra con
  `SetWindowPos(HWND_TOPMOST, SWP_NOACTIVATE|SWP_SHOWWINDOW)` y cada cuadro va por `UpdateLayeredWindow`
  (BGRA con alpha premultiplicado). Medido: nunca toma el foco. Permite sombra, cristal, resplandor, sin fondo.
- **Estilos de la ventanita**: config guarda `overlay_preset` ("aurora"…, "custom" o "mine:<nombre>"),
  `overlay_custom` y `overlay_mine`; `looks.current(config)` devuelve el estilo resuelto. `looks.resolve`
  descarta valores inválidos (un prefs.json viejo o editado a mano nunca rompe el overlay).
- **Movimiento de las barras (solo visual)**: bandas del mic → `looks.resample` → `looks.exaggerate`
  (curva gain+gamma según `config.bar_intensity`, 0.8 por defecto, deslizador en Ajustes) → `looks.follow`
  (suben rápido, bajan suave). El silencio sigue quieto (0 → 0). Las barras usan hasta ~78% del alto y está
  verificado que nunca se salen de la forma (648 combinaciones al 100%). El dueño NO quiere tocar la
  ganancia de audio/transcripción: lo que se exagera es solo lo visual.
- **Crear el Tk root activa la ventana un instante** (aunque se retire enseguida): pasa al arrancar la app (ok)
  y en autotests/capturas → ahí se devuelve el foco en el acto (`ui.restore_foreground`).
- **Arranque instantáneo**: el modelo carga + warmup del mic en un hilo de fondo; el tray aparece al toque.
  El delay de ~6s al abrir es cargar el modelo en VRAM; **se resuelve con el auto-arranque** (queda caliente).
- **Modelo STT**: large-v3-turbo, CUDA int8, `beam_size=5`, `hotwords=vocabulario`,
  `condition_on_previous_text=False`. RTX 3070 del dueño → ~0.45 s por dictado corto (36% es detectar idioma).
  Medido: int8_float16/float16 no mejoran nada; nuestros cambios no afectan la precisión. Pesa la distancia al mic.
- **Idioma: la regla de siempre (gana el más probable entre es/en)**. La v1.2.20 probó "≥1% de inglés =
  en" (en 15 audios SINTÉTICOS: 14 idénticos y un mezclado de 30 errores a 0), pero en uso real coincidió con
  un "Closed Captioning by." inventado y 13 s de espera en un dictado con palabras en inglés → VUELTA ATRÁS en
  la v1.2.21 (regla del dueño: solo positivo). Desde la v1.2.21 el log anota `[stt] idioma es (inglés X%)` y
  el tiempo de la detección: usar ESOS datos reales antes de volver a tocar el idioma.
  Ojo con los tiempos viejos del log: desde la v1.2.7 "[stt] proceso" incluye la detección de idioma (antes no),
  así que no son comparables con los de versiones anteriores.
- **Transcribir de a tramos mientras se graba: PROBADO Y DESCARTADO (2026-09)**. Baja la espera al cortar
  2-3× en dictados largos (80 s: ~2.5 s → ~1 s) y en español da igual, pero en dictados mezclados pierde
  frases enteras en inglés (47-49 errores vs 0-36), incluso con idioma por tramo. El dueño mezcla idiomas y
  pidió "solo positivo" → no. Pruebas y la versión con tramos quedaron en el scratchpad de esa sesión.
- **Una sola versión para todas las PCs**: con NVIDIA usa CUDA (escritorio del dueño: RTX 3070, nada
  cambia ahí); sin NVIDIA (notebook Ryzen 5 7430U + Radeon integrada) cae a CPU int8 con todos los hilos,
  MISMO modelo y misma precisión (el dueño prefiere esperar más antes que perder calidad). Habla español e
  inglés MEZCLADOS en el mismo dictado.
- **CPU = una sola pasada del codificador** (~7 s c/u en un Ryzen de 6 núcleos; la GPU no lo nota): en CPU el
  idioma se detecta dentro de la misma pasada (`multilingual=True` + `_EsEnOnly`, que filtra la detección
  interna a es/en). Medido: mismo texto exacto en es, en y mezclado, ~1.9× más rápido. En GPU sigue la
  detección aparte de siempre (el dueño pidió no tocar el escritorio).
- **Modelo "Rápido" (small) solo sin NVIDIA**: Ajustes → Modelo (la fila aparece solo si transcribe en CPU;
  en el escritorio no existe). Cambia `config.whisper_model` y recarga en vivo (`main._set_model`). Medido en
  CPU Ryzen 5600G: turbo ~8 s, small ~2.7 s, medium ~8 s y peor (descartado). small es perfecto en un solo
  idioma pero en dictados MEZCLADOS perdió la parte en inglés (lo dice la UI).
- **Radeon integrada: probada y DESCARTADA** (2026-09): ONNX Runtime + DirectML con el codificador turbo fp16
  en la Vega 7 del 5600G: 5 s la 1ra pasada y después Windows reseteó la GPU (TDR, 887A0006). En la notebook
  esa GPU maneja la pantalla → parpadeo negro. whisper.cpp+Vulkan no se probó: no hay binarios Windows y
  compilar pide Windows SDK + Vulkan SDK (instalación con admin).
- **GPU trabada al volver de suspender (v1.3.13)**: a veces CUDA queda roto en el proceso ("CUDA failed with
  error unknown error" en CADA dictado, visto 2026-11-27) y solo vuelve reiniciando la app. Ahora: el watchdog,
  al detectar el resume, prueba la GPU (`transcriber.healthy`) y si no responde reinicia (`main._restart`). Si
  igual falla un dictado: guarda el audio en ~/.dictado/pending.npy, avisa, se reinicia y al arrancar lo
  transcribe, lo deja en Historial y avisa "pegalo con Alt+F1" (`_recover_pending`). Si la GPU sigue rota tras
  reiniciar, `load` cae a CPU (el warmup ahora está dentro del try).
- **Primera descarga del modelo**: `_model_path` reintenta (WinError 1314 de symlinks de Hugging Face en
  Windows sin modo desarrollador). Antes, en una PC nueva, ese error hacía caer a CPU aunque hubiera GPU.
- **"Mayúscula" al principio (v1.3.11, pedido del dueño)**: si la PRIMERA palabra del dictado es "mayúscula(s)"
  (o caps / all caps / uppercase), se saca esa palabra y lo que sigue se pega TODO EN MAYÚSCULAS con "!!!!!!" al
  final (`transcriber.caps_command` + `shout`, aplicado en `main.work`). Vale en español, inglés y modo IA (F8:
  a Gemini va el pedido sin la palabra y se grita su respuesta). También como ÚLTIMA palabra ("me olvidé de
  decirlo al principio"), salvo "con/en/in mayúscula(s)", que es parte de la frase. En el medio no.
  v1.3.12: acepta "mayus"/"mayús" y como lo escucha mal Whisper ("Mascula", "Máscula"; "Más" solo no). Si el
  dictado es SOLO esa palabra (`transcriber.caps_only`), copia el texto SELECCIONADO y lo pega en MAYÚSCULAS
  (sin "!"): en F9 normal copia al cortar; en F8 usa la selección ya copiada; con Cruce lo hace la PC donde
  pega ({"t":"text","upper":true}). Vocabulario: `config._TERMS_V1` (HubSpot, GHL, Zapier...) se suma una vez
  a lo guardado (`vocab_v`), porque escribía "hotspot" en vez de HubSpot.
  v1.3.15: con UNA palabra sola la detección de idioma falla (real: "inglés" 4% → "Mashukula", y pegaba eso
  encima de la selección). El patrón acepta "Ma shukula"/"Mashukula", y `Transcriber._maybe_caps` repite en
  español con "Mayúscula" de pista SOLO si son ≤3 palabras, empieza con m y suena a -cula/-kula o "mayus".
  Probado con voces sintéticas: 6/8 mayúscula reconocidas, 0/13 palabras parecidas (Maybe, My school, Más,
  Mamá, Muscle...) cambiadas. Sin ese filtro de sonido, "Maybe" salía "Mayúscula": no sacarlo.
  v1.3.16: igual salían "Máshukulia", "Masukulya" (reales). `caps_only` ahora compara por SONIDO
  (`_sound_key`: saca sh/ch/ll/y/j/i/h, k=c; a 2 letras o menos de "mauscula", empieza con "ma", ≤2 palabras).
  El dueño: "no me interesa si detecta alguna parecida" → se prefiere de más a de menos ("Más chula" cuenta).
  "Más", "Masculino", "Músculo", "Marcela", "Maybe" no.
- **No usa la nube ni IA** para el dictado normal. Cleanup Gemini (cleaner.py) existe pero está OFF y oculto.
- **MODO IA (v1.3.0, lo pidió el dueño)**: `ai.py`. Mientras grabás, la tecla `config.ai_hotkey` (F10; opciones
  F10/F8/F11/F7, globalkey.AI_OPTIONS) activa el modo IA en ESE dictado: se copia el texto seleccionado
  (`injector.copy_selection`: Ctrl+C con scan codes, detecta por GetClipboardSequenceNumber, restaura el
  portapapeles; NO en terminales porque Ctrl+C corta procesos), y al cortar el dictado es el PEDIDO: Gemini
  (`ai.MODEL` = gemini-3.8-flash, elegido por el dueño: "Flash, no Lite") escribe el texto y se pega eso.
  Salida en inglés salvo que pida otro idioma. Desde v1.3.2 la tecla (el dueño usa F8) está SIEMPRE registrada
  (RegisterHotKey, se la traga) y es "dictar con IA": sin grabar arranca un dictado ya en modo IA; grabando lo
  pasa a IA; en modo IA lo corta. F9 y F8 van por la MISMA cola `_toggles` (tuplas (origen, ai)).
  LATENCIA (pedido explícito "instantáneo"): al apretar, PRIMERO ventanita + sonido (overlay._kick dibuja ya,
  sin esperar el tic de 33 ms) y DESPUÉS el mic (~10 ms). La copia de la selección (hasta ~1 s por el
  portapapeles) corre en 2do plano (`_enable_ai`); work() la espera (`_rec["sel_ready"]`, máx 1.5 s) antes
  de llamar a Gemini. La terminal es "optimista": muestra y suena al instante sin esperar a la principal
  (no repite el sonido cuando llega la confirmación), manda {"t":"toggle","ai":bool} y la selección aparte
  con {"t":"sel"}. Medido con simuladores de la app real (main.main() con dobles, sin tocar mic/portapapeles):
  ventanita y sonido a 0.1 ms de la tecla en ambos papeles. Visual: `looks.ai_frame` (halo que late, insignia
  ✦ que entra desde la derecha, destello al procesar) sobre cualquier estilo, ~5 ms/cuadro. Entrada (v1.3.2):
  una sola curva (ease-out) para fundido/deslizamiento/halo + rebote leve en la escala, 0.55 s, la ventanita
  sube a ~60 cuadros/s solo durante la entrada (las barras siguen a ~30/s) y lo fijo se precalcula al empezar
  a grabar (`looks.warm_ai`). El dueño dijo que la entrada anterior se sentía trabada. Sonidos
  `sounds.ai_on`/`ai_done` (v1.3.2): notas "de cristal" con coro, filtro de agudos, brillo de aire y
  reverberación por convolución; el dueño dijo que los primeros sonaban "baratos". La clave de Gemini: cifrada con DPAPI en ~/.dictado/gemini.key (ai.save_key);
  la dejó configurada el asistente en el escritorio; NUNCA en prefs.json ni en el repo.
  v1.3.3 hizo que la tecla IA grabando CORTARA: ERROR, se revirtió en la v1.3.4. El log muestra que el dueño
  SIEMPRE hace F9 y al segundo F8 (pasa a IA) y recién ahí habla; con la 1.3.3 se le cortaba a los 0.4 s.
  NO volver a cambiar eso: F8 grabando sin IA = pasa a IA y sigue grabando; F8 en modo IA = corta.
  VELOCIDAD (v1.3.7, el dueño: "demasiado lenta, poné el más barato y rápido"): lo lento era el "thinking"
  (3.8 Flash 3-5 s reales). Por defecto ahora gemini-3.1-flash-lite (~1.5 s de mediana, igual que 3.5 Flash Lite y 2.5 Flash; no piensa) y a los Flash se
  les pide pensar lo mínimo (`ai._THINK`; si la API da 400 reintenta sin eso). gemini-2.5-flash-lite ya
  no existe (404). Abrir la conexión son 0.07 s: no vale la pena reusarla. `config.ai_model_v` migra una
  vez a quien tenía el modelo viejo. Modelo elegible en Ajustes → Modo IA (`config.ai_model`,
  `ai.MODELS`; solo en la PC con la clave). Si Whisper devuelve solo un sonido ("Music.", "Cough.",
  `transcriber.is_noise`) o el pedido es de una palabra sin selección, NO se manda a Gemini (antes "Music."
  generó un párrafo sobre música). Rayas (— –) prohibidas: regla en el prompt + `ai._no_dashes`.
  v1.3.17: Google a veces está saturado (503 en 3.8 Flash y 3.1 Lite el 2026-12-03, y otro modelo colgado 45 s).
  `ai.generate` reintenta 1 vez el mismo modelo y después pasa por `_FALLBACK` (3.1 Lite, 3.5 Lite, 2.5 Flash);
  cada intento corta a los `_TRY_S`=15 s, total `timeout`=45 s. Probado contra la API real en plena caída: 503,
  503 → respondió 3.5 Lite (~11 s). Sin red falla en ~1 s como antes.

## Estado actual (v1.2.0)
Funciona end-to-end: dicta, transcribe, pega donde cortás, overlay con espectro, sonidos, splash, avisos si el
mic no capta o no se pudo pegar, Ajustes rediseñados (guardado automático), historial de 3 días con ventana
propia y búsqueda, vocabulario en etiquetas con "Ver más", auto-arranque, idioma en/es.
v1.2: ventanita personalizable (12 estilos prearmados, editor pieza por pieza con vista previa en vivo,
"Mis estilos" con nombre) y packs de sonidos.

## Cómo verificar (sin poder hablar)
El asistente NO puede usar la voz ni ver la pantalla del dueño. Para validar:
- Compilar + autotest de interfaz (`--selftest-ui`) + smoke-test: lanzar el .exe, leer
  `~/.dictado/dictado.log` → debe llegar a "Listo para dictar. ✓" sin Traceback.
- Diseño: `assets/capture_ui.py` (o un visor igual) genera capturas reales con datos de ejemplo.
- Verificaciones de API se pueden correr (ej. `ctypes.sizeof(_INPUT)==40`).
- Lo demás (que pegue, calidad de audio) lo prueba el dueño y reporta.

## Ideas a futuro (discutidas)
El dueño YA RECHAZÓ por ahora: limpieza con IA, modo comando, tono por app, reemplazos/snippets, preview toast,
detectar el idioma mientras habla (más rápido pero no garantiza igual precisión; pidió solo mejoras objetivas).
Hecho: punto final + espacio, normalización de espacios, idioma en/es, historial, resiliencia a suspensión,
colchón de silencio + filtro de alucinaciones, pegado robusto, rediseño completo de Ajustes/Historial, ícono y
nombre nuevos, publicación: repo **PÚBLICO** `ivorojas/dictado-app` (README en inglés, MIT, releases).
Roadmap público: aceleración GPU AMD/Intel (whisper.cpp+Vulkan). Mac se sacó a pedido (Windows-only).

## Convenciones
- Responder siempre en español. Mensajes de usuario en la app, en español.
- Sin comentarios obvios. Código limpio y consistente con el existente. Títulos de la UI sin guiones.
- Verificar (compilar + autotest + smoke-test del .exe + leer el log) antes de reportar algo como hecho.
- Tras cambiar código: recompilar y pisar la instalada (`%LOCALAPPDATA%\Programs\Dictado App`).
  Si no, el dueño sigue usando la versión vieja (pasó muchas veces: "no se ejecutaba en la que usaba").
