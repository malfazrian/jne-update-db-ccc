"""Resume saved AWB chunks and continue RT/FW/template processing."""
import argparse
import csv
import json
import re
from pathlib import Path

from apex_query import upload_apex
from file_ops import get_base_filename, get_tracker_value, is_already_done


def discover_sources(base_dir):
    from update_db import build_step1_worker_dir
    workers = base_dir / "temp" / "step1_workers"
    manifest = base_dir / "temp" / "run_sources.json"
    if manifest.exists():
        sources = json.loads(manifest.read_text(encoding="utf-8"))
    else:
        log = base_dir / "temp" / "tracker" / "log.txt"
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        sources = []
        for index, line in enumerate(lines):
            match = re.fullmatch(r"Found (\d+) matching Excel files:", line.strip())
            if match:
                sources = lines[index + 1:index + 1 + int(match[1])]
    if not sources:
        raise ValueError("Daftar input run terakhir tidak ditemukan.")
    if not manifest.exists():
        # Legacy runs may have removed inputs after printing the discovery list.
        # Match the actual worker stems; never attach a tracker by list position.
        recovered = []
        for worker in sorted(workers.iterdir()):
            if not worker.is_dir():
                continue
            index = int(worker.name.split("_", 1)[0])
            matches = [source for source in sources if
                       build_step1_worker_dir(base_dir / "temp", index, Path(source)) == worker]
            if len(matches) != 1:
                raise ValueError(f"Sumber worker tidak dapat dipastikan: {worker}")
            recovered.append(matches[0])
        sources = recovered
    for index, source in enumerate(sources, 1):
        worker = build_step1_worker_dir(base_dir / "temp", index, Path(source))
        if not worker.is_dir():
            # File di antrian STEP 1 yang belum kebagian worker — diproses baru.
            continue
    return sources


def query_stage(*, resume=False, **kwargs):
    """Reuse completed stages, or a matching saved tracker; never guess ownership."""
    source = kwargs["source_path"]
    merged = kwargs["merged_dir"] / f"Updated {source.stem}.csv"
    if resume and merged.exists():
        print(f"Menggunakan hasil query tersimpan: {merged}")
        return merged
    files = list(kwargs["upload_dir"].glob("*.csv"))
    tracker = kwargs["tracker_dir"] / "status_tracker.csv"
    matching = False
    if resume and files and tracker.exists():
        with tracker.open(newline="", encoding="utf-8") as stream:
            names = {row["filename"] for row in csv.DictReader(stream)}
        matching = bool(names) and names <= {get_base_filename(f.name) for f in files}
    result = upload_apex(**kwargs, resume=matching)
    if not result:
        raise RuntimeError(f"Query belum lengkap: {source}; laporan dihentikan.")
    return result


def show_status(base_dir):
    from update_db import build_step1_worker_dir
    sources = discover_sources(base_dir)
    for index, source in enumerate(sources, 1):
        worker = build_step1_worker_dir(base_dir / "temp", index, Path(source))
        tracker = worker / "tracker" / "status_tracker.csv"
        files = list((worker / "awb" / "upload").glob("*.csv"))
        done = sum(is_already_done(tracker, get_base_filename(f.name)) for f in files)
        status = base_dir / "data" / "status" / f"{Path(source).stem} processed_status.csv"
        print(f"{Path(source).name}: chunk {done}/{len(files)} selesai; status CSV={status.exists()}")
        hosts = {}
        for file in files:
            if not is_already_done(tracker, get_base_filename(file.name)):
                host = get_tracker_value(tracker, file.name, "uploaded_host") or "belum punya host"
                hosts[host] = hosts.get(host, 0) + 1
        if hosts:
            print(f"  Pending: {hosts}")
    return sources


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", action="store_true", help="Lihat progres saja")
    args = parser.parse_args()
    base = Path(__file__).resolve().parent
    show_status(base)
    if args.status:
        return
    # Older runs have no lock file: detect a live writer before touching trackers.
    import os
    import subprocess
    if os.name == "nt":
        command = "Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^python(w)?\\.exe$' } | Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
        output = subprocess.check_output(["powershell", "-NoProfile", "-Command", command], text=True)
        processes = json.loads(output) if output.strip() else []
        if isinstance(processes, dict):
            processes = [processes]
        for process in processes:
            cmd = process.get("CommandLine") or ""
            if process["ProcessId"] != os.getpid() and any(
                name in cmd for name in ("update_db.py", "resume_step6.py")
            ):
                raise RuntimeError(f"Proses bot masih aktif (PID {process['ProcessId']}); hentikan sebelum resume.")
    from update_db import main as pipeline, run_with_logging
    run_with_logging(lambda: pipeline(resume=True), base / "temp" / "tracker" / "resume.log")


if __name__ == "__main__":
    main()
