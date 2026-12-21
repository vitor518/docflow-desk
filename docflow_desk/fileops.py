"""
fileops.py — mover arquivos sem NUNCA sobrescrever nem perder conteúdo (Windows e Linux).

* Linux:   o destino é criado de forma exclusiva (hard link + remoção da origem). rename() comum
           substituiria um arquivo existente em silêncio; aqui isso é impossível.
* Windows: os.rename() recusa destino existente (FileExistsError), então já é "sem sobrescrever".
* Entre discos/volumes diferentes: copia, CONFERE (tamanho + SHA-256) e só então remove a origem.
"""

from __future__ import annotations

import errno
import hashlib
import logging
import os
import shutil
import sys
from pathlib import Path

log = logging.getLogger("docflow_desk.fileops")
_IS_WINDOWS = sys.platform.startswith("win")
_WIN_NOT_SAME_DEVICE = 17  # ERROR_NOT_SAME_DEVICE


def sha256_file(path: str | Path) -> str | None:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()
    except OSError as exc:
        log.error("Erro ao calcular hash de %s: %s", path, exc)
        return None


def unique_path(directory: Path, file_name: str) -> Path:
    """directory/file_name, ou com sufixo _2, _3... se já existir (nunca devolve um caminho ocupado)."""
    directory.mkdir(parents=True, exist_ok=True)
    stem, ext = os.path.splitext(file_name)
    candidate = directory / file_name
    n = 2
    while os.path.lexists(candidate):
        candidate = directory / f"{stem}_{n}{ext}"
        n += 1
    return candidate


def rename_checked(src: Path, dest: Path) -> None:
    """Renomeia recusando destino existente (também em sistemas sem hard link, como FAT/exFAT)."""
    if os.path.lexists(dest):
        raise FileExistsError(errno.EEXIST, "destino já existe", str(dest))
    os.rename(src, dest)


def _copy_verify_move(src: Path, dest: Path) -> None:
    """Copia para um temporário, confere tamanho e SHA-256, publica sem sobrescrever e só então remove a origem."""
    tmp = dest.with_name(f".{dest.name}.docflow-desk-part")
    try:
        shutil.copy2(src, tmp)
        digest_src, digest_tmp = sha256_file(src), sha256_file(tmp)
        if digest_src is None or digest_src != digest_tmp or src.stat().st_size != tmp.stat().st_size:
            raise OSError(errno.EIO, "a cópia não confere com o original; a origem foi mantida", str(src))
        rename_checked(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    try:
        src.unlink()
    except OSError:
        dest.unlink(missing_ok=True)  # nunca deixa duas cópias; a origem continua onde estava
        raise


def _is_cross_device(exc: OSError) -> bool:
    return exc.errno == errno.EXDEV or getattr(exc, "winerror", None) == _WIN_NOT_SAME_DEVICE


def no_clobber_move(src: Path | str, dest: Path | str) -> None:
    """Move src -> dest sem jamais sobrescrever o que já existe em dest (FileExistsError em caso de colisão)."""
    src, dest = Path(src), Path(dest)
    if _IS_WINDOWS:
        try:
            rename_checked(src, dest)
        except OSError as exc:
            if isinstance(exc, FileExistsError) or not _is_cross_device(exc):
                raise
            _copy_verify_move(src, dest)
        return
    try:
        os.link(src, dest)
    except FileExistsError:
        raise
    except OSError as exc:
        if _is_cross_device(exc):
            _copy_verify_move(src, dest)
        else:  # sistema de arquivos sem hard link (FAT/exFAT...) ou proibido pelo kernel
            rename_checked(src, dest)
        return
    try:
        os.unlink(src)
    except OSError:
        os.unlink(dest)  # desfaz o link: nunca deixa duas cópias
        raise
