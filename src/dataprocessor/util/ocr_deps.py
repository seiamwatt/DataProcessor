"""Check for (and offer to install) the system binaries OCR needs.

ocrmypdf is a Python dependency, but it shells out to Tesseract and
Ghostscript, which `uv tool install` cannot provide. On launch we look for
them and, on macOS with Homebrew, offer to install whatever is missing.
"""

import os
import platform
import shutil
import subprocess

import questionary
from rich.console import Console

# binary name on PATH -> Homebrew formula
OCR_BINARIES = {"tesseract": "tesseract", "gs": "ghostscript"}

# Written when the user declines, so we don't ask on every launch.
SKIP_MARKER = os.path.join(os.path.expanduser("~"), ".dataprocessor", ".skip_ocr_install")

_BREW_FALLBACKS = ("/opt/homebrew/bin/brew", "/usr/local/bin/brew")


def missing_ocr_binaries() -> list[str]:
    """Homebrew formula names for the OCR binaries not found on PATH."""
    return [formula for binary, formula in OCR_BINARIES.items() if shutil.which(binary) is None]


def _find_brew() -> str | None:
    found = shutil.which("brew")
    if found:
        return found
    return next((p for p in _BREW_FALLBACKS if os.path.exists(p)), None)


def ensure_ocr_deps(console: Console | None = None) -> bool:
    """Return True if OCR binaries are available (possibly after installing them)."""
    console = console or Console()
    missing = missing_ocr_binaries()
    if not missing:
        return True
    if os.path.exists(SKIP_MARKER):
        return False

    names = " and ".join(missing)
    console.print(f"[yellow]OCR for scanned PDFs needs {names}, which is not installed.[/yellow]")

    if platform.system() != "Darwin":
        console.print(f"Install it with your package manager, e.g. [bold]sudo apt install "
                      f"{' '.join('tesseract-ocr' if m == 'tesseract' else m for m in missing)}[/bold]")
        return False

    brew = _find_brew()
    if brew is None:
        console.print("Homebrew was not found. Install it from https://brew.sh, then run "
                      f"[bold]brew install {' '.join(missing)}[/bold]")
        return False

    if not questionary.confirm(f"Install {names} with Homebrew now?", default=True).ask():
        os.makedirs(os.path.dirname(SKIP_MARKER), exist_ok=True)
        open(SKIP_MARKER, "w").close()
        console.print(f"Skipped. OCR will not work until you run "
                      f"[bold]brew install {' '.join(missing)}[/bold] (you won't be asked again).")
        return False

    console.print(f"Running [bold]brew install {' '.join(missing)}[/bold] ...")
    result = subprocess.run([brew, "install", *missing])
    if result.returncode != 0:
        console.print(f"[red]brew install failed (exit {result.returncode}). "
                      "OCR will not work until it is installed.[/red]")
        return False

    # brew's bin dir may not be on PATH in this process yet.
    brew_bin = os.path.dirname(brew)
    if brew_bin not in os.environ.get("PATH", "").split(os.pathsep):
        os.environ["PATH"] = brew_bin + os.pathsep + os.environ.get("PATH", "")

    still_missing = missing_ocr_binaries()
    if still_missing:
        console.print(f"[red]Still missing after install: {', '.join(still_missing)}[/red]")
        return False
    console.print("[green]OCR dependencies installed.[/green]")
    return True
