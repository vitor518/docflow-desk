"""
service.py — rodar em segundo plano, instância única e início automático ao entrar no sistema.

  * Windows: tarefa agendada do usuário (schtasks, "ao fazer logon"); não precisa de administrador.
  * Linux:   unidade `systemd --user`.

Os comandos de instalação podem ser apenas IMPRESSOS (`--print`), para a TI revisar antes.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import subprocess
import sys
from pathlib import Path

from .platform_support import APP_NAME, APP_SLUG, Platform

TASK_NAME = APP_NAME
UNIT_NAME = f"{APP_SLUG}.service"


# ── instância única ──────────────────────────────────────────────────────────
class SingleInstance:
    """Impede dois `run` ao mesmo tempo no mesmo usuário (trava de arquivo, Windows e Linux)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._fh = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+b")
        try:
            if sys.platform.startswith("win"):  # pragma: no cover - só roda no Windows
                import msvcrt
                fh.seek(0)
                if not fh.read(1):
                    fh.write(b"0")
                    fh.flush()
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self._fh = fh
        return True

    def release(self) -> None:
        if self._fh:
            try:
                if sys.platform.startswith("win"):  # pragma: no cover
                    import msvcrt
                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            self._fh.close()
            self._fh = None


def setup_logging(state_dir: Path, verbose: bool = False) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(state_dir / "desk.log", maxBytes=1_000_000, backupCount=3,
                                                   encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    root.addHandler(handler)
    if sys.stderr and sys.stderr.isatty():
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        root.addHandler(console)


# ── autoinício ───────────────────────────────────────────────────────────────
def _python_for_background(plat: Platform) -> str:
    exe = Path(sys.executable)
    if plat.is_windows:  # pythonw não abre janela de console
        pyw = exe.with_name("pythonw.exe")
        if pyw.exists():
            return str(pyw)
    return str(exe)


def windows_install_command(plat: Platform, python: str | None = None) -> list[str]:
    py = python or _python_for_background(plat)
    run = f'"{py}" -m docflow_desk run'
    return ["schtasks", "/Create", "/TN", TASK_NAME, "/SC", "ONLOGON", "/TR", run, "/F"]


def windows_uninstall_command() -> list[str]:
    return ["schtasks", "/Delete", "/TN", TASK_NAME, "/F"]


def systemd_unit(python: str | None = None) -> str:
    py = python or sys.executable
    return (
        "[Unit]\n"
        "Description=DocFlow Desk - organizador de pastas do usuário\n\n"
        "[Service]\n"
        f"ExecStart={py} -m docflow_desk run\n"
        "Restart=on-failure\n"
        "RestartSec=30\n"
        "Nice=10\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def systemd_unit_path(plat: Platform, home: Path) -> Path:
    base = Path(plat.env.get("XDG_CONFIG_HOME") or home / ".config")
    return base / "systemd" / "user" / UNIT_NAME


def install(plat: Platform, home: Path, print_only: bool = False, out=print) -> int:
    if plat.is_windows:
        cmd = windows_install_command(plat)
        out("Comando: " + " ".join(cmd))
        if print_only:
            return 0
        return subprocess.run(cmd).returncode
    if plat.name == "linux":
        unit = systemd_unit_path(plat, home)
        out(f"Arquivo: {unit}\n{systemd_unit()}")
        out("Depois: systemctl --user daemon-reload && systemctl --user enable --now " + UNIT_NAME)
        if print_only:
            return 0
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(systemd_unit(), encoding="utf-8")
        for cmd in (["systemctl", "--user", "daemon-reload"],
                    ["systemctl", "--user", "enable", "--now", UNIT_NAME]):
            if subprocess.run(cmd).returncode != 0:
                out("Não consegui ativar pelo systemd; rode manualmente os comandos acima.")
                return 1
        return 0
    out(f"Início automático não é suportado em {plat.label}.")
    return 2


def uninstall(plat: Platform, home: Path, print_only: bool = False, out=print) -> int:
    if plat.is_windows:
        cmd = windows_uninstall_command()
        out("Comando: " + " ".join(cmd))
        return 0 if print_only else subprocess.run(cmd).returncode
    if plat.name == "linux":
        unit = systemd_unit_path(plat, home)
        out(f"Comandos: systemctl --user disable --now {UNIT_NAME}; remover {unit}")
        if print_only:
            return 0
        subprocess.run(["systemctl", "--user", "disable", "--now", UNIT_NAME])
        unit.unlink(missing_ok=True)
        subprocess.run(["systemctl", "--user", "daemon-reload"])
        return 0
    out(f"Início automático não é suportado em {plat.label}.")
    return 2
