# 🚀 Synk

A lightning-fast macOS app and command-line tool for tracking your time in Moco and JIRA. Spend less time logging, more time working.

## What is this?

Synk creates time entries in Moco and logs work in JIRA at the same time, from one quick entry. It's designed to be
efficient, smart, and straightforward to use. You can use it in two ways, side by side:

* **Desktop app**: a macOS window with a day timeline, a week view, in-app settings and a built-in reminder.
* **Command-line tool**: a clear, interactive terminal tool that asks you a few questions and books your answers.

## Highlights

* **MOCO Integration**: Automatically fetches and filters your active, assigned MOCO projects and tasks.
* **JIRA Integration**: Validates JIRA ticket numbers and adds worklogs automatically.
* **Continuous Tracking**: The "last" command automatically uses the end time of your previous entry as the start time for the next.
* **Smart Project Sorting**: Automatically sorts projects based on your recent tracking behavior.
* **Configurable Default Task**: Set a default task (e.g., "CH: Main") to make your most common entries even faster.
* **Task filtering**: Hide tasks that you don't want to track.
* **Automatic rounding**: Rounds the time to the nearest Xx minutes (15 by default) to avoid unnecessary worklogs.
* **Per-project duration rules**: Set a maximum duration for each project to avoid overtime.
* **Looping**: Add multiple entries for a day without restarting the tool.
* **Reminder**: Set a reminder to automatically remind you to log time, if you haven't done so in the last X minutes or hours.

### Example: Overview of daily tracked time

The following table shows the daily tracked time for the week of April 1, 2026.
It will automatically update every time you add a new time-booking entry.
The total time booked for the day is also shown at the bottom.

🗓️ Entries for Wednesday, 2026-04-01:

| Time            | Project   | Task     | Description                                     |
| --------------- |-----------| -------- |-------------------------------------------------|
| 09:00 - 09:15   | Project A | CH: Main | Daily                                           |
| 09:15 - 09:30   | Project A | CH: Main | Feedback PRs                                    |
| 09:30 - 10:00   | Project A | CH: Main | ACS / Versand Sondermailing                     |
| 10:00 - 12:00   | Project A | CH: Main | JIRA-815 / PageFlow-Integration Header-Template |
| 12:30 - 14:00   | Project A | CH: Main | JIRA-815 / PageFlow-Integration Header-Template |
| 14:00 - 15:00   | Project A | CH: Main | Check PRs and Redeploy QA                       |
| 15:00 - 15:30   | Project C | CH: Main | JIRA-10073 Implement Base logic                 |
| 15:30 - 16:00   | Project D | CH: Main | Feedback Newsletter 04/2026                     |
| 16:00 - 16:30   | Project C | CH: Main | JIRA-9801 fix input logic                       |
| 16:30 - 16:45   | Project C | CH: Main | JIRA-9613 update pr and re-deploy to DEV        |

Total time booked: **_07:15_** 

## Install

Synk runs on macOS. Each person installs it on their own Mac, which takes about two minutes.

### Step 1: Install Python

Synk needs Python 3.9 or newer. Install the latest Python from the [official Python website](https://www.python.org/downloads/) (recommended).

To check whether you already have it, open the **Terminal** app and run `python3 --version`. If you see a version number of 3.9 or higher, you're all set. If macOS offers to install the "command line developer tools" instead, you can accept: they include Python 3.9, which works too.

### Step 2: Get Synk

Get Synk with git (recommended), so you can update it later with `git pull`:
```bash
git clone https://github.com/vass-cornelius/synk.git ~/synk
```

This puts Synk in a folder called `synk` in your home folder.

<details>
<summary>No git? Download a release instead</summary>

1.  Go to the [latest Synk release page](https://github.com/vass-cornelius/synk/releases/latest).
2.  Under "Assets", download the `.zip` file and double-click it in your Downloads folder. You now have a `synk-<version>` folder. Move it somewhere permanent (for example your home folder) before you continue: Synk runs from that folder.
3.  In Terminal, type `cd ` (with a space), drag the folder onto the Terminal window and press **Enter**. Then run the command from Step 3 without the `cd ~/synk &&` part.

</details>

### Step 3: Install the app or the terminal tool

**Option A: Desktop app and terminal tool (recommended)**

```bash
cd ~/synk && ./app/build_macos_app.sh --install
```

This sets up everything Synk needs and puts `Synk.app` in `~/Applications`. Open it with CMD+Spacebar → *Synk*. On first launch it opens **Settings**, where you enter your Moco API key and JIRA token.

The app stores your settings in the `.env` file in your `synk` folder. The terminal tool reads the same file, so after this step both work. See [app/README.md](app/README.md) for the app's features, reminders and troubleshooting.

**Option B: Terminal tool only**

```bash
cd ~/synk && python3 install.py
```

The installer sets up Synk's dependencies, asks for your Moco and JIRA details to create the `.env` file, and makes the start scripts ready to use. You can add the app later with Option A: it keeps your `.env`.

## How to Run Synk

**Desktop app:** press CMD+Spacebar and type `Synk`.

**Terminal:** double-click one of these files in your `synk` folder:

* **`start-synk.command`**: opens a new terminal window and starts the interactive time tracker.
* **`start-watcher.command`**: silently starts the background reminder process.
* **`stop-watcher.command`**: stops the background reminder process.

Or press CMD+Spacebar and type `start-synk`. You can also run it in Terminal, inside your `synk` folder:
```bash
./venv/bin/python track_time.py
```

When asked for a date, press Enter for today, type `-1` for yesterday, `-2` for two days ago and so on (up to `-7`), or enter a date as `YYYY-MM-DD`.

Add `-t` to see today's entries (`-t1` for yesterday) or `-w` for this week (`-w1` for last week).

**Reminders:** the app has a built-in reminder, so you don't need the watcher while the app is open. Reminders use `terminal-notifier`, an Intel program that needs Rosetta on Apple Silicon Macs. The app falls back to *Script Editor* notifications without Rosetta; the watcher doesn't.

## Updating

If you installed with git:
```bash
cd ~/synk && git pull
```

Then run your install command from Step 3 again and restart Synk. Re-running is safe: the app build never touches your `.env`, and `install.py` asks before overwriting it (answer No to keep it).

If you downloaded a release, download the new one, copy your `.env` file from the old folder into the new one, and run your install command from Step 3 in the new folder.

---

## Manual Installation (Advanced)

If you prefer to set things up manually, follow these steps inside your `synk` folder instead of running `install.py`.

1.  **Create a virtual environment**: this keeps Synk's dependencies separate from your system's Python.
    ```bash
    python3 -m venv venv
    ```
2.  **Activate the virtual environment**: you must do this before installing packages.
    ```bash
    source venv/bin/activate
    ```
    _Your terminal prompt now shows (venv) at the beginning._
3.  **Install dependencies**: update pip first, because old pip versions can fail to install some packages.
    ```bash
    pip install --upgrade pip
    pip install -r requirements.txt
    ```
    _Once you're done, you can leave the virtual environment by typing `deactivate`._
4.  **Create the configuration file**: copy the example and fill in your Moco and JIRA details.
    ```bash
    cp .env.example .env
    ```
    Each JIRA instance listed in `JIRA_INSTANCES` needs its own four settings, named after the instance in capitals. For example, `JIRA_INSTANCES="work"` needs `JIRA_WORK_SERVER`, `JIRA_WORK_USER_EMAIL`, `JIRA_WORK_API_TOKEN` and `JIRA_WORK_PROJECT_KEYS`.
5.  **Make the scripts executable**:
    ```bash
    chmod +x *.command
    ```
