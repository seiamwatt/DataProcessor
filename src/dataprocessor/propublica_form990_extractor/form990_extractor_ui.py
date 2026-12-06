import time
import random
import platform
from datetime import datetime, timedelta
from collections import deque
import questionary
import argparse
from rich.console import Console
from rich.layout import Layout
from rich.live import Live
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
from rich.rule import Rule
from rich.padding import Padding
from rich.console import Group
from dotenv import load_dotenv
from dataprocessor.config import load_env
import os

import sys
import uuid
from rich.columns import Columns
import boto3
import pytz
import pandas as pd
from concurrent.futures import ThreadPoolExecutor
from dataprocessor.propublica_form990_extractor import form990_extractor
from dataprocessor.util.rate_limiter import rate_limiter


console = Console()
from dataprocessor.theme import (
    ACCENT, ACCENT_BAR, OK_BAR, PURPLE_BAR, ERR_BAR, EMPHASIS, MUTED, OK, WARN, ERR,
    CYAN, GREEN, RED, BLUE, PURPLE, PROMPT_STYLE, chip, section,
)


def resource_path(relative_path):
    """Get path for bundled files (works for both dev and PyInstaller)"""
    if hasattr(sys, "_MEIPASS"):
        return os.path.join(sys._MEIPASS, relative_path)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), relative_path)


load_env()
def banner_panel() -> Panel:
    """Application masthead."""
    title = Text(" PROPUBLICA NONPROFIT EXPLORER ", style=f"bold {ACCENT_BAR}")
    subtitle = Text("Nonprofit data collection pipeline \u2014 output to local CSV", style=MUTED)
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

    table.add_row("Input CSV", "Existing CSV to append results, or a folder for a new file", f"[bold {RED}]Yes[/]", "\u2014")
    table.add_row("Output CSV", "Existing CSV to append results, or a folder for a new file", f"[bold {RED}]Yes[/]", "\u2014")
    return table

def display_tables():
    console.print(banner_panel())
    console.print(Columns(
        [propublica_index(), args_table()],
        equal=True,
        expand=True,
    ))
    console.print()


def run_summary_panel(rows_appended: int, output_path: str) -> Panel:
    """Final report card for the completed run."""
    table = Table(box=box.SIMPLE, show_header=False, pad_edge=False)
    table.add_column(style=ACCENT, no_wrap=True)
    table.add_column(style=EMPHASIS)
    table.add_row("Rows appended", f"{rows_appended:,}")
    table.add_row("Output file", Text(output_path, style=GREEN))
    return Panel(table, title=Text(" Run complete ", style=f"bold {OK_BAR}"),
                 title_align="left", border_style=OK, box=box.SQUARE)


def show():
    console.clear()
    display_tables()



    rate_limiter = rate_limiter(window_size=60,max_request=500)

    status = True

    while status:
        console.print(section("Configuration"))
        input_valid = False

        while not input_valid:
            try:
                input_csv_path = questionary.path("Input CSV file (or drag a folder path in):", style=PROMPT_STYLE).ask()
                input_csv_path = input_csv_path.strip("'\"")

            

                if os.path.isfile(input_csv_path):
                    df = form990_extractor.load_csv(input_csv_path)
                    console.print(f"[{MUTED}]Loaded existing CSV: {input_csv_path}[/]")
                elif os.path.isdir(input_csv_path):
                    input_csv_path = os.path.join(input_csv_path, "output.csv")
                    console.print(f"[{MUTED}]A new file will be created: {input_csv_path}[/]")
                else:
                    console.print(f"[{ERR_BAR}] ERR [/] [{RED}]Path is not a valid file or folder.[/] [{MUTED}]Provide an existing CSV file or a folder, then try again.[/]")
                    continue

                output_csv_path = questionary.path("Output CSV file (or drag a folder path in):", style=PROMPT_STYLE).ask()
                output_csv_path = input_csv_path.strip("'\"")

                if os.path.isfile(input_csv_path):
                    df = form990_extractor.load_csv(input_csv_path)
                    console.print(f"[{MUTED}]Loaded existing CSV: {input_csv_path}[/]")
                elif os.path.isdir(input_csv_path):
                    input_csv_path = os.path.join(input_csv_path, "output.csv")
                    console.print(f"[{MUTED}]A new file will be created: {input_csv_path}[/]")
                else:
                    console.print(f"[{ERR_BAR}] ERR [/] [{RED}]Path is not a valid file or folder.[/] [{MUTED}]Provide an existing CSV file or a folder, then try again.[/]")
                    continue
                start_row = questionary.text("Start row: ",default= 0,style= PROMPT_STYLE).ask()
                start_row = int(start_row)

                end_row = questionary.text("End row: ",default=len(df),style= PROMPT_STYLE).ask()
                end_row = int(end_row)

            except Exception as e:
                console.print(f"[{ERR_BAR}] ERR [/] [{RED}]Invalid input.[/] [{MUTED}]Ensure numeric fields contain whole numbers, then try again.[/]")

        console.print(section("Processing"))
        console.print(f"[{ACCENT}]Collecting data from ProPublica...[/]")

        df_subset = df.iloc[start_row:end_row]
        BATCH_SIZE = 50
        total_batches = (len(df_subset) + BATCH - 1) // BATCH
        row_track = start_row

        with Progress(
            SpinnerColumn(style=ACCENT),
            TextColumn(f"[bold {ACCENT}]{{task.description}}"),
            BarColumn(bar_width=None, style="grey23", complete_style=OK,
                finished_style=OK, pulse_style=ACCENT),
            TextColumn(f"[{MUTED}]batches"),
            TimeElapsedColumn(),
            console=console,
        ) as progress:
            time_start = time.time()
            task1 = progress.add_task("extracting form990s",total=total_batches)

            for i in range(0,len(df_subset),BATCH_SIZE):
                rows = []
                futures = []
                batch = df_subset.iloc[i: i + BATCH_SIZE]

                with ThreadPoolExecutor(max_workers=BATCH_SIZE) as executor: 
                    for j in range(len(batch)):
                        ein = batch.iloc[j]["ein"]
                        if ein:
                            process = executor.submit(form990_extractor,ein)
                        else:
                            continue

                        futures.append(process)

                for j in range(len(BATCH_SIZE)):
                    result_row = batch.iloc[j].copy

                    fields = futures[j]
                    result_row["mission_statement_part1"] = fields["mission_statement"]["part1"]
                    result_row["mission_statement_part2"] = fields["mission_statement"]["part2"]
                    result_row["political_campigh"] = fields["lobbying_indicators"]["political_camapaign"]
                    result_row["lobbyign"] = fields["lobbying_indicators"]["lobbying"]
                    result_row["grants_paid"] = fields["grants_paid"]
                    result_row["form_type"] = fields["form_type"]

                    rows.append(result_row)

                batch_result = pd.DataFrame(rows)

                progress.console.print(f"[{OK_BAR}] OK [/] [{MUTED}]rows {row_track:,} – {row_track + len(batch):,} → {batch_dead}/{len(batch)} dead[/]")
                row_track += len(batch)

                if os.path.exists(output_csv_path):
                    write_header = False
                else:
                    write_header = True

                batch_result.to_csv(output_csv_path,mode='a',header=write_header,index=False)
                progress.update(task1,advance=1)

        console.print(run_summary_panel(id, start_row, row_track, dead_count, time_elapsed, output_path))
        
        run_again = questionary.confirm("Repeat processing?", style=PROMPT_STYLE).ask()

        if not run_again:
            console.print(f"[{MUTED}]Session ended.[/]")
            status = False



                   



                


        

