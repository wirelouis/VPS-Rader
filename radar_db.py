"""Atomic schema migrations and consistent pre-upgrade SQLite backups."""
import os
import sqlite3
from pathlib import Path
from contextlib import closing

SCHEMA_VERSION=1

def statements(c,sql):
    # sqlite3.executescript implicitly commits an open transaction. Execute
    # complete static DDL statements individually inside the caller's transaction.
    chunk=''
    for line in sql.splitlines(keepends=True):
        chunk+=line
        # Some legacy DDL has several statements on one line.
        while ';' in chunk:
            pos=chunk.index(';')+1
            part=chunk[:pos]
            if not sqlite3.complete_statement(part):break
            c.execute(part);chunk=chunk[pos:]
    if chunk.strip():c.execute(chunk)

def prepare(path):
    path=Path(path)
    if not path.is_file() or not path.stat().st_size:return
    with closing(sqlite3.connect(str(path),timeout=30)) as source:
        version=source.execute('PRAGMA user_version').fetchone()[0]
        if version>SCHEMA_VERSION:raise RuntimeError('database schema newer than this application')
        if version==SCHEMA_VERSION:return
        if not source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='products'").fetchone():return
        backup=path.with_name(path.name+'.before-schema-'+str(SCHEMA_VERSION)+'.bak')
        if backup.exists():
            with closing(sqlite3.connect(str(backup))) as c:
                if c.execute('PRAGMA quick_check').fetchone()[0]=='ok':return
            raise RuntimeError('existing pre-upgrade backup failed integrity check')
        temp=backup.with_suffix(backup.suffix+'.tmp')
        if temp.exists():temp.unlink()
        fd=os.open(temp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600);os.close(fd)
        try:
            with closing(sqlite3.connect(str(temp))) as dest:
                source.backup(dest)
                if dest.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                    raise RuntimeError('pre-upgrade backup failed integrity check')
            os.replace(temp,backup)
        finally:
            if temp.exists():temp.unlink()

def finish(c):
    c.execute('PRAGMA user_version='+str(SCHEMA_VERSION))
