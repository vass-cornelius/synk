# 🖥️ Synk App

A desktop app for Synk: the same Moco + JIRA time tracking as the command-line tool, in a native macOS window.

The app **reuses the original Synk code unchanged**. It imports `logic.py` (project sorting, task filtering, rounding, duration rules, saving to Moco and JIRA) and `track_time.py` (reading `.env` and connecting to Moco and JIRA). It also reads the same `.env` file. The CLI and the app can be used side by side.

## Features

* **Day view**: your entries for the day, a timeline, the total booked, and any gaps. Click **Fill this gap** to put that gap's start and end into the form.
* **Quick entry form**: the project and task you most likely want are preselected (★), the start time is prefilled from your last entry, and you can type the end as `1730`, `17:30` or `1.5` (hours). A live preview shows the rounded time, applies your duration rules and warns about overlaps. Press **⌘↵** to save.
* **JIRA**: tickets are verified as you type (`PROJ-123`). **Recent** (or typing `?`) lists your in-progress and recently updated tickets across all instances.
* **Week view**: all seven days at a glance. Click a day to open it.
* **Settings**: edit your Moco and JIRA credentials, defaults and duration rules in the app. Saved secrets are never shown again. Leave those fields blank to keep the current value.
* **Built-in reminder**: replaces `watcher.py` while the app is open. You get a macOS notification when your last entry ended more than *N* minutes ago. Clicking the notification brings Synk to the front.

Keyboard: `←`/`→` move between days (in the week view, between weeks), `T` jumps to today, `N` jumps to the form, `⌘↵` saves.

## Install

Each person installs Synk on their own Mac. It takes about a minute.

1. **Python 3.** Install the latest Python from [python.org](https://www.python.org/downloads/) (recommended).
   The Python 3.9 that comes with macOS's developer tools also works.
2. **Get Synk with git** (recommended over the release zip, so that `git pull` updates it later):
   ```bash
   git clone git@github.com:vass-cornelius/synk.git ~/synk
   ```
3. **Build and install the app:**
   ```bash
   cd ~/synk && ./app/build_macos_app.sh --install
   ```
   This sets up `./venv` with everything Synk needs, upgrading pip first because old pip versions can't install the app's window library. It then puts `Synk.app` in `~/Applications`.
4. **Open Synk** with ⌘-Space → *Synk*. On first launch it opens **Settings**: enter your own Moco API key and JIRA token there. If you already use the Synk CLI, the app picks up your existing `.env`.

Notes:

* **Don't copy `Synk.app` to someone else's Mac.** It runs from the `synk` folder it was built in. If that folder is moved or its Python breaks, the app shows an alert telling you to run the build script again.
* **Updating:** run `git pull` in your `synk` folder and restart Synk. Re-run `./app/build_macos_app.sh --install` when the dependencies change or you move the folder.
* **Reminders** work only while Synk is running. Minimize the window instead of closing it, or add Synk under *System Settings → General → Login Items*. Reminders come from `terminal-notifier`, an Intel program that needs Rosetta on Apple Silicon Macs. Without Rosetta, they come from *Script Editor* instead. Either way, allow notifications for that sender the first time macOS asks, or in *System Settings → Notifications*.
* **Logs** are in `app/.state/app.log`. Send that file along when you report a problem. It never contains your keys.

## Sharing Synk with colleagues

Share the **git repository** (or a release made from it), never a copy of your own folder. Your folder contains your `.env` with your API keys, your `venv`, logs, and `app/.state` (which includes a backup of `.env`). Everything Synk needs is tracked in git, and the ignore rules keep those personal files out of commits.

## Run without building

```bash
./venv/bin/python app/main.py            # native window
./venv/bin/python app/main.py --browser  # in your default browser
```

## How it works

```
app/
├── main.py           # starts the local server and opens the native window (pywebview)
├── server.py         # small JSON API on 127.0.0.1, protected by a random token for each launch
├── service.py        # wraps logic.TimeTracker and track_time.setup_clients; reminder; .env editor
├── static/           # the UI (HTML/CSS/JS, no build step)
├── tools/make_icon.py
├── build_macos_app.sh
└── tests/            # ./venv/bin/python -m pytest app/tests
```

The app keeps its own files in `app/.state/` (ignored by git): reminder preferences, a backup of `.env` from before your last settings change, and `app.log`.
