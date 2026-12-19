# Updating PulseForge

Two kinds of install exist, and code changes do **not** take effect the same way
in each. Check which one you have before following a recipe.

## Which install am I on?

```bash
# Where is the running process actually importing pulseforge FROM?
P=$(pgrep -f 'python3 -m pulseforge.launch' | head -1)
tr '\0' '\n' < /proc/$P/environ | grep -E '^PYTHONPATH'
cat /proc/$P/cmdline | tr '\0' ' '; echo
```

- **Repo checkout (dev / main PC)** — `PYTHONPATH` points at the checkout
  (e.g. `/home/snow/.openclaw/workspace/sonar-linux:`). The app imports the
  files in the working tree, so a code edit is live after a **restart**; no
  reinstall needed.
- **Installed venv (VM / other machines)** — the launcher runs
  `~/.local/share/pulseforge/venv/bin/python -m pulseforge.launch`, and
  `site-packages/pulseforge/` is a **real directory, not an editable link**.
  That copy is what runs. Pulling git alone changes **nothing**; you must
  reinstall the package into the venv (step 2 below).

`./install.sh` does a plain (non-editable) `pip install`, which is why the copy
exists. There is no `--editable` mode today.

## Update a repo-checkout install

```bash
cd /path/to/pulseforge
git pull
# Python/QML changes need a restart; web/ (HTML/CSS/JS) changes are served from
# disk, so a browser refresh is enough for those.
systemctl --user restart "$(grep -oE 'app-pulseforge@[a-f0-9]+\.service' \
  /proc/$(pgrep -f 'python3 -m pulseforge.launch' | head -1)/cgroup | head -1)"
```

Restart the **existing** unit, do not launch again: a relaunch only raises the
running window (single-instance guard) and leaves the old code serving. See the
`pulseforge-dev` skill for why.

Confirm the restart actually picked up the change by comparing the new
`MainPID`'s start time against the mtime of the file you changed:

```bash
P=$(pgrep -f 'python3 -m pulseforge.launch' | head -1)
ps -o lstart= -p "$P"                       # must be AFTER the edit
```

## Update an installed-venv install (e.g. a VM)

```bash
cd ~/pulseforge                              # the clone made by install.sh
git pull                                     # 1. get the new code

# 2. reinstall INTO THE VENV — this refreshes the copied package
./install.sh                                 # add --ai if you use AI denoise

# 3. restart the app (it may have been stopped by the reinstall)
pulseforge &                                 # or relaunch from the app menu
```

If you use AI denoise, keep the same extras flag you installed with (`--ai` /
`--all`) so `onnxruntime` is not dropped.

Sanity check after updating:

```bash
curl -s -m5 -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8765/   # 200
pactl list short sinks | grep -c pulseforge                           # 6
```

## Which branch?

- `main` — released/stable; what a fresh `git clone` gets, and what the VM
  tracks. Fast-forwards cleanly from `feature/ui-port`.
- `feature/ui-port` — the active development branch; can be ahead of `main`.

If a fix was pushed to `feature/ui-port` and your clone is on `main`, a plain
`git pull` will not see it until `main` is advanced:

```bash
# on the machine that has the commits
git push origin feature/ui-port:main
```

## Version number

`VERSION` / `pyproject.toml` are **not** bumped automatically. Bump them
deliberately when cutting a release; `git pull` alone does not change the
version string.
