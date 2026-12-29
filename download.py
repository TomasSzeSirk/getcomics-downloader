import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlparse
import mediafire_dl
from getinfo import fetch

import requests
from rich.console import Console
from rich.progress import Progress, BarColumn, DownloadColumn, TextColumn, TimeRemainingColumn, TransferSpeedColumn
from rich.prompt import Prompt
import subprocess

console = Console()

def is_aria2c_available() -> bool:
    try:
        subprocess.run(
            ["aria2c", "--version"], 
            check=True, 
            capture_output=True, 
            text=True
        )
        return True
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False


def download_comics(comic_links, download_path, verbose=False, prompt=True, use_aria2c=False):
    for mirrors, title in comic_links.items():
        if prompt and "n" in Prompt.ask(f"Download '{title}'?", choices=["y", "n"], default="y").lower():
            continue
        # mirrors: "main mediafire pixeldrain" (those available); fall back to the next one on failure
        for n, url in enumerate(mirrors.split(), 1):
            try:
                download_mirror(url, title, download_path, verbose, use_aria2c)
                break
            except Exception as e:
                console.print(f"[yellow]Mirror {n} failed for '{title}': {e}[/yellow]")
                if n == len(mirrors.split()):
                    raise


def download_mirror(url, title, download_path, verbose=False, use_aria2c=False):
    file_name = ""
    if verbose:
        console.print(f"Downloading {title} from {url}")

    if url.startswith("_MEDIAFIRE_"):
        url = fetch(url[url.index('http'):], "head", allow_redirects=True).url
        path = unquote(urlparse(url).path)
        ext = next((e for s in reversed(path.split("/")) if (e := os.path.splitext(s)[1])), None)
        if not ext:
            ext = ".zip"
        file_name = safe_filename(f"{title}{ext}")

    if "." not in url.rpartition("/")[-1]:
        url = fetch(url, "head", allow_redirects=True).url

    if m := re.search(r"pixeldrain\.com/(?:u|api/file)/(\w+)", url):
        info = fetch(f"https://pixeldrain.com/api/file/{m[1]}/info")
        info.raise_for_status()
        file_name = safe_filename(info.json()["name"])
        url = f"https://pixeldrain.com/api/file/{m[1]}?download"

    if not file_name:
        file_name = safe_filename(unquote(url.rpartition("/")[-1]))
    
    if not use_aria2c: # apply create_file_name if not using aria
        file_name = create_file_name(str(download_path / file_name))
    else:
        file_name = str(download_path / file_name) #full path string for aria
    
    download_file(
        url, 
        filename=Path(file_name),
        verbose=True, 
        transient=True,
        use_aria2c=use_aria2c
    )
    console.print(f"'{title}' downloaded.")

def download_file(url, filename=None, chunk_size=1024, verbose=False, transient=False, use_aria2c=False):
    destination = filename
    temp_file = Path(tempfile.gettempdir()) / filename.name

    if use_aria2c and is_aria2c_available():
        try:
            aria2c_command = [
                "aria2c",
                "--console-log-level=warn",
                "--summary-interval=0",
                "-d", str(destination.parent),
                "-o", destination.name,
                url
            ]
            if not verbose:
                aria2c_command.insert(1, "--quiet")

            console.print(f"[bold green]Downloading with aria2c: {destination.name}[/bold green]")
            subprocess.run(aria2c_command, check=True)
            return
        except subprocess.CalledProcessError as e:
            console.print(f"[bold red]aria2c download failed: {e}[/bold red]")
            console.print("[yellow]Falling back to requests download.[/yellow]")
        except FileNotFoundError:
            console.print("[bold red]aria2c not found. Falling back to requests download.[/bold red]")

    if "mediafire.com" in url:
        console.print(f"[bold green]Downloading from MediaFire: {destination.name}[/bold green]")
        mediafire_dl.download(url, str(temp_file), quiet=not verbose)
        fix_zip_for_kavita(temp_file)
        shutil.move(temp_file, destination)
        return

    response = fetch(url, stream=True)
    response.raise_for_status()  # never save an error page as the comic

    if response.history and filename.suffix.lower() not in (".cbz", ".cbr", ".cb7", ".pdf", ".zip"):
        filename = filename.parent / unquote(Path(response.url).name)
    destination = filename
    temp_file = Path(tempfile.gettempdir()) / filename.name
    
    total_size_in_bytes = int(response.headers.get('content-length', 0))
    
    if verbose:
        console.print(f"[bold cyan]{destination.name}[/bold cyan]")

    with open(temp_file, "wb") as file:
        progress = Progress(
            BarColumn(bar_width=None), 
            "[progress.percentage]{task.percentage:>3.1f}%",
            "•",
            DownloadColumn(binary_units=True),
            "•",
            TransferSpeedColumn(),
            "•",
            TimeRemainingColumn(compact=True),
            disable=not verbose,
            transient=transient
        )
        
        with progress:
            task_id = progress.add_task(
                description="", 
                total=total_size_in_bytes,
                visible=verbose
            )
            
            for chunk in response.iter_content(chunk_size=chunk_size):
                file.write(chunk)
                progress.update(task_id, advance=len(chunk))
                
    fix_zip_for_kavita(temp_file)
    shutil.move(temp_file, destination)

YEAR_VOLUME = re.compile(rb"\s*<Volume>\s*(19[3-9]\d|20\d\d)\s*</Volume>")
YEAR = re.compile(rb"<Year>\s*(\d{4})\s*</Year>")


def strip_year_volume(xml: bytes) -> bytes:
    # ComicVine-style <Volume> = series start year (1930-2099, not after <Year>), not a real volume number
    volume, year = YEAR_VOLUME.search(xml), YEAR.search(xml)
    if volume and (not year or int(volume[1]) <= int(year[1])):
        return xml[:volume.start()] + xml[volume.end():]
    return xml


def fix_zip_for_kavita(path: Path):
    # Fixes two things Kavita trips on, rewriting the zip at most once:
    # - garbage Unix modes (Internet Archive's /compress): pages unreadable after extract
    # - ComicInfo.xml <Volume>2024</Volume>: Kavita files the issue under "Volume 2024"
    if not zipfile.is_zipfile(path):
        return
    with zipfile.ZipFile(path) as z:
        good_modes = all((i.external_attr >> 16) & 0o400 or not i.external_attr >> 16 for i in z.infolist())
        info = next((i for i in z.infolist() if i.filename.lower().endswith("comicinfo.xml")), None)
        if good_modes and not (info and strip_year_volume(z.read(info)) != z.read(info)):
            return
    fixed = path.with_name(path.name + ".fixed")
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(fixed, "w", zipfile.ZIP_STORED) as zout:
        for info in sorted(zin.infolist(), key=lambda i: i.filename):
            new = zipfile.ZipInfo(info.filename, info.date_time)
            new.create_system = 3
            new.external_attr = (0o40755 << 16) if info.is_dir() else (0o644 << 16)
            data = zin.read(info)
            if info.filename.lower().endswith("comicinfo.xml"):
                data = strip_year_volume(data)
            zout.writestr(new, data)
    fixed.replace(path)

def safe_filename(filename: str) -> str:
    return re.sub(r"[\\/\\:\\*\\?\\\"<>\\|]", "", filename)

def create_file_name(filename: str) -> str:
    filename = filename.replace("\\\\", "/")
    if not Path(filename).exists():
        return filename
    
    if "/" in filename:
        directories, _, filename = filename.rpartition("/") 
        directories += "/"
    else:
        directories = ""
    
    if "." in filename:
        stem, _, suffix = filename.rpartition(".")
        suffix = "." + suffix
    else:
        stem, suffix = filename, ""

    num = 0
    while Path(f"{directories}{stem} ({num}){suffix}").exists():
        num += 1
    return f"{directories}{stem} ({num}){suffix}"
