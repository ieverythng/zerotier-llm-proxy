"""Write only the viewer's public projection for a user-selected sidebar file."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import time

from .client import StackClient
from .lifecycle import StackLifecycle
from .observatory import BoundedStatusOpener, OwnedStatus, _snapshot


NAME = 'watson-observatory.json'


def export(source, directory):
    # Collect and sanitize first. A failed poll never replaces a good capture.
    data = _snapshot(source.status())
    data['captured_at'] = datetime.now(timezone.utc).isoformat()
    payload = json.dumps(data, allow_nan=False, separators=(',', ':'))
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / NAME
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=directory, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(payload)
        except BaseException:
            handle.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--canonical-root', required=True, type=Path)
    parser.add_argument('--directory', required=True, type=Path)
    parser.add_argument('--watch', action='store_true')
    args = parser.parse_args(argv)
    root = args.canonical_root.resolve()
    client = StackClient(state_dir=root / '.runtime/local-stack', opener=BoundedStatusOpener())
    source = OwnedStatus(StackLifecycle(client=client, state_dir=client.state_dir, registry_path=root / 'config/models.json'))
    print(f'Sidebar snapshot: {args.directory.resolve() / NAME}', flush=True)
    if args.watch:
        print('Refreshes every 3 s. Ctrl+C ends export only. Import this file in the DSH right panel.', flush=True)
    was_ok = None
    try:
        while True:
            try:
                export(source, args.directory)
                ok = True
            except (OSError, ValueError, RuntimeError):
                ok = False
            if ok != was_ok:
                print('Snapshot ready.' if ok else 'No fresh export: verified status unavailable or output not writable.', flush=True)
                was_ok = ok
            if not args.watch:
                return 0 if ok else 1
            time.sleep(3)
    except KeyboardInterrupt:
        return 0


if __name__ == '__main__':
    sys.exit(main())
