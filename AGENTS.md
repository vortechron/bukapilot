# Bukapilot for the Proton X50 FL

Guide for every coding agent (Claude Code, Codex). `AGENT.md` is Kommu's own map of the KA2
device: boot chain, processes, paths. Read it for anything about the device itself.

## What this branch is

- `release_2_x50_fl` is Kommu's official `release_2` (bukapilot 10.1.1, openpilot 0.10.3,
  device OS 12.0.1) plus the follow feel for the X50 FL.
- Kommu tells v10.0.5 users to pick `beta`. That is only the first step. Their updaters go
  `beta` -> `staging` -> `release_2` by themselves, so `release_2` is the real target.
- The follow feel applies only to `CAR.PROTON_S70`, which covers the X50 FL and the S70. They see
  the car ahead with the camera only. The other Protons plan and drive as Kommu ships them.
- Two small fixes reach the other Protons too. A gap bar value that is not a bar no longer counts as
  a button press. The logged `actuatorsOutput.accel` is right on every frame.
- **Not driven yet.** All numbers here come from a pretend car on the Mac.

## Git cannot merge a new Kommu release

Kommu starts every release branch without history. `release_2` has no common commit with
`pre_release_2`, `staging`, `beta` or `release_ka2`.

- When Kommu ships a new release, branch from it and carry the work over by hand.
  `git diff upstream/release_2 release_2_x50_fl` shows all of it. Then run every check below.
- Never merge or cherry-pick from the old branch `release_ka2_x50_fl` (v10.0.5). The old tuning
  notes stay in that branch's `AGENTS.md`.

## Rules

- Stay out of `panda/`, `system/hardware/`, `/system/` and anything about firmware or flashing.
- Run tests on the Mac. Never on the dongle, never in a container.
- The dongle's tmux uses backtick as its prefix. Detach with backtick, then `d`. `Ctrl+C` or
  `exit` in there stops the running bukapilot.
- A deploy is four steps: tests on the Mac, `git push`, `git pull origin release_2_x50_fl` on the
  dongle, `sudo reboot`. Everything changed here is Python, and `release_2` ships `prebuilt`, so
  nothing is compiled.
- Before a push, run `git status --short` and `git log --oneline -3` on the dongle, so edits made
  there are not lost.
- For the first move from v10.0.5 to this branch, follow `docs/agents/dongle-update.md`.
- When `ssh dongle` fails, read `~/Projects/bukapilot/docs/agents/dongle-access.md`.

## Where the follow feel lives

| File | What it does |
|---|---|
| `selfdrive/controls/lib/close_follow.py` | All follow numbers, the gap per bar, the catch-up rule, the camera lead filter and its memory |
| `selfdrive/controls/lib/longitudinal_mpc_lib/long_mpc.py` | Feeds those numbers to the solver, and brakes along with the lead |
| `selfdrive/controls/lib/longitudinal_planner.py` | Plans from the real speed, makes up for braking that would come too late, decides when the soft stop may start, lets the car use gas behind a lead |
| `selfdrive/controls/lib/longcontrol.py` | Compares the car with the request from 0.6 s ago, drops the gas learned on a climb when it brakes, soft end of a stop |
| `opendbc_repo/opendbc/car/proton/carcontroller.py` | Holds back tiny brake requests, keeps the car's own hard braking as a floor, RESUME delay per bar |
| `opendbc_repo/opendbc/car/proton/carstate.py` | Ignores gap bar values that are not a bar |
| `opendbc_repo/opendbc/car/proton/interface.py` | `kiV` 0.4 and `vEgoStopping` 0.3 |
| `selfdrive/controls/conditional_experimental_mode.py` | Bar 1 never switches to experimental mode. Bars 2 and 3 only when the KommuApp switch is on |

Kommu's extra brake for a fast closing speed (`DANGER_*` in the planner, strength `BrakeMagGain`)
does nothing on this car. The solver costs in `close_follow.py` do that job. Other Protons keep it.

## Gaps

`t_follow` and `stop_distance` are in `get_follow_gap`. The car comes to rest about 2 m closer than
`stop_distance`. Gaps are averages in the pretend car, camera noise on.

| Bar | `t_follow` / `stop_distance` | 30 km/h | 50 km/h | 90 km/h | Standing | RESUME after |
|---|---|---|---|---|---|---|
| 1 | 0.80 s / 5.5 m | 12.0 m | 16.9 m | 25.9 m | 3.3 m | 0.5 s |
| 2 | 0.95 s / 6.2 m | 13.9 m | 19.7 m | 30.3 m | 4.3 m | 1.5 s |
| 3 | 1.18 s / 7.2 m | 16.8 m | 24.0 m | 37.1 m | 5.8 m | 3.1 s |
| Kommu bar 1 | 1.25 s / 7.0 m | 17.0 m | 24.4 m | 38.2 m | 4.9 m | 3.4 s |
| Old branch bar 1 | 0.81 s / 4.0 m | 10.8 m | 16.0 m | 25.9 m | 1.5 m | 0.5 s |

## Results in the pretend car, bar 1

`tune_all.py`, normal and slow car, 3 noise seeds.

| | Kommu | Old branch | This branch |
|---|---|---|---|
| Brake taps a minute, steady road | 13.9 | 27.4 | 7.3 |
| Brake presses in a city drive | 4.1 | 7.8 | 3.9 |
| Hardest brake in a traffic jam, mean / worst (m/s²) | 1.72 / 2.56 | 2.12 / 2.73 | 1.52 / 2.31 |
| Hardest brake, close cut-in | 1.50 | 2.24 | 1.29 |
| Hardest brake, lead taps three times | 1.43 | 1.68 | 2.05 |
| Smallest gap at a jam stop | 3.3 m | 0.3 m | 3.0 m |
| Lowest gap, lead stops from 90 km/h at 3 m/s² | hit | hit | 1.9 m |
| Lowest gap, car cuts in during a jam, then stops | hit | hit | 1.6 m |
| Moves off after the lead does | 2.0 s | 2.9 s | 1.9 s |
| Most extra gap while the lead pulls away | 6.3 m | 9.8 m | 8.2 m |
| Closed up again after a pull-away | 4.0 s | 7.3 s | 7.5 s |
| Gap error on a 3 percent hill | 21 m | 5.7 m | 4.1 m |
| Slowing in the last moment of a stop, 8 cars (m/s²) | 0.94 | 1.14 | 0.50 |

`danger/`, 12,680 hard cases: Kommu hits in 2,796, this branch in 2,077. In 68 of those Kommu stops in
time.

Known weak spots:

- **Emergency stops in town.** The shorter gap leaves less room. Speed at the hit in km/h, bar 1,
  normal car, without the car's own emergency brake:

  | Lead brakes at | Speed | Kommu | This branch |
  |---|---|---|---|
  | 4 m/s² | 50 / 65 / 79 / 90 | 5 / 20 / 29 / 31 | 13 / 22 / 23 / 24 |
  | 5 m/s² | 40 / 50 / 65 / 79 / 90 | stops / 17 / 29 / 40 / 44 | 12 / 22 / 32 / 34 / 35 |

- Several quick brake taps by the lead are felt more than with Kommu's longer gap.
- It closes up about as fast as the old branch, slower than Kommu's. A faster catch-up leaves less
  room when the lead brakes again.
- A cut-in that closes at 16 km/h or more can get about 0.35 m/s² more brake than with Kommu's. It
  keeps about 1 m more room.
- A lead that turns off is remembered for up to 1.5 s, so the car slows about 1 s longer than Kommu's.
- When the camera loses the lead for half a second at a time, both versions can still touch it.
- Standing 7 to 9 m or more behind a stopped car, bar 1 keeps pressing RESUME to close up. The old
  branch already did that from 5 m. Watch it on the road.

## Tuning rules

1. The pedal answers late. Kommu uses 0.6 s for this car. A correction that compares the car with the
   newest request always sees "too little brake" and adds more. Going back to that turns the hardest
   brake behind three quick taps from 2.0 into 2.7 m/s².
2. One score board is not enough. `tune_all.py` measures comfort, `danger/` measures hits. The first
   tune won on comfort and still hit cars that Kommu stops for: a lead that blinks, a stopped car seen
   late, and a stopped car approached at walking speed.
3. A score board needs several slow-downs in a row and a close cut-in. Single clean stops looked
   perfect with a tune that braked at 3 m/s² in city traffic.
4. Check on at least the normal, slow, weak brake and strong brake cars. Nothing is fitted to real
   drive logs.
5. Change one number at a time.
6. Do not weaken `CRUISE_MIN_ACCEL`. The navigation slow-down counts on 1.25 m/s², and the "driver
   not attentive" stop uses it.
7. Tried and rejected with measurements:
   - danger cost 400 instead of 1000 in town: 581 hits in `jamcut` instead of 503
   - danger share 0.75 instead of 0.85 on the highway: 87 cut-in hits instead of 58
   - not braking along with the lead: peaks in the city and in jams 11 to 24 percent harder, and a hit
     in the 90 km/h stop above
   - `CATCH_UP_GAP_COST` 8 instead of 6: closes up 1 s sooner, 129 hits in `chase` instead of 119. With
     4 it is 105, but closing up takes 9.1 s, longer than on the old branch
   - smoothing the brake pedal itself: late
   - `vEgoStopping` 0.5: moves off 0.2 to 0.5 s later. 0.2: bar 3 crawls for seconds
   - a soft stop that may switch off again: hits on a steep downhill

## Tests

```bash
cd ~/Projects/bukapilot-release2
.venv/bin/python -m pytest -n 4 -p no:cacheprovider \
  selfdrive/controls/tests/test_close_follow.py opendbc_repo/opendbc/car/proton/tests
.venv/bin/python -m ruff check selfdrive/controls/lib/{close_follow,longcontrol}.py \
  selfdrive/controls/tests/test_close_follow.py opendbc_repo/opendbc/car/proton/{carcontroller,carstate,interface}.py \
  opendbc_repo/opendbc/car/proton/tests
```

- The Mac needs its own copies of the compiled modules. `build/native-macos/setup_native.py` makes
  them. `build/` and `.venv/` are not in git, so a fresh checkout has to build them again.
- These already fail on Kommu's own `release_2`, so they are not caused by this branch: "NaN
  recovery" in `test_longitudinal.py`, `test_leads.py` on a Mac, five `test_jerk_limits` cars, the
  Chery Tiggo 8 Pro in two car test files, and the two `test_fwd_*` tests of the Proton safety code.
  The six 10 m/s cases of `test_following_distance.py` fail too, except on a busy Mac. They drive a
  Honda, and Kommu's extra brake holds for 0.2 s of real time while the test runs much faster.

The pretend car is in `build/native-macos/` (`world.py`, `bench.py`). `danger/results/` holds Kommu's
numbers (`kommu`) and this version's (`first`):

```bash
cd ~/Projects/bukapilot-release2/build/native-macos
../../.venv/bin/python tune_all.py ../.. nominal,slow 3 ""   # comfort, 2 minutes
../../.venv/bin/python danger/grids.py now ../..             # hits, 9 minutes
../../.venv/bin/python danger/cmpall.py first now            # compares both with Kommu
../../.venv/bin/python danger/mutate.py 8                    # breaks one part at a time, lists what the tests miss
```

## After the first drives

Read one full log (`rlog`) before any new tuning. It settles what the pretend car only assumes:

- `sendcan` `ACC_CMD` against `carState.aEgo`: the real pedal delay and strength.
- `BRAKE_PRESSURE` and the brake lamp against small commands: does one step light the lamp?
- `radarState.leadOne` against `modelV2.leadsV3`: real camera noise and lost leads.
- The car's own `ACC_CMD` on the camera bus: how often it brakes harder than -30.
