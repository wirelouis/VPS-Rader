#!/usr/bin/env python3
"""Create a consistent private SQLite backup, including committed WAL transactions."""
import argparse, os, pathlib, sqlite3, tempfile

def backup(source, destination):
    source=pathlib.Path(source).resolve(strict=True);destination=pathlib.Path(destination).absolute()
    if destination.exists() or destination.is_symlink():raise FileExistsError(destination)
    destination.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix='.radar-backup-',dir=destination.parent);os.close(fd)
    try:
        src=sqlite3.connect(source.as_uri()+'?mode=ro',uri=True,timeout=30)
        try:
            dst=sqlite3.connect(tmp,timeout=30)
            try:
                src.backup(dst,pages=128,sleep=.05)
                if dst.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('backup integrity check failed')
            finally:dst.close()
        finally:src.close()
        os.link(tmp,destination) # atomic, no overwrite, mode 0600 from mkstemp
        return destination
    finally:
        os.unlink(tmp)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('destination');p.add_argument('--source',default=os.getenv('DB_PATH','data/radar.db'));a=p.parse_args()
    print(backup(a.source,a.destination))
if __name__=='__main__':main()
