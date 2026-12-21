import time
import json
from datetime import datetime
import questionary
from rich.console import Console
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.table import Table
from rich.text import Text
from rich.align import Align
from rich import box
from rich.padding import Padding
from rich.console import Group
from dataprocessor.config import load_env
import os
import sys
import pandas as pd
from concurrent.futures import ThreadPoolExecutor
from dataprocessor.propublica_form990_extractor import form990_extractor


console = Console()
from dataprocessor.theme import (
    ACCENT, ACCENT_BAR, OK_BAR, ERR_BAR, WARN_BAR, EMPHASIS, MUTED, OK, WARN,
    GREEN, RED, BLUE, PROMPT_STYLE, section,
)

# rows per batch; each batch is written to the CSV before the next one starts
BATCH_SIZE = 50
# 200 req/min shared limiter, 2 requests per EIN (API + PDF) ≈ 100 EINs/min,
# so a few threads are enough to keep the limiter busy while OCR runs
MAX_WORKERS = 10


def resource_path(relative_path):
    """Get path for bundled files (works for both dev and PyInstaller)"""
    if hasattr(sys, "_MEIPASS"):
        return os.path.join(sys._MEIPASS, relative_path)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), relative_path)


load_env()
def banner_panel() -> Panel:
    """Application masthead."""
    title = Text(" PROPUBLICA FORM 990 EXTRACTOR ", style=f"bold {ACCENT_BAR}")
    subtitle = Text("Website, mission, programs, lobbying and grants from Form 990 filings — output to local CSV", style=MUTED)
    meta = Text(datetime.now().strftime("Session started %Y-%m-%d %H:%M"), style=MUTED)
    body = Group(
        Align.center(title),
        Align.center(subtitle),
        Align.center(meta),
    )
    return Panel(
        Padding(body, (1, 4)),
        box=box.SQUARE,
        border_style=ACCENT,
    )


def args_table() -> Table:
    """Single reference table: parameter, description, required flag, default."""
    table = Table(
        title="Run parameters",
        title_style=f"bold {ACCENT}",
        title_justify="left",
        box=None,
        header_style=f"bold {ACCENT_BAR}",
        pad_edge=False,
        expand=True,
    )
    table.add_column("PARAMETER", no_wrap=True, style=EMPHASIS)
    table.add_column("DESCRIPTION", style=MUTED)
    table.add_column("REQUIRED", justify="center", no_wrap=True)
    table.add_column("DEFAULT", no_wrap=True, style=BLUE)

    table.add_row("Input CSV", "CSV with an 'ein' column", f"[bold {RED}]Yes[/]", "—")
    table.add_row("Output CSV", "Existing CSV to append results, or a folder for a new file", f"[bold {RED}]Yes[/]", "—")
    table.add_row("Start row", "First input row to process", f"[{GREEN}]No[/]", "0")
    table.add_row("End row", "Row to stop before", f"[{GREEN}]No[/]", "last row")
    return table


def display_tables():
    console.print(banner_panel())
    console.print(args_table())
    console.print()


def run_summary_panel(rows_appended: int, rows_failed: int, time_elapsed: float, output_path: str) -> Panel:
    """Final report card for the completed run."""
    table = Table(box=box.SIMPLE, show_header=False, pad_edge=False)
    table.add_column(style=ACCENT, no_wrap=True)
    table.add_column(style=EMPHASIS)
    table.add_row("Rows appended", f"{rows_appended:,}")
    table.add_row("Rows failed", f"{rows_failed:,}")
    table.add_row("Time elapsed", f"{time_elapsed / 60:.1f} min")
    table.add_row("Output file", Text(output_path, style=GREEN))
    return Panel(table, title=Text(" Run complete ", style=f"bold {OK_BAR}"),
                 title_align="left", border_style=OK, box=box.SQUARE)


def show():
    console.clear()
    display_tables()

    status = True

    while status:
        console.print(section("Configuration"))
        input_valid = False

        while not input_valid:
            try:
                input_csv_path = questionary.path("Input CSV file:", style=PROMPT_STYLE).ask()
                input_csv_path = input_csv_path.strip("'\"")

                if os.path.isfile(input_csv_path):
                    df = form990_extractor.load_csv(input_csv_path)
                    console.print(f"[{MUTED}]Loaded input CSV: {input_csv_path}[/]")
                else:
                    console.print(f"[{ERR_BAR}] ERR [/] [{RED}]Input is not a valid file.[/] [{MUTED}]Provide an existing CSV file, then try again.[/]")
                    continue

                if df is None or "ein" not in df.columns:
                    console.print(f"[{ERR_BAR}] ERR [/] [{RED}]Input CSV has no 'ein' column.[/] [{MUTED}]Add an 'ein' column, then try again.[/]")
                    continue

                output_csv_path = questionary.path("Output CSV file (or drag a folder path in):", style=PROMPT_STYLE).ask()
                output_csv_path = output_csv_path.strip("'\"")

                if os.path.isfile(output_csv_path):
                    console.print(f"[{MUTED}]Results will be appended to: {output_csv_path}[/]")
                elif os.path.isdir(output_csv_path):
                    output_csv_path = os.path.join(output_csv_path, "form990_output.csv")
                    console.print(f"[{MUTED}]A new file will be created: {output_csv_path}[/]")
                else:
                    console.print(f"[{ERR_BAR}] ERR [/] [{RED}]Output is not a valid file or folder.[/] [{MUTED}]Provide an existing CSV file or a folder, then try again.[/]")
                    continue

                start_row = questionary.text("Start row:", default="0", style=PROMPT_STYLE).ask()
                start_row = int(start_row)

                end_row = questionary.text("End row:", default=str(len(df)), style=PROMPT_STYLE).ask()
                end_row = int(end_row)

                input_valid = True
            except Exception as e:
                console.print(f"[{ERR_BAR}] ERR [/] [{RED}]Invalid input.[/] [{MUTED}]Ensure numeric fields contain whole numbers, then try again.[/]")

        console.print(section("Processing"))
        console.print(f"[{ACCENT}]Extracting Form 990s from ProPublica...[/]")

        df_subset = df.iloc[start_row:end_row]
        total_batches = (len(df_subset) + BATCH_SIZE - 1) // BATCH_SIZE
        row_track = start_row
        rows_appended = 0
        rows_failed = 0

        with Progress(
            SpinnerColumn(style=ACCENT),
            TextColumn(f"[bold {ACCENT}]{{task.description}}"),
            BarColumn(bar_width=None, style="grey23", complete_style=OK,
                finished_style=OK, pulse_style=ACCENT),
            TextColumn(f"[{MUTED}]{{task.completed}}/{{task.total}} batches"),
            TimeElapsedColumn(),
            console=console,
        ) as progress:
            time_start = time.time()
            task1 = progress.add_task("extracting form990s", total=total_batches)

            for i in range(0, len(df_subset), BATCH_SIZE):
                rows = []
                futures = []
                batch = df_subset.iloc[i: i + BATCH_SIZE]
                batch_failed = 0

                with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
                    for j in range(len(batch)):
                        ein = batch.iloc[j]["ein"]
                        if pd.isna(ein) or str(ein).strip() == "":
                            futures.append(None)
                        else:
                            # keep one entry per row so futures[j] lines up with batch.iloc[j]
                            futures.append(executor.submit(form990_extractor.get_form990_fields, str(ein).strip()))

                for j in range(len(batch)):
                    result_row = batch.iloc[j].copy()

                    fields = futures[j].result() if futures[j] else None
                    if not fields:
                        batch_failed += 1
                        rows.append(result_row)
                        continue

                    result_row["domain"] = fields["domain"]
                    result_row["mission_statement_part1"] = fields["mission_statement"]["part1"]
                    result_row["mission_statement_part3"] = fields["mission_statement"]["part3"]
                    result_row["program_services"] = json.dumps(fields["program_services"])
                    result_row["political_campaign"] = fields["lobbying_indicators"]["political_campaign"]
                    result_row["lobbying"] = fields["lobbying_indicators"]["lobbying"]
                    result_row["grants_paid"] = fields["grants_paid"]
                    result_row["year_of_formation"] = fields["year_of_formation"]
                    result_row["employees"] = fields["employees"]
                    result_row["subsection"] = fields["subsection"]
                    result_row["form_type"] = fields["form_type"]
                    result_row["city"] = fields["city"]
                    result_row["state"] = fields["state"]

                    rows.append(result_row)

                batch_result = pd.DataFrame(rows)

                if batch_failed:
                    progress.console.print(f"[{WARN_BAR}] WARN [/] [{MUTED}]rows {row_track:,} – {row_track + len(batch):,} → {batch_failed}/{len(batch)} failed[/]")
                else:
                    progress.console.print(f"[{OK_BAR}] OK [/] [{MUTED}]rows {row_track:,} – {row_track + len(batch):,} → {len(batch)}/{len(batch)} extracted[/]")
                row_track += len(batch)
                rows_appended += len(batch)
                rows_failed += batch_failed

                if os.path.exists(output_csv_path):
                    write_header = False
                else:
                    write_header = True

                batch_result.to_csv(output_csv_path, mode='a', header=write_header, index=False)
                progress.update(task1, advance=1)

            time_elapsed = time.time() - time_start

        console.print(run_summary_panel(rows_appended, rows_failed, time_elapsed, output_csv_path))

        run_again = questionary.confirm("Repeat processing?", style=PROMPT_STYLE).ask()

        if not run_again:
            console.print(f"[{MUTED}]Session ended.[/]")
            status = False


if __name__ == "__main__":
    show()
