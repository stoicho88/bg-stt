# BG STT – транскрипция на български в реално време

```
Raspberry Pi (Arch, kiosk)                                Сървър
┌─────────────────────────────────────────┐             ┌──────────────────────────────┐
│ USB слушалка ─► agent.py (sounddevice)  │──ws PCM────►│ app.py (FastAPI)             │
│                    │  ▲                 │◄─JSON текст─│  Silero VAD → [DeepFilterNet]│
│  ws://127.0.0.1:8765  │                 │             │  → Parakeet TDT 0.6B v3      │
│                    ▼  │                 │             │  → corrections.json          │
│ Kiosk браузър (stt-client.js)           │             └──────────────────────────────┘
└─────────────────────────────────────────┘
```

Браузърът не пипа микрофона, затова не трябват HTTPS и разрешения. Звукът се записва
от агента, а страницата получава само текста от `localhost`.

## 1. Сървър

```bash
sudo useradd -r -m -d /opt/bg-stt stt
sudo -u stt bash
cd /opt/bg-stt && python -m venv venv && . venv/bin/activate
pip install -r server/requirements.txt          # без GPU: onnx-asr[cpu,hub]
cp server/.env.example server/.env              # редактирай
python server/app.py                            # първо пускане сваля модела (~2.5 GB fp32 / ~0.7 GB int8)
```

Проверка: `curl http://СЪРВЪР:8000/health`


**Без GPU:** `STT_DEVICE=cpu`, `ASR_QUANT=int8`. Междинните резултати (partial) натоварват
процесора. При много едновременни Pi-та сложи `PARTIALS=0` или увеличи `PARTIAL_INTERVAL_S`.

**`SEND_TEXT=0`** (по подразбиране): към интерфейса не се праща разпознатият текст – няма
`partial`, `final.text` и `command.text` са празни, а всичко, което не е команда, идва като
`command` с `id: null` и `label: "Неразпозната команда"` (`reason` остава само за позната команда
с грешно/липсващо число, напр. „липсва число“). Текстът се вижда само в лога на сървъра.
`SEND_TEXT=1` връща пълния текст (за настройка/демо).

**Офлайн:** свали модела веднъж (`huggingface-cli download istupakov/parakeet-tdt-0.6b-v3-onnx --local-dir /opt/models/parakeet-v3`)
и задай `ASR_MODEL_PATH`. Silero VAD също се сваля при първо пускане.

**Шумопотискане:** `pip install torch torchaudio deepfilternet` и `DENOISE=1`. Сравни резултатите
с `DENOISE=0` на реални записи, защото понякога изчистването влошава разпознаването.

### Сървърът като услуга (daemon)

```bash
sudo ./deploy/server-service.sh install            # като root; или --user ИМЕ
./deploy/server-service.sh status | logs | restart
sudo ./deploy/server-service.sh uninstall
```
Скриптът ползва `venv` на проекта и папката, в която е. Нищо не се копира. Тръгва при
стартиране на машината и се рестартира сам при срив.

## 2. Raspberry Pi (Arch Linux ARM)

### Без интернет на Pi-то (препоръчително)

На машина с интернет (напр. твоят Ubuntu) се сваля всичко за агента в един архив:
```bash
cd pi-agent/offline
./download.sh            # системните пакети на Arch ARM + Python пакетите за Pi (ARM64)
```
Скриптът:
- чете хранилищата на Arch Linux ARM без pacman и сваля `python`, `python-numpy`, `python-cffi`,
  `python-websockets`, `portaudio`, `libpulse`, `espeak-ng` и `alsa-utils` с всички зависимости,
  като пропуска базовите библиотеки, които всяко Arch има. С `ARCH_FULL=1` ги включва и тях.
  Python библиотеките са пакети на Arch, затова съвпадат с архитектурата и версията на Python;
- добавя `sounddevice` (чист Python, работи навсякъде);
- прави `bg-stt-agent-offline.tar.gz` с агента, пакетите и инсталатора.

**Архитектура:** провери на Pi-то с `uname -m`:
- `aarch64` (64-битово): `./download.sh`
- `armv7l` (32-битово): `ARCH_REPO=armv7h ./download.sh`

Инсталаторът отказва, ако архитектурата не съвпада.

На Pi-то (без интернет):
```bash
tar xzf bg-stt-agent-offline.tar.gz && cd bg-stt-agent
./offline/install.sh               # системни пакети (само липсващите/по-старите) + venv
nano .env                          # STT_SERVER_URL=ws://IP_НА_СЪРВЪРА:8000/ws/stt
./deploy/agent-service.sh install  # услуга (като влезлия потребител – kiosk)
```

### Стари устройства (Python 3.7+, без инсталация) – `agent_lite.py`

За устройства със стара система (напр. Arch ARM от 2019 г.: Python 3.7, pacman 5.1, който не
отваря днешните `.zst` пакети) има **лек агент**. Ползва само стандартната библиотека на
Python, без numpy, sounddevice и websockets:
- запис през `parec` (PulseAudio), `arecord` или **директно през libasound (ALSA, ctypes)** – без никакви програми; USB картата е с предимство;
- сигнали през `paplay` / `aplay`;
- WebSocket: библиотеката `websockets`, ако е инсталирана (напр. 11.0.3), иначе вградена реализация;
- избор на микрофон (USB > жак) и превключване – през `pactl`;
- същият протокол към сървъра и страницата. Говорът (espeak) не се поддържа, само сигнали.

```bash
cd pi-agent/offline && ./lite-package.sh            # → bg-stt-agent-lite.tar.gz (~20 KB)
scp bg-stt-agent-lite.tar.gz alarm@IP_НА_PI:~/
# на устройството:
tar xzf bg-stt-agent-lite.tar.gz && cd bg-stt-agent
nano .env                                            # STT_SERVER_URL, STATION_ID
python3 agent_lite.py                                # тест
./deploy/agent-service.sh install --root             # услуга (сама избира agent_lite.py)
```

### Изцяло офлайн пакет за Raspberry Pi на Pirintex (препоръчително)

Един архив с всичко – лекият агент, Bluetooth (BlueZ/PulseAudio от Debian buster, вече свалени)
и инсталатор. Сглобява се веднъж на компютър с интернет; на Pi-тата не трябва интернет.

```bash
# на компютъра с интернет
cd pi-agent/offline && ./make-pirintex-package.sh          # → bg-stt-pirintex-offline.tar.gz
scp bg-stt-pirintex-offline.tar.gz alarm@IP:~/
# на всяко Pi (root)
cd /home/alarm && tar xzf bg-stt-pirintex-offline.tar.gz && cd bg-stt-pirintex
./install-all.sh --server ws://IP_НА_СЪРВЪРА:8000/ws/stt --station pi-2
```
Опции: `--no-bluetooth` (само агентът, USB микрофон през ALSA), `--feedback beep` (звукови
сигнали; по подразбиране са изключени), `uninstall` (премахва всичко). Агентът е в
`/opt/bg-stt-agent`, Bluetooth в `/opt/bg-bt`; съществуващ `.env` се запазва при обновяване.

### Bluetooth слушалки на старо устройство – BlueZ/PulseAudio от Debian buster

Старите пакети на Arch ARM за 2019 г. вече ги няма онлайн (tardis, alaa и хранилището на
производителя са спрени). **Debian 10 buster** има същите glibc 2.28, BlueZ 5.50 и PulseAudio 12.2
и ги пази завинаги в `archive.debian.org` (armhf = armv7h). `pi-agent/offline/bt-debian/`
ги сваля на самото устройство (нужен е интернет) в **отделна папка `/opt/bg-bt`** – системата и
pacman не се пипат, всичко е обратимо.

```bash
scp -r pi-agent/offline/bt-debian alarm@IP:~/          # от компютъра
# на устройството (root) – ПРЕДИ ТОВА копие на SD картата
cd /home/alarm/bt-debian && ./install.sh               # сваляне + услуги bg-bluetooth, bg-pulseaudio
./install.sh uninstall                                 # премахване напълно
```
Програмите на Debian вървят с `run.sh`, който подава техните библиотеки само на тях
(`LD_LIBRARY_PATH`); `bluetoothctl` е обвит в `/usr/local/bin`, агентът ползва PulseAudio през
`/run/pulse/native`.

### Bluetooth слушалки на старо устройство – пакети на Arch (ако все още ги има някъде)

**Препоръчително – по адресите от pacman на устройството.** Pacman решава зависимостите по своите
бази (хранилището на производителя, напр. `repo.pirintex.com`) без интернет; компютърът само сваля:

```bash
# на устройството
pacman -Sp --print-format '%l' bluez bluez-utils pulseaudio pulseaudio-bluetooth > /home/alarm/bt-urls.txt
# на компютъра с интернет
cd pi-agent/offline
scp alarm@IP:/home/alarm/bt-urls.txt .
./download-bluetooth.sh --urls bt-urls.txt      # → bg-stt-bluetooth-offline.tar.gz
```

**Алтернатива – архивът на Arch Linux ARM** (`tardis.tiny-vps.com/aarm` е изключен на 2 юни 2026 г.;
скриптът работи с всеки архив със същата структура – `ARCHIVE=…`):

```bash
# 1) на устройството
pacman -Q > /home/alarm/installed.txt
# 2) на компютъра с интернет
cd pi-agent/offline
scp alarm@IP:/home/alarm/installed.txt .
./download-bluetooth.sh installed.txt        # сама намира датата → bg-stt-bluetooth-offline.tar.gz
scp bg-stt-bluetooth-offline.tar.gz alarm@IP:~/
# 3) на устройството (root) – ПРЕДИ ТОВА копие на SD картата!
tar xzf bg-stt-bluetooth-offline.tar.gz && cd bg-stt-bluetooth && ./install-bluetooth.sh
```

Инсталира BlueZ, PulseAudio и `pulseaudio-bluetooth` (само липсващото, без връщане на версии)
и пуска PulseAudio в системен режим с Bluetooth (HSP). Агентът го ползва автоматично:
- включва адаптера и свързва сдвоените слушалки (и наново, ако изпаднат);
- превключва ги в профил с микрофон и ги предпочита пред USB (`MIC_PRIORITY`);
- праща статус `bt` към страницата; страницата може да търси и сдвоява (`bt_scan`, `bt_pair`…).

⚠ Микрофонът по Bluetooth (HSP) е 8 kHz – разпознаването е по-слабо от USB. Тествай с един модел.

### Агентът като услуга (daemon)

```bash
./deploy/agent-service.sh install                  # като текущия потребител (kiosk), без sudo
sudo ./deploy/agent-service.sh install --user kiosk   # от root, за друг потребител
sudo ./deploy/agent-service.sh install --root      # като root (само при чист ALSA)
./deploy/agent-service.sh status | logs | restart | uninstall
```
Агентът трябва да е в звуковата сесия (PipeWire/PulseAudio) на влезлия потребител, затова по
подразбиране върви като него. Скриптът включва `loginctl enable-linger`, за да тръгва и без вход.

### С интернет на Pi-то

```bash
sudo pacman -S --needed python python-numpy portaudio pipewire pipewire-pulse wireplumber
mkdir -p ~/bg-stt && cp -r pi-agent ~/bg-stt/
cd ~/bg-stt && python -m venv --system-site-packages venv
venv/bin/pip install sounddevice websockets
cp pi-agent/.env.example pi-agent/.env          # STT_SERVER_URL, MODE, MIC_DEVICE
venv/bin/python -c "import sounddevice; print(sounddevice.query_devices())"   # името на слушалката
venv/bin/python pi-agent/agent.py               # тест
```


**Микрофон (автоматично):** агентът сам избира микрофона по `MIC_PRIORITY`
(по подразбиране USB → 3.5mm жак → вграден) и превключва до ~2 сек след включване или изваждане.
- С PulseAudio/PipeWire (`pactl` е наличен: на Arch `pacman -S libpulse`, на Ubuntu е по подразбиране)
  избраният микрофон става системен по подразбиране. Вижда се и дали в жака е включен микрофон.
  Микрофонът остава споделен с други програми, напр. с Chrome.
- Без PulseAudio/PipeWire агентът отваря ALSA устройството директно (USB карта, ако има) и
  ресемплира до 16 kHz.
- **Raspberry Pi няма микрофонен вход на 3.5mm жака** (той е само за звук навън). За жак на Pi
  трябва USB звукова карта с микрофонен вход.
- В шумен цех задай `MIC_PRIORITY=usb,jack`, за да не се ползва вграден микрофон.
- За конкретно устройство впиши част от името му в `MIC_DEVICE`, напр. `MIC_DEVICE=Jabra`.

## 3. Фронтенд

```html
<script src="stt-client.js"></script>
<script>
  const stt = new SttClient({
    onPartial: (t) => draft.textContent = t,
    onFinal:   (t) => { draft.textContent = ""; addLine(t); },
    onStatus:  (s) => showStatus(s),   // {server, mic, mode, sending}
  });
  // при MODE=ptt: stt.pttDown() / stt.pttUp()
</script>
```

`frontend/demo.html` е готова тестова страница с индикатори, VU метър и PTT бутон (или Space).

**Сравнение с Chrome Web Speech:** отметката „сравни с Chrome Web Speech“ показва втора колона с вграденото
разпознаване на браузъра. Проверява дали има български (локално или в облака), може да свали езиковия
пакет и показва резултатите редом с Parakeet. Работи само в **Google Chrome на компютър** (не в Chromium на Pi),
отворен през `localhost`, `https` или като локален файл. Двете колони слушат различни микрофони: агентът
използва своя, а Chrome микрофона на компютъра. За честно сравнение пусни агента на същия компютър.

**Chromium и localhost:** новите версии на Chromium могат да блокират връзка от страница в
LAN към `127.0.0.1` (Local Network Access). Ако WebSocket-ът не се свързва, сложи
`deploy/chromium-local-network.json` в `/etc/chromium/policies/managed/` с адреса на твоето
приложение.

## 4. Настройка на място в цеха

1. Пусни сървъра с `SAVE_AUDIO_DIR=...` и говори нормално на работното място.
2. Ако шумът от машините пуска VAD сам: вдигни `VAD_THRESHOLD` (0.7, 0.8). Ако реже началото на
   думите: увеличи `VAD_PAD_MS`. Ако разделя изречението на две: увеличи `VAD_MIN_SILENCE_MS`.
3. При много шум или много хора наоколо: `MODE=ptt` (бутон на екрана или физически бутон).
4. Грешно разпознати думи вписвай в `corrections.json`. Записаните WAV+TXT са и основа за
   бъдещо дообучение на модела.

## Двигател Google Chrome (`ASR_BACKEND=chrome`)

Вместо Parakeet сървърът може да ползва вграденото разпознаване на реч на Google Chrome.
Агентът, командите, числата, базата и звукът не се променят.

```bash
pip install playwright              # само библиотеката; браузърът е инсталираният Google Chrome
# в server/.env:
ASR_BACKEND=chrome
CHROME_LOCAL=1                      # разпознаване на машината, без интернет
```

Как работи: сървърът пуска Google Chrome без прозорец и отваря скрит таб
(`static/chrome-worker.html`) за всяко работно място. Звукът от агента се подава на живо като
аудио поток (`SpeechRecognition.start(track)`). Chrome сам реже изреченията, затова Silero VAD
и моделът не се зареждат. Думите на командите се подават като подсказка (`phrases`), ако
версията на Chrome го поддържа.

- **Български пакет:** при `CHROME_LOCAL=1` табът проверява наличността и при `downloadable`
  сваля пакета. Пакетът се пази в `CHROME_PROFILE`. Ако свалянето без прозорец не стане,
  пусни веднъж с `CHROME_HEADLESS=0` (на компютър с екран) или свали пакета от демо страницата
  в същия профил.
- **Версия:** нужен е Chrome **139+** (локално разпознаване и звук от поток). Ако системният е
  по-стар, `python install_chrome.py` сваля преносим „Chrome for Testing“ в `server/vendor/`
  (без инсталация) и показва реда за `CHROME_PATH`.
- **Проверка:** `python chrome_check.py` показва стъпка по стъпка дали Chrome тръгва и дали има
  български локално.
- **Като root:** сървърът добавя `--no-sandbox`, иначе Chrome не тръгва.
- **`CHROME_LOCAL=0`:** звукът отива в облака на Google (нужен е интернет). Chrome постепенно
  спира този режим.
- **Проблеми:** в лога на сървъра се вижда `Chrome: local:available` / `listening` или грешката
  (`local-unavailable`, `language-not-supported`, `network`).

## Само български

`ASR_LANGUAGE=bg` (по подразбиране) ограничава Parakeet до български още в декодера.
Токените с латиница или с небългарска кирилица (ы, э, ё, і, ј…) получават −∞, така че моделът
не може да изведе английска дума. Избира най-близкия български вариант. Алтернативата е
`ASR_MODEL=nemo-canary-1b-v2`, който има изричен езиков токен, но е около 2 пъти по-голям и по-бавен.

## Команди и измервания

Фразата е **изделие + позиция + разстояние в см**: „сако горе дванайсет и половина“.
Има 4 команди: `podplata_gore`, `podplata_dolu`, `sako_gore`, `sako_dolu`.
Действията са **„отмени“** (или „грешка“, „изтрий“) и **„следващо“** (или „ново“) за ново изделие.

**Разпознаване на думите:** за изделието и позицията се търси най-близката дума по **Levenshtein**
(праг `threshold` 0.72). Редът на думите няма значение, формите се покриват от вариантите
(„подплатата“, „отгоре“, „долния“, „доло“), а грешките се прощават („подплтата“).
Латиницата се транслитерира.

**Числото** може да е с цифри или с думи:

| Казано | Стойност |
|---|---|
| „12,5“ / „12.5“ | 12,5 |
| „дванайсет и половина“ / „дванайсет цяло пет“ / „дванайсет и пет“ | 12,5 |
| „двайсет и пет“ | 25 |
| „12 сантиметра и 5 милиметра“ | 12,5 |
| „четиринайсе“, „дванадесет“ | 14, 12 |
| „дванайсет, не, тринайсет“ | 13 (печели последното) |

Числата под 5 букви („две“, „пет“) се приемат само точно, по-дългите с толерантност към грешки.
Стойност извън `value.min`–`value.max` (0–100 см) или липсващо число отхвърля командата,
като причината се показва. С `"step": 0.5` се приемат само цели числа и половинки.

**Записи по ред:** всяка приета мярка е нов ред в SQLite (`DB_PATH`, по подразбиране
`/var/lib/bg-stt/measurements.db`) с пореден номер, час, работно място (`STATION_ID` на агента),
номер на изделие и чутия текст. Нищо не се презаписва.
- **Нова мярка за същата позиция замества старата** (старата се маркира „заменен“).
- **„изтрий“ / „отказ“ / „грешка“** изтрива последния активен запис и позицията остава
  **празна** (не се връща старата стойност). Повторно казване трие предишния по ред.
- Заменените и изтритите записи остават в базата за справка (`/export.csv?deleted=true`).
- **„следващо“ / „ново“** започва ново изделие.

**Пауза (Off/On):** „оф“ (off) (или `{"type":"pause"}` от страницата) – командите спират да се
изпълняват, а казаното се пренебрегва тихо. Микрофонът продължава да слуша само за **„он“ (on)**
(или `{"type":"resume"}`). Паузата е за всяко работно място; ново изделие от страницата я маха.
`measurements` съдържа `paused` и събития `pause` / `resume`.

**Легенда:** `measurements.legend` = `[{say, does, id?}]` – готов списък „какво да кажеш → какво
прави“, генериран от `commands.json` (полето `say` на действията).

**Маркер (курсор) върху стойностите:** една от четирите стойности е маркирана (`cursor`).
- **„напред“ / „нататък“** и **„назад“ / „обратно“** местят маркера (ред: подплата горе →
  подплата долу → сако горе → сако долу – редът на `commands` в `commands.json`).
- **Само число** („дванайсет и половина“, „12,5 см“) се записва в маркираната стойност.
  Пълната команда („сако горе 12“) работи както досега, независимо от маркера.
- След запис маркерът отива на **следващата празна** стойност (`cursor.advance`:
  `next_empty` | `next` | `none`). След „изтрий“ – на изтритата позиция, при ново изделие – на първата.

**Разлики** (`diffs` в `commands.json`): горе = подплата горе − сако горе,
долу = подплата долу − сако долу.

При всяка промяна сървърът праща `measurements` със записите по ред, стойностите и разликите.

**Експорт:** `http://СЪРВЪР:8000/export.csv` (за Excel; `?station=pi-1`, `?deleted=true` за
изтритите) или `http://СЪРВЪР:8000/entries` (JSON).

## Звук в слушалката

Агентът пуска обратна връзка в същата слушалка/карта като микрофона (`FEEDBACK_SINK=auto`):

| Събитие | `FEEDBACK=beep` | `FEEDBACK=speech` |
|---|---|---|
| записано | два възходящи тона | тон + „сако горе, дванайсет и половина“ |
| всички 4 мерки | три възходящи тона | тон + стойността |
| грешно/липсващо число | нисък двоен бъз | бъз + причината („сто и петдесет е извън…“) |
| изтрито | два низходящи тона | тон + „изтрито“ |
| ново изделие | дълъг тон | тон + „изделие 2“ |

Обикновеният говор, който не е команда, не издава звук. Сигналите се генерират в кода, без
файлове. За говор е нужен само системният пакет **espeak-ng** (без модели, без интернет):
`pacman -S espeak-ng` (Arch) / `apt install espeak-ng` (Ubuntu). Без него остават само сигналите.
Силата се задава с `FEEDBACK_VOLUME` (0–1).

Във фронтенда: `onCommand` (банер с последната команда) и `onMeasurements` (таблица 2×2 + разлики).

**Bluetooth от страницата** (лекият агент, ако има `bluetoothctl`):
`status.bt = {enabled, available, powered, busy, devices:[{mac, name, paired, connected, headset, battery}]}`;
команди `{"type":"bt_scan","seconds":12}` → `{"type":"bt_scan","devices":[{mac,name}]}`,
`bt_pair` / `bt_connect` / `bt_disconnect` / `bt_remove` с `mac`, `bt_power` с `on`;
грешки – `{"type":"bt_error","message"}`.

**USB Bluetooth донгъл:** `BT_CONTROLLER=auto` (по подразбиране) ползва USB донгъла, ако е включен,
иначе вградения Bluetooth; `usb` | `onboard` | `hci1` | MAC – изрично. `status.bt.controller =
{hci, mac, usb, name}`. Сдвояването е за всеки контролер поотделно – след смяна слушалките се сдвояват
наново. За да не пречи вграденият: `dtoverlay=pi3-disable-bt` в `/boot/config.txt` (Pi 3).

**Управление от страницата** (през агента): `{"type":"state"}` – покажи текущото изделие;
`{"type":"next"}` – ново изделие (само ако текущото има записи); `{"type":"delete"}` – изтрий
последния запис; `{"type":"move","dir":1|-1}` – маркер напред/назад;
`{"type":"select","key":"sako_gore"}` – маркер върху стойност (клик). Когато страница се свърже с агента, той сам иска `state`, така че текущото
изделие се показва веднага. В `stt-client.js`: `stt.state()`, `stt.next()`, `stt.del()`, `stt.move(±1)`, `stt.select(key)`, `stt.pause()`, `stt.resume()`.
`measurements` съдържа и `cursor`, `cursor_label` и `order`.
Демо страницата показва точно това.

## Протокол

Агент → сървър: binary PCM int16 16 kHz mono; `{"type":"flush"}`, `{"type":"reset"}`.

Сървър → агент → страница:
`ready`, `speech {active, seg}`, `partial {seg, text}`, `final {seg, text, duration, latency}`, `error`.

Агентът добавя `status` и `level`. Страницата може да праща `ptt`, `mute`, `unmute`, `flush`.

## Тест без модел

```bash
ASR_BACKEND=dummy VAD_BACKEND=energy python server/app.py
```
