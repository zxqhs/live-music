# live-music

A 10-band equalizer and reverb for all system sound. PipeWire inserts the chain
(WirePlumber smart filters) in front of the chosen output, so the effect is heard in
every application and the sliders act immediately — no audio restart.

```
any application → 10 × bq_peaking (31 Hz … 16 kHz, ±12 dB) → Calf Reverb → output
```

The application has no DSP of its own: it writes a filter-chain config and changes the
parameters of the running chain through `pw-cli` / `pw-metadata`. The default output is
not changed.

## Requirements

- PipeWire and WirePlumber ≥ 0.5 (smart filters were added in it).
- The packages `gtk4`, `json-glib`, `calf`, plus `gcc` and `make` to build:

```
sudo pacman -S --needed gtk4 json-glib calf gcc make
```

Calf Reverb is taken from `/usr/lib/lv2/calf.lv2/Reverb.ttl` — the `calf` package
installs it.

## Build and run

```
make
./live-music
```

The window has a ten-band equalizer with vertical sliders (the dB value on top, the
frequency below, a 0 dB mark), labelled Bass, Mids and Treble under their bands. Below
it, under a **Reverb (echo)** heading, are two sliders — **Effect strength** and
**Room size** — each showing its value. A **Turn effects off** switch and a **Stop and
close** button sit at the bottom. **Stop and close** and closing the window stop the
chain and save the slider positions.

Service modes:

```
./live-music --check                  # what the system sees: output, chain, values, bypass
./live-music --stop                   # stop the chain and remove the config
./live-music --print-fragment OUTPUT # print the chain config for the given output
make test                             # checks without PipeWire
```

## Files the application writes

- `~/.config/pipewire/filter-chain.conf.d/live-music.conf` — the chain config, created
  on start and removed on stop. Other PipeWire configs are left untouched.
- `~/.config/live-music/state.json` — the slider positions.

The chain is hosted by a separate PipeWire process: the temporary unit `live-music-chain`
or the already running `filter-chain.service`. A second instance of the latter would
duplicate its nodes, so on start it is restarted.

## If the application is killed

The chain lives not in the window but in a separate process: after `kill -9` the sound
keeps going with the effects. To remove them, run `./live-music --stop`; the sound returns
to the previous output directly.
