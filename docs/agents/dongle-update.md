# Moving the dongle from v10.0.5 to this branch

Do this once, parked, with the owner in the car. After it, use the normal four-step deploy.
Written on 2026-12-30 from Kommu's code. **None of these steps has been run on the dongle yet.**

## Why it takes several steps

- The dongle runs OS 11.3.2. This branch needs OS 12.0.1. Kommu's updaters install it on the way:
  `beta` (11.3.2) -> `staging` (12.0.0) -> `release_2` (12.0.1).
- Those updaters only look for branches on the git remote called `origin`. The owner's fork has no
  `beta`, `staging` or `release_2`, so `origin` has to be Kommu's repository for this part.
- The two OS downloads are 0.9 GB and 0.7 GB, plus the code. Use home Wi-Fi if the car reaches it.

Do not check out this branch straight from v10.0.5. The start script would then download and swap
the OS by itself at the next start, with nothing on Kommu's side tested first.

## How the updater behaves

- It runs only with the **ignition off**. Turning the ignition on stops it. Turning it off again
  starts it fresh, and an update that was ready has to be downloaded again.
- One minute after it starts it checks and downloads. After that it looks every 90 minutes, or 5
  minutes after a failure.
- Choosing a branch in KommuApp only checks. The download starts when the app asks for it.
- On `staging` and `release_2` the dongle powers itself off after **30 minutes** with the ignition
  off. On v10.0.5 and `beta` it is 30 hours. `DisablePowerDown` stops that, see step 1.
- After a download, the start script installs it at the next start. It skips the install when
  anything in `/data/openpilot/.git` changed after the download began. So run no git command there
  between the download and the restart, not even `git status`.

## 1. Look before touching anything

```bash
ssh dongle
cd /data/openpilot
git remote -v; git status --short; git log --oneline -3; git stash list
cat /VERSION; df -h /data; cat /data/params/d/DisableUpdates /data/params/d/DisablePowerDown 2>/dev/null
```

- Save any local edits first: `git diff > /data/dongle-local.patch`, then copy it to the Mac.
- `DisableUpdates` must not be `1`, or the updater stops at once.
- Keep the dongle on during the long downloads: `echo -n 1 > /data/params/d/DisablePowerDown`.
  This setting stays after a restart and drains the car battery, so step 3 puts it back.

## 2. Follow Kommu's path

Set the remote before the updater downloads anything:

```bash
git remote set-url origin https://github.com/kommuai/bukapilot.git
```

1. Ignition off. Keep the dongle powered. Losing power while the OS is written or swapped is the
   real danger, and the swap happens during the restart.
2. In KommuApp, set `target_branch` to `beta`, check, then download.
3. When the app says the update is ready, install it from the app with the ignition still off.
4. Repeat check, download and install. `beta` moves on to `staging`, and `staging` to `release_2`,
   without choosing a branch again. Each of these two brings a new OS, so that restart takes longer
   and may restart twice.
5. Done when `cat /VERSION` prints `12.0.1` and `common/version.h` says `10.1.1-release`.

If `ssh dongle` now says the host key changed, the new OS brought its own key. Follow
`~/Projects/bukapilot/docs/agents/dongle-access.md` before trusting it.

Check that Kommu's version starts, shows the road and engages. Then a later problem is ours, not theirs.

## 3. Switch to this branch

It has to be on the fork first (`git push`, only when the owner asks). The first push sends all of
Kommu's files too, about 500 MB before packing.

```bash
cd /data/openpilot
git remote set-url origin https://github.com/vortechron/bukapilot
git fetch origin release_2_x50_fl
git checkout -B release_2_x50_fl FETCH_HEAD
echo -n 0 > /data/params/d/DisablePowerDown
sudo reboot
```

- Later deploys: `git pull origin release_2_x50_fl`. A plain `git pull` fails, because this checkout
  has no upstream branch.
- The updater follows the branch that is checked out. With `origin` on the fork it downloads later
  pushes by itself while the ignition is off, and installs them at the next start.
- "This branch is not tested" at startup is normal for any branch that is not Kommu's.
- In KommuApp, keep "Conditional Experimental Mode" off. When it is on, bars 2 and 3 may switch to
  the camera model's own speed control.

## 4. First drive

Quiet road, dry, bar 2 first, foot over the brake.

1. Steady follow at 50 km/h, then 90 km/h. Is the gap right? Do the brake lamps stay off?
2. Lead slows gently, then goes again.
3. Three stop-and-go rounds in light traffic. Then bar 1.
4. Standing well back from a stopped car: does it creep up calmly?

Then pull one `rlog` from `/data/media/0/realdata/`. `AGENTS.md` lists what to read in it.

## Going back

Use Kommu's own branch. It runs on the same OS.

```bash
cd /data/openpilot
git remote set-url origin https://github.com/kommuai/bukapilot.git
git fetch origin release_2 && git checkout -B release_2 FETCH_HEAD && sudo reboot
```

Do not check out the old `release_ka2_x50_fl` on the new OS. It expects 11.3.2, and its updater
would try to write the old OS back. Nobody has tested that.
