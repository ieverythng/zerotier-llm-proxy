"""Read-only sizing for Watson model builds. Never open weights, follow links or delete files.

Run with `python -B scripts/windows/local_model_storage.py [--json]`.
GB is decimal. File length is not allocated space: hard links, compression, sparse
files and other activity make drive free space the authoritative pressure signal.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import stat


ROOT = Path(__file__).resolve().parents[2]


def linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def measure(directory):
    """Report multi-link bytes separately. Do not promise reclaimable bytes."""
    counts = dict(files=0, logical_bytes=0, single_link_bytes=0, skipped_links=0, errors=0)
    pending = [directory]
    while pending:
        path = pending.pop()
        try:
            if linked(path.lstat()):
                counts['skipped_links'] += 1
                continue
            with os.scandir(path) as entries:
                for entry in entries:
                    try:
                        # Windows DirEntry.stat reports st_nlink=0 from FindFirstFile.
                        # lstat asks for the actual link count without resolving links.
                        info = os.lstat(entry.path)
                        if linked(info):
                            counts['skipped_links'] += 1
                        elif stat.S_ISDIR(info.st_mode):
                            pending.append(Path(entry.path))
                        elif stat.S_ISREG(info.st_mode):
                            counts['files'] += 1
                            counts['logical_bytes'] += info.st_size
                            if info.st_nlink == 1:
                                counts['single_link_bytes'] += info.st_size
                    except OSError:
                        counts['errors'] += 1
        except OSError:
            counts['errors'] += 1
    return counts


def inventory(root, models):
    runtime = root / '.runtime'
    trials = runtime / 'hill-r43'
    paths = []
    if runtime.exists() and not linked(runtime.lstat()):
        deps = runtime / 'local-model-deps'
        if deps.exists() and not linked(deps.lstat()):
            paths.extend(('runtime', p) for p in sorted(deps.iterdir())
                         if stat.S_ISDIR(p.lstat().st_mode) and not linked(p.lstat()))
        if trials.exists() and not linked(trials.lstat()):
            paths.extend(('trial', trials / child) for child in ('downloads', 'engines', 'qwen-0.1.84'))
    if models.exists() and not linked(models.lstat()):
        pack = models / 'watson-r43'
        if pack.exists() and not linked(pack.lstat()):
            paths.extend(('model', pack / child) for child in ('pi', 'vision', 'sq', 'st'))
        compact = models / 'qwen4-civilian-strata'
        if compact.exists() and not linked(compact.lstat()):
            paths.extend(('Qwen', compact / child) for child in ('engine-0.1.75.1', 'engine-0.1.76-trial'))
    volumes = {}
    results = []
    for group, path in paths:
        if not path.exists():
            continue
        volume = path.anchor
        if volume not in volumes:
            volumes[volume] = shutil.disk_usage(volume).free
        results.append(dict(volume=volume, group=group, folder=path.name, **measure(path)))
    return dict(free_bytes=volumes, folders=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    data = inventory(ROOT, Path('D:/MODELS'))
    if args.json:
        print(json.dumps(data, indent=2))
        return
    for drive, free in data['free_bytes'].items():
        print(f'{drive} free: {free / 1e9:.2f} GB')
    print('GB by folder. Single-link excludes hard-linked files; neither column is a deletion estimate.')
    print('Drive    Logical Single-link   Skips Errors    Scope / folder')
    for row in data['folders']:
        print(f"{row['volume']:<7} {row['logical_bytes']/1e9:8.3f} {row['single_link_bytes']/1e9:11.3f}"
              f" {row['skipped_links']:7} {row['errors']:6}    {row['group']} / {row['folder']}")


if __name__ == '__main__':
    main()
