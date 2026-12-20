"""
platform_support.py — tudo o que depende do sistema operacional fica neste arquivo.

O restante do programa pergunta a esta camada:
  * em que sistema estou?                       -> detect_os()
  * onde ficam Downloads, Área de Trabalho...?  -> Platform.known_dir()
  * quais pastas são do sistema?                -> Platform.system_dirs()
  * este arquivo é oculto / só existe na nuvem? -> Platform.is_hidden(), is_cloud_placeholder()
  * algum programa está usando este arquivo?    -> Platform.probe()
  * onde ficam configuração, política e estado? -> Platform.user_config_file() etc.

Suporte: Windows e Linux. Em outros sistemas (ex.: macOS) o programa só SIMULA; nunca move nada.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Mapping

WINDOWS, LINUX, OTHER = "windows", "linux", "other"
APP_NAME = "DocFlowDesk"
APP_SLUG = "docflow-desk"

# Atributos de arquivo do Windows (st_file_attributes)
_ATTR_HIDDEN = 0x2
_ATTR_SYSTEM = 0x4
_ATTR_OFFLINE = 0x1000
_ATTR_RECALL_ON_OPEN = 0x40000
_ATTR_RECALL_ON_DATA_ACCESS = 0x400000
_HIDDEN_MASK = _ATTR_HIDDEN | _ATTR_SYSTEM
_CLOUD_MASK = _ATTR_OFFLINE | _ATTR_RECALL_ON_OPEN | _ATTR_RECALL_ON_DATA_ACCESS

_WIN_FOLDER_IDS = {
    "DOWNLOAD": "{374DE290-123F-4565-9164-39C4925E467B}",
    "DESKTOP": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "DOCUMENTS": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
}
_FALLBACK_NAMES = {"DOWNLOAD": "Downloads", "DESKTOP": "Desktop", "DOCUMENTS": "Documents"}
KNOWN_KINDS = tuple(_FALLBACK_NAMES)

_LINUX_SYSTEM_DIRS = ("/etc", "/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/boot", "/dev",
                      "/proc", "/sys", "/var", "/opt", "/root", "/snap", "/run", "/srv")


def make_guid(text: str):
    """Monta a estrutura GUID do Windows a partir de '{xxxxxxxx-xxxx-...}' (usada por SHGetKnownFolderPath)."""
    import ctypes
    import uuid

    class GUID(ctypes.Structure):  # tipos de largura fixa: igual ao DWORD/WORD do Windows em qualquer plataforma
        _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                    ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]

    u = uuid.UUID(text)
    return GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))


def detect_os() -> str:
    """Identifica o sistema operacional em que o programa está rodando."""
    if sys.platform.startswith("win"):
        return WINDOWS
    if sys.platform.startswith("linux"):
        return LINUX
    return OTHER


# ── "algo está usando este arquivo?" ─────────────────────────────────────────
class InUseProbe:
    """Interface: decide se um arquivo/pasta está em uso. Nunca lança exceção."""

    can_check_dirs = False

    def refresh(self) -> None:
        """Chamado no início de cada plano: descarta o que foi lido antes (os processos mudam)."""

    def file_in_use(self, path: Path) -> bool:
        return False

    def dir_in_use(self, path: Path) -> bool:
        return False


class NullProbe(InUseProbe):
    """Não verifica nada (check_open_files: false)."""


class SetProbe(InUseProbe):
    """
    Probe baseada em um conjunto de caminhos abertos (arquivos abertos e pastas de trabalho de
    processos). Subclasses preenchem `_collect()`; os testes usam o conjunto direto.
    """

    can_check_dirs = True

    def __init__(self, opened: set[str] | None = None):
        self._opened = opened
        self._injected = opened is not None

    def refresh(self) -> None:
        if not self._injected:
            self._opened = None

    def _collect(self) -> set[str]:
        return set()

    def opened(self) -> set[str]:
        if self._opened is None:
            self._opened = {os.path.normcase(os.path.realpath(p)) for p in self._collect()}
        return self._opened

    def file_in_use(self, path: Path) -> bool:
        return os.path.normcase(os.path.realpath(path)) in self.opened()

    def dir_in_use(self, path: Path) -> bool:
        real = os.path.normcase(os.path.realpath(path))
        prefix = real.rstrip(os.sep) + os.sep
        return any(o == real or o.startswith(prefix) for o in self.opened())


class LinuxProbe(SetProbe):
    """Lê /proc: arquivos abertos e pasta de trabalho (cwd) dos processos que o usuário pode ver."""

    def _collect(self) -> set[str]:
        found: set[str] = set()
        proc = Path("/proc")
        if not proc.is_dir():
            return found
        for pid_dir in proc.iterdir():
            if not pid_dir.name.isdigit():
                continue
            try:
                found.add(os.readlink(pid_dir / "cwd"))
            except OSError:
                pass
            try:
                with os.scandir(pid_dir / "fd") as it:
                    for fd in it:
                        try:
                            target = os.readlink(fd.path)
                        except OSError:
                            continue
                        if target.startswith("/"):
                            found.add(target)
            except OSError:
                continue
        return found


class WindowsProbe(SetProbe):
    """
    Windows: um arquivo está "em uso" se não dá para abri-lo com acesso exclusivo (CreateFileW com
    compartilhamento zero). Para PASTAS (renomear projetos) é preciso o pacote opcional `psutil`;
    sem ele, `can_check_dirs` é False e o organizador não renomeia pastas.
    """

    def __init__(self, opened: set[str] | None = None):
        super().__init__(opened)
        try:
            import psutil  # noqa: F401
            self.can_check_dirs = True
        except ImportError:
            self.can_check_dirs = False

    def _collect(self) -> set[str]:
        found: set[str] = set()
        try:
            import psutil
        except ImportError:
            return found
        for proc in psutil.process_iter(["pid"]):
            try:
                found.add(proc.cwd())
                for f in proc.open_files():
                    found.add(f.path)
            except Exception:  # processos de outros usuários/sistema: sem permissão
                continue
        return found

    def file_in_use(self, path: Path) -> bool:
        if self._opened is not None:  # conjunto injetado (testes)
            return super().file_in_use(path)
        return _windows_exclusive_open_fails(path)


def _windows_exclusive_open_fails(path: Path) -> bool:  # pragma: no cover - só roda no Windows
    """True se outro processo mantém o arquivo aberto (erros 32/33: violação de compartilhamento/bloqueio)."""
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        invalid = wintypes.HANDLE(-1).value
        handle = k32.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)  # GENERIC_READ, sem share
        if handle == invalid or handle is None:
            return ctypes.get_last_error() in (32, 33)
        k32.CloseHandle(handle)
        return False
    except Exception:
        return False  # na dúvida não bloqueia; o movimento falhará sozinho se o arquivo estiver preso


# ── a plataforma ─────────────────────────────────────────────────────────────
class Platform:
    def __init__(self, name: str | None = None, env: Mapping[str, str] | None = None):
        self.name = name or detect_os()
        self.env: Mapping[str, str] = os.environ if env is None else env

    # --- identidade ---
    @property
    def is_windows(self) -> bool:
        return self.name == WINDOWS

    @property
    def can_apply(self) -> bool:
        """Só Windows e Linux podem MOVER arquivos. Os demais apenas simulam."""
        return self.name in (WINDOWS, LINUX)

    @property
    def label(self) -> str:
        return {WINDOWS: "Windows", LINUX: "Linux"}.get(self.name, sys.platform)

    # --- pastas conhecidas ---
    def home(self) -> Path:
        return Path.home()

    def known_dir(self, kind: str, home: Path) -> Path:
        """Downloads / Área de Trabalho / Documentos do usuário, no idioma e no local reais do sistema."""
        if kind not in _FALLBACK_NAMES:
            raise KeyError(kind)
        found = self._windows_known_folder(kind) if self.is_windows else self._xdg_dir(kind, home)
        return found or (home / _FALLBACK_NAMES[kind])

    def _xdg_dir(self, kind: str, home: Path) -> Path | None:
        cfg_home = Path(self.env.get("XDG_CONFIG_HOME") or home / ".config")
        try:
            for line in (cfg_home / "user-dirs.dirs").read_text(encoding="utf-8").splitlines():
                m = re.match(rf'\s*XDG_{kind}_DIR="(.*)"', line)
                if m:
                    return Path(m.group(1).replace("$HOME", str(home)))
        except OSError:
            pass
        return None

    def _windows_known_folder(self, kind: str) -> Path | None:  # pragma: no cover - só roda no Windows
        try:
            import ctypes

            guid = make_guid(_WIN_FOLDER_IDS[kind])
            out = ctypes.c_wchar_p()
            shell32, ole32 = ctypes.windll.shell32, ctypes.windll.ole32
            if shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)) != 0:
                return None
            value = out.value
            ole32.CoTaskMemFree(out)
            return Path(value) if value else None
        except Exception:
            return None

    def standard_dirs(self, home: Path) -> set[Path]:
        return {self.known_dir(k, home) for k in KNOWN_KINDS}

    # --- pastas proibidas ---
    def system_dirs(self, home: Path) -> list[Path]:
        if self.is_windows:
            names = ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData")
            dirs = [Path(self.env[n]) for n in names if self.env.get(n)]
            dirs.append(home / "AppData")
            return dirs or [Path("C:/Windows"), Path("C:/Program Files"), home / "AppData"]
        return [Path(p) for p in _LINUX_SYSTEM_DIRS]

    # --- onde ficam as coisas do programa ---
    def user_config_file(self, home: Path) -> Path:
        if self.is_windows:
            base = Path(self.env.get("APPDATA") or home / "AppData" / "Roaming")
            return base / APP_NAME / "desk.yaml"
        base = Path(self.env.get("XDG_CONFIG_HOME") or home / ".config")
        return base / APP_SLUG / "desk.yaml"

    def system_config_file(self) -> Path:
        """Política da empresa (TI): vale para todos os usuários do computador."""
        if self.is_windows:
            return Path(self.env.get("ProgramData") or "C:/ProgramData") / APP_NAME / "desk.yaml"
        return Path("/etc") / APP_SLUG / "desk.yaml"

    def state_dir(self, home: Path) -> Path:
        if self.is_windows:
            base = Path(self.env.get("LOCALAPPDATA") or home / "AppData" / "Local")
            return base / APP_NAME
        base = Path(self.env.get("XDG_STATE_HOME") or home / ".local" / "state")
        return base / APP_SLUG

    # --- atributos de arquivo ---
    def is_hidden(self, name: str, attrs: int | None = None) -> bool:
        if name.startswith("."):
            return True
        return bool(self.is_windows and attrs and attrs & _HIDDEN_MASK)

    def is_cloud_placeholder(self, attrs: int | None) -> bool:
        """OneDrive 'Arquivos sob demanda': tocar no arquivo dispara um download. Não mexemos."""
        return bool(self.is_windows and attrs and attrs & _CLOUD_MASK)

    # --- uso de arquivos ---
    def probe(self, enabled: bool = True) -> InUseProbe:
        if not enabled:
            return NullProbe()
        if self.name == LINUX:
            return LinuxProbe()
        if self.is_windows:
            return WindowsProbe()
        return NullProbe()
