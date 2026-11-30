# 🚀 Synk

A lightning-fast command-line tool for tracking your time in Moco and JIRA. Spend less time logging, more time working.

## What is this?

Synk is a Python-based, beautiful and clear command-line interface that asks you a series of questions in your terminal 
and uses your answers to create time entries in Moco and log work in JIRA simultaneously. It's designed to be efficient, 
smart, and straightforward to use.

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

## Getting Started (Easy Method)

Follow these simple steps to get Synk up and running.

### Step 1: Install Python

Synk is a Python script, so you need Python installed. On macOS, it's likely already there.

1.  Open the **Terminal** app.
2.  Type `python3 --version` and press Enter.
3.  If you see a version number (like `Python 3.9.6`), you're all set! If not, download and install the latest version of Python from the [official Python website](https://www.python.org/downloads/).

### Step 2: Download Synk

1.  Go to the [latest Synk release page](https://github.com/vass-cornelius/synk/releases/latest).
2.  Under the "Assets" section, download either the `.zip` or `.tar.gz` file.
3.  Find the downloaded file in your Downloads folder and double-click it to unzip it. You will now have a `synk-<version>` folder.

### Step 3: Run the Installer

The installer will check for dependencies, help you create your configuration file, and make the scripts ready to use.

1.  Open the **Terminal** app.
2.  Type `cd ` (with a space after `cd`).
3.  Drag the `synk-<version>` folder you unzipped and drop it directly onto the Terminal window. The path to the folder will appear.
4.  Press **Enter**. Your terminal is now inside the Synk folder.
5.  Run the installer with this command:
    ```bash
    python3 install.py
    ```
6.  The installer will guide you through the rest of the setup.

## How to Run Synk

After running the installer, you can start using Synk by double-clicking the command files in the `synk-main` folder:

* **`start-synk.command`**: Opens a new terminal window and starts the interactive time tracker.
* **`start-watcher.command`**: Silently starts the background reminder process.
* **`stop-watcher.command`**: Stops the background reminder process.

Alternatively, you can run the following in your terminal (inside the installation folder):
```bash
./venv/bin/python track_time.py
```

Or: press CMD+Spacebar and type `start-synk`.

## Desktop App

Prefer a window over the terminal? Synk also comes as a macOS app. It uses the same `.env` and the same logic as the command-line tool, and adds a day timeline, a week view, in-app settings and a built-in reminder.

Build and install it from your Synk folder:
```bash
./app/build_macos_app.sh --install
```

Then press CMD+Spacebar and type `Synk`. Every colleague builds the app on their own Mac. See [app/README.md](app/README.md) for details, updating, and how to share Synk safely.

---

## Manual Installation (Advanced)

If you prefer to set things up manually, follow these steps instead of running the `install.py` script.

1. **Create a Virtual Environment**: This creates a safe, isolated environment for Synk's dependencies and avoids conflicts with your system's Python.
    ```bash
    python3 -m venv venv
    ```
2.  **Activate the Virtual Environment**: You must activate the environment before installing packages.:
    ```bash
    source venv/bin/activate
    ```
    _Your terminal prompt should now show (venv) at the beginning._
3.  **Install Dependencies**: Install all the required packages inside the active environment.
    ```bash
    pip install -r requirements.txt
    ```
    _Once you're done, you can leave the virtual environment by typing `deactivate`._
4.  **Create Configuration File**:
    * Rename the .env.example file to .env.
    * Open the `.env` file and fill in your Moco and JIRA credentials. Pay close attention to the new multi-JIRA format.
6.  **Make Scripts Executeable**:
    ```bash
    chmod +x *.command
    ```
