import os
import stat
import glob
import sys
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt, Confirm

def run_rich_setup():
    """
    Runs the main part of the setup using the 'rich' library for a better UI.
    This function is called only after dependencies are confirmed to be installed.
    """
    console = Console()
    console.print("\nThis script will help you create your personal `.env` configuration file.")

    # --- Step 1: Create .env file ---
    env_vars = {}
    
    if os.path.exists('.env'):
        if not Confirm.ask("\n[yellow]An `.env` file already exists. Do you want to overwrite it?[/yellow]", default=False):
            console.print("\nSkipping `.env` file creation.")
            env_vars = None # Flag to skip writing the file
        else:
            console.print() # Add a newline for spacing

    if env_vars is not None:
        console.print("[bold]Please provide your Moco details:[/bold]")
        env_vars['MOCO_SUBDOMAIN'] = Prompt.ask("  Enter your Moco subdomain (e.g., 'your-company')")
        env_vars['MOCO_API_KEY'] = Prompt.ask("  Enter your Moco API Key", password=True)

        console.print("\n[bold]JIRA Configuration (supports multiple instances):[/bold]")
        jira_instances_str = Prompt.ask("  Enter short names for your JIRA instances, separated by commas (e.g., work,client_a)")
        jira_instances = [name.strip() for name in jira_instances_str.split(',') if name.strip()]
        
        jira_configs = {}
        for instance in jira_instances:
            console.print(f"\n[bold]Configuring JIRA instance: '{instance}'[/bold]")
            server = Prompt.ask(f"  Enter server URL for '{instance}' (e.g., 'https://{instance}.atlassian.net')")
            email = Prompt.ask(f"  Enter login email for '{instance}'")
            token = Prompt.ask(f"  Enter API Token for '{instance}'", password=True)
            keys = Prompt.ask(f"  Enter project keys for '{instance}', separated by commas (e.g., SYN,DEVOPS)")
            jira_configs[instance] = {
                "server": server,
                "email": email,
                "token": token,
                "keys": keys.upper()
            }

        console.print("\n[bold]Optional Configuration:[/bold]")
        env_vars['DEFAULT_TASK_NAME'] = Prompt.ask("  Enter a default task name pattern (e.g., '^CH: Main'). Leave empty to skip")
        env_vars['TASK_FILTER_REGEX'] = Prompt.ask("  Enter a regex to hide tasks from the list (e.g., '^MK:'). Leave empty to skip")
        env_vars['MIN_DURATION_MINUTES'] = Prompt.ask("  Enter a global minimum entry duration in minutes (e.g., 15). Leave empty for no minimum")
        env_vars['MAX_DURATION_MINUTES'] = Prompt.ask("  Enter a global maximum entry duration in minutes (e.g., 180 for 3 hours). Leave empty for no maximum")
        env_vars['DURATION_ROUNDING_INCREMENT'] = Prompt.ask("  Enter a duration rounding increment in hours (e.g., 0.25 for 15 mins). Leave empty for no rounding")
        env_vars['QUESTION_ORDER'] = Prompt.ask("  Enter question order (default: project,task,jira,comment,time)", default="project,task,jira,comment,time")

        # Create the .env file content
        env_content = f"""# -- Moco Configuration --
MOCO_SUBDOMAIN="{env_vars['MOCO_SUBDOMAIN']}"
MOCO_API_KEY="{env_vars['MOCO_API_KEY']}"

# -- JIRA Instance Configuration --
JIRA_INSTANCES="{','.join(jira_instances)}"

"""
        for instance, config in jira_configs.items():
            env_content += f"""# -- JIRA '{instance}' Details --
JIRA_{instance.upper()}_SERVER="{config['server']}"
JIRA_{instance.upper()}_USER_EMAIL="{config['email']}"
JIRA_{instance.upper()}_API_TOKEN="{config['token']}"
JIRA_{instance.upper()}_PROJECT_KEYS="{config['keys']}"

"""
        env_content += f"""# -- Workflow Configuration --
DEFAULT_TASK_NAME="{env_vars['DEFAULT_TASK_NAME']}"
TASK_FILTER_REGEX="{env_vars['TASK_FILTER_REGEX']}"
QUESTION_ORDER="{env_vars['QUESTION_ORDER']}"

# -- Duration Rules (in minutes) --
# Global minimum/maximum duration for a single time entry.
# Leave empty for no limit.
MIN_DURATION_MINUTES="{env_vars['MIN_DURATION_MINUTES']}"
MAX_DURATION_MINUTES="{env_vars['MAX_DURATION_MINUTES']}"

# Round duration to the nearest increment (in hours).
# e.g., 0.25 rounds to the nearest 15 minutes. Leave empty to disable.
DURATION_ROUNDING_INCREMENT="{env_vars['DURATION_ROUNDING_INCREMENT']}"

# Per-project duration rules (optional, overrides global settings).
# This must be a valid JSON string. The key should match the project display name: "Customer / Project Name".
# Example: PROJECT_DURATION_RULES='{{"Internal / Synk": {{"min": 5, "max": 120}}, "Big Client / Website Relaunch": {{"min": 15}}}}'
PROJECT_DURATION_RULES=''
"""
        try:
            with open('.env', 'w') as f:
                f.write(env_content)
            console.print("\n✅ [green]Successfully created the `.env` configuration file.[/green]")
        except IOError as e:
            console.print(f"\n❌ [red]Error: Could not write to .env file: {e}[/red]")
            sys.exit(1)

    make_scripts_executable(console)
    console.print(Panel.fit(
        "\n🎉 [bold green]Setup Complete![/bold green] 🎉\n"
        "You can now use the `start-synk.command` and `start-watcher.command` files.\n\n"
        "Prefer a window? Install the Synk desktop app with:\n"
        "  [bold]./app/build_macos_app.sh --install[/bold]\n"
        "It uses the same settings, so you won't have to enter them again."
    ))

def make_scripts_executable(console):
    """Makes .command files executable."""
    try:
        console.print("\nMaking script files executable...")
        command_files = glob.glob('*.command')
        if not command_files:
            console.print("[yellow]No `.command` files found to make executable.[/yellow]")
            return

        for file_path in command_files:
            try:
                current_permissions = os.stat(file_path).st_mode
                os.chmod(file_path, current_permissions | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                console.print(f"  ✅ [green]Made `{file_path}` executable.[/green]")
            except (IOError, OSError) as e:
                console.print(f"  ❌ [red]Could not make `{file_path}` executable: {e}[/red]")

    except Exception as e: # Catch any other unexpected errors during glob
        console.print(f"\n❌ [red]An unexpected error occurred while finding .command files: {e}[/red]")

if __name__ == "__main__":
    run_rich_setup()
