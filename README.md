# SurvivorBench

Repeatable benchmarks for the PC version of Star Wars Jedi: Survivor. You record a route
once, and the game then flies the identical route for every measurement.

**Status: untested in the real game.** The logic passes offline tests against a fake
engine. The camera, area loading and graphics-settings readout still need a first try.

Inspired by [VIrage](https://github.com/VIrage-bench/VIrage); it shares no code with it.

## Setup (Windows)

1. Install [UE4SS v4.0.0](https://github.com/UE4SS-RE/RE-UE4SS/releases/tag/v4.0.0) into
   `<game>\SwGame\Binaries\Win64`. Then copy the files from its
   [Jedi Survivor config](https://github.com/UE4SS-RE/RE-UE4SS/tree/v4.0.0/assets/CustomGameConfigs/Star%20Wars%20Jedi%20Survivor)
   over the ones in the UE4SS folder. If the game crashes at startup, set
   `GraphicsAPI = dx11` in `UE4SS-settings.ini`.
2. Install Python 3.10 or newer.
3. Put `PresentMon-2.6.1-x64.exe` (the console version) from the
   [PresentMon release](https://github.com/GameTechDev/PresentMon/releases/tag/v2.6.1)
   next to `survivorbench.py`.
4. Run `python survivorbench.py install "C:\path\to\Jedi Survivor"`.

## Record the stress route

Use a save on Koboh with Rambler's Reach unlocked, and copy that save somewhere safe.
Clear the enemies along the way first. Set ray tracing on and turn off VSync, the frame
cap and frame generation. Aim for 2 to 3 minutes; the limit is 5.

Press **F7** to start, **F9** at the start of each new section, and **F7** to finish.

| Section | What to do | What it exposes |
|---|---|---|
| 1. Town | Run through Rambler's Reach, past the most people, turning the camera to look back across the whole town | CPU limit, ray tracing cost on the CPU |
| 2. Cantina | Go in, turn around once, come out | Loading at doorways, indoor lighting |
| 3. Wilds | Leave town and cross open Koboh in one long line at full sprint, without stopping | Traversal stutter while areas load |
| 4. Vista | Stop at a high point and pan slowly over the widest view for 10 s | GPU limit |
| 5. Return | Go straight back into town by the same path | Areas being unloaded and loaded again |

Press **F8** to preview the route. F8 again cancels. Section names can be edited in the
`# section` lines of the file in `Mods\SurvivorBench\routes`; do that before measuring,
because any edit makes the route count as a different one.

## Measure

For a true first pass, restart the game, load the save and do not walk the route. In a
terminal opened **as administrator**:

    python survivorbench.py run --label "RT on"

Switch to the game during the countdown and leave the controls alone. This makes one first
pass and three measured runs. Change **one** setting, restart, repeat, then compare:

    python survivorbench.py report results\<first> results\<second>

## Reading the report

| Port problem | Where it shows |
|---|---|
| CPU limit | High "GPU waiting" in a section, with VSync and frame cap off |
| Traversal stutter | "Hitches that repeat at the same spot" |
| Shader or first-visit stutter | First pass much worse than later runs |
| Ray tracing cost | Compare an "RT on" result with an "RT off" one |

It does not measure VRAM use, texture pop-in, crashes, or uneven animation at a steady
frame rate.

## Limits

- The flight moves Cal directly, so it includes no combat and little animation cost.
- NPCs move freely, so runs are close but not identical. Check the ± values.
- If the view is frozen or wrong, set `camera = "pawn"` in `Scripts\config.lua`.
- Use it only in this single-player game, on a save you have backed up.

## Tests

    pip install lupa
    python -m unittest discover -s tests
