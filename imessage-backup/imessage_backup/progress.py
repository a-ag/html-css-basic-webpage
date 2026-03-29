"""
Progress reporting and logging facade for iMessage Backup.

Wraps `rich` for terminal progress bars and configures Python logging
to write DEBUG output to a file while showing only WARNING+ on the console.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Iterable, Iterator, TypeVar

try:
    from rich.console import Console
    from rich.logging import RichHandler
    from rich.progress import (
        BarColumn,
        MofNCompleteColumn,
        Progress,
        SpinnerColumn,
        TaskProgressColumn,
        TextColumn,
        TimeElapsedColumn,
        TimeRemainingColumn,
    )
    from rich.table import Table
    from rich import print as rprint
    _RICH_AVAILABLE = True
except ImportError:
    _RICH_AVAILABLE = False

T = TypeVar("T")

_console: "Console | None" = None


def get_console() -> "Console":
    global _console
    if _console is None:
        if _RICH_AVAILABLE:
            from rich.console import Console
            _console = Console(stderr=True)
        else:
            class _FallbackConsole:
                def print(self, *args, **kwargs):
                    print(*args, file=sys.stderr)
            _console = _FallbackConsole()
    return _console


def setup_logging(log_file: Path, quiet: bool = False) -> None:
    """
    Configure root logger:
    - DEBUG → log_file (always)
    - WARNING+ → stderr console (unless quiet, then ERROR+)
    """
    log_file.parent.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)

    # File handler (always DEBUG)
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-8s %(name)s: %(message)s")
    )
    root.addHandler(fh)

    # Console handler
    console_level = logging.ERROR if quiet else logging.WARNING
    if _RICH_AVAILABLE:
        ch = RichHandler(
            level=console_level,
            console=get_console(),
            show_path=False,
            rich_tracebacks=True,
        )
    else:
        ch = logging.StreamHandler(sys.stderr)
        ch.setLevel(console_level)
        ch.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    root.addHandler(ch)


def make_progress() -> "Progress":
    """Create a Rich Progress instance configured for iMessage export."""
    if not _RICH_AVAILABLE:
        # Return a no-op context manager
        class _NoOpProgress:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def add_task(self, *args, **kwargs): return 0
            def update(self, *args, **kwargs): pass
            def advance(self, *args, **kwargs): pass
        return _NoOpProgress()

    return Progress(
        SpinnerColumn(),
        TextColumn("[bold blue]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TaskProgressColumn(),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
        console=get_console(),
        transient=False,
    )


def track(iterable: Iterable[T], description: str = "Processing...", total: int = None) -> Iterator[T]:
    """Wrap an iterable with a Rich progress bar."""
    if not _RICH_AVAILABLE:
        yield from iterable
        return

    from rich.progress import track as rich_track
    yield from rich_track(iterable, description=description, total=total, console=get_console())


def print_info(message: str) -> None:
    """Print an info message to the console."""
    if _RICH_AVAILABLE:
        get_console().print(f"[cyan]ℹ[/cyan]  {message}")
    else:
        print(f"INFO: {message}", file=sys.stderr)


def print_success(message: str) -> None:
    """Print a success message to the console."""
    if _RICH_AVAILABLE:
        get_console().print(f"[green]✓[/green]  {message}")
    else:
        print(f"OK: {message}", file=sys.stderr)


def print_warning(message: str) -> None:
    """Print a warning to the console."""
    if _RICH_AVAILABLE:
        get_console().print(f"[yellow]⚠[/yellow]  {message}")
    else:
        print(f"WARNING: {message}", file=sys.stderr)


def print_error(message: str) -> None:
    """Print an error to the console."""
    if _RICH_AVAILABLE:
        get_console().print(f"[red]✗[/red]  {message}")
    else:
        print(f"ERROR: {message}", file=sys.stderr)


def print_consistency_report(report: "ConsistencyReport") -> None:
    """Print a formatted consistency report to the console."""
    if not _RICH_AVAILABLE:
        _print_consistency_plain(report)
        return

    from rich.table import Table
    console = get_console()

    status = "[green]PASSED[/green]" if report.passed else "[red]FAILED[/red]"
    console.print(f"\n[bold]Consistency Check: {status}[/bold]")
    console.print(f"  Checked at: {report.checked_at.isoformat()}")
    console.print(f"  Conversations checked: {report.checked_chats}")

    if report.message_count_mismatches:
        t = Table(title="Message Count Mismatches", show_header=True)
        t.add_column("Chat ID")
        t.add_column("Expected (DB)")
        t.add_column("Actual (JSON)")
        t.add_column("Delta")
        for m in report.message_count_mismatches:
            t.add_row(
                str(m["chat_id"]),
                str(m["expected"]),
                str(m["actual"]),
                f"[red]{m['delta']}[/red]" if m["delta"] > 0 else str(m["delta"]),
            )
        console.print(t)
    else:
        console.print("  [green]✓ Message counts match[/green]")

    if report.missing_attachments:
        console.print(f"  [yellow]⚠ {len(report.missing_attachments)} attachments missing from disk[/yellow]")
    else:
        console.print("  [green]✓ All attachment files present[/green]")

    if report.sha256_mismatches:
        console.print(f"  [red]✗ {len(report.sha256_mismatches)} SHA256 mismatches detected[/red]")
    else:
        console.print("  [green]✓ SHA256 spot-check passed[/green]")

    console.print(f"  iCloud placeholders: {report.icloud_placeholder_count}")
    console.print()


def _print_consistency_plain(report) -> None:
    status = "PASSED" if report.passed else "FAILED"
    print(f"\nConsistency Check: {status}")
    print(f"  Message count mismatches: {len(report.message_count_mismatches)}")
    print(f"  Missing attachments: {len(report.missing_attachments)}")
    print(f"  SHA256 mismatches: {len(report.sha256_mismatches)}")
    print(f"  iCloud placeholders: {report.icloud_placeholder_count}")
