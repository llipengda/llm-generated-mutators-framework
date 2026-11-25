"""Validated attachments. Untrusted archive names never become server paths."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import zipfile

from pypdf import PdfReader
from fastapi import UploadFile

from chat_backend.store import document, array, Record, Store, uid, now


@dataclass(frozen=True)
class Limits:
    file_bytes: int = 50 * 1024**2
    session_bytes: int = 200 * 1024**2
    extracted_bytes: int = 500 * 1024**2
    seed_count: int = 10000

    def __post_init__(self) -> None:
        if min(self.file_bytes, self.session_bytes, self.extracted_bytes, self.seed_count) <= 0:
            raise ValueError('Upload limits must all be positive')

    @classmethod
    def environment(cls) -> Limits:
        return cls(**{key: int(os.environ.get('PEACH_CHAT_' + key.upper(), str(value)))
                      for key, value in vars(cls()).items()})


def extract_seeds(source: Path, destination: Path, limits: Limits) -> list[dict[str, str]]:
    mapping: list[dict[str, str]] = []
    total = 0
    names: set[str] = set()
    with zipfile.ZipFile(source) as archive:
        for member in archive.infolist():
            name = member.filename
            path = PurePosixPath(name)
            mode = member.external_attr >> 16
            if (path.is_absolute() or '..' in path.parts or '\\' in name or ':' in name
                    or stat.S_ISLNK(mode) or (mode and stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR))):
                raise ValueError('ZIP contains unsafe paths or special files')
            key = str(path).casefold()
            if key in names:
                raise ValueError('ZIP contains duplicate paths')
            names.add(key)
            if member.is_dir():
                continue
            if member.file_size == 0:
                raise ValueError('ZIP contains an empty seed')
            total += member.file_size
            if total > limits.extracted_bytes or len(mapping) >= limits.seed_count:
                raise ValueError('ZIP exceeds extracted size or seed count limit')
            target = destination / f'{len(mapping):05d}.raw'
            with archive.open(member) as reader, target.open('wb') as writer:
                copied = 0
                while chunk := reader.read(1024 * 1024):
                    copied += len(chunk)
                    if copied > member.file_size:
                        raise ValueError('ZIP size mismatch')
                    writer.write(chunk)
            mapping.append({'file': target.name, 'original_name': name})
    if not mapping:
        raise ValueError('ZIP has no seeds')
    return mapping


def prepare(source: Path, directory: Path, kind: str, suffix: str, name: str, limits: Limits) -> list[dict[str, str]]:
    mapping: list[dict[str, str]] = []
    text = ''
    if kind == 'spec':
        if suffix == '.pdf':
            try:
                reader = PdfReader(source)
                text = '\n\n'.join(f'[page {i+1}]\n{page.extract_text() or ""}' for i, page in enumerate(reader.pages))
            except Exception as error:
                raise ValueError('PDF cannot be parsed') from error
        else:
            text = source.read_text(encoding='utf-8-sig')
        if not text.strip() or (suffix == '.pdf' and not any(line.strip() and not line.startswith('[page ') for line in text.splitlines())):
            raise ValueError('Document has no searchable text; OCR is not supported')
        (directory / 'text.txt').write_text(text, encoding='utf-8')
    else:
        seeds = directory / 'seeds'
        seeds.mkdir()
        if suffix == '.zip':
            try:
                mapping = extract_seeds(source, seeds, limits)
            except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as error:
                raise ValueError('ZIP cannot be read; encrypted or unsupported archives are not supported') from error
        else:
            shutil.copyfile(source, seeds / '00000.raw')
            mapping = [{'file': '00000.raw', 'original_name': name}]
    return mapping


async def upload(store: Store, session: str, kind: str, file: UploadFile, limits: Limits) -> Record:
    if kind not in {'spec', 'seed'}:
        raise ValueError('kind must be spec or seed')
    name = (file.filename or 'upload').replace('\\', '/').split('/')[-1]
    suffix = Path(name).suffix.lower()
    if kind == 'spec' and suffix not in {'.pdf', '.txt'}:
        raise ValueError('Specifications must be PDF or TXT')
    identifier = uid()
    directory = store.root / 'attachments' / session / identifier
    directory.mkdir(parents=True)
    source = directory / ('source' + (suffix if kind == 'spec' or suffix == '.zip' else '.raw'))
    size = 0
    digest = hashlib.sha256()
    try:
        with source.open('wb') as stream:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > limits.file_bytes:
                    raise ValueError('File exceeds upload size limit')
                stream.write(chunk)
                digest.update(chunk)
        if size == 0:
            raise ValueError('Empty files are not supported')
        mapping = await asyncio.to_thread(prepare, source, directory, kind, suffix, name, limits)
        record: Record = document(id=identifier, session_id=session, kind=kind, name=name, size=size,
                              sha256=digest.hexdigest(), path=str(source), directory=str(directory),
                              seed_map=mapping, extracted_bytes=sum(p.stat().st_size for p in (directory / 'seeds').glob('*')),
                              created_at=now())
        with store.transaction() as db:
            existing = store.list('attachment', session, db)
            if sum(int(str(a['size'])) for a in existing) + size > limits.session_bytes:
                raise ValueError('Session upload size limit exceeded')
            if sum(int(str(a.get('extracted_bytes', 0))) for a in existing) + int(str(record['extracted_bytes'])) > limits.extracted_bytes:
                raise ValueError('Session extracted size limit exceeded')
            if sum(len(array(a.get('seed_map', []))) for a in existing) + len(mapping) > limits.seed_count:
                raise ValueError('Session seed count limit exceeded')
            store.save('attachment', record, db)
        return record
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    finally:
        await file.close()
