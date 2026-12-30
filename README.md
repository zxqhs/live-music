# live-music

Системный 10-полосный EQ + реверб поверх **всего** звука CachyOS/PipeWire — в реальном времени, без своего DSP и без перезапуска аудиоцепочки при движении ползунков.


## Как это устроено

Стек одной строкой: **Python 3 + Tkinter (stdlib) → `pw-cli`/`pw-metadata` → два PipeWire smart-filter (`libpipewire-module-filter-chain`)**.

```
браузер / любой звук
  → smart-filter «Live Music EQ»        10 × bq_peaking (builtin), 31 Гц…16 кГц, ±12 дБ
  → smart-filter «Live Music Reverb»    Calf LV2 Reverb (amount / room_size / decay_time)
  → твой прежний выход (default sink, он же smart.target)
```

- WirePlumber Smart Filters: железный выход остаётся системным default sink, WirePlumber сам вставляет цепочку перед любым потоком на этот выход. Default sink не переключается, потоки не «таскаются» руками.
- Все контролы живые: ползунки шлют `pw-cli set-param <id> Props '{ params = [ "b3:Gain" -4.0 ] }'` в уже работающую цепочку — без перезапуска, без провалов. Bypass — `pw-metadata -n filters … filter.smart.disabled true/false`: WirePlumber снимает/возвращает фильтры, звук идёт напрямую на выход.
- Почему Calf, а не builtin-конвольвер: у конвольвера нет контролов (gain/filename — только конфиг при старте), размер комнаты у него вживую не меняется. У Calf Reverb порты `amount`, `room_size`, `decay_time` — живые Props, как у biquad'ов.
- Fail-open: если цепочка мертва, WirePlumber линкует звук напрямую на железо. Тишины не бывает.

## Зависимости

Нужны (уточнить у хозяина перед установкой — ставить только через pacman):

```bash
sudo pacman -S calf tk        # calf — LV2 Reverb; tk — нужен tkinter для GUI
python3 -c "import tkinter"   # проверка; pipewire/wireplumber уже есть в системе
```

Версии сверены с документацией: PipeWire filter-chain (docs.pipewire.org, 1.6.x), WirePlumber Smart Filters (0.5.x), пакеты Arch `calf 0.90.9-2` (Extra, `/usr/lib/lv2/calf.lv2/Reverb.ttl`), `tk`.

## Запуск

```bash
./live-music.py            # или: python3 live-music.py
```

В окне: 10 вертикальных ползунков EQ, «Реверб, количество», «Реверб, размер комнаты», чекбокс Bypass, кнопка «Стоп и закрыть». Закрытие окна = штатная остановка (настройки вернутся при следующем запуске).

GUI — Tkinter/XWayland: на niri нужен XWayland (`xwayland-satellite`), иначе Tk скажет, что нет дисплея.

Служебные режимы:

```bash
./live-music.py --check    # только чтение: инструменты, calf, узлы, контролы, активные линки цепочки
./live-music.py --stop     # остановить цепочку, убрать фрагмент (восстановление после kill -9)
./live-music.py --print-fragment alsa_output.…   # показать генерируемый конфиг цепочки
```

## Что приложение пишет (и не пишет)

Пишет только:

- `~/.config/pipewire/filter-chain.conf.d/live-music.conf` — фрагмент filter-chain; основной `pipewire.conf.d/` не трогается, `pipewire.service` **не** перезапускается. Цепочку хостит отдельный процесс `pipewire -c filter-chain.conf` (transient systemd unit `live-music-chain`, либо уже работающий `filter-chain.service`, либо setsid-процесс — по ситуации).
- `~/.config/live-music/state.json` — последние ползунки; `chain-mode` — способ запуска (для `--stop`).

`--stop` удаляет фрагмент и останавливает цепочку. Если у тебя уже работает `filter-chain.service` со своими цепочками, приложение его перезапустит (свои цепочки на секунду дёрнутся) — иначе второй инстанс дублировал бы их ноды.

## Если приложение убито (kill -9)

Цепочка живёт отдельным процессом, а не внутри GUI, поэтому `kill -9` окна её не убивает: звук **продолжает идти через твой прежний выход с эффектами**, тишины нет. Следующий запуск подключится к живой цепочке и подхватит ползунки. Полная остановка после kill -9 — `./live-music.py --stop`.

## Если что-то не так

- **Нет эффекта, звук обычный** — smart-фильтры требуют WirePlumber ≥ 0.5; проверь `./live-music.py --check` при играющей музыке (должны быть линки `effect_input.live-music-eq` → `…reverb` → выход). Fallback вручную: `pactl set-default-sink effect_input.live-music-eq`.
- **«Цепочка не поднялась»** — не хватает Calf или LV2-загрузчика PipeWire; смотри `journalctl --user -u live-music-chain`. Обычный звук при этом не тронут.
- **Тишина** — не должно случаться (fail-open); лечение — `./live-music.py --stop`, звук вернётся напрямую на выход.

## Тесты

```bash
python3 -m unittest test_live_music.py   # чистая логика: фрагмент, маппинги, парсер pw-dump
```

## Чеклист прослушивания (включи музыку в браузере)

1. Запусти приложение — звук должен стать «своим» (при amount=25% уже лёгкий реверб), оригинал поверх не слышен.
2. Подвигай любую полосу EQ (например 125 Гц ±12 дБ) — тембр меняется сразу, провалов/щёлканьев нет.
3. Amount 0% → 100% — явный рост хвоста; Room 0% → 100% — хвост длиннее/пространство больше.
4. Bypass — чистый оригинал; сними Bypass — эффекты вернулись.
5. Закрой окно штатно — звук играет дальше через тот же выход, уже без эффектов.
6. Запусти снова, двигай ползунки, убей окно `kill -9` — звук не оборвался и идёт через тот же выход (с эффектами). `./live-music.py --stop` — звук напрямую, без эффектов.
