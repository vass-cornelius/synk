# --- IMPORTS ---
import os
import re
import sys
import json
import argparse
from datetime import date, datetime, timedelta

# --- Rich and other library imports ---
import requests
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt, Confirm
from rich.text import Text
from rich.table import Table

import connectors
from logic import TimeTracker, SynkError, parse_and_validate_time_input, parse_work_date_input, MAX_DAYS_BACK, format_hours, split_planned_projects, over_plan_hours

# --- WORKFLOW STEP FUNCTIONS ---
def display_daily_entries(console, activities):
    """Fetches and displays all entries for a given date."""
    if not activities:
        console.print("  [grey53]No entries found for this date.[/grey53]")
        return

    table = Table(show_header=True, header_style="bold magenta", border_style="dim")
    table.add_column("Time", style="cyan", width=15)
    table.add_column("Project")
    table.add_column("Task")
    table.add_column("Description", no_wrap=False)

    total_seconds = 0
    for activity in activities:
        description = activity.get("description", "")
        match = re.search(r'\((\d{4})-(\d{4})\)', description)
        time_str = ""
        if match:
            start, end = match.groups()
            time_str = f"{start[:2]}:{start[2:]} - {end[:2]}:{end[2:]}"
        
        project_name = activity.get('project', {}).get('name', 'N/A')
        
        hours = activity.get('hours', 0)
        total_seconds += hours * 3600
        task_name = activity.get('task', {}).get('name', 'N/A').split('|')[0].strip()
        
        # Remove the time part from the description for cleaner display
        desc_display = re.sub(r'\s*\(\d{4}-\d{4}\)$', '', description).strip()

        table.add_row(time_str, project_name, task_name, desc_display)
    
    console.print(table)

    total_hours = int(total_seconds // 3600)
    total_minutes = int((total_seconds % 3600) // 60)
    console.print(f"\n[bold]Total time booked: {total_hours:02d}:{total_minutes:02d}[/bold]")


def project_hours_note(hours, day_label):
    """Returns ' (planned today: 4:00 / booked today: 1:30)' for a project, or '' if it has neither."""
    if not hours or not (hours.get('planned') or hours.get('booked')):
        return ""
    return (f" [grey53](planned {day_label}: {format_hours(hours.get('planned', 0))}"
            f" / booked {day_label}: {format_hours(hours.get('booked', 0))})[/grey53]")

def fetch_day_hours(console, tracker, work_date, daily_entries):
    """Planned vs booked hours per project; planning is optional, so errors only warn."""
    try:
        with console.status("[yellow]Fetching planning...[/yellow]"):
            return tracker.get_day_hours_by_project(work_date, daily_entries)
    except SynkError as e:
        console.print(f"  [yellow]Could not load Moco planning, showing projects without it: {e}[/yellow]")
        return {}

def hide_unplanned_projects(console, tracker, work_date, projects, default_project):
    """Applies the HIDE_UNPLANNED_PROJECTS setting; on any planning error all projects are kept."""
    try:
        with console.status("[yellow]Fetching this week's planning...[/yellow]"):
            planned_ids = tracker.get_week_planned_project_ids(work_date)
    except SynkError as e:
        console.print(f"  [yellow]Could not load Moco planning, showing all projects: {e}[/yellow]")
        return projects, default_project
    return split_planned_projects(projects, default_project, planned_ids)

def over_plan_note(project, duration_hours, day_hours, day_label):
    """A gentle note if this entry books more on the project than planned for the day, else ''."""
    hours = day_hours.get(project['id']) or {}
    over = over_plan_hours(hours.get('planned', 0), hours.get('booked', 0), duration_hours)
    if not over:
        return ""
    total = hours.get('booked', 0) + duration_hours
    return (f"💡 [yellow]This brings {project['name']} to {format_hours(total)} {day_label}, "
            f"{format_hours(over)} more than the {format_hours(hours['planned'])} planned.[/yellow]")

def ask_for_project(console, assigned_projects, default_project, day_hours=None, day_label="today",
                    all_projects=None, all_default=None):
    """
    Asks the user to select a project from a list.
    If all_projects is longer than assigned_projects (unplanned projects hidden), 'a' shows them all.
    """
    day_hours = day_hours or {}
    hidden_count = len(all_projects) - len(assigned_projects) if all_projects else 0

    project_prompt = Text("\n▶️ ", style="cyan", end="")
    project_prompt.append("What project did you work on?", style="bold")
    if default_project:
        default_project = assigned_projects[0]
        customer_name = default_project.get('customer', {}).get('name', 'No Customer')
        project_name = default_project['name']
        project_prompt.append(f" (empty for last used: {customer_name} / {project_name})")

    console.print(project_prompt)
    last_customer = None
    for i, p in enumerate(assigned_projects):
        customer = p.get('customer', {}).get('name', 'No Customer')
        # Add a newline if the customer is different from the last one
        if last_customer is not None and customer != last_customer:
            console.print(f"-")
        console.print(f"  [magenta][{i+1:>2}][/magenta] {customer} / {p['name']}{project_hours_note(day_hours.get(p['id']), day_label)}")
        last_customer = customer
    if hidden_count:
        console.print(f"-\n  [magenta][ a][/magenta] [grey53]Show all projects ({hidden_count} not planned this week)[/grey53]")
    
    while True:
        try:
            choice_input = Prompt.ask("[bold]Project number[/bold]")
            if hidden_count and choice_input.strip().lower() == "a":
                return ask_for_project(console, all_projects, all_default, day_hours, day_label)
            if default_project and not choice_input:
                selected_project_data = assigned_projects[0]
                customer = selected_project_data.get('customer', {}).get('name', 'No Customer')
                project_name = selected_project_data['name']
                console.print(f"  ✅ Defaulting to: [bright_magenta]{customer} / {project_name}[/bright_magenta]")
                return selected_project_data

            proj_choice = int(choice_input) - 1
            if 0 <= proj_choice < len(assigned_projects):
                return assigned_projects[proj_choice]
            else:
                console.print("  [red]Choice out of range. Try again.[/red]")
        except ValueError:
            console.print("  [red]Please enter a valid number.[/red]")

def ask_for_task(console, tasks_display, default_task):
    """Asks the user to select a task from a list."""
    task_prompt = Text("\n▶️ ", style="cyan", end="")
    task_prompt.append("What task did you work on?", style="bold")
    if default_task:
        task_prompt.append(f" (empty for '{default_task['display_name']}')")
    
    console.print(task_prompt)
    for i, t in enumerate(tasks_display):
        console.print(f"  [magenta][{i+1:>2}][/magenta] {t['display_name']}")
    
    while True:
        choice_input = Prompt.ask("[bold]Task number[/bold]")
        if default_task and not choice_input:
            console.print(f"  ✅ Defaulting to: [bright_magenta]{default_task['display_name']}[/bright_magenta]")
            return default_task
        try:
            choice = int(choice_input) - 1
            if 0 <= choice < len(tasks_display):
                return tasks_display[choice]
            else:
                console.print("  [red]Choice out of range. Try again.[/red]")
        except ValueError:
            console.print("  [red]Invalid input. Please enter a number.[/red]")

def ask_for_connector_field(console, connector, field, project=None):
    """
    Asks for one value a connector needs (e.g. a JIRA ticket). '?' lists values to pick from, if the
    connector has some; a value the connector can check is looked up and confirmed. Returns the value or ''.
    """
    hints = [f"e.g., {field.placeholder}"] if field.placeholder else []
    if field.has_options:
        hints.append("'?' for list")
    if field.optional:
        hints.append("empty to skip")
    question = f"\n▶️ [bold]{field.label}?[/bold]" + (f" ({', '.join(hints)})" if hints else "")

    while True:
        value = Prompt.ask(question).strip()
        if field.uppercase:
            value = value.upper()

        if not value:
            if field.optional:
                return ""
            console.print(f"  [red]{field.label} is required.[/red]")
            continue

        if value == '?' and field.has_options:
            with console.status(f"[yellow]Fetching {field.options_label.lower()} values...[/yellow]"):
                options = connector.options(field.name, project)
            if not options:
                console.print(f"  [yellow]{field.options_empty}[/yellow]")
                continue
            console.print("  [bold]Select one:[/bold]")
            for i, option in enumerate(options):
                group = f"({option.group}) " if option.group else ""
                console.print(f"    [magenta][{i+1:>2}][/magenta] {group}{option.value}: {option.label}")
            while True:
                try:
                    choice = int(Prompt.ask("  [bold]Number[/bold] (or 0 to go back)"))
                except ValueError:
                    console.print("  [red]Please enter a number.[/red]")
                    continue
                if choice == 0:
                    break
                if 1 <= choice <= len(options):
                    return options[choice - 1].value
                console.print("  [red]Choice out of range.[/red]")
            continue

        if field.pattern and not re.match(field.pattern, value):
            console.print(f"  [red]{field.pattern_hint or 'Invalid format.'}[/red]")
            continue
        if not field.checkable:
            return value

        try:
            with console.status(f"[yellow]Verifying {value}...[/yellow]"):
                checked = connector.check(field.name, value)
        except SynkError as e:
            console.print(f"  ❌ [red]{e}[/red]")
            continue
        console.print(f"  ✅ [green]Found:[/green] {checked.label}")
        if Confirm.ask(f"Is this the right {field.label}?", default=True):
            return checked.value
        console.print("  [yellow]Please enter it again.[/yellow]")


def ask_for_connector(console, connector, project=None):
    """Asks for a connector's values for an entry. Returns them, or None if the entry isn't mirrored there."""
    values = {}
    for field in connector.fields(project):
        value = ask_for_connector_field(console, connector, field, project)
        if value:
            values[field.name] = value
    return values or None


def question_steps(question_order, connector_list):
    """QUESTION_ORDER with every connector that isn't named there asked right after the task."""
    order = [step.strip() for step in question_order if step.strip()]
    missing = [c.id for c in connector_list if c.id not in order]
    at = order.index("task") + 1 if "task" in order else len(order)
    return order[:at] + missing + order[at:]

def ask_for_comment(console):
    return Prompt.ask("\n▶️ [bold]Anything to add (comment)?[/bold]")
    
def ask_for_time(console, tracker, last_activity, project: dict = None):
    """Handles the time input workflow."""
    last_end_time = tracker.get_start_time_suggestion(last_activity)
    
    start_prompt = Text("\n▶️ ", style="cyan", end="")
    start_prompt.append("When did you start?", style="bold")
    if last_end_time: start_prompt.append(f" ('last' or 'l' for {last_end_time})")
    
    while True:
        start_time_input = Prompt.ask(start_prompt)
        if (start_time_input.lower() == 'last' or start_time_input.lower() == 'l') and last_end_time:
            start_time_str = last_end_time
            break
        if (start_time_input.lower() == 'last' or start_time_input.lower() == 'l') and not last_end_time:
            console.print(f"  [yellow]No previous entries to start after.[/yellow]")
        
        parsed_time = parse_and_validate_time_input(start_time_input)
        if parsed_time:
            start_time_str = parsed_time
            break
        else:
            console.print("  [red]Invalid format. Use (h)hmm (e.g., 800 or 1730) or 'last'/'l'.[/red]")

    end_prompt = Text("▶️ ", style="cyan", end="")
    end_prompt.append(f"When did you finish? (start: {start_time_str})", style="bold")
    end_prompt.append(" ((h)hmm or decimal hours)")
    
    while True:
        end_input = Prompt.ask(end_prompt)        
        try:
            end_time_str, duration_hours = tracker.calculate_duration(start_time_str, end_input, project=project)
            break
        except ValueError as e:
            console.print(f"  [red]{e}[/red]")
    
    return start_time_str, end_time_str, duration_hours

# --- SETUP AND VERIFICATION ---
def parse_flag(value, default=False):
    """Reads a true/false setting: true/yes/on/1 or false/no/off/0; empty or missing gives the default."""
    value = (value or "").strip().lower()
    if not value:
        return default
    return value in ("1", "true", "yes", "on")

def env_flag(name, default=False):
    """parse_flag() for an environment variable."""
    return parse_flag(os.getenv(name), default)

def setup_clients(console, is_preview=False):
    """Load environment variables, verify credentials, and initialize API clients."""
    load_dotenv()
    config = {
        "moco_subdomain": os.getenv("MOCO_SUBDOMAIN"),
        "moco_api_key": os.getenv("MOCO_API_KEY"),
        "question_order": os.getenv("QUESTION_ORDER", "project,task,jira,comment,time").split(','),
        "default_task_name": os.getenv("DEFAULT_TASK_NAME"),
        "task_filter_regex": os.getenv("TASK_FILTER_REGEX"),
        "hide_unplanned_projects": env_flag("HIDE_UNPLANNED_PROJECTS", default=True),
        "warn_over_plan": env_flag("WARN_OVER_PLAN", default=True),
        "connectors": [],
    }

    if not all([config["moco_subdomain"], config["moco_api_key"]]):
        raise SynkError("Moco configuration is missing in your .env file. Please run install.py again.")

    status_context_configuration = console.status("[yellow]Verifying configuration is valid...[/yellow]") if not is_preview else open(os.devnull, 'w')
    # Parse duration rules
    with status_context_configuration:
        try:
            min_dur = os.getenv("MIN_DURATION_MINUTES")
            config["min_duration_minutes"] = int(min_dur) if min_dur else None
        except (ValueError, TypeError):
            if not is_preview:
                console.print("[yellow]Warning: MIN_DURATION_MINUTES is not a valid number. Ignoring.[/yellow]")
            config["min_duration_minutes"] = None
        
        try:
            max_dur = os.getenv("MAX_DURATION_MINUTES")
            config["max_duration_minutes"] = int(max_dur) if max_dur else None
        except (ValueError, TypeError):
            if not is_preview:
                console.print("[yellow]Warning: MAX_DURATION_MINUTES is not a valid number. Ignoring.[/yellow]")
            config["max_duration_minutes"] = None

        try:
            rounding_str = os.getenv("DURATION_ROUNDING_INCREMENT")
            config["duration_rounding_increment"] = float(rounding_str) if rounding_str else None
            if config["duration_rounding_increment"] is not None and config["duration_rounding_increment"] <= 0:
                if not is_preview:
                    console.print("[yellow]Warning: DURATION_ROUNDING_INCREMENT must be positive. Ignoring.[/yellow]")
                config["duration_rounding_increment"] = None
        except (ValueError, TypeError):
            if not is_preview:
                console.print("[yellow]Warning: DURATION_ROUNDING_INCREMENT is not a valid number. Ignoring.[/yellow]")
            config["duration_rounding_increment"] = None

        rules_str = os.getenv("PROJECT_DURATION_RULES")
        try:
            config["project_duration_rules"] = json.loads(rules_str) if rules_str else {}
        except json.JSONDecodeError:
            raise SynkError("Invalid format for PROJECT_DURATION_RULES in .env. It must be valid JSON.")

        console.print("✅ [green]Configuration is valid.[/green]")

    # Verify Moco and the connectors' connections (JIRA, ...)
    status_context = console.status("[yellow]Connecting to services...[/yellow]") if not is_preview else open(os.devnull, 'w')
    with status_context:
        try:
            auth_header = {'Authorization': f'Bearer {config["moco_api_key"]}'}
            session_url = f"https://{config['moco_subdomain']}.mocoapp.com/api/v1/session"
            response = requests.get(session_url, headers=auth_header)
            response.raise_for_status()
            config["moco_user_id"] = response.json()['id']
            if not is_preview:
                console.print("✅ [green]Moco connection successful.[/green]")
        except (requests.exceptions.RequestException, KeyError) as e:
            raise SynkError(f"Moco connection failed: {e}") from e

        config["connectors"] = connectors.from_env(os.environ)
        if not config["connectors"] and not is_preview:
            console.print("[yellow]No JIRA instances configured. JIRA features will be disabled.[/yellow]")
        for connector in config["connectors"]:
            for message in connector.connect():
                if not is_preview:
                    console.print(f"✅ [green]{message}[/green]")

    config["moco_session"] = requests.Session()
    config["moco_session"].headers.update({'Authorization': f'Bearer {config["moco_api_key"]}', 'Content-Type': 'application/json'})

    return config

def handle_preview_and_exit(console: Console, days_ago: int):
    """Handles the preview functionality and exits the script."""
    try:
        config = setup_clients(console, is_preview=True)
        tracker = TimeTracker(config)
        
        preview_date = date.today() - timedelta(days=days_ago)
        
        console.print(f"\n[bold]🗓️  Entries for {preview_date.strftime('%A, %Y-%m-%d')}:[/bold]")
        with console.status("[yellow]Fetching entries for preview...[/yellow]"):
            daily_entries = tracker.get_daily_entries(preview_date)
        
        display_daily_entries(console, daily_entries)

    except SynkError as e:
        console.print(f"\n[bold red]❌ An error occurred:[/bold red]\n{e}")
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        console.print("\n\n[bold yellow]Operation cancelled. Goodbye! 👋[/bold yellow]")
        sys.exit(0)
    
    sys.exit(0)

def handle_weekly_preview_and_exit(console: Console, weeks_ago: int):
    """Handles the weekly preview functionality and exits the script."""
    try:
        config = setup_clients(console, is_preview=True)
        tracker = TimeTracker(config)
        
        today = date.today()
        start_of_week = today - timedelta(days=today.weekday(), weeks=weeks_ago)
        
        for i in range(7):
            preview_date = start_of_week + timedelta(days=i)
            console.print(f"\n[bold]🗓️  Entries for {preview_date.strftime('%A, %Y-%m-%d')}:[/bold]")
            with console.status("[yellow]Fetching entries for preview...[/yellow]"):
                daily_entries = tracker.get_daily_entries(preview_date)
            display_daily_entries(console, daily_entries)

    except SynkError as e:
        console.print(f"\n[bold red]❌ An error occurred:[/bold red]\n{e}")
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        console.print("\n\n[bold yellow]Operation cancelled. Goodbye! 👋[/bold yellow]")
        sys.exit(0)
    
    sys.exit(0)

def main_loop(console: Console, config):
    """The main application logic, wrapped to handle exceptions gracefully."""
    tracker = TimeTracker(config)

    while True:
        date_input = Prompt.ask(f"▶️ Enter date ([bold]YYYY-MM-DD[/bold], or [bold]-1[/bold] to [bold]-{MAX_DAYS_BACK}[/bold] for days ago), or leave empty for today")
        work_date = parse_work_date_input(date_input)
        if work_date:
            break
        console.print(f"  [red]Invalid date. Use YYYY-MM-DD or -1 to -{MAX_DAYS_BACK}. Please try again.[/red]")

    console.print(f"\n[bold]🗓️  Entries for {work_date.strftime('%A, %Y-%m-%d')}:[/bold]")
    with console.status("[yellow]Fetching existing entries...[/yellow]"):
        daily_entries = tracker.get_daily_entries(work_date)
    display_daily_entries(console, daily_entries)

    last_activity = tracker.get_last_activity(work_date)

    while True:
        entry_data = {}
        
        with console.status("[yellow]Fetching projects...[/yellow]"):
            assigned_projects, default_project = tracker.get_project_choices(work_date, last_activity)

        if not assigned_projects:
            console.print("\n[bold red]❌ No assigned projects with active tasks were found.[/bold red]")
            break

        day_label = "today" if work_date == date.today() else f"on {work_date.strftime('%a %d %b')}"
        all_projects, all_default = assigned_projects, default_project
        if config.get("hide_unplanned_projects"):
            assigned_projects, default_project = hide_unplanned_projects(console, tracker, work_date, all_projects, all_default)

        day_hours = {}
        entry_data["links"] = {}
        for step in question_steps(config["question_order"], tracker.connectors):
            if step == "project":
                day_hours = fetch_day_hours(console, tracker, work_date, daily_entries)
                entry_data["selected_project"] = ask_for_project(console, assigned_projects, default_project, day_hours, day_label,
                                                                 all_projects, all_default)
            elif step == "task":
                if "selected_project" not in entry_data: console.print("[red]Error: Project must be selected before task.[/red]"); break
                tasks, default_task = tracker.get_task_choices(entry_data["selected_project"])
                entry_data["selected_task"] = ask_for_task(console, tasks, default_task)
            elif tracker.connector(step):  # e.g. "jira"; skipped if that connector isn't configured
                connector = tracker.connector(step)
                project = entry_data.get("selected_project")
                if project is None or connector.applies_to(project):
                    values = ask_for_connector(console, connector, project)
                    if values:
                        entry_data["links"][connector.id] = values
            elif step == "comment":
                entry_data["comment"] = ask_for_comment(console)
            elif step == "time":
                selected_project = entry_data.get("selected_project")
                start_time, end_time, duration = ask_for_time(console, tracker, last_activity, project=selected_project)
                entry_data.update({"start_time": start_time, "end_time": end_time, "duration_hours": duration})
        
        # Re-validate duration. If the order was time,project,..., this ensures the project-specific
        # rules are checked. If validation fails, it prompts the user to re-enter the time.
        while True:
            try:
                tracker.validate_duration_rules(
                    duration_hours=entry_data.get('duration_hours', 0),
                    project=entry_data.get('selected_project')
                )
                break  # Validation passed, continue to summary
            except (ValueError, KeyError) as e:
                console.print(f"\n[bold red]❌ Validation Error:[/bold red] {e}")
                console.print("[yellow]The entered time violates a duration rule for the selected project. Please correct the time.[/yellow]")
                
                # Re-ask for time, preserving other data
                selected_project = entry_data.get("selected_project")
                start_time, end_time, duration = ask_for_time(console, tracker, last_activity, project=selected_project)
                entry_data.update({"start_time": start_time, "end_time": end_time, "duration_hours": duration})

        # A connector asked before the project may not apply to the project picked afterwards.
        entry_data["links"] = {cid: values for cid, values in entry_data["links"].items()
                               if tracker.connector(cid).applies_to(entry_data.get("selected_project"))}
        description, _ = tracker.entry_description(entry_data)

        summary_text = Text()
        summary_text.append(f"Project:    {entry_data['selected_project'].get('customer',{}).get('name', 'N/A')} / {entry_data['selected_project']['name']}\n", style="white")
        summary_text.append(f"Task:       {entry_data['selected_task']['display_name']}\n", style="white")
        for connector_id, values in entry_data["links"].items():
            connector = tracker.connector(connector_id)
            for field in connector.fields(entry_data['selected_project']):
                if values.get(field.name):
                    summary_text.append(f"{field.label}: {values[field.name]}\n", style="white")
        summary_text.append(f"Time:       {entry_data.get('start_time', 'N/A')} - {entry_data.get('end_time', 'N/A')} ({entry_data.get('duration_hours', 0):.2f} hours)\n", style="yellow")
        summary_text.append(f"Description: {description}", style="white")
        
        console.print(Panel(summary_text, title="[bold blue]Summary[/bold blue]", border_style="blue", expand=False))
        if config.get("warn_over_plan"):
            note = over_plan_note(entry_data['selected_project'], entry_data.get('duration_hours', 0), day_hours, day_label)
            if note:
                console.print(note)

        if Confirm.ask("\n[bold]💾 Save this entry?[/bold]", default=True):
            with console.status("[yellow]Saving...[/yellow]"):
                result = tracker.save_entry(work_date, entry_data)
            console.print("✅ [green]Entry saved to Moco.[/green]")
            for note in result["notes"]:
                console.print(f"✅ [green]{note}.[/green]")
            for warning in result["warnings"]:
                console.print(f"⚠️  [yellow]{warning}[/yellow]")
        else:
            console.print(" Canceled.")

        last_activity = tracker.get_last_activity(work_date)

        console.print(f"\n[bold]🗓️  Entries for {work_date.strftime('%A, %Y-%m-%d')}:[/bold]")
        with console.status("[yellow]Fetching updated entries...[/yellow]"):
            daily_entries = tracker.get_daily_entries(work_date)
        display_daily_entries(console, daily_entries)

        if not Confirm.ask("\n[bold]➕ Add another entry for this date?[/bold]", default=True):
            break
            
    console.print("\n[bold blue]Time tracking finished. Goodbye! 👋[/bold blue]")

# --- MAIN WORKFLOW ---
def main():
    """Initializes the console and runs the main application."""
    console = Console()

    # --- Argument Parsing ---
    parser = argparse.ArgumentParser(description="Synk Time Tracking Tool.")
    parser.add_argument("-t", type=int, nargs='?', const=0, default=None, help="Display entries for a specific day. -t for today, -t1 for yesterday, etc.")
    parser.add_argument("-w", type=int, nargs='?', const=0, default=None, help="Display entries for a specific week. -w for this week, -w1 for last week, etc.")
    args, unknown_args = parser.parse_known_args()

    if args.t is not None:
        handle_preview_and_exit(console, args.t)
    
    if args.w is not None:
        handle_weekly_preview_and_exit(console, args.w)

    # Fallback for -tN and -wN format
    for arg in unknown_args:
        if arg.startswith('-t'):
            try:
                days_ago = int(arg[2:])
                handle_preview_and_exit(console, days_ago)
            except ValueError:
                pass
        elif arg.startswith('-w'):
            try:
                weeks_ago = int(arg[2:])
                handle_weekly_preview_and_exit(console, weeks_ago)
            except ValueError:
                pass

    # --- Main Application Logic ---
    try:
        console.print("\n")
        console.print(Panel.fit("🚀 [bold blue]Synk Time Tracking Tool[/bold blue] 🚀"))
        console.print("\n")
        config = setup_clients(console)
        console.print("\n")
        main_loop(console, config)
    except SynkError as e:
        console.print(f"\n[bold red]❌ An unrecoverable error occurred:[/bold red]\n{e}")
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        console.print("\n\n[bold yellow]Operation cancelled by user. Goodbye! 👋[/bold yellow]")
        sys.exit(0)

if __name__ == "__main__":
    main()